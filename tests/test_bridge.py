"""Run from the repository root: python3 -B -m unittest discover -s tests -v"""
import asyncio
import json
import pathlib
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, call, patch

import stubs

import custom_components.shelly_blu_trv_bridge as bridge
from custom_components.shelly_blu_trv_bridge import (
    binary_sensor, button, client as client_module, climate, config_flow, discovery,
    sensor as sensor_platform,
)
from custom_components.shelly_blu_trv_bridge.binary_sensor import TrvPaired
from custom_components.shelly_blu_trv_bridge.button import TrvPair
from custom_components.shelly_blu_trv_bridge.client import (
    ShellyClient, ShellyRpcError, TrvState, shared_client,
)
from custom_components.shelly_blu_trv_bridge.climate import BluTrv
from custom_components.shelly_blu_trv_bridge.config_flow import ShellyBluTrvFlow, TrvFlow
from custom_components.shelly_blu_trv_bridge.coordinator import TrvCoordinator
from custom_components.shelly_blu_trv_bridge.sensor import GatewayConnections, TrvBattery

ADDR = "aa:bb:cc:dd:ee:ff"
OTHER = "11:22:33:44:55:66"


def later(seconds):
    """Advance the clock of the client only, not the one of asyncio."""
    return patch.object(client_module, "time", MagicMock(
        monotonic=MagicMock(return_value=time.monotonic() + seconds)))


def device(addr, number=200, last_updated_ts=1000):
    return {"key": f"bthomedevice:{number}", "config": {"addr": addr},
            "status": {"last_updated_ts": last_updated_ts, "paired": addr == ADDR}}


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
        await asyncio.sleep(0)  # let other callers in, like a real request
        if method == "Shelly.GetComponents":
            offset = params["offset"]
            return {"components": self.components[offset:offset + 2],
                    "total": len(self.components)}
        if method.startswith("BTHome."):
            return {"added": "x"}
        if method == "BLE.Client.Disconnect":
            raise ShellyRpcError("already disconnected")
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
            self.assertEqual(state, TrvState(21.5, 19.8, 77, 2000, paired=True))

    async def test_reading_never_contacts_the_trv(self):
        gateway = FakeGateway(TRV)
        await gateway.read_trv(ADDR)
        self.assertEqual(gateway.called("BLE."), [])

    async def test_errors_reported_by_the_gateway_are_kept(self):
        broken = device(ADDR)
        broken["status"]["errors"] = ["decrypt_failed"]
        self.assertEqual((await FakeGateway([broken]).read_trv(ADDR)).errors, ("decrypt_failed",))

    async def test_trvs_polled_together_share_one_read(self):
        gateway = FakeGateway(TRV)
        first, second = await asyncio.gather(gateway.read_trv(ADDR), gateway.read_trv(OTHER))
        self.assertEqual((first.target, second.target), (21.5, 5.0))
        await gateway.read_trv(ADDR)  # polls are up to half a second apart
        self.assertEqual(len(gateway.calls), 4)
        with later(6):
            await gateway.read_trv(ADDR)
        self.assertEqual(len(gateway.calls), 8)

    async def test_removing_a_trv_does_not_fail_the_read_of_the_others(self):
        gateway = FakeGateway(TRV)
        removed, other = (asyncio.create_task(gateway.read_trv(a)) for a in (OTHER, ADDR))
        await asyncio.sleep(0)
        removed.cancel()
        self.assertEqual((await other).target, 21.5)

    async def test_slow_failing_read_is_shared_and_then_repeated(self):
        gateway = FakeGateway()
        gate = asyncio.Event()

        async def offline(method, params):
            gateway.calls.append(method)
            await gate.wait()
            raise ShellyRpcError("offline")

        gateway.rpc = offline
        first = asyncio.create_task(gateway.read_trv(ADDR))
        await asyncio.sleep(0)
        with later(6):
            second = asyncio.create_task(gateway.read_trv(OTHER))
            await asyncio.sleep(0)
            gate.set()
            for result in await asyncio.gather(first, second, return_exceptions=True):
                self.assertIsInstance(result, ShellyRpcError)
            self.assertEqual(len(gateway.calls), 1)
            with self.assertRaises(ShellyRpcError):
                await gateway.read_trv(ADDR)
        self.assertEqual(len(gateway.calls), 2)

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

    async def test_does_not_add_sensors_the_gateway_created_itself(self):
        gateway = FakeGateway()
        answer = gateway.rpc

        async def rpc(method, params):
            if method == "BTHome.AddDevice":
                gateway.components = TRV
            return await answer(method, params)

        gateway.rpc = rpc
        await gateway.setup_trv(ADDR)
        self.assertEqual([method for method, _ in gateway.called("BTHome.")],
                         ["BTHome.AddDevice"])

    async def refuse(self, refused, code):
        """Add a TRV to a gateway that refuses one of the calls."""
        gateway = FakeGateway()
        answer = gateway.rpc

        async def rpc(method, params):
            result = await answer(method, params)
            if refused == (method, params.get("config", {}).get("obj_id")):
                raise ShellyRpcError("refused", code)
            return result

        gateway.rpc = rpc
        await gateway.setup_trv(ADDR)
        return [method for method, _ in gateway.called("BTHome.")]

    async def test_what_the_gateway_adds_in_the_meantime_is_no_error(self):
        """Seen on a real gateway: the battery sensor appeared after the components were read."""
        for refused in (("BTHome.AddDevice", None), ("BTHome.AddSensor", 69),
                        ("BTHome.AddSensor", 1)):
            with self.subTest(refused):
                self.assertEqual(await self.refuse(refused, -106),
                                 ["BTHome.AddDevice"] + ["BTHome.AddSensor"] * 3)
                with self.assertRaisesRegex(ShellyRpcError, "refused"):
                    await self.refuse(refused, -103)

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
                         ["BLE.Client.Connect", "BLE.Client.Write", "BLE.Client.Read",
                          "BLE.Client.Disconnect"])
        self.assertEqual(gateway.calls[3][1], {"addr": ADDR})
        self.assertEqual(gateway.calls[0][1],
                         {"addr": ADDR, "secure": True, "idle_timeout_ms": 10000})
        self.assertEqual(gateway.calls[1][1]["data"], "d700")

    async def test_retries_once_when_the_trv_was_not_found(self):
        missed = ShellyRpcError("not found", -104)
        gateway = FakeGateway(replies=[missed, self.CONNECTED, None, {"data": "d700"}])
        self.assertEqual(await gateway.write_target(ADDR, 21.5), 21.5)
        gateway = FakeGateway(replies=[missed, missed])
        with self.assertRaises(ShellyRpcError):
            await gateway.write_target(ADDR, 21.5)
        self.assertEqual(len(gateway.called("BLE.Client.Connect")), 2)

    async def test_connection_is_released_when_the_write_fails(self):
        gateway = FakeGateway(replies=[self.CONNECTED, ShellyRpcError("write failed")])
        with self.assertRaisesRegex(ShellyRpcError, "write failed"):
            await gateway.write_target(ADDR, 21.5)
        self.assertEqual(gateway.calls[-1], ("BLE.Client.Disconnect", {"addr": ADDR}))

    async def test_writes_to_several_trvs_run_one_after_another(self):
        gateway = FakeGateway(replies=[self.CONNECTED, None, {"data": "d700"}] * 2)
        await asyncio.gather(gateway.write_target(ADDR, 21.5), gateway.write_target(OTHER, 21.5))
        self.assertEqual([params["addr"] for _, params in gateway.calls], [ADDR] * 4 + [OTHER] * 4)

    def written(self, gateway):
        return [(params["addr"], int.from_bytes(bytes.fromhex(params["data"]), "little") / 10)
                for _, params in gateway.called("BLE.Client.Write")]

    async def test_outdated_temperatures_are_skipped(self):
        gateway = FakeGateway(replies=[
            self.CONNECTED, None, {"data": "c800"}, self.CONNECTED, None, {"data": "be00"},
            self.CONNECTED, None, {"data": "dc00"}, self.CONNECTED, None, {"data": "d200"}])
        results = await asyncio.gather(
            gateway.write_target(ADDR, 20), gateway.write_target(ADDR, 21),
            gateway.write_target(OTHER, 19), gateway.write_target(ADDR, 22))
        # 20 was already being written when 21 and 22 came in.
        self.assertEqual(results, [20, None, 19, 22])
        self.assertEqual(self.written(gateway), [(ADDR, 20), (OTHER, 19), (ADDR, 22)])
        self.assertEqual(len(gateway.called("BLE.Client.Connect")), 3)
        self.assertEqual(await gateway.write_target(ADDR, 21), 21)

    async def test_only_a_valid_newer_temperature_replaces_a_waiting_one(self):
        gateway = FakeGateway(replies=[
            self.CONNECTED, None, {"data": "be00"}, self.CONNECTED, None, {"data": "d200"}])
        results = await asyncio.gather(
            gateway.write_target(OTHER, 19), gateway.write_target(ADDR, 21),
            gateway.write_target(ADDR, 99), return_exceptions=True)
        self.assertEqual(results[:2], [19, 21])
        self.assertIsInstance(results[2], ShellyRpcError)

    async def test_waiting_temperature_is_set_when_the_newer_one_is_cancelled(self):
        gateway = FakeGateway(replies=[
            self.CONNECTED, None, {"data": "be00"}, self.CONNECTED, None, {"data": "d200"}])
        other, waiting, newest = (asyncio.create_task(gateway.write_target(*write))
                                  for write in ((OTHER, 19), (ADDR, 21), (ADDR, 22)))
        await asyncio.sleep(0)
        newest.cancel()
        self.assertEqual(await asyncio.gather(other, waiting), [19, 21])

    async def test_failure_is_reported_for_the_newest_temperature(self):
        gateway = FakeGateway(replies=[
            self.CONNECTED, None, {"data": "be00"}, ShellyRpcError("not paired", -109)])
        results = await asyncio.gather(
            gateway.write_target(OTHER, 19), gateway.write_target(ADDR, 21),
            gateway.write_target(ADDR, 22), return_exceptions=True)
        self.assertEqual(results[:2], [19, None])
        self.assertEqual(results[2].code, -109)

    async def test_does_not_retry_when_the_trv_is_not_paired(self):
        gateway = FakeGateway(replies=[ShellyRpcError("not paired", -109)])
        with self.assertRaises(ShellyRpcError):
            await gateway.write_target(ADDR, 21.5)
        self.assertEqual(len(gateway.called("BLE.Client.Connect")), 1)

    async def test_never_writes_a_temperature_out_of_range(self):
        for temperature in (3.9, 30.1, -5, 215, float("nan")):
            gateway = FakeGateway()
            with self.assertRaisesRegex(ShellyRpcError, "4.0..30.0"):
                await gateway.write_target(ADDR, temperature)
            self.assertEqual(gateway.calls, [])
        for temperature, data in ((4.0, "2800"), (30.0, "2c01")):
            gateway = FakeGateway(replies=[self.CONNECTED, None, {"data": data}])
            self.assertEqual(await gateway.write_target(ADDR, temperature), temperature)
            self.assertEqual(gateway.calls[1][1]["data"], data)

    async def test_never_writes_over_an_insecure_connection(self):
        for reply in ({"flags": []}, {}, None):
            gateway = FakeGateway(replies=[reply])
            with self.assertRaisesRegex(ShellyRpcError, "not confirmed secure"):
                await gateway.write_target(ADDR, 21.5)
            self.assertEqual(gateway.called("BLE.Client.Write"), [])

    async def test_a_different_or_missing_value_read_back_is_an_error(self):
        for reply, reason in (({"data": "d200"}, "wanted 21.5, read 21.0"),
                              ({"data": "d7"}, "length"), ({}, "verification read failed")):
            gateway = FakeGateway(replies=[self.CONNECTED, None, reply])
            with self.assertRaisesRegex(ShellyRpcError, reason):
                await gateway.write_target(ADDR, 21.5)

    async def test_cancelling_a_write_stops_the_gateway(self):
        gateway, calls = FakeGateway(), []

        async def rpc(method, params):
            calls.append(method)
            if method == "BLE.Client.Connect":
                await asyncio.sleep(60)

        gateway.rpc = rpc
        writing = asyncio.create_task(gateway.write_target(ADDR, 21.5))
        await asyncio.sleep(0)
        writing.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await writing
        self.assertEqual(calls, ["BLE.Client.Connect", "BLE.Client.Disconnect"])


