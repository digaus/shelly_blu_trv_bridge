"""Run from the repository root: python3 -B -m unittest discover -s tests -v"""
import asyncio
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import stubs

import custom_components.shelly_blu_trv_bridge as bridge
from custom_components.shelly_blu_trv_bridge import climate, sensor as sensor_platform
from custom_components.shelly_blu_trv_bridge.client import ShellyClient, ShellyRpcError, TrvState
from custom_components.shelly_blu_trv_bridge.climate import BluTrv
from custom_components.shelly_blu_trv_bridge.config_flow import ShellyBluTrvOptions
from custom_components.shelly_blu_trv_bridge.coordinator import TrvCoordinator
from custom_components.shelly_blu_trv_bridge.sensor import GatewayConnections, TrvBattery

ADDR = "aa:bb:cc:dd:ee:ff"
OTHER = "11:22:33:44:55:66"


def device(addr, number=200, last_updated_ts=1000):
    return {"key": f"bthomedevice:{number}", "config": {"addr": addr},
            "status": {"last_updated_ts": last_updated_ts}}


def sensor(addr, number, obj_id, idx, value):
    return {"key": f"bthomesensor:{number}", "status": {"value": value},
            "config": {"addr": addr, "obj_id": obj_id, "idx": idx}}


TRV = [
    {"key": "bthomecontrol:200", "config": {}, "status": {}},
    device(OTHER), sensor(OTHER, 200, 0x01, 0, 93), sensor(OTHER, 204, 0x45, 0, 5.0),
    device(ADDR, 201, 2000), sensor(ADDR, 201, 0x45, 0, 21.5),
    sensor(ADDR, 202, 0x45, 1, 19.8), sensor(ADDR, 203, 0x01, 0, 77),
]


class FakeGateway(ShellyClient):
    """Answers from a component list, two per page, and records every call."""

    def __init__(self, components=(), replies=()):
        super().__init__(MagicMock(), "192.0.2.1")
        self.components, self.replies, self.calls = list(components), list(replies), []

    async def rpc(self, method, params=None):
        self.calls.append((method, params))
        if method == "Shelly.GetComponents":
            offset = params["offset"]
            return {"components": self.components[offset:offset + 2],
                    "total": len(self.components)}
        if method.startswith("BTHome."):
            return {"added": "x"}
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def called(self, prefix):
        return [call for call in self.calls if call[0].startswith(prefix)]


class ReadTest(unittest.IsolatedAsyncioTestCase):
    async def test_reads_only_the_values_of_this_trv_from_all_pages(self):
        for addr in (ADDR, ADDR.upper() + ",p"):
            state = await FakeGateway(TRV).read_trv(addr)
            self.assertEqual(state, TrvState(21.5, 19.8, 77, 2000))

    async def test_reading_never_contacts_the_trv(self):
        gateway = FakeGateway(TRV)
        await gateway.read_trv(ADDR)
        self.assertEqual(gateway.called("BLE."), [])

    async def test_errors_reported_by_the_gateway_are_kept(self):
        broken = device(ADDR)
        broken["status"]["errors"] = ["decrypt_failed"]
        self.assertEqual((await FakeGateway([broken]).read_trv(ADDR)).errors, ("decrypt_failed",))

    async def test_unknown_trv_is_an_error(self):
        with self.assertRaisesRegex(ShellyRpcError, "not set up on the gateway"):
            await FakeGateway([device(OTHER)]).read_trv(ADDR)


class SetupTest(unittest.IsolatedAsyncioTestCase):
    async def test_adds_device_and_all_sensors_without_address_suffix(self):
        gateway = FakeGateway([device(OTHER)])
        await gateway.setup_trv(ADDR + ",p")
        self.assertEqual(gateway.called("BTHome."), [
            ("BTHome.AddDevice", {"config": {"addr": ADDR}}),
            ("BTHome.AddSensor", {"config": {"addr": ADDR, "obj_id": 69, "idx": 0}}),
            ("BTHome.AddSensor", {"config": {"addr": ADDR, "obj_id": 69, "idx": 1}}),
            ("BTHome.AddSensor", {"config": {"addr": ADDR, "obj_id": 1, "idx": 0}}),
        ])

    async def test_adds_only_what_is_missing(self):
        gateway = FakeGateway(TRV[:-1])
        await gateway.setup_trv(ADDR)
        self.assertEqual(gateway.called("BTHome."), [
            ("BTHome.AddSensor", {"config": {"addr": ADDR, "obj_id": 1, "idx": 0}}),
        ])

    async def test_changes_nothing_when_complete(self):
        gateway = FakeGateway(TRV)
        await gateway.setup_trv(ADDR)
        self.assertEqual(gateway.called("BTHome."), [])