class PairTest(unittest.IsolatedAsyncioTestCase):
    async def test_pairs_once_without_pin(self):
        gateway = FakeGateway(replies=[{"flags": ["secure"]}])
        await gateway.pair(ADDR + ",p")
        self.assertEqual(gateway.calls, [
            ("BLE.Client.Bond", {"addr": ADDR + ",p", "idle_timeout_ms": 10000}),
            ("BLE.Client.Disconnect", {"addr": ADDR + ",p"})])

    async def test_closing_the_dialog_stops_the_gateway(self):
        gateway, calls = FakeGateway(), []

        async def rpc(method, params):
            calls.append(method)
            if method == "BLE.Client.Bond":
                await asyncio.sleep(60)

        gateway.rpc = rpc
        pairing = asyncio.create_task(gateway.pair(ADDR))
        await asyncio.sleep(0)
        pairing.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pairing
        self.assertEqual(calls, ["BLE.Client.Bond", "BLE.Client.Disconnect"])


class RepeatedPairTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gateway = FakeGateway(TRV)
        answer, self.bonded = self.gateway.rpc, asyncio.get_running_loop().create_future()

        async def rpc(method, params=None):
            if method == "BLE.Client.Bond":
                self.gateway.calls.append((method, params))
                return await self.bonded
            return await answer(method, params)

        self.gateway.rpc = rpc

    async def test_second_pairing_of_a_trv_is_refused_while_one_runs(self):
        """The button shows no progress, and the dialog can be open too."""
        first = asyncio.create_task(self.gateway.pair(ADDR))
        await asyncio.sleep(0.01)
        with self.assertRaisesRegex(ShellyRpcError, "already running"):
            await asyncio.wait_for(self.gateway.pair(ADDR), 0.1)
        self.assertEqual(len(self.gateway.called("BLE.Client.Bond")), 1)
        other = asyncio.create_task(self.gateway.pair(OTHER))  # waits for its turn
        self.bonded.set_result({})
        await asyncio.gather(first, other)
        await self.gateway.pair(ADDR)

    async def test_pairing_can_be_repeated_after_a_failure(self):
        self.bonded.set_exception(ShellyRpcError("timeout", -104))
        for _ in range(2):
            with self.assertRaisesRegex(ShellyRpcError, "timeout"):
                await self.gateway.pair(ADDR)

    async def test_result_is_not_taken_from_an_earlier_read(self):
        unpaired = device(ADDR)
        unpaired["status"]["paired"] = False
        self.gateway.components = [unpaired]
        self.assertFalse((await self.gateway.read_trv(ADDR)).paired)
        self.gateway.components = [device(ADDR)]
        self.bonded.set_result({})
        await self.gateway.pair(ADDR)
        self.assertTrue((await self.gateway.read_trv(ADDR)).paired)


class LimitTest(unittest.IsolatedAsyncioTestCase):
    """Limits of the gateway: two connections, one device added at a time."""

    async def test_one_connection_at_a_time_for_writing_and_pairing(self):
        gateway, connected, most = FakeGateway(), set(), 0

        async def rpc(method, params):
            nonlocal most
            if method in ("BLE.Client.Connect", "BLE.Client.Bond"):
                self.assertNotIn(params["addr"], connected)
                connected.add(params["addr"])
                most = max(most, len(connected))
            await asyncio.sleep(0)
            if method == "BLE.Client.Disconnect":
                connected.remove(params["addr"])
            return {"flags": ["secure"], "data": "d700"}

        gateway.rpc = rpc
        await asyncio.gather(
            gateway.write_target(ADDR, 21.5), gateway.pair(ADDR),
            gateway.write_target(OTHER, 21.5), gateway.pair(OTHER))
        self.assertEqual((most, connected), (1, set()))

    async def test_trvs_are_added_one_after_another(self):
        gateway = FakeGateway()
        await asyncio.gather(gateway.setup_trv(ADDR), gateway.setup_trv(OTHER))
        self.assertEqual([params["config"]["addr"] for _, params in gateway.called("BTHome.")],
                         [ADDR] * 4 + [OTHER] * 4)

    async def test_new_trv_is_not_looked_up_in_an_earlier_read(self):
        gateway = FakeGateway()
        with self.assertRaises(ShellyRpcError):
            await gateway.read_trv(ADDR)
        await gateway.setup_trv(ADDR)
        gateway.components = TRV
        self.assertEqual((await gateway.read_trv(ADDR)).target, 21.5)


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


class FakeSocket:
    """A WebSocket that delivers the given frames and is then closed by the gateway."""

    def __init__(self, *frames):
        self.frames, self.sent, self.open = frames, [], False

    async def __aenter__(self):
        self.open = True
        return self

    async def __aexit__(self, *args):
        self.open = False

    async def send_json(self, data):
        self.sent.append(data)

    async def __aiter__(self):
        for frame in self.frames:
            if frame == "wait":
                await asyncio.sleep(60)
            yield MagicMock(json=MagicMock(
                **{"side_effect" if isinstance(frame, Exception) else "return_value": frame}))


class ScanTest(unittest.IsolatedAsyncioTestCase):
    STARTED = {"id": 1, "result": {"scan_id": 7}}
    ENDED = {"method": "NotifyEvent", "params": {"events": [
        {"event": "client_scan_ended", "scan_id": 7}]}}

    @staticmethod
    def heard(addr, rssi, scan_id=7, name="SBTR-EU1"):
        return {"method": "NotifyEvent", "params": {"events": [
            {"event": "client_scan_result", "scan_id": scan_id,
             "result": {"addr": addr, "rssi": rssi, "local_name": name}}]}}

    async def scan(self, *frames):
        self.socket, session = FakeSocket(*frames), MagicMock()
        session.ws_connect.return_value = self.socket
        try:
            self.found, self.reported = {}, []
            await ShellyClient(session, "192.0.2.1").find_trvs(
                self.found, lambda: self.reported.append(list(self.found)))
            return self.found
        finally:
            session.ws_connect.assert_called_once_with("http://192.0.2.1/rpc")
            self.assertFalse(self.socket.open)  # closing it also ends the scan

    async def test_trvs_are_found_with_their_best_signal(self):
        found = await self.scan(
            {"method": "NotifyStatus", "params": {"ts": 1}}, self.STARTED,
            self.heard(ADDR.upper(), -70), self.heard(ADDR, -50), self.heard(ADDR, -60),
            self.heard(OTHER, -80, name="SBTR-EU2"), self.heard("cc:cc:cc:cc:cc:cc", -40, scan_id=8),
            {"method": "NotifyEvent", "params": {"events": [
                {"event": "single_push"}, {"event": "client_scan_ended", "scan_id": 8}]}},
            self.heard(OTHER, -75, name="SBTR-EU2"), self.ENDED, self.heard("dd:dd:dd:dd:dd:dd", -40))
        self.assertEqual(found, {ADDR: ("SBTR-EU1", -50), OTHER: ("SBTR-EU2", -75)})
        self.assertEqual(self.reported, [[ADDR], [ADDR, OTHER]])  # at once, and only new ones

    async def test_devices_without_the_name_of_a_trv_are_not_offered(self):
        """The gateway reports some in spite of the filter, and they can accept pairing."""
        found = await self.scan(
            self.STARTED, self.heard(OTHER, -40, name=None), self.heard(OTHER, -40, name=""),
            self.heard("cc:cc:cc:cc:cc:cc", -30, name="Speaker"),
            self.heard(ADDR, -60, name=None), self.heard(ADDR, -70),
            self.heard(ADDR, -50, name=None), self.ENDED)
        self.assertEqual(found, {ADDR: ("SBTR-EU1", -70)})
        self.assertEqual(self.reported, [[ADDR]])

    async def test_scan_keeps_the_default_radio_window(self):
        """A wider one makes the gateway unreachable for seconds."""
        self.assertEqual(await self.scan(self.STARTED, self.ENDED), {})
        (request,) = self.socket.sent
        self.assertEqual((request["method"], request["params"]), ("BLE.Client.Scan", {
            "duration_ms": 40000, "active": True, "filters": [{"name": "SBTR-*"}]}))
        self.assertTrue(request["src"])  # without it no events are sent

    async def test_refused_scan_names_the_reason(self):
        with self.assertRaisesRegex(ShellyRpcError, "Scan limit") as caught:
            await self.scan({"id": 1, "error": {"code": -108, "message": "Scan limit reached"}})
        self.assertEqual(caught.exception.code, -108)

    async def test_failed_scan_is_not_reported_as_finding_nothing(self):
        failed = {"method": "NotifyEvent", "params": {"events": [{
            "event": "client_scan_ended", "scan_id": 7,
            "error": {"code": -1, "message": "radio busy"}}]}}
        with self.assertRaisesRegex(ShellyRpcError, "radio busy"):
            await self.scan(self.STARTED, failed)
        with self.assertRaisesRegex(ShellyRpcError, "radio busy"):
            await self.scan(self.STARTED, self.heard(ADDR, -50), failed)
        self.assertEqual(self.found, {ADDR: ("SBTR-EU1", -50)})

    async def test_interrupted_scan_keeps_what_was_found(self):
        with patch.object(client_module, "SCAN_SECONDS", 0.01), \
                patch.object(client_module, "SCAN_GRACE_SECONDS", 0):
            for end in ((), ("wait",), (TypeError("connection error"),), (ValueError("no JSON"),),
                        ({"params": None},), ({"params": {"events": [{"scan_id": 7}]}},)):
                with self.subTest(end=end):
                    with self.assertRaisesRegex(ShellyRpcError, "BLE.Client.Scan: .+"):
                        await self.scan(self.STARTED, self.heard(ADDR, -50), *end)
                    self.assertEqual(self.found, {ADDR: ("SBTR-EU1", -50)})

    async def test_gateway_that_cannot_be_reached_is_reported(self):
        session = MagicMock()
        session.ws_connect.side_effect = client_module.ClientError("offline")
        with self.assertRaisesRegex(ShellyRpcError, "offline"):
            await ShellyClient(session, "192.0.2.1").find_trvs({}, MagicMock())