class WriteTest(unittest.IsolatedAsyncioTestCase):
    CONNECTED = {"flags": ["secure"]}

    async def test_writes_and_verifies_the_setpoint(self):
        gateway = FakeGateway(replies=[self.CONNECTED, None, {"data": "d700"}])
        self.assertEqual(await gateway.write_target(ADDR, 21.5), 21.5)
        self.assertEqual([call[0] for call in gateway.calls],
                         ["BLE.Client.Connect", "BLE.Client.Write", "BLE.Client.Read"])
        self.assertEqual(gateway.calls[0][1]["idle_timeout_ms"], 10000)
        self.assertEqual(gateway.calls[1][1]["data"], "d700")

    async def test_retries_once_when_the_trv_was_not_found(self):
        missed = ShellyRpcError("not found", -104)
        gateway = FakeGateway(replies=[missed, self.CONNECTED, None, {"data": "d700"}])
        self.assertEqual(await gateway.write_target(ADDR, 21.5), 21.5)
        gateway = FakeGateway(replies=[missed, missed])
        with self.assertRaises(ShellyRpcError):
            await gateway.write_target(ADDR, 21.5)
        self.assertEqual(len(gateway.calls), 2)

    async def test_does_not_retry_when_the_trv_is_not_paired(self):
        gateway = FakeGateway(replies=[ShellyRpcError("not paired", -109)])
        with self.assertRaises(ShellyRpcError):
            await gateway.write_target(ADDR, 21.5)
        self.assertEqual(len(gateway.calls), 1)


class RpcTest(unittest.IsolatedAsyncioTestCase):
    def client(self, reply=None):
        session = MagicMock()
        response = session.post.return_value.__aenter__.return_value
        response.raise_for_status = MagicMock()
        response.json = AsyncMock(return_value=reply)
        return ShellyClient(session, "192.0.2.1"), session

    async def test_error_keeps_code_and_message_and_is_shown_by_home_assistant(self):
        client, _ = self.client({"error": {"code": -109, "message": "no pairing"}})
        with self.assertRaisesRegex(stubs.HomeAssistantError, "BLE.Client.Connect.*no pairing") as caught:
            await client.rpc("BLE.Client.Connect")
        self.assertEqual(caught.exception.code, -109)

    async def test_timeout_names_its_reason(self):
        client, session = self.client()
        session.post.side_effect = asyncio.TimeoutError()
        with self.assertRaisesRegex(ShellyRpcError, "Shelly.GetComponents: TimeoutError"):
            await client.rpc("Shelly.GetComponents")

    async def test_only_calls_that_wait_for_the_trv_get_a_long_timeout(self):
        client, session = self.client({"result": {}})
        for method, expected in (("BLE.Client.Connect", 70), ("BTHome.AddDevice", 70),
                                 ("BTHome.AddSensor", 10), ("Shelly.GetComponents", 10)):
            await client.rpc(method)
            self.assertEqual(session.post.call_args.kwargs["timeout"], expected, method)