class CoordinatorTest(unittest.IsolatedAsyncioTestCase):
    def coordinator(self, **read_trv):
        client = MagicMock(read_trv=AsyncMock(**read_trv), write_target=AsyncMock(return_value=23.0))
        return TrvCoordinator(MagicMock(), MagicMock(), client, ADDR, "Kitchen", "gateway-id")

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
        paired = TrvPaired(coordinator, entry)
        self.assertIsNone(paired.is_on)
        for value in (False, True):
            coordinator.data = TrvState(21.5, 19.8, 77, 2000, paired=value)
            self.assertIs(paired.is_on, value)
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

        # Once confirmed, any change made on the TRV itself is shown at once.
        for broadcast in (23.0, 21.5):
            coordinator.client.read_trv = AsyncMock(
                return_value=TrvState(broadcast, 19.8, 77, time.time()))
            await coordinator.poll()
            self.assertEqual(trv.native_target_temperature, broadcast)

    async def test_only_replaced_setpoints_are_hidden(self):
        coordinator = self.coordinator(return_value=TrvState(21.5, 19.8, 77, time.time()))
        await coordinator.poll()
        for written in (23.0, 25.0):
            coordinator.client.write_target.return_value = written
            await coordinator.write_target(written)
        # 18.0 was set on the TRV itself, so 21.5 is no old value any more after it.
        for broadcast, shown in ((21.5, 25.0), (23.0, 25.0), (18.0, 18.0), (21.5, 21.5)):
            coordinator.client.read_trv = AsyncMock(
                return_value=TrvState(broadcast, 19.8, 77, time.time()))
            await coordinator.poll()
            self.assertEqual(coordinator.data.target, shown)

    async def test_setting_the_previous_temperature_again_is_shown(self):
        coordinator = self.coordinator(return_value=TrvState(21.5, 19.8, 77, time.time()))
        await coordinator.poll()
        for written in (23.0, 21.5):
            coordinator.client.write_target.return_value = written
            await coordinator.write_target(written)
        # Once 21.5 is confirmed, 23.0 was set on the TRV itself.
        for broadcast in (21.5, 23.0):
            coordinator.client.read_trv.return_value = TrvState(broadcast, 19.8, 77, time.time())
            await coordinator.poll()
            self.assertEqual(coordinator.data.target, broadcast)

    async def test_skipped_setpoint_is_not_shown(self):
        coordinator = self.coordinator(return_value=TrvState(21.5, 19.8, 77, time.time()))
        await coordinator.poll()
        coordinator.client.write_target.return_value = None
        await coordinator.write_target(25.0)
        self.assertEqual(coordinator.data.target, 21.5)
        await coordinator.poll()
        self.assertEqual(coordinator.data.target, 21.5)

    async def test_new_setpoint_is_shown_while_it_is_written(self):
        coordinator = self.coordinator(return_value=TrvState(21.5, 19.8, 77, time.time()))
        await coordinator.poll()
        trv, shown = BluTrv(coordinator, MagicMock()), []
        trv.async_write_ha_state = lambda: shown.append(trv.native_target_temperature)
        first, second = asyncio.Event(), asyncio.Event()

        async def write(addr, temperature):
            await (first if temperature == 22 else second).wait()
            if temperature == 24:
                raise ShellyRpcError("no connection")
            return temperature

        coordinator.client.write_target = write
        writing = [asyncio.create_task(trv.async_set_temperature(temperature=temperature))
                   for temperature in (22, 23)]
        await asyncio.sleep(0)
        self.assertEqual(shown, [22.0, 23.0])
        first.set()
        await writing[0]
        self.assertEqual(trv.native_target_temperature, 23.0)  # not back to the older one
        second.set()
        await writing[1]
        self.assertEqual(shown, [22.0, 23.0, 23.0])

        with self.assertRaisesRegex(ShellyRpcError, "no connection"):
            await trv.async_set_temperature(temperature=24)
        self.assertEqual(shown[3:], [24.0, 23.0])  # the TRV still has the old one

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
            coordinator = TrvCoordinator(MagicMock(), MagicMock(), MagicMock(), addr, "Kitchen", "gateway-id")
            entry = MagicMock(entry_id="entry")
            ids.add((BluTrv(coordinator, entry)._attr_unique_id,
                     TrvBattery(coordinator, entry)._attr_unique_id,
                     *coordinator.device_info["identifiers"]))
        self.assertEqual(ids, {(f"entry_{ADDR}_trv", f"entry_{ADDR}_battery",
                                ("shelly_blu_trv_bridge", ADDR))})
        self.assertEqual(coordinator.device_info["via_device_id"], "gateway-id")

    async def test_names_come_from_the_trv(self):
        coordinator = self.coordinator()
        self.assertEqual(coordinator.device_info["name"], "Kitchen")
        self.assertIn("Kitchen", coordinator.name)
        entities = [cls(coordinator, MagicMock()) for cls in (BluTrv, TrvBattery, TrvPaired, TrvPair)]
        self.assertEqual([entity._attr_name for entity in entities], [
            None, "Battery", "Paired", "Pair"])
        self.assertTrue(all(entity._attr_has_entity_name for entity in entities))

    async def test_pair_button_pairs_and_shows_the_result(self):
        coordinator = self.coordinator()
        coordinator.client.pair, order = AsyncMock(), MagicMock()
        order.attach_mock(coordinator.client.pair, "pair")
        order.attach_mock(coordinator.async_refresh, "refresh")
        coordinator.addr = ADDR + ",p"
        pair = TrvPair(coordinator, MagicMock(entry_id="entry"))
        self.assertEqual(pair._attr_unique_id, f"entry_{ADDR}_pair")
        self.assertIs(pair._attr_device_info, coordinator.device_info)
        await pair.async_press()
        self.assertEqual(order.mock_calls, [call.pair(ADDR + ",p"), call.refresh()])

    async def test_pair_button_names_the_reason_and_can_be_pressed_again(self):
        coordinator = self.coordinator()
        pair = TrvPair(coordinator, MagicMock())
        for error, text in ((ShellyRpcError("timeout", -104), "reset button"),
                            (ShellyRpcError("rejected", 517), "rejected")):
            coordinator.client.pair = AsyncMock(side_effect=error)
            with self.assertRaisesRegex(ShellyRpcError, text):
                await pair.async_press()
        coordinator.async_refresh.assert_not_awaited()
        coordinator.client.pair = AsyncMock()
        await pair.async_press()
        coordinator.async_refresh.assert_awaited_once_with()

    def test_thermostat_offers_a_target_temperature(self):
        self.assertIn(climate.ClimateEntityFeature.TARGET_TEMPERATURE,
                      BluTrv._attr_supported_features)

    async def test_scenes_can_set_the_heat_mode(self):
        await BluTrv(self.coordinator(), MagicMock()).async_set_hvac_mode("heat")


class EntrySetupTest(unittest.IsolatedAsyncioTestCase):
    async def setup_entry(self, trvs, **data):
        entry = MagicMock(data={"host": "192.0.2.1"}, entry_id="entry", subentries={
            f"sub-{title}": MagicMock(title=title, data={"trv_addr": addr, **data})
            for title, addr in trvs.items()})
        self.hass = hass = MagicMock(data={})
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        registry = MagicMock()
        registry.async_get_or_create.return_value.id = "gateway-id"
        with patch.object(bridge.dr, "async_get", return_value=registry):
            self.assertTrue(await bridge.async_setup_entry(hass, entry))
        hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(
            entry, ["binary_sensor", "button", "climate", "number", "sensor", "switch"])
        return entry

    async def added(self, platform, entry):
        """Return the type, TRV and subentry of each added entity."""
        entities = []

        def add(new, config_subentry_id=None):
            entities.extend((type(entity), getattr(entity, "coordinator", None),
                             config_subentry_id) for entity in new)

        await platform.async_setup_entry(MagicMock(), entry, add)
        return entities

    async def test_gateway_without_trvs(self):
        entry = await self.setup_entry({})
        self.assertEqual(await self.added(sensor_platform, entry),
                         [(GatewayConnections, None, None)])
        self.assertEqual(await self.added(climate, entry), [])
        self.assertEqual(await self.added(binary_sensor, entry), [])
        self.assertEqual(await self.added(button, entry), [])

    async def test_every_trv_gets_its_own_entities_and_device(self):
        entry = await self.setup_entry({"Kitchen": ADDR, "Bath": OTHER})
        kitchen, bath = trvs = list(entry.runtime_data.trvs.values())
        self.assertEqual([(trv.addr, trv.device_info["name"]) for trv in trvs],
                         [(ADDR, "Kitchen"), (OTHER, "Bath")])
        for trv in trvs:
            trv.async_refresh.assert_awaited_once()
            self.assertEqual(trv.device_info["via_device_id"], "gateway-id")
        for platform, entity in ((sensor_platform, TrvBattery), (climate, BluTrv),
                                 (binary_sensor, TrvPaired), (button, TrvPair)):
            added = [item for item in await self.added(platform, entry) if item[0] is entity]
            self.assertEqual(added, [(entity, kitchen, "sub-Kitchen"), (entity, bath, "sub-Bath")])

    async def test_choice_of_the_external_sensor_reaches_the_trv(self):
        for data, sensor_id in (({}, ""), ({"external_sensor": None}, None),
                                ({"external_sensor": "sensor.room"}, "sensor.room")):
            entry = await self.setup_entry({"Kitchen": ADDR}, **data)
            (trv,) = entry.runtime_data.trvs.values()
            self.assertEqual(trv.external_sensor, sensor_id)

    async def test_all_trvs_and_dialogs_share_one_client(self):
        entry = await self.setup_entry({"Kitchen": ADDR, "Bath": OTHER})
        data = entry.runtime_data
        self.assertEqual({trv.client for trv in data.trvs.values()}, {data.client})
        flow = TrvFlow()
        flow.hass, flow._get_entry = self.hass, lambda: entry
        self.assertIs(flow._client(), data.client)
        self.assertIsNot(shared_client(self.hass, "192.0.2.2"), data.client)

    async def test_adding_or_removing_a_trv_reloads_the_entry(self):
        entry = await self.setup_entry({})
        # Registered before anything that waits, so that no change is missed.
        self.assertEqual([c[0] for c in entry.mock_calls[:2]],
                         ["add_update_listener", "async_on_unload"])
        (listener,) = entry.add_update_listener.call_args.args
        entry.async_on_unload.assert_called_once_with(entry.add_update_listener.return_value)
        hass = MagicMock()
        await listener(hass, entry)
        self.assertEqual(hass.mock_calls, [call.config_entries.async_schedule_reload("entry")])

    async def test_unload_unloads_all_platforms(self):
        hass, entry = MagicMock(), MagicMock()
        hass.config_entries = MagicMock(spec=["async_unload_platforms"])
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        self.assertTrue(await bridge.async_unload_entry(hass, entry))
        hass.config_entries.async_unload_platforms.assert_awaited_once_with(
            entry, ["binary_sensor", "button", "climate", "number", "sensor", "switch"])


class FakeServiceInfo:
    """A Shelly announcement. Expired parts are only there after a request."""

    network = {}
    requested = []

    def __init__(self, service_type, name):
        assert service_type == "_shelly._tcp.local."
        if name.startswith("Bad"):
            raise discovery.BadTypeInNameException
        self.name, self.properties, self.addresses = name, {}, []

    def _load(self, *parts):
        for part, value in self.network[self.name].items():
            if part in parts:
                setattr(self, part, value)

    @property
    def decoded_properties(self):
        return self.properties

    def load_from_cache(self, zc):
        expired = self.network[self.name].get("expired", ())
        self._load(*{"properties", "addresses"} - set(expired))
        return not expired

    async def async_request(self, zc, timeout):
        self.requested.append(self.name.partition(".")[0])
        self._load("properties", "addresses")
        return True

    def get_name(self):
        return self.name.removesuffix("._shelly._tcp.local.")

    def parsed_addresses(self, version):
        return [addr for addr in self.addresses if version == "V4Only" and ":" not in addr]


class DiscoveryTest(unittest.IsolatedAsyncioTestCase):
    async def find(self, *devices):
        """Each device: name, generation, firmware, addresses and expired parts."""
        FakeServiceInfo.requested = []
        FakeServiceInfo.network = {
            f"{name}._shelly._tcp.local.": {
                "properties": {"gen": gen, "app": "X", "ver": ver} if gen else {},
                "addresses": addresses, "expired": expired}
            for name, gen, ver, addresses, expired in devices}
        zc = MagicMock()
        zc.zeroconf.cache.async_all_by_details = lambda name, record_type, record_class: [
            MagicMock(alias=alias) for alias in FakeServiceInfo.network
            if (name, record_type, record_class) == ("_shelly._tcp.local.", 12, 1)] * 2
        with (patch.object(discovery, "AsyncServiceInfo", FakeServiceInfo),
              patch.object(discovery.zeroconf, "async_get_async_instance",
                           AsyncMock(return_value=zc))):
            return await discovery.find_gateways(MagicMock())

    async def test_only_gen3_and_newer_with_firmware_2_3_are_offered(self):
        for gen, firmware, suitable in (
            ("4", "2.3.0-beta1", True), ("3", "2.3.0", True), ("3", "2.10.1", True),
            ("4", "3.0.0", True), ("3", "2.2.9", False), ("4", "2.1.99-samples1", False),
            ("2", "2.8.7", False), ("2", "1.7.6", False), ("x", "2.3.0", False),
            ("3", "", False), ("3", None, False), (None, None, False),
        ):
            with self.subTest(gen=gen, firmware=firmware):
                found = await self.find(("ShellyX-AA", gen, firmware, ["192.0.2.1"], ()))
                self.assertEqual(list(found), ["shellyx-aa"] if suitable else [])

    async def test_address_name_generation_and_firmware_are_shown(self):
        found = await self.find(
            ("shellydimmer-aabb", "4", "2.3.0", ["2001:db8::1", "192.0.2.1", "192.0.2.9"], ()),
            ("1. OG Licht", "3", "2.4.1", ["192.0.2.2"], ()))  # a name given by the user
        self.assertEqual(found, {
            "shellydimmer-aabb": (["192.0.2.1", "192.0.2.9"], "shellydimmer-aabb (192.0.2.1, Gen4, 2.3.0)"),
            "1. og licht": (["192.0.2.2"], "1. OG Licht (192.0.2.2, Gen3, 2.4.1)")})

    async def test_only_missing_data_that_matters_is_requested(self):
        found = await self.find(
            ("Suitable-1", "4", "2.3.0", ["192.0.2.1"], ("addresses",)),
            ("Unknown-2", "3", "2.3.0", ["192.0.2.2"], ("properties", "addresses")),
            ("Old-3", "2", "1.7.6", ["192.0.2.3"], ("addresses",)),
            ("Cached-4", "4", "2.3.0", ["192.0.2.4"], ()))
        self.assertEqual(sorted(found), ["cached-4", "suitable-1", "unknown-2"])
        self.assertEqual(sorted(FakeServiceInfo.requested), ["Suitable-1", "Unknown-2"])

    async def test_device_without_an_address_is_left_out(self):
        self.assertEqual(await self.find(("Gone-1", "4", "2.3.0", [], ("addresses",))), {})

    async def test_invalid_name_does_not_hide_the_others(self):
        found = await self.find(("Bad", "4", "2.3.0", ["192.0.2.1"], ()),
                                ("Good", "4", "2.3.0", ["192.0.2.2"], ()))
        self.assertEqual(list(found), ["good"])