class CoordinatorTest(unittest.IsolatedAsyncioTestCase):
    def coordinator(self, **read_trv):
        client = MagicMock(read_trv=AsyncMock(**read_trv), write_target=AsyncMock(return_value=23.0))
        return TrvCoordinator(MagicMock(), MagicMock(), client, ADDR, "gateway-id")

    def test_gateway_is_asked_every_30_seconds(self):
        self.assertEqual(self.coordinator().update_interval.total_seconds(), 30)

    async def test_fresh_broadcast_is_returned(self):
        state = TrvState(21.5, 19.8, 77, time.time() - 14 * 60)
        self.assertEqual(await self.coordinator(return_value=state)._async_update_data(), state)

    async def test_every_failure_names_its_reason(self):
        for read_trv, reason in (
            ({"side_effect": ShellyRpcError("gateway: refused")}, "gateway: refused"),
            ({"return_value": TrvState(None, None, None, 0)}, "not received a temperature"),
            ({"return_value": TrvState(21.5, 19.8, 77, time.time() - 16 * 60)}, "for 16 minutes$"),
            ({"return_value": TrvState(21.5, 19.8, 77, 0, ("decrypt_failed",))}, "decrypt_failed"),
            ({"return_value": TrvState(None, None, None, 0, ("key_missing_or_bad",))}, "key_missing"),
        ):
            with self.subTest(reason), self.assertRaisesRegex(stubs.UpdateFailed, reason):
                await self.coordinator(**read_trv)._async_update_data()

    async def test_entities_show_the_broadcast_values(self):
        coordinator, entry = self.coordinator(), MagicMock(entry_id="entry")
        trv, battery = BluTrv(coordinator, entry), TrvBattery(coordinator, entry)
        self.assertIsNone(trv.native_target_temperature)
        self.assertIsNone(trv.native_current_temperature)
        self.assertIsNone(battery.native_value)
        coordinator.data = TrvState(21.5, 19.8, 77, 2000)
        self.assertEqual(trv.native_target_temperature, 21.5)
        self.assertEqual(trv.native_current_temperature, 19.8)
        self.assertEqual(battery.native_value, 77)

    async def test_new_setpoint_survives_older_broadcasts(self):
        old = TrvState(21.5, 19.8, 77, time.time())
        coordinator = self.coordinator(return_value=old)
        trv = BluTrv(coordinator, MagicMock())
        await coordinator.poll()

        # A poll that started before the write finishes after it.
        gate = asyncio.Event()

        async def slow_read(addr):
            await gate.wait()
            return old

        coordinator.client.read_trv = slow_read
        running = asyncio.create_task(coordinator.poll())
        await asyncio.sleep(0)
        await trv.async_set_temperature(temperature=23)
        coordinator.client.write_target.assert_awaited_once_with(ADDR, 23.0)
        self.assertEqual(trv.native_target_temperature, 23.0)
        gate.set()
        await running
        self.assertEqual(trv.native_target_temperature, 23.0)

        # Once confirmed, a change made on the TRV itself is shown at once.
        for broadcast in (23.0, 18.0):
            coordinator.client.read_trv = AsyncMock(
                return_value=TrvState(broadcast, 19.8, 77, time.time()))
            await coordinator.poll()
            self.assertEqual(trv.native_target_temperature, broadcast)

    async def test_unconfirmed_setpoint_is_given_up_after_a_minute(self):
        coordinator = self.coordinator(return_value=TrvState(21.5, 19.8, 77, time.time()))
        await coordinator.poll()
        await coordinator.write_target(23.0)
        with patch.object(time, "monotonic", return_value=time.monotonic() + 61):
            await coordinator.poll()
        self.assertEqual(coordinator.data.target, 21.5)

    async def test_missing_first_broadcast_is_retried_soon(self):
        with self.assertRaises(stubs.UpdateFailed) as caught:
            await self.coordinator(return_value=TrvState(None, None, None, 0))._async_update_data()
        self.assertEqual(caught.exception.retry_after, 10)

    async def test_address_suffix_does_not_change_the_identity(self):
        ids = set()
        for addr in (ADDR, ADDR + ",p"):
            coordinator = TrvCoordinator(MagicMock(), MagicMock(), MagicMock(), addr, "gateway-id")
            entry = MagicMock(entry_id="entry")
            ids.add((BluTrv(coordinator, entry)._attr_unique_id,
                     TrvBattery(coordinator, entry)._attr_unique_id,
                     *coordinator.device_info["identifiers"]))
        self.assertEqual(ids, {(f"entry_{ADDR}_trv", f"entry_{ADDR}_battery",
                                ("shelly_blu_trv_bridge", ADDR))})
        self.assertEqual(coordinator.device_info["via_device_id"], "gateway-id")

    async def test_scenes_can_set_the_heat_mode(self):
        await BluTrv(self.coordinator(), MagicMock()).async_set_hvac_mode("heat")