class GatewayFlowTest(unittest.IsolatedAsyncioTestCase):
    FOUND = {"shelly-1": (["192.0.2.1", "192.0.2.9"], "Hallway"),
             "shelly-2": (["192.0.2.2"], "Kitchen")}

    def setUp(self):
        self.find = AsyncMock(return_value={})
        patcher = patch.object(config_flow, "find_gateways", self.find)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def form(self, found, known=(), hosts=()):
        flow = ShellyBluTrvFlow()
        flow.hass, flow._async_current_ids = MagicMock(), lambda: set(known)
        flow._async_current_entries = lambda: [MagicMock(data={"host": host}) for host in hosts]
        self.find.return_value = found
        ((key, field),) = (await flow.async_step_user())["data_schema"].items()
        return flow, key.options["description"]["suggested_value"], field

    async def test_found_gateways_are_offered_and_others_can_be_entered(self):
        _, suggested, field = await self.form(self.FOUND)
        self.assertIsNone(suggested)
        self.assertEqual(field["options"], [{"value": "192.0.2.1", "label": "Hallway"},
                                            {"value": "192.0.2.2", "label": "Kitchen"}])
        self.assertTrue(field["custom_value"] and field["sort"])

    async def test_only_new_gateway_is_preselected(self):
        # The address counts too: a device with a name given by the user announces no ID.
        for configured in ({"known": ["shelly-1"]}, {"hosts": ["192.0.2.1"]}, {"hosts": ["192.0.2.9"]}):
            with self.subTest(configured):
                _, suggested, field = await self.form(self.FOUND, **configured)
                self.assertEqual(suggested, "192.0.2.2")
                self.assertEqual([option["label"] for option in field["options"]], ["Kitchen"])

    async def test_without_a_found_gateway_the_address_is_entered(self):
        for found, known in (({}, ()), (self.FOUND, list(self.FOUND))):
            _, suggested, field = await self.form(found, known)
            self.assertEqual((suggested, field), (None, str))

    async def test_search_runs_once_and_a_wrong_entry_stays(self):
        flow, _, _ = await self.form({"shelly-1": (["192.0.2.1"], "Hallway")})
        form = await flow.async_step_user({"host": "192.0.2"})
        ((key, field),) = form["data_schema"].items()
        self.assertEqual(key.options["description"], {"suggested_value": "192.0.2"})
        self.assertEqual(len(field["options"]), 1)
        self.find.assert_awaited_once_with(flow.hass)

    async def test_gateway_is_added_without_a_trv(self):
        flow = ShellyBluTrvFlow()
        flow.hass = MagicMock()
        (host,) = (await flow.async_step_user())["data_schema"]
        self.assertEqual((host, host.options), ("host", {"description": {"suggested_value": None}}))
        flow.async_set_unique_id, order = AsyncMock(), MagicMock()
        order.attach_mock(flow.async_set_unique_id, "set_id")
        flow._abort_if_unique_id_configured = order.abort_if_known
        methods = {"methods": list(config_flow.REQUIRED_METHODS)}
        client = MagicMock(gateway_info=AsyncMock(return_value=(methods, {"id": "shelly-1", "ver": "2.3.0"})))
        with patch.object(config_flow, "shared_client", return_value=client):
            result = await flow.async_step_user({"host": " 192.0.2.1 "})
        self.assertEqual((result["type"], result["data"]), ("create_entry", {"host": "192.0.2.1"}))
        # The device ID, because the gateway can have several addresses.
        self.assertEqual(order.mock_calls, [call.set_id("shelly-1"), call.abort_if_known()])

    def test_only_plain_ipv4_addresses_are_accepted(self):
        for host, valid in (("192.0.2.1", True), ("192.0.02.1", False), ("192.0.2.256", False),
                            ("192.0.2", False), ("shelly.local", False), ("", False)):
            self.assertIs(config_flow.valid_host(host), valid, host)

    async def test_gateway_problems_are_shown(self):
        complete = sorted(config_flow.REQUIRED_METHODS)
        for reply, errors in (
            ({"return_value": ({"methods": complete[1:]}, {"ver": "2.3.0"})},
             {"base": "missing_methods"}),
            ({"return_value": ({"methods": []}, {"ver": "2.2.0"})}, {"base": "old_firmware"}),
            ({"side_effect": ShellyRpcError("refused")}, {"base": "cannot_connect"}),
            ({"return_value": ({"methods": complete}, {"id": "shelly-1", "ver": "2.3.0-beta1"})}, None),
        ):
            flow = ShellyBluTrvFlow()
            flow.hass = MagicMock()
            client = MagicMock(gateway_info=AsyncMock(**reply))
            with patch.object(config_flow, "shared_client", return_value=client):
                result = await flow.async_step_user({"host": "192.0.2.1"})
            self.assertEqual(result.get("errors"), errors)
            if errors == {"base": "old_firmware"}:
                self.assertEqual(result["description_placeholders"], {"firmware": "2.2.0"})
            if errors:  # the entered address stays in the form
                (host,) = result["data_schema"]
                self.assertEqual(host.options, {"description": {"suggested_value": "192.0.2.1"}})

    async def test_device_without_ble_is_not_reported_as_unreachable(self):
        async def rpc(method, params=None):
            return {"Shelly.ListMethods": {"methods": []},
                    "Shelly.GetDeviceInfo": {"id": "shelly-1", "ver": "2.3.0"}}[method]
        client = ShellyClient(MagicMock(), "192.0.2.1")
        client.rpc = rpc
        with (patch.object(config_flow, "shared_client", return_value=client),
              self.assertRaises(config_flow.UnsupportedGateway) as caught):
            await config_flow.check_gateway(MagicMock(), "192.0.2.1")
        self.assertEqual(caught.exception.args[0], "missing_methods")

    async def test_dialog_for_a_trv_follows(self):
        flow = ShellyBluTrvFlow()
        flow.hass = MagicMock()
        start = flow.hass.config_entries.subentries.async_init = AsyncMock(
            return_value={"flow_id": "trv-flow"})
        result = await flow.async_on_create_entry({"result": MagicMock(entry_id="gateway")})
        start.assert_awaited_once_with(("gateway", "trv"), context={"source": "user"})
        self.assertEqual(result["next_flow"], ("config_subentries_flow", "trv-flow"))

    def test_trvs_are_subentries(self):
        self.assertEqual(ShellyBluTrvFlow.async_get_supported_subentry_types(MagicMock()),
                         {"trv": TrvFlow})


class TrvFlowTest(unittest.IsolatedAsyncioTestCase):
    INPUT = {"name": " Kitchen "}
    CHOICE = {"trv_addr": f" {ADDR.upper()},p "}
    paired, unreadable = False, None  # what the gateway reports after adding

    def flow(self, found=None):
        """A dialog whose search is over."""
        flow = TrvFlow()
        flow.hass = MagicMock()
        flow.hass.async_create_task = lambda target, eager_start: asyncio.create_task(target)
        flow._get_entry = lambda: MagicMock(
            data={"host": "192.0.2.1"}, subentries={"sub": MagicMock(unique_id=OTHER)})
        flow._get_reconfigure_subentry = lambda: MagicMock(data={"trv_addr": ADDR})
        flow._found, flow._scan = found or {}, MagicMock()
        flow._ready.set()
        return flow

    async def run_progress(self, flow, form, user_input, progress, method, error=None):
        """Submit a form and walk on like Home Assistant does, up to the result."""
        client = MagicMock(**{method: AsyncMock(side_effect=error)})
        client.read_trv = AsyncMock(
            side_effect=self.unreadable, return_value=MagicMock(paired=self.paired))
        client.temperature_sensors = AsyncMock(return_value={})
        with patch.object(config_flow, "shared_client", return_value=client) as shared:
            shown = await getattr(flow, f"async_step_{form}")(user_input)
            self.assertEqual((shown["type"], shown["step_id"]), ("progress", progress))
            getattr(client, method).assert_not_awaited()
            await asyncio.sleep(0.01)
            done = await getattr(flow, f"async_step_{progress}")()
            shared.assert_called_once_with(flow.hass, "192.0.2.1")
            self.client = client
            self.assertEqual(done["type"], "progress_done")
            self.sent_to = getattr(client, method).await_args.args
            getattr(client, method).assert_awaited_once()
            return await getattr(flow, f"async_step_{done['step_id']}")()

    async def add(self, flow, error=None):
        form = await flow.async_step_user(self.CHOICE)
        self.assertEqual((form["type"], form["step_id"]), ("form", "name"))
        return await self.run_progress(flow, "name", self.INPUT, "adding", "setup_trv", error)

    async def pair_new(self, flow, error=None):
        """Choose to pair in the menu that follows the adding."""
        return await self.run_progress(flow, "pairing", None, "pairing", "pair", error)

    async def pair(self, flow, error=None):
        return await self.run_progress(flow, "pair", {}, "pairing", "pair", error)

    async def test_added_trv_becomes_a_subentry(self):
        flow = self.flow()
        self.assertEqual(await self.add(flow), {
            "type": "menu", "step_id": "added", "menu_options": ["pairing", "sensor"]})
        self.assertEqual(self.sent_to, (ADDR + ",p",))
        self.assertEqual(await flow.async_step_sensor({}), {
            "type": "create_entry", "title": "Kitchen", "unique_id": ADDR,
            "data": {"trv_addr": ADDR + ",p"}})

    async def test_new_trv_is_paired_before_the_sensor_is_chosen(self):
        for sensor in ({"entity": "sensor.x"}, {"gateway_sensor": f"{OTHER}/69/0"}):
            flow = self.flow()
            flow._get_reconfigure_subentry = MagicMock(side_effect=ValueError("not yet"))
            await self.add(flow)
            form = await self.pair_new(flow)
            self.assertEqual(self.sent_to, (ADDR + ",p",))
            self.assertEqual((form["type"], form["step_id"], form["errors"]),
                             ("form", "sensor", {}))
            result = await flow.async_step_sensor(sensor)
            self.assertEqual((result["type"], result["data"]), ("create_entry", {
                "trv_addr": ADDR + ",p", "external_sensor": next(iter(sensor.values()))}))

    async def test_failed_pairing_of_a_new_trv_can_be_repeated_or_left_out(self):
        flow = self.flow()
        await self.add(flow)
        for _ in range(2):
            self.assertEqual(await self.pair_new(flow, ShellyRpcError("timeout", -104)), {
                "type": "menu", "step_id": "not_paired", "menu_options": ["pairing", "sensor"],
                "description_placeholders": {"error": "timeout"}})
        self.assertEqual((await self.pair_new(flow))["step_id"], "sensor")
        self.assertEqual((await flow.async_step_sensor({}))["type"], "create_entry")

    async def test_trv_that_is_still_paired_is_not_paired_again(self):
        self.paired = True
        self.assertEqual((await self.add(self.flow()))["step_id"], "sensor")
        self.client.read_trv.assert_awaited_once_with(ADDR + ",p")
        self.unreadable = ShellyRpcError("gateway: timeout")
        self.assertEqual((await self.add(self.flow()))["step_id"], "added")

    async def test_trv_without_a_name_is_named_after_its_address(self):
        flow = self.flow()
        with patch.dict(self.INPUT, name=" "):
            await self.add(flow)
        self.assertEqual((await flow.async_step_sensor({}))["title"], ADDR)

    async def test_deleting_the_trv_while_pairing_does_not_block_the_dialog(self):
        flow = self.flow()
        lookup = flow._get_reconfigure_subentry
        flow._get_reconfigure_subentry = MagicMock(side_effect=[lookup(), KeyError("deleted")])
        self.assertEqual((await self.pair(flow))["reason"], "paired")

    async def test_failed_adding_names_the_reason_and_keeps_the_input(self):
        flow = self.flow()
        form = await self.add(flow, ShellyRpcError("gateway: refused"))
        self.assertEqual((form["step_id"], form["errors"]), ("user", {"base": "adding_failed"}))
        self.assertEqual(form["description_placeholders"], {"error": "gateway: refused"})
        (addr,) = form["data_schema"]
        self.assertEqual(addr.options["description"], {"suggested_value": ADDR + ",p"})
        (name,) = (await flow.async_step_user(self.CHOICE))["data_schema"]
        self.assertEqual(name.options["default"], "Kitchen")
        self.assertEqual((await self.add(flow))["step_id"], "added")

    async def test_wrong_and_known_addresses_are_refused(self):
        for addr, error in (("aa:bb", "invalid_address"), (OTHER.upper(), "already_added"),
                            (OTHER + ",p", "already_added")):
            form = await self.flow().async_step_user({"trv_addr": addr})
            self.assertEqual((form["type"], form["errors"]), ("form", {"trv_addr": error}))

    async def test_dialogs_start_without_an_error(self):
        for step in ("user", "pair"):
            form = await getattr(self.flow({ADDR: ("SBTR-1", -50)}), f"async_step_{step}")()
            self.assertEqual((form["type"], form["step_id"], form["errors"]), ("form", step, {}))

    async def test_successful_pairing_changes_nothing_in_home_assistant(self):
        self.assertEqual(await self.pair(self.flow()), {"type": "abort", "reason": "paired"})
        self.assertEqual(self.sent_to, (ADDR,))

    async def test_failed_pairing_names_the_reason_and_can_be_repeated(self):
        flow = self.flow()
        for error, key in ((ShellyRpcError("timeout", -104), "trv_not_found"),
                           (ShellyRpcError("rejected", 517), "pairing_failed")):
            form = await self.pair(flow, error)
            self.assertEqual((form["step_id"], form["errors"]), ("pair", {"base": key}))
            self.assertEqual(form["description_placeholders"], {"error": str(error)})
        self.assertEqual((await self.pair(flow))["type"], "abort")

    def test_every_dialog_text_exists(self):
        base = pathlib.Path(config_flow.__file__).parent
        texts = json.loads((base / "strings.json").read_text())
        self.assertEqual(texts, json.loads((base / "translations/en.json").read_text()))
        self.assertEqual(set(texts["config"]["error"]), {
            "cannot_connect", "missing_methods", "old_firmware", "invalid_host"})
        self.assertIn("{firmware}", texts["config"]["error"]["old_firmware"])
        trv = texts["config_subentries"]["trv"]
        self.assertTrue(trv["entry_type"])
        self.assertEqual(set(trv["initiate_flow"]), {"user", "reconfigure"})
        self.assertEqual(set(trv["step"]), {
            "searching", "found", "user", "name", "adding", "added", "not_paired", "sensor",
            "reconfigure", "pair", "pairing", "external"})
        for step in ("added", "not_paired"):
            self.assertEqual(set(trv["step"][step]["menu_options"]), {"pairing", "sensor"})
        self.assertIn("{error}", trv["step"]["not_paired"]["description"])
        self.assertEqual(set(trv["step"]["reconfigure"]["menu_options"]), {"pair", "external"})
        self.assertEqual(set(trv["step"]["external"]["data"]), {"gateway_sensor", "entity"})
        self.assertEqual(trv["step"]["sensor"]["data"], trv["step"]["external"]["data"])
        self.assertEqual(trv["step"]["found"]["data"], trv["step"]["user"]["data"])
        self.assertEqual(set(trv["step"]["user"]["data"]), {"trv_addr"})
        self.assertEqual(set(trv["step"]["name"]["data"]), {"name"})
        self.assertEqual(set(trv["error"]), {
            "invalid_address", "already_added", "adding_failed", "search_failed", "no_trv_found",
            "trv_not_found", "pairing_failed", "only_one_sensor"})
        for error in ("adding_failed", "search_failed", "pairing_failed"):
            self.assertIn("{error}", trv["error"][error])
        self.assertEqual(set(trv["progress"]), {"searching", "adding", "pairing"})
        self.assertEqual(set(trv["abort"]), {
            "paired", "already_configured", "external_saved", "own_sensor_saved"})