class EntrySetupTest(unittest.IsolatedAsyncioTestCase):
    async def setup_entry(self, addr, **setup_trv):
        entry = MagicMock(data={"host": "192.0.2.1", "trv_addr": addr}, options={})
        hass = MagicMock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        client = MagicMock(setup_trv=AsyncMock(**setup_trv))
        self.registry = MagicMock()
        self.registry.async_get_or_create.return_value.id = "gateway-id"
        with (patch.object(bridge, "ShellyClient", return_value=client),
              patch.object(bridge.dr, "async_get", return_value=self.registry),
              patch.object(bridge.dr, "async_entries_for_config_entry", return_value=[
                  MagicMock(id="gateway-id", identifiers={(bridge.DOMAIN, "192.0.2.1")}),
                  MagicMock(id="trv-id", identifiers={(bridge.DOMAIN, ADDR)})])):
            self.assertTrue(await bridge.async_setup_entry(hass, entry))
        hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(
            entry, ["sensor", "climate"])
        return entry, client

    async def added(self, platform, entry):
        entities = []
        await platform.async_setup_entry(MagicMock(), entry, entities.extend)
        return [type(entity) for entity in entities]

    async def test_without_trv_the_gateway_is_not_changed(self):
        entry, client = await self.setup_entry("")
        client.setup_trv.assert_not_called()
        self.assertIsNone(entry.runtime_data.coordinator)
        self.assertEqual(await self.added(sensor_platform, entry), [GatewayConnections])
        self.assertEqual(await self.added(climate, entry), [])

    async def test_with_trv_values_are_read_before_entities_are_added(self):
        entry, client = await self.setup_entry(ADDR)
        client.setup_trv.assert_awaited_once_with(ADDR)
        entry.runtime_data.coordinator.async_refresh.assert_awaited_once()
        self.assertEqual(entry.runtime_data.coordinator.addr, ADDR)
        self.assertEqual(await self.added(sensor_platform, entry), [GatewayConnections, TrvBattery])
        self.assertEqual(await self.added(climate, entry), [BluTrv])

    async def test_only_a_removed_or_changed_trv_is_deleted(self):
        for addr, removed in ((ADDR, []), (ADDR + ",p", []), ("", ["trv-id"]), (OTHER, ["trv-id"])):
            with self.subTest(addr):
                await self.setup_entry(addr)
                calls = self.registry.async_remove_device.call_args_list
                self.assertEqual([call.args[0] for call in calls], removed)

    async def test_unload_unloads_both_platforms(self):
        hass, entry = MagicMock(), MagicMock()
        hass.config_entries = MagicMock(spec=["async_unload_platforms"])
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        self.assertTrue(await bridge.async_unload_entry(hass, entry))
        hass.config_entries.async_unload_platforms.assert_awaited_once_with(
            entry, ["sensor", "climate"])

    async def test_unreachable_gateway_makes_home_assistant_retry(self):
        with self.assertRaisesRegex(stubs.ConfigEntryNotReady, "refused"):
            await self.setup_entry(ADDR, side_effect=ShellyRpcError("refused"))


class OptionsFlowTest(unittest.IsolatedAsyncioTestCase):
    def flow(self):
        return ShellyBluTrvOptions(MagicMock(data={"trv_addr": OTHER}, options={"trv_addr": ADDR}))

    async def test_current_address_is_suggested_but_not_a_default(self):
        form = await self.flow().async_step_init()
        (key,) = form["data_schema"]
        self.assertEqual(key.options, {"description": {"suggested_value": ADDR}})

    async def test_emptied_field_removes_the_address(self):
        # The frontend leaves an emptied optional field out of the submitted data.
        for user_input in ({}, {"trv_addr": ""}):
            result = await self.flow().async_step_init(user_input)
            self.assertEqual(result["data"], {"trv_addr": ""})


if __name__ == "__main__":
    unittest.main()