class SearchTest(unittest.IsolatedAsyncioTestCase):
    """The search goes on while the TRVs found so far can already be chosen."""

    async def asyncSetUp(self):
        self.scan_end, self.scan_cancelled = asyncio.get_running_loop().create_future(), False

        async def find_trvs(found, on_new):
            self.report = lambda trvs: (found.update(trvs), on_new())
            try:
                await self.scan_end
            except asyncio.CancelledError:
                self.scan_cancelled = True
                raise

        self.client = MagicMock(find_trvs=find_trvs)
        patcher = patch.object(config_flow, "shared_client", return_value=self.client)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.dialog = TrvFlowTest.flow(self)
        self.dialog._scan = None
        self.dialog._ready.clear()
        self.dialog.hass.async_create_background_task = (
            lambda target, name: asyncio.Task(  # starts at once, like in Home Assistant
                target, loop=asyncio.get_running_loop(), eager_start=True))
        self.dialog.async_notify_flow_changed = self.refresh = MagicMock()

    async def show(self, step="user", user_input=None):
        """Call a step like Home Assistant does, and remember what is shown."""
        shown = await getattr(self.dialog, f"async_step_{step}")(user_input)
        while shown["type"] == "progress_done":
            shown = await getattr(self.dialog, f"async_step_{shown['step_id']}")()
        self.dialog.cur_step = shown
        await asyncio.sleep(0.01)
        return shown

    async def open_with(self, trvs):
        self.assertEqual((await self.show())["type"], "progress")
        self.report(trvs)
        await asyncio.sleep(0.01)
        return await self.show("searching")

    def field(self, form):
        (addr,) = form["data_schema"]
        return addr.options["description"]["suggested_value"], form["data_schema"][addr]

    async def test_list_appears_with_the_first_new_trv(self):
        form = await self.open_with({OTHER: ("SBTR-ADDED", -40)})  # not a new one
        self.assertEqual((form["type"], form["step_id"]), ("progress", "searching"))
        self.report({ADDR: ("SBTR-1", -50)})
        await asyncio.sleep(0.01)
        form = await self.show("searching")
        self.assertEqual((form["type"], form["step_id"], form["errors"]), ("form", "found", {}))
        suggested, field = self.field(form)
        self.assertEqual(suggested, ADDR)
        self.assertEqual(field["options"], [
            {"value": ADDR, "label": f"SBTR-1 ({ADDR}, -50 dBm)"}])
        self.assertTrue(field["custom_value"])
        self.assertFalse(self.scan_cancelled)
        self.refresh.assert_not_called()

    async def test_shown_list_grows_until_the_search_ends(self):
        near = "00:00:00:00:00:01"  # not first by address
        await self.open_with({ADDR: ("SBTR-1", -80)})
        self.report({near: ("SBTR-2", -50)})
        self.refresh.assert_called_once_with()
        form = await self.show("found")
        suggested, field = self.field(form)
        self.assertEqual((form["step_id"], suggested), ("found", None))
        self.assertEqual([option["value"] for option in field["options"]], [near, ADDR])
        self.assertFalse(field["sort"])
        self.scan_end.set_result(None)
        await asyncio.sleep(0.01)
        self.assertEqual(self.refresh.call_count, 2)
        form = await self.show("found")
        self.assertEqual((form["step_id"], form["errors"]), ("user", {}))
        self.assertEqual(self.field(form)[1]["options"], field["options"])

    async def test_search_that_fails_at_once_is_reported(self):
        self.client.find_trvs = AsyncMock(side_effect=ShellyRpcError("refused"))
        form = await self.show()
        self.assertEqual((form["step_id"], form["errors"]), ("user", {"base": "search_failed"}))
        self.assertIsNone(self.dialog._scan.exception())

    async def test_unexpected_error_does_not_leave_the_dialog_waiting(self):
        await self.show()
        self.scan_end.set_exception(KeyError("gateway was deleted"))
        await asyncio.sleep(0.01)
        self.assertEqual((await self.show("searching"))["type"], "form")
        self.assertIsInstance(self.dialog._scan.exception(), KeyError)

    async def test_interrupted_search_is_no_error_if_a_new_trv_was_found(self):
        await self.open_with({ADDR: ("SBTR-1", -50)})
        self.scan_end.set_exception(ShellyRpcError("connection closed"))
        await asyncio.sleep(0.01)
        form = await self.show("found")
        self.assertEqual((form["step_id"], form["errors"], self.field(form)[0]), ("user", {}, ADDR))

    async def test_list_sent_again_after_the_choice_is_accepted(self):
        """A refresh at the moment of submitting leaves the old list on the screen."""
        await self.open_with({ADDR: ("SBTR-1", -50)})
        form = await self.show("found", {"trv_addr": ADDR})
        self.assertEqual(form["data_schema"].extra, "allow")
        # Home Assistant adds the default name.
        form = await self.show("name", {"trv_addr": "cc:cc:cc:cc:cc:cc", "name": "BLU TRV"})
        self.assertEqual((form["type"], form["step_id"]), ("form", "name"))
        self.assertEqual(self.dialog._input["trv_addr"], "cc:cc:cc:cc:cc:cc")

    async def test_choosing_a_trv_ends_the_search(self):
        await self.open_with({ADDR: ("SBTR-1", -50)})
        form = await self.show("found", {"trv_addr": "aa:bb"})
        self.assertEqual((form["step_id"], form["errors"]),
                         ("found", {"trv_addr": "invalid_address"}))
        self.assertFalse(self.scan_cancelled)
        self.assertEqual((await self.show("found", {"trv_addr": ADDR}))["step_id"], "name")
        self.assertTrue(self.scan_cancelled)
        self.report({"cc:cc:cc:cc:cc:cc": ("SBTR-2", -50)})
        self.refresh.assert_not_called()  # it would clear the name being typed
        self.dialog._error = ShellyRpcError("refused")
        self.assertEqual((await self.show())["step_id"], "user")

    async def test_closing_the_dialog_ends_the_search(self):
        self.dialog.async_remove()  # before it has started, as when pairing
        await self.open_with({ADDR: ("SBTR-1", -50)})
        self.dialog.async_remove()
        await asyncio.sleep(0.01)
        self.assertTrue(self.scan_cancelled)

    async def test_without_a_found_trv_the_address_is_entered(self):
        for error, key, text in ((None, "no_trv_found", ""),
                                 (ShellyRpcError("gateway: refused"), "search_failed",
                                  "gateway: refused")):
            with self.subTest(key):
                await self.asyncSetUp()
                await self.show()
                self.report({OTHER: ("SBTR-ADDED", -40)})
                if error:
                    self.scan_end.set_exception(error)
                else:
                    self.scan_end.set_result(None)
                await asyncio.sleep(0.01)
                form = await self.show("searching")
                self.assertEqual((form["step_id"], form["errors"]), ("user", {"base": key}))
                self.assertEqual(self.field(form), (None, str))
                self.assertEqual(form["description_placeholders"], {"error": text})
                self.assertEqual((await self.show("user", TrvFlowTest.CHOICE))["step_id"], "name")


if __name__ == "__main__":
    unittest.main()
