"""Settings, boost, schedule rules and the external sensor, with a simulated TRV.

The simulation behaves as Shelly documents it. It is no proof that a real TRV does.
"""
import asyncio
from datetime import datetime, time as clock, timezone
import json
import math
import pathlib
import re
import struct
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import stubs
from test_bridge import ADDR, OTHER, FakeGateway, device, sensor

import custom_components.shelly_blu_trv_bridge as bridge
from custom_components.shelly_blu_trv_bridge import (
    binary_sensor, button, climate, client as client_module, config_flow, number, select,
    sensor as sensor_platform, settings, switch,
)
from custom_components.shelly_blu_trv_bridge.client import ShellyRpcError, TrvState
from custom_components.shelly_blu_trv_bridge.climate import BluTrv
from custom_components.shelly_blu_trv_bridge.coordinator import TrvCoordinator

UUID = {**settings.READABLE, "calibration": settings.CALIBRATION_UUID,
        "external": client_module.EXTERNAL_UUID, "rpc_data": client_module.RPC_DATA_UUID,
        "rpc_5f72": client_module.RPC_CONTROL_UUIDS[0],
        "rpc_5f74": client_module.RPC_CONTROL_UUIDS[1]}
# From Shelly's page about the schedules.
RULES = bytes.fromhex("00010000ac41113020302037202a202a204d4f4e2d465249"
                      "030000009041" "0d3020333020323220" "2a202a202a" "ff")
WEEKDAYS_AT_7 = "3020302037202a202a204d4f4e2d465249"
FLAGS = 0b010_0010_0001  # enabled, power saving, °C


class FakeTrv(FakeGateway):
    """A gateway that is connected to one TRV."""

    def __init__(self, missing=(), mtu=247, rx="rpc_5f72", **values):
        super().__init__([device(ADDR), sensor(ADDR, 201, 0x45, 0, 21.5),
                          sensor(ADDR, 202, 0x45, 1, 19.8)])
        self.values = {
            "target": "d700", "flags": FLAGS.to_bytes(2, "little").hex(), "offset": "00",
            "boost_time": "08070000", "min_target": "3200", "max_target": "2c01",
            "errors": "00", "boost": "00000000", "schedules": "ff", "calibration": "01",
            "external": "0000", "rpc_data": "", "rpc_5f72": "", "rpc_5f74": "", **values}
        for name in missing:
            del self.values[name]
        self.mtu, self.rx = mtu, rx
        self.handles = {10 * number: name for number, name in enumerate(self.values, 1)}
        self.fail = {}  # by method and name: an error, or a function that returns one
        self.expected, self.received, self.answer = 0, b"", b""
        self.answers = lambda request: {"id": request["id"], "src": "trv", "result": None}
        self.delay = 0

    async def rpc(self, method, params=None):
        if not method.startswith("BLE.Client."):
            return await super().rpc(method, params)
        self.calls.append((method, params))
        await asyncio.sleep(0)
        method = method.removeprefix("BLE.Client.")
        name = self.handles.get(params.get("handle")) or next(
            (name for name, uuid in UUID.items() if uuid == params.get("chr")), None)
        if error := self.fail.get((method, name)):
            raise error
        if method == "Connect":
            return {"flags": ["connected", "secure"], "mtu": self.mtu}
        if method == "Discover":
            return {"results": [row for handle, name in self.handles.items() for row in (
                {"svc": "x", "chr": UUID[name].upper(), "handle": handle,
                 "props": self.props(name)},
                {"svc": "x", "chr": UUID[name].upper(), "dsc": "2902", "handle": handle + 1})]}
        if method == "Read":
            return {"data": self.read(name)}
        if method == "Write":
            self.write(name, bytes.fromhex(params["data"]))
        return None

    def remove(self, name):
        self.handles = {key: value for key, value in self.handles.items() if value != name}

    def props(self, name):
        if name.startswith("rpc_5f"):
            return 0x32 if name == self.rx else 0x08
        return 0x0A

    def read(self, name):
        if name == self.rx:
            self.delay -= 1
            return (0 if self.delay >= 0 else len(self.answer)).to_bytes(4, "big").hex()
        if name == "rpc_data":
            chunk, self.answer = self.answer[:20], self.answer[20:]
            return chunk.hex()
        return self.values[name]

    def write(self, name, data):
        if name == "boost":
            position, seconds = struct.unpack("<BH", data)
            data = struct.pack("<BBH", seconds > 0, position, max(seconds - 1, 0))
        elif name == "schedules":
            data = self.change_rules(data)
        elif name == "rpc_data":
            self.received += data
            if len(self.received) == self.expected:
                self.answer = json.dumps(self.answers(json.loads(self.received))).encode()
        elif name in ("rpc_5f72", "rpc_5f74"):
            self.expected, self.received = int.from_bytes(data, "big"), b""
        self.values[name] = data.hex()

    def change_rules(self, data):
        rules = {rule.rule_id: rule for rule in
                 settings.decode("schedules", bytes.fromhex(self.values["schedules"]))}
        command, rest = data[0], data[1:]
        rule_id = next(new for new in range(11) if new not in rules) if command == 1 else rest[0]
        if command == 3:
            del rules[rule_id]
        else:
            (rule,) = settings.decode("schedules", bytes([rule_id]) + rest[command - 1:] + b"\xff")
            rules[rule_id] = rule
        return b"".join(bytes([key]) + settings.rule_body(rules[key])
                        for key in sorted(rules)) + b"\xff"

    def written(self, name=None):
        return [params["data"] for _, params in self.called("BLE.Client.Write")
                if name in (None, self.handles.get(params.get("handle")))]


class Clock:
    """Moves the time of the code under test, but not the one of asyncio."""

    def __init__(self, case):
        self.offset, monotonic, wall = 0, time.monotonic, time.time
        fake = MagicMock(monotonic=lambda: monotonic() + self.offset,
                         time=lambda: wall() + self.offset)
        for module in (client_module, bridge.coordinator):
            patcher = patch.object(module, "time", fake)
            patcher.start()
            case.addCleanup(patcher.stop)


class FormatTest(unittest.TestCase):
    def test_addresses_match_the_documentation(self):
        self.assertEqual(UUID, {
            "target": "4936d0ba-ff05-472c-907b-6551898fc016",
            "flags": "7ff16da2-6f68-4dc6-a97a-bee89d36e739",
            "offset": "56133ba2-7fc5-4fd9-a0ef-621afddd8b7d",
            "boost_time": "a184e9b0-9c01-4f02-b6fc-0e2d247a7979",
            "min_target": "a4e3b1d7-7c92-4f38-b5a1-1d2e3f4a5b6c",
            "max_target": "b5f4c2e8-8da3-5049-c6b2-2e3f4a5b6c7d",
            "errors": "00a347f9-4a0a-4ad4-a2d5-1cc01f9b3fe8",
            "boost": "3becac15-13db-4e51-bcb0-3a3f79376604",
            "schedules": "b77abf7f-66b5-4899-821d-efb177843783",
            "calibration": "6db6f15e-43d6-425e-8669-5b449ab08250",
            "external": "5cb70992-381e-4c21-84d8-b7fd1173597e",
            "rpc_data": "5f6d4f53-5f52-5043-5f64-6174615f5f5f",
            "rpc_5f72": "5f6d4f53-5f52-5043-5f72-785f63746c5f",
            "rpc_5f74": "5f6d4f53-5f52-5043-5f74-785f63746c5f",
        })

    def test_documented_rules_are_read(self):
        self.assertEqual([rule.as_dict() for rule in settings.decode("schedules", RULES)], [
            {"rule_id": 0, "enabled": True, "temperature": 21.5, "timespec": "0 0 7 * * MON-FRI"},
            {"rule_id": 3, "enabled": False, "temperature": 18.0, "timespec": "0 30 22 * * *"}])
        self.assertEqual(settings.decode("schedules", b"\xff"), ())

    def test_rule_can_set_the_valve_instead(self):
        body = struct.pack("<BBfB", 1, 1, 0.35, 1) + b"x\xff"
        self.assertEqual(settings.decode("schedules", body)[0].as_dict(), {
            "rule_id": 1, "enabled": True, "valve_position": 35, "timespec": "x"})

    def test_rules_that_make_no_sense_are_unreadable(self):
        rule, infinite = RULES[1:24], struct.pack("<BfB", 1, math.inf, 0)
        for raw in (b"", RULES[:-1], RULES[:24], RULES[:-3], RULES[:4],
                    b"\x0a" + rule + b"\xff", (b"\x00" + rule) * 2 + b"\xff",
                    b"\x00" + infinite + b"\xff"):
            with self.subTest(raw.hex()), self.assertRaises(ValueError):
                settings.decode("schedules", raw)

    def test_numbers_outside_their_range_or_length_are_unreadable(self):
        for name, good, bad in (
            ("flags", "ff07", "0008"), ("offset", "83", "82"), ("offset", "7d", "7e"),
            ("min_target", "2800", "2700"), ("min_target", "2b01", "2c01"),
            ("max_target", "2900", "2800"), ("max_target", "5e01", "5f01"),
            ("target", "2c01", "2d01"), ("target", "2800", "0028"), ("errors", "0f", "0f00"),
            ("boost_time", "08070000", "0807"), ("boost", "01640807", "016408"),
        ):
            with self.subTest(name, bad=bad):
                value = settings.decode(name, bytes.fromhex(good))
                self.assertEqual(settings.encode(name, value).hex(), good)
                with self.assertRaises(ValueError):
                    settings.decode(name, bytes.fromhex(bad))
        self.assertEqual(settings.decode("offset", b"\xfb"), -5)
        with self.assertRaises(ValueError):
            settings.encode("offset", 126)

    def test_time_and_days_become_a_timespec(self):
        for at, days, text in (
            (clock(7, 5), settings.WEEK, "0 5 7 * * *"), (clock(0, 0, 9), ["sun"], "9 0 0 * * SUN"),
            (clock(22, 30), ["sun", "mon", "wed"], "0 30 22 * * MON,WED,SUN"),
        ):
            self.assertEqual(settings.timespec(at, days), text)


class SettingsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.trv = FakeTrv()

    def stored(self, name):
        return self.trv.settings[ADDR].values[name]

    async def test_everything_is_read_over_one_connection(self):
        trv = FakeTrv(offset="fb", errors="05", schedules=RULES.hex(), flags="2107")
        await trv.read_settings(ADDR + ",p")
        values = trv.settings[ADDR].values
        self.assertEqual({name: values[name] for name in values if name != "schedules"}, {
            "target": 215, "flags": 0x721, "offset": -5, "boost_time": 1800, "min_target": 50,
            "max_target": 300, "errors": 5, "boost": 0})
        self.assertEqual([rule.rule_id for rule in values["schedules"]], [0, 3])
        methods = [method.removeprefix("BLE.Client.") for method, _ in trv.calls]
        self.assertEqual(methods, ["Connect", "Discover", *["Read"] * 9, "Disconnect"])
        self.assertEqual(trv.called("BLE.Client.Connect")[0][1]["addr"], ADDR + ",p")
        self.assertTrue(trv.called("BLE.Client.Connect")[0][1]["secure"])

    async def test_missing_or_strange_values_do_not_hide_the_others(self):
        trv = FakeTrv(missing=["schedules"], offset="7f")
        trv.fail["Read", "boost"] = ShellyRpcError("read not permitted", 258)
        with self.assertLogs(client_module._LOGGER, "WARNING") as logs:
            await trv.read_settings(ADDR)
        self.assertEqual(len(logs.output), 2)  # nothing about the one it does not have
        values = trv.settings[ADDR].values
        self.assertEqual({name for name in values if values[name] is None},
                         {"schedules", "offset", "boost"})
        for change in (trv.set_value(ADDR, "offset", 5), trv.set_boost(ADDR, True),
                       trv.set_rule(ADDR, True, 20, "x"), trv.remove_rule(ADDR, 0)):
            with self.assertLogs(client_module._LOGGER), self.assertRaisesRegex(
                    ShellyRpcError, "does not offer"):
                await change
        self.assertEqual(trv.written(), [])

    async def test_lost_connection_keeps_what_was_known(self):
        await self.trv.read_settings(ADDR)
        known = self.trv.settings[ADDR]
        for code in (520, 531, 574, -105, None):
            self.trv.calls.clear()
            self.trv.fail["Read", "errors"] = ShellyRpcError("lost", code)
            with self.subTest(code), self.assertRaisesRegex(ShellyRpcError, "lost"):
                await self.trv.read_settings(ADDR)
            self.assertIs(self.trv.settings[ADDR], known)
            self.assertEqual(self.trv.calls[-1][0], "BLE.Client.Disconnect")
        self.assertFalse(self.trv.busy)

    async def test_unknown_device_and_strange_discovery_are_errors(self):
        nothing = FakeTrv(missing=[name for name in UUID if name != "external"])
        with self.assertRaisesRegex(ShellyRpcError, "any of the known settings"):
            await nothing.read_settings(ADDR)
        for answer in (None, {}, {"results": [{}]}):
            trv = FakeTrv()
            trv.rpc = AsyncMock(side_effect=lambda method, params, answer=answer: {
                "BLE.Client.Connect": {"flags": ["secure"]}}.get(method, answer))
            with self.assertRaisesRegex(ShellyRpcError, "unexpected response"):
                await trv.read_settings(ADDR)

    async def test_only_the_background_does_without_a_second_attempt(self):
        self.trv.fail["Connect", None] = ShellyRpcError("not found", -104)
        for retry, attempts in ((True, 2), (False, 1)):
            self.trv.calls.clear()
            with self.assertRaises(ShellyRpcError):
                await self.trv.read_settings(ADDR, retry=retry)
            self.assertEqual(len(self.trv.called("BLE.Client.Connect")), attempts)

    async def test_switch_changes_only_its_own_bit(self):
        for bit, on, flags in ((8, True, "2103"), (5, False, "0103"), (8, False, "0102")):
            await self.trv.set_flag(ADDR, bit, on)
            self.assertEqual(self.trv.written("flags")[-1], flags)
            self.assertEqual(self.stored("flags"), int.from_bytes(bytes.fromhex(flags), "little"))
        await self.trv.set_flag(ADDR, 8, False)
        self.assertEqual(len(self.trv.written()), 3)

    async def test_two_switches_at_once_do_not_undo_each_other(self):
        await asyncio.gather(self.trv.set_flag(ADDR, 8, True), self.trv.set_flag(ADDR, 6, True))
        self.assertEqual(self.stored("flags"), FLAGS | 1 << 8 | 1 << 6)

    async def test_flags_in_another_byte_order_are_never_written(self):
        # 0x0201 would look fine the other way round, but the target temperature does not.
        for values in ({"flags": "0221"}, {"flags": "0201", "target": "00d7"}):
            trv = FakeTrv(**values)
            with self.assertLogs(client_module._LOGGER), self.assertRaisesRegex(
                    ShellyRpcError, "does not offer"):
                await trv.set_flag(ADDR, 8, True)
            self.assertEqual(trv.written(), [])

    async def test_refused_change_is_an_error_and_the_real_value_is_shown(self):
        self.trv.write = lambda name, data: None
        with self.assertRaisesRegex(ShellyRpcError, "did not accept the change .offset."):
            await self.trv.set_value(ADDR, "offset", 15)
        self.assertEqual(self.trv.written("offset"), ["0f"])
        self.assertEqual(self.stored("offset"), 0)
        self.trv.fail["Write", "offset"] = ShellyRpcError("not allowed", 275)
        with self.assertRaisesRegex(ShellyRpcError, "not allowed"):
            await self.trv.set_value(ADDR, "offset", 15)
        self.assertEqual(self.trv.calls[-1][0], "BLE.Client.Disconnect")

    async def test_boost_uses_the_documented_bytes(self):
        await self.trv.set_boost(ADDR, False)
        self.assertEqual(self.trv.written(), [])
        await self.trv.set_boost(ADDR, True)
        self.assertEqual(self.trv.written(), ["640807"])  # 100 %, 1800 seconds
        now = self.trv.settings[ADDR].read_at
        self.assertTrue(self.trv.settings[ADDR].boost_active(now + 1700))
        self.assertFalse(self.trv.settings[ADDR].boost_active(now + 1800))
        await self.trv.set_boost(ADDR, False)
        self.assertEqual(self.trv.written()[1:], ["000000"])
        self.assertFalse(self.trv.settings[ADDR].boost_active(now))

    async def test_boost_time_that_cannot_be_used_is_replaced(self):
        for values, data in (({"boost_time": "00000000"}, "640807"),
                             ({"missing": ["boost_time"]}, "640807"),
                             ({"boost_time": "05000100"}, "644038")):  # 4 hours
            trv = FakeTrv(**values)
            await trv.set_boost(ADDR, True)
            self.assertEqual(trv.written(), [data])

    async def test_refused_boost_is_an_error(self):
        self.trv.write = lambda name, data: None
        with self.assertRaisesRegex(ShellyRpcError, "did not accept"):
            await self.trv.set_boost(ADDR, True)
        self.assertLess(self.trv.settings[ADDR].refresh_at, time.monotonic())
        self.trv.write = lambda name, data: self.trv.values.update(boost="")
        with (self.assertLogs(client_module._LOGGER),
              self.assertRaisesRegex(ShellyRpcError, "did not accept")):
            await self.trv.set_boost(ADDR, True)
        # The valve can be open nevertheless.
        self.assertLess(self.trv.settings[ADDR].refresh_at, time.monotonic())

    async def test_lost_connection_after_a_change_is_followed_by_a_new_read(self):
        """The TRV has the change, but nobody knows it yet."""
        def lost(name):
            self.trv.fail["Read", name] = ShellyRpcError("lost", 520)

        write = self.trv.write
        for name, change, shown in (
            ("offset", self.trv.set_value(ADDR, "offset", 15), 0),
            ("schedules", self.trv.set_rule(ADDR, True, 20, "x"), ()),
            ("boost", self.trv.set_boost(ADDR, True), 1 | 1800 << 16),
        ):
            self.trv.fail.clear()
            self.trv.write = lambda name, data: (write(name, data), lost(name))
            with self.subTest(name), self.assertRaisesRegex(ShellyRpcError, "lost"):
                await change
            known = self.trv.settings[ADDR]
            self.assertEqual(known.values[name], shown)
            self.assertLess(known.refresh_at, time.monotonic())
        self.assertTrue(known.boost_active(time.monotonic() + 1700))
        self.trv.fail.clear()
        self.trv.write = write
        await self.trv.read_settings(ADDR)
        self.assertEqual(self.stored("offset"), 15)
        self.assertGreater(self.trv.settings[ADDR].refresh_at, time.monotonic() + 86000)
        await self.trv.set_value(ADDR, "offset", 0)
        self.assertGreater(self.trv.settings[ADDR].refresh_at, time.monotonic() + 86000)

    async def test_pairing_forgets_what_was_known(self):
        await self.trv.read_settings(ADDR)
        await self.trv.set_external_temperature(ADDR, 20)
        self.trv.settings[OTHER] = self.trv.settings[ADDR]
        await self.trv.pair(ADDR + ",p")
        self.assertEqual((list(self.trv.settings), self.trv.external), ([OTHER], {}))

    async def test_calibration_is_started_and_read_again_soon(self):
        await self.trv.calibrate(ADDR)
        self.assertEqual(self.trv.written(), ["01"])
        known = self.trv.settings[ADDR]
        self.assertAlmostEqual(known.refresh_at - known.read_at, 15, delta=1)
        with self.assertRaisesRegex(ShellyRpcError, "calibration"):
            await FakeTrv(missing=["calibration"]).calibrate(ADDR)
        trv = FakeTrv()  # possibly started
        trv.fail["Write", "calibration"] = ShellyRpcError("lost", 520)
        with self.assertRaisesRegex(ShellyRpcError, "lost"):
            await trv.calibrate(ADDR)
        self.assertLess(trv.settings[ADDR].refresh_at, time.monotonic() + 16)


class RuleTest(unittest.IsolatedAsyncioTestCase):
    def rules(self, trv):
        return [rule.as_dict() for rule in trv.settings[ADDR].values["schedules"]]

    async def test_commands_match_the_documentation(self):
        trv = FakeTrv()
        await trv.set_rule(ADDR, True, 21.5, "0 0 7 * * MON-FRI")
        await trv.set_rule(ADDR, True, 18, "0 30 22 * * *", 0)
        await trv.remove_rule(ADDR, 0)
        self.assertEqual(trv.written(), [
            "01" "01" "0000ac41" "11" + WEEKDAYS_AT_7,
            "02" "00" "01" "00009041" "0d" "30203330203232202a202a202a", "0300"])
        self.assertEqual(self.rules(trv), [])
        trv = FakeTrv(schedules=RULES.hex())
        await trv.remove_rule(ADDR, 3)
        self.assertEqual([rule["rule_id"] for rule in self.rules(trv)], [0])

    async def test_temperature_that_is_stored_less_exactly_is_accepted(self):
        trv = FakeTrv(schedules=RULES.hex())
        await trv.set_rule(ADDR, False, 21.3, "0 0 6 * * *")
        self.assertEqual(self.rules(trv)[1], {
            "rule_id": 1, "enabled": False, "temperature": 21.3, "timespec": "0 0 6 * * *"})
        await trv.set_rule(ADDR, True, 21.3, "0 0 6 * * *", 3)
        self.assertEqual([rule["rule_id"] for rule in self.rules(trv)], [0, 1, 3])
        self.assertTrue(self.rules(trv)[2]["enabled"])

    async def test_same_rule_is_not_added_twice(self):
        trv = FakeTrv(schedules=RULES.hex())
        await trv.set_rule(ADDR, True, 21.5, "0 0 7 * * MON-FRI")
        self.assertEqual(trv.written(), [])
        await trv.set_rule(ADDR, True, 21.5, "0 0 7 * * MON-FRI", 3)  # but another can become it
        self.assertEqual(len(trv.written()), 1)

    async def test_impossible_changes_are_refused_before_writing(self):
        full = b"".join(bytes([key]) + RULES[1:24] for key in range(10)) + b"\xff"
        trv = FakeTrv(schedules=full.hex())
        for change, reason in ((trv.set_rule(ADDR, True, 20, "x"), "already has 10"),
                               (trv.set_rule(ADDR, True, 3.9, "x"), "4.0..30.0"),
                               (trv.set_rule(ADDR, True, 30.1, "x"), "4.0..30.0"),
                               (trv.set_rule(ADDR, True, math.nan, "x"), "4.0..30.0")):
            with self.assertRaisesRegex(ShellyRpcError, reason):
                await change
        self.assertEqual(trv.written(), [])
        await trv.set_rule(ADDR, True, 20, "x", 9)  # but one of the ten can be changed
        self.assertEqual(self.rules(trv)[9]["temperature"], 20)
        trv = FakeTrv(schedules=RULES.hex())
        for change in (trv.set_rule(ADDR, True, 20, "x", 1), trv.remove_rule(ADDR, 1)):
            with self.assertRaisesRegex(ShellyRpcError, "no schedule rule 1"):
                await change
        self.assertEqual(trv.written(), [])

    async def test_rule_that_was_not_stored_is_an_error(self):
        trv = FakeTrv(schedules=RULES.hex())
        trv.write = lambda name, data: None
        for change in (trv.set_rule(ADDR, True, 20, "x"), trv.set_rule(ADDR, True, 20, "x", 0),
                       trv.remove_rule(ADDR, 0)):
            with self.assertRaisesRegex(ShellyRpcError, "did not accept"):
                await change

    async def test_rules_can_be_removed_from_a_list_that_cannot_be_read(self):
        trv = FakeTrv(schedules=RULES[:-1].hex())
        trv.change_rules = lambda data: RULES
        with self.assertLogs(client_module._LOGGER):
            await trv.remove_rule(ADDR, 9)
        self.assertEqual(trv.written(), ["0309"])
        self.assertLess(trv.settings[ADDR].refresh_at, time.monotonic())


class ExternalClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_temperature_is_sent_without_discovery(self):
        trv = FakeTrv()
        for temperature, data in ((21.3, "d500"), (-0.5, "fbff"), (50, "f401")):
            await trv.set_external_temperature(ADDR + ",p", temperature)
            self.assertEqual(trv.values["external"], data)
            self.assertEqual(trv.external[ADDR][0], temperature)
            self.assertGreater(trv.external[ADDR][1], client_module.UNCONFIRMED)
        self.assertEqual(trv.called("BLE.Client.Discover"), [])
        trv.calls.clear()
        for temperature in (-10.1, 50.1, math.nan):
            with self.assertRaisesRegex(ShellyRpcError, "-10..50"):
                await trv.set_external_temperature(ADDR, temperature)
        self.assertEqual(trv.calls, [])

    async def test_own_sensor_is_chosen_over_the_rpc_channel(self):
        # Shelly's page and the description of the channel disagree about which is which.
        for rx, tx in (("rpc_5f72", "rpc_5f74"), ("rpc_5f74", "rpc_5f72")):
            for mtu, longest in ((247, 244), (23, 20), (None, 20)):
                trv = FakeTrv(rx=rx, mtu=mtu)
                trv.delay, requests = 2, []
                answers = trv.answers
                trv.answers = lambda request: requests.append(request) or answers(request)
                with patch.object(client_module, "RPC_ANSWER_PAUSE_SECONDS", 0):
                    await trv.clear_external_temperature(ADDR)
                self.assertEqual(requests, [
                    {"id": 1, "method": "TRV.SetExternalTemperature", "params": {"id": 0}}])
                frame = json.dumps(requests[0]).encode()
                self.assertEqual(trv.written(tx), [len(frame).to_bytes(4, "big").hex()])
                self.assertEqual(len(trv.written("rpc_data")), -(-len(frame) // longest))
                self.assertLessEqual(max(map(len, trv.written("rpc_data"))), 2 * longest)
                self.assertEqual(trv.external[ADDR][0], None)

    async def test_late_answer_to_an_earlier_call_is_not_taken(self):
        trv, answers = FakeTrv(), []
        trv.answers = lambda request: answers.append({"id": request["id"]}) or answers[0]
        await trv.clear_external_temperature(ADDR)
        with self.assertRaisesRegex(ShellyRpcError, "unexpected"):
            await trv.clear_external_temperature(ADDR)

    async def test_failed_switch_back_is_not_taken_for_a_success(self):
        def answering(answer):
            return lambda trv: setattr(trv, "answers", lambda request: answer)

        for change, reason in (
            (answering({"id": 1, "error": {"code": -103, "message": "no"}}), "-103"),
            (answering({"id": 7, "result": None}), "unexpected"), (answering([]), "unexpected"),
            (lambda trv: setattr(trv, "delay", 99), "did not answer"),
            (lambda trv: setattr(trv, "props", lambda name: 0x0A), "no RPC channel"),
            (lambda trv: setattr(trv, "props", lambda name: 0x02), "no RPC channel"),
            *((lambda trv, name=name: trv.remove(name), "no RPC channel")
              for name in ("rpc_data", "rpc_5f72", "rpc_5f74")),
            (answering({"id": 1, "text": "x" * 1024}), "bytes"),
            (lambda trv: trv.fail.update({("Read", "rpc_data"): ShellyRpcError("lost", 520)}),
             "lost"),
        ):
            trv = FakeTrv()
            await trv.set_external_temperature(ADDR, 20)
            change(trv)
            with (self.subTest(reason), self.assertRaisesRegex(ShellyRpcError, reason),
                  patch.object(client_module, "RPC_ANSWER_PAUSE_SECONDS", 0)):
                await trv.clear_external_temperature(ADDR)
            self.assertEqual(trv.external, {ADDR: (20, client_module.UNCONFIRMED)})
            self.assertFalse(trv.busy)

    async def test_answer_that_ends_too_early_or_is_no_json_is_an_error(self):
        for data, reason in (("", "incomplete"), ("7b" * 60, "unexpected"), ("zz", "unexpected")):
            trv = FakeTrv()
            read = trv.read
            trv.read = lambda name: data if name == "rpc_data" else read(name)
            with self.assertRaisesRegex(ShellyRpcError, reason):
                await asyncio.wait_for(trv.clear_external_temperature(ADDR), 1)

    async def test_background_transfers_connect_only_once(self):
        trv = FakeTrv()
        trv.fail["Connect", None] = ShellyRpcError("not found", -104)
        for change in (trv.set_external_temperature(ADDR, 20),
                       trv.clear_external_temperature(ADDR)):
            trv.calls.clear()
            with self.assertRaises(ShellyRpcError):
                await change
            self.assertEqual(len(trv.called("BLE.Client.Connect")), 1)

    async def test_temperature_sensors_of_the_gateway_are_listed(self):
        def entry(addr, name, *sensors):
            result = device(addr)
            result["config"]["name"] = name
            for obj_id, idx, value, own_name in sensors:
                item = sensor(addr, 300, obj_id, idx, value)
                item["config"]["name"], item["status"]["last_updated_ts"] = own_name, 500
                result = [*(result if isinstance(result, list) else [result]), item]
            return result

        gateway = FakeGateway([
            *entry("AB:CD:EF:AB:CD:EF", "Living room", (0x45, 0, 21.3, None), (0x2E, 0, 40, None)),
            *entry("cc:cc:cc:cc:cc:cc", None, (0x02, 0, 3.0, None), (0x57, 1, 4, None),
                   (0x58, 2, 5.25, "Pipe"))])
        sensors = await gateway.temperature_sensors()
        self.assertEqual({key: (item.name, item.value, item.last_seen)
                          for key, item in sensors.items()}, {
            "ab:cd:ef:ab:cd:ef/69/0": ("Living room", 21.3, 500),
            "cc:cc:cc:cc:cc:cc/2/0": ("cc:cc:cc:cc:cc:cc #1", 3.0, 500),
            "cc:cc:cc:cc:cc:cc/87/1": ("cc:cc:cc:cc:cc:cc #2", 4, 500),
            "cc:cc:cc:cc:cc:cc/88/2": ("Pipe", 5.25, 500)})


class TrvCase(unittest.IsolatedAsyncioTestCase):
    """A coordinator with a simulated TRV. The background tasks really run."""

    def setUp(self):
        self.clock, self.tasks = Clock(self), []
        self.states = {}
        self.trv = FakeTrv()

    def coordinator(self, sensor="", paired=True, trv=None):
        trv = trv or self.trv
        entry, loop = MagicMock(entry_id="entry"), asyncio.get_running_loop()

        def start(hass, call, name):
            self.tasks.append(asyncio.Task(call, loop=loop, eager_start=True))
            return self.tasks[-1]

        entry.async_create_background_task = start
        hass = MagicMock()
        hass.states.get = self.states.get
        coordinator = TrvCoordinator(hass, entry, trv, ADDR, "Kitchen", "gateway-id", sensor)
        self.paired = paired
        trv.read_trv = AsyncMock(side_effect=lambda addr: TrvState(
            21.5, 19.8, 77, bridge.coordinator.time.time(), paired=self.paired))
        return coordinator

    async def poll(self, coordinator, seconds=0):
        """Update after some time, and wait for what it started."""
        self.clock.offset += seconds
        started = len(self.tasks)
        await coordinator.poll()
        await asyncio.gather(*self.tasks[started:])
        return len(self.tasks) - started

    def report(self, value, unit="°C", age=0, entity="sensor.room"):
        reported = datetime.fromtimestamp(time.time() + self.clock.offset - age, timezone.utc)
        self.states[entity] = MagicMock(
            state=str(value), attributes={"unit_of_measurement": unit}, last_reported=reported)


class CoordinatorSettingsTest(TrvCase):
    async def test_settings_are_read_when_unknown_and_then_daily(self):
        coordinator = self.coordinator()
        self.assertIsNone(coordinator.setting("offset"))
        self.assertEqual(await self.poll(coordinator), 1)
        self.assertEqual(coordinator.setting("offset"), 0)
        coordinator.async_update_listeners.assert_called_once_with()
        self.assertEqual(await self.poll(coordinator, 23 * 3600), 0)
        self.assertEqual(await self.poll(coordinator, 3601), 1)
        # A reload of the entry makes a new coordinator, but the TRV is not asked again.
        self.assertEqual(await self.poll(self.coordinator()), 0)

    async def test_unpaired_trv_is_left_alone(self):
        self.report(20)
        for paired in (False, None):
            coordinator = self.coordinator("sensor.room", paired)
            self.assertEqual(await self.poll(coordinator), 0)
        self.paired = True
        self.assertEqual(await self.poll(coordinator), 1)

    async def test_failure_is_logged_once_and_repeated_after_an_hour(self):
        coordinator = self.coordinator()
        self.trv.fail["Connect", None] = ShellyRpcError("not found", -104)
        with self.assertLogs(bridge.coordinator._LOGGER, "DEBUG") as logs:
            self.assertEqual(await self.poll(coordinator), 1)
            self.assertEqual(await self.poll(coordinator, 3500), 0)
            self.assertEqual(await self.poll(coordinator, 200), 1)
        self.assertEqual([record.levelname for record in logs.records], ["WARNING", "DEBUG"])
        self.assertIn("Kitchen", logs.output[0])
        self.assertIn("not found", logs.output[0])
        self.assertEqual(len(self.trv.called("BLE.Client.Connect")), 2)  # one per attempt
        self.trv.fail.clear()
        self.assertEqual(await self.poll(coordinator, 3601), 1)
        self.trv.fail["Connect", None] = ShellyRpcError("not found", -104)
        with self.assertLogs(bridge.coordinator._LOGGER, "WARNING"):
            await self.poll(coordinator, 24 * 3600)

    async def test_change_by_the_user_ends_the_pause_after_a_failure(self):
        coordinator = self.coordinator()
        self.trv.fail["Connect", None] = ShellyRpcError("not found", -104)
        with self.assertLogs(bridge.coordinator._LOGGER, "WARNING"):
            await self.poll(coordinator)
        self.trv.fail = {("Read", "boost"): ShellyRpcError("lost", 520)}
        thermostat = BluTrv(coordinator, MagicMock())
        with self.assertRaisesRegex(ShellyRpcError, "lost"):
            await thermostat.async_set_preset_mode("boost")
        self.trv.fail.clear()
        self.assertEqual(await self.poll(coordinator), 1)

    async def test_pairing_ends_the_pause_after_a_failure(self):
        coordinator = self.coordinator()
        self.trv.fail["Connect", None] = ShellyRpcError("not paired", -109)
        with self.assertLogs(bridge.coordinator._LOGGER, "WARNING"):
            await self.poll(coordinator)
        self.trv.fail.clear()
        await self.trv.pair(ADDR + ",p")
        self.assertEqual(await self.poll(coordinator), 1)

    async def test_boost_that_was_started_without_an_answer_can_be_ended(self):
        coordinator, write = self.coordinator(), self.trv.write
        await self.poll(coordinator)
        thermostat = BluTrv(coordinator, MagicMock())
        self.trv.write = lambda name, data: (
            write(name, data), self.trv.fail.update({("Read", name): ShellyRpcError("lost", 520)}))
        with self.assertRaisesRegex(ShellyRpcError, "lost"):
            await thermostat.async_set_preset_mode("boost")
        self.assertEqual(thermostat.preset_mode, "boost")
        self.trv.fail.clear()
        with self.assertRaisesRegex(ShellyRpcError, "lost"):
            await thermostat.async_set_preset_mode("none")
        self.assertEqual(thermostat.preset_mode, "boost")  # possibly still active
        self.assertEqual(self.trv.written("boost"), ["640807", "000000"])
        self.trv.fail.clear()
        self.trv.write = write
        await thermostat.async_set_preset_mode("none")  # it is not, so nothing is written
        self.assertEqual((len(self.trv.written("boost")), thermostat.preset_mode), (2, "none"))

    async def test_update_does_not_wait_for_the_trv(self):
        coordinator, answer = self.coordinator(), asyncio.Event()
        real = self.trv.rpc

        async def slow(method, params=None):
            await answer.wait()
            return await real(method, params)

        self.trv.rpc = slow
        await asyncio.wait_for(coordinator.poll(), 0.5)
        self.assertEqual(coordinator.data.target, 21.5)
        self.assertTrue(self.trv.busy)
        # Nothing else starts meanwhile, so a new temperature waits for this one only.
        self.report(20)
        other = self.coordinator("sensor.room")
        await other.poll()
        self.assertEqual(len(self.tasks), 1)
        answer.set()
        await self.tasks[0]
        await other.poll()
        self.assertEqual(len(self.tasks), 2)
        await self.tasks[1]

    async def test_calibration_result_is_read_soon(self):
        coordinator = self.coordinator()
        await self.poll(coordinator)
        self.trv.values["errors"] = "01"
        await button.TrvCalibrate(coordinator, MagicMock()).async_press()
        self.assertEqual(self.trv.written(), ["01"])
        self.assertEqual(await self.poll(coordinator, 10), 0)
        self.assertEqual(await self.poll(coordinator, 10), 1)
        self.assertEqual(await self.poll(coordinator, 3600), 0)


class EntityTest(TrvCase):
    async def entities(self, coordinator):
        entry = MagicMock(entry_id="entry")
        entry.runtime_data.trvs = {"sub": coordinator}
        added = []
        for platform in (
                binary_sensor, button, climate, number, select, sensor_platform, switch):
            await platform.async_setup_entry(
                MagicMock(), entry, lambda new, config_subentry_id=None: added.extend(
                    entity for entity in new if config_subentry_id == "sub"))
        return {entity._attr_unique_id: entity for entity in added}

    async def test_unique_ids_never_change(self):
        coordinator = self.coordinator()
        entities = await self.entities(coordinator)
        self.assertEqual({key.removeprefix(f"entry_{ADDR}_"): entity._attr_name
                          for key, entity in entities.items()}, {
            "trv": None, "battery": "Battery", "paired": "Paired", "pair": "Pair",
            "calibrate": "Calibrate", "read_settings": "Read settings",
            "not_calibrated": "Calibration", "not_mounted": "Mounting",
            "battery_low": "Battery power", "external_missing": "External temperature",
            "external_sensor": "External sensor",
            "offset": "Temperature offset", "boost_time": "Boost duration",
            "schedule_rules": "Schedule rules", "child_lock": "Child lock",
            "silent_mode": "Silent mode", "flip_display": "Flip display",
            "accelerated_heating": "Accelerated heating", "power_saving": "Power saving"})
        for entity in entities.values():
            self.assertTrue(entity._attr_has_entity_name)
            self.assertIs(entity._attr_device_info, coordinator.device_info)
        for key, limits in (("offset", (-12.5, 12.5, 0.1)), ("boost_time", (1, 240, 1))):
            entity = entities[f"entry_{ADDR}_{key}"]
            self.assertEqual((entity._attr_native_min_value, entity._attr_native_max_value,
                              entity._attr_native_step), limits)
        self.assertEqual({entity._attr_name for entity in entities.values()
                          if not getattr(entity, "_attr_entity_registry_enabled_default", True)},
                         {"Accelerated heating", "Power saving", "External temperature"})

    async def shown(self, **values):
        coordinator = self.coordinator(trv=FakeTrv(**values))
        entities = await self.entities(coordinator)
        return coordinator, {key.removeprefix(f"entry_{ADDR}_"): entity
                             for key, entity in entities.items()}

    async def test_settings_are_unavailable_until_they_are_read(self):
        coordinator, entities = await self.shown()
        known = {"trv", "battery", "paired", "pair", "calibrate", "read_settings",
                 "external_sensor"}
        self.assertEqual({key for key, entity in entities.items() if entity.available}, known)
        for key in ("child_lock", "not_mounted"):
            self.assertIsNone(entities[key].is_on)
        for key in ("offset", "schedule_rules"):
            self.assertIsNone(entities[key].native_value)
        self.assertIsNone(entities["schedule_rules"].extra_state_attributes)
        await entities["read_settings"].async_press()
        self.assertEqual(coordinator.client.written(), [])
        self.assertTrue(all(entity.available for entity in entities.values()))
        coordinator.last_update_success = False
        self.assertFalse(any(entity.available for entity in entities.values()))

    async def test_values_and_problems_are_shown(self):
        _, entities = await self.shown(flags="2107", errors="06", offset="fb", boost_time="2c010000",
                                       schedules=RULES.hex())
        await entities["read_settings"].async_press()
        self.assertEqual({key for key, entity in entities.items()
                          if key != "paired" and getattr(entity, "is_on", False)},
                         {"child_lock", "flip_display", "power_saving", "not_mounted",
                          "battery_low"})
        self.assertEqual(entities["offset"].native_value, -0.5)
        self.assertEqual(entities["boost_time"].native_value, 5)
        self.assertEqual(entities["schedule_rules"].native_value, 1)
        rules = entities["schedule_rules"].extra_state_attributes["rules"]
        self.assertEqual([rule["rule_id"] for rule in rules], [0, 3])

    async def test_every_error_has_its_own_sensor(self):
        for bit, key in enumerate(
                ("not_calibrated", "not_mounted", "battery_low", "external_missing")):
            _, entities = await self.shown(errors=f"{1 << bit:02x}")
            await entities["read_settings"].async_press()
            self.assertEqual([name for name, entity in entities.items() if isinstance(
                entity, binary_sensor.TrvProblem) and entity.is_on], [key])

    async def test_changes_reach_the_trv_and_are_shown(self):
        coordinator, entities = await self.shown()
        trv = coordinator.client
        for key, bit in (("child_lock", 8), ("silent_mode", 6), ("flip_display", 10),
                         ("accelerated_heating", 2), ("power_saving", 5)):
            on = not FLAGS >> bit & 1
            coordinator.async_update_listeners.reset_mock()
            await (entities[key].async_turn_on() if on else entities[key].async_turn_off())
            self.assertEqual(int.from_bytes(bytes.fromhex(trv.written("flags")[-1]), "little")
                             >> bit & 1, on)
            self.assertIs(entities[key].is_on, on)
            coordinator.async_update_listeners.assert_called_once_with()
            await (entities[key].async_turn_off() if on else entities[key].async_turn_on())
        await entities["offset"].async_set_native_value(-0.7)
        await entities["boost_time"].async_set_native_value(45)
        self.assertEqual((trv.values["offset"], trv.values["boost_time"]), ("f9", "8c0a0000"))
        self.assertEqual(trv.values["flags"], FLAGS.to_bytes(2, "little").hex())
        await entities["offset"].async_set_native_value(-0.5556)  # -1 °F
        self.assertEqual(trv.values["offset"], "fa")

    async def test_refused_change_shows_what_the_trv_has(self):
        coordinator, entities = await self.shown()
        coordinator.client.write = lambda name, data: None
        with self.assertRaises(ShellyRpcError):
            await entities["child_lock"].async_turn_on()
        coordinator.async_update_listeners.assert_called_once_with()
        self.assertIs(entities["child_lock"].is_on, False)

    async def test_boost_is_a_preset_that_ends_by_itself(self):
        coordinator, entities = await self.shown()
        thermostat, trv = entities["trv"], coordinator.client
        self.assertIn(climate.ClimateEntityFeature.PRESET_MODE, thermostat._attr_supported_features)
        self.assertEqual(thermostat._attr_preset_modes, ["none", "boost"])
        await thermostat.async_set_preset_mode("none")  # as every scene does
        self.assertEqual((thermostat.preset_mode, trv.calls), ("none", []))
        await thermostat.async_set_preset_mode("boost")
        self.assertEqual(thermostat.preset_mode, "boost")
        self.clock.offset += 1801
        self.assertEqual(thermostat.preset_mode, "none")
        await thermostat.async_set_preset_mode("boost")
        await thermostat.async_set_preset_mode("none")
        self.assertEqual(trv.written(), ["640807", "640807", "000000"])
        self.assertEqual(thermostat.preset_mode, "none")

    async def test_thermostat_uses_the_limits_of_the_trv(self):
        for low, high, limits in (("5000", "fa00", (8, 25)), ("2800", "5e01", (4, 30)),
                                  ("fa00", "5000", (4, 30))):
            _, entities = await self.shown(min_target=low, max_target=high)
            thermostat = entities["trv"]
            self.assertEqual((thermostat.min_temp, thermostat.max_temp), (4, 30))
            await entities["read_settings"].async_press()
            self.assertEqual((thermostat.min_temp, thermostat.max_temp), limits)

    async def test_actions_change_the_rules(self):
        coordinator, entities = await self.shown()
        thermostat = entities["trv"]
        await thermostat.async_set_schedule_rule(time=clock(7), temperature=21.0)
        await thermostat.async_set_schedule_rule(
            time=clock(22, 30), temperature=17.0, days=["sat", "fri"], enabled=False)
        await thermostat.async_set_schedule_rule(time=clock(8), temperature=20.0, rule_id=0)
        self.assertEqual(entities["schedule_rules"].extra_state_attributes["rules"], [
            {"rule_id": 0, "enabled": True, "temperature": 20.0, "timespec": "0 0 8 * * *"},
            {"rule_id": 1, "enabled": False, "temperature": 17.0,
             "timespec": "0 30 22 * * FRI,SAT"}])
        await thermostat.async_remove_schedule_rule(rule_id=0)
        self.assertEqual(entities["schedule_rules"].native_value, 0)


class ExternalSensorTest(TrvCase):
    def sent(self):
        return [int.from_bytes(bytes.fromhex(params["data"]), "little", signed=True) / 10
                for _, params in self.trv.called("BLE.Client.Write") if "chr" in params]

    def switched_back(self):
        return len(self.trv.written("rpc_data"))

    async def start(self, sensor):
        coordinator = self.coordinator(sensor)
        self.trv.settings[ADDR] = MagicMock(refresh_at=math.inf)
        return coordinator

    async def test_temperature_is_sent_on_change_but_not_too_often(self):
        coordinator = await self.start("sensor.room")
        for seconds, value, sent in (
            (0, 20.0, [20.0]), (30, 21.0, []), (260, 21.0, []), (11, 21.0, [21.0]),
            (400, 21.1, []), (30, 20.8, [20.8]), (400, 20.9, []), (1300, 20.9, []),
            (101, 20.9, [20.9]), (1801, 20.9, [20.9]),
        ):
            before = len(self.sent())
            self.clock.offset += seconds
            self.report(value)
            await self.poll(coordinator)
            self.assertEqual(self.sent()[before:], sent, (seconds, value))
        self.assertEqual(self.switched_back(), 0)
        thermostat = BluTrv(coordinator, MagicMock())
        self.assertEqual(thermostat.extra_state_attributes, {
            "external_sensor": "sensor.room", "external_temperature": 20.9,
            "external_status": "active"})
        # A reload does not send it again.
        await self.poll(await self.start("sensor.room"))
        self.assertEqual(len(self.sent()), 5)

    async def test_values_are_converted_and_checked(self):
        for value, unit, sent in ((68, "°F", [20.0]), (21.349, "°C", [21.3]), (-10, "°C", [-10]),
                                  (50.1, "°C", []), (-11, "°C", []), ("nan", "°C", []),
                                  ("unknown", "°C", []), (20, "%", []), (20, None, [])):
            with self.subTest(value, unit=unit):
                self.trv = FakeTrv()
                self.report(value, unit)
                coordinator = await self.start("sensor.room")
                self.assertEqual(await self.poll(coordinator), len(sent))
                self.assertEqual(self.sent(), sent)
                self.assertEqual(coordinator.external_temperature, sent[0] if sent else None)
        for gone in ("sensor.gone", f"{OTHER}/69/0"):
            self.trv = FakeTrv()
            coordinator = await self.start(gone)
            await self.poll(coordinator)
            self.assertEqual((self.sent(), coordinator.external_status), ([], "waiting"))

    async def test_trv_goes_back_to_its_own_sensor_without_a_measurement(self):
        self.report(17)
        coordinator = await self.start("sensor.room")
        await self.poll(coordinator)
        self.report("unavailable")
        self.assertEqual(await self.poll(coordinator, 7100), 0)
        self.assertEqual(coordinator.external_status, "active")
        self.assertEqual(await self.poll(coordinator, 200), 1)
        self.assertEqual((self.switched_back(), coordinator.external_status),
                         (1, "no value, own sensor used"))
        self.assertIsNone(coordinator.external_temperature)
        self.assertEqual(await self.poll(coordinator, 7201), 0)
        self.report(18)
        self.assertEqual(await self.poll(coordinator), 1)
        self.assertEqual((self.sent(), coordinator.external_status), ([17, 18], "active"))

    async def test_two_hours_count_from_the_last_measurement(self):
        self.report(17)
        coordinator = await self.start("sensor.room")
        await self.poll(coordinator)
        for age, seconds in ((0, 7100), (7000, 100)):  # it can be old when it is read
            self.clock.offset += 7100
            self.report(17, age=age)
            await self.poll(coordinator)
            self.report("unavailable")
            await self.poll(coordinator, seconds)
            self.assertEqual((self.switched_back(), coordinator.external_status), (0, "active"))
        await self.poll(coordinator, 200)
        self.assertEqual(self.switched_back(), 1)

    async def test_measurement_can_be_old_at_the_start(self):
        self.report(17, age=7000)
        coordinator = await self.start("sensor.room")
        await self.poll(coordinator)
        self.assertEqual((self.sent(), self.switched_back()), ([17], 0))
        await self.poll(coordinator, 300)
        self.assertEqual(self.switched_back(), 1)

    async def test_reload_does_not_prolong_the_two_hours(self):
        for silent in (17, "unavailable"):  # the first one is still there, but frozen
            with self.subTest(silent):
                self.trv = FakeTrv()
                self.report(17)
                await self.poll(await self.start("sensor.room"))
                self.report(17)
                reported = self.states["sensor.room"]
                await self.poll(await self.start("sensor.room"), 1810)  # sends it again
                self.report(silent)
                if silent == 17:
                    self.states["sensor.room"] = reported
                for _ in range(3):
                    coordinator = await self.start("sensor.room")
                    await self.poll(coordinator, 1790)
                self.assertEqual(self.switched_back(), 0)
                await self.poll(coordinator, 100)
                self.assertEqual(self.switched_back(), 1)

    async def test_pause_grows_with_every_failure(self):
        """Connecting costs battery, even if the TRV can never be switched back."""
        coordinator = await self.start(None)
        self.trv.props = lambda name: 0
        with self.assertLogs(bridge.coordinator._LOGGER, "WARNING") as logs:
            self.assertEqual(await self.poll(coordinator), 1)
            for minutes in (15, 30, 60, 60):
                self.assertEqual(await self.poll(coordinator, minutes * 60 - 5), 0)
                self.assertEqual(await self.poll(coordinator, 10), 1)
        self.assertEqual(len(logs.output), 1)
        del self.trv.props
        self.assertEqual(await self.poll(coordinator, 3601), 1)
        self.assertEqual(self.switched_back(), 1)

    async def test_trv_that_was_removed_and_added_again_is_switched_back(self):
        self.report(17)
        await self.poll(await self.start("sensor.room"))
        coordinator = await self.start("")
        thermostat = BluTrv(coordinator, MagicMock())
        self.assertEqual(thermostat.extra_state_attributes["external_status"], "switching back")
        self.assertEqual(await self.poll(coordinator), 1)
        self.assertEqual(self.switched_back(), 1)
        self.assertEqual(thermostat.extra_state_attributes, {
            "external_sensor": None, "external_temperature": None, "external_status": None})
        self.assertEqual(await self.poll(coordinator, 7201), 0)

    async def test_interrupted_transfer_does_not_leave_an_old_temperature(self):
        """The TRV can have it. That must not be forgotten when it is added again."""
        self.report(17)
        for method, sensor_id in (("Write", "sensor.room"), ("Discover", "")):
            coordinator = await self.start(sensor_id)
            self.trv.fail = {(method, name): ShellyRpcError("lost", 520)
                             for name in ("external", None)}
            with (self.subTest(method),
                  self.assertLogs(bridge.coordinator._LOGGER, "WARNING")):
                self.assertEqual(await self.poll(coordinator), 1)
                self.assertIsNone(coordinator.external_temperature)
                self.assertEqual(coordinator.external_status,
                                 "waiting" if sensor_id else "switching back")
            self.trv.fail.clear()
        coordinator = await self.start("")  # again, in the middle of that
        self.assertEqual(await self.poll(coordinator), 1)
        self.assertEqual((self.switched_back(), coordinator.external_status), (1, None))

    async def test_interrupted_transfer_is_repeated_with_the_same_value(self):
        self.report(17)
        coordinator = await self.start("sensor.room")
        self.trv.fail["Write", "external"] = ShellyRpcError("lost", 520)
        with self.assertLogs(bridge.coordinator._LOGGER, "WARNING"):
            await self.poll(coordinator)
        self.trv.fail.clear()
        self.assertEqual(await self.poll(coordinator, 901), 1)
        self.assertEqual((self.sent(), coordinator.external_status), ([17, 17], "active"))

    async def test_frozen_sensor_counts_as_silent(self):
        self.report(17)
        coordinator = await self.start("sensor.room")
        for _ in range(3):
            await self.poll(coordinator, 2390)
        self.assertEqual((self.sent(), self.switched_back()), ([17, 17, 17], 0))
        await self.poll(coordinator, 100)
        self.assertEqual((len(self.sent()), self.switched_back()), (3, 1))

    async def test_value_from_before_a_restart_is_taken_back(self):
        """The TRV can still have one although nothing was sent in this run."""
        coordinator = await self.start("sensor.room")
        self.assertEqual(await self.poll(coordinator, 7100), 0)
        self.assertEqual(await self.poll(coordinator, 200), 1)
        self.assertEqual(self.switched_back(), 1)

    async def test_sensor_of_the_gateway_is_used(self):
        room = sensor(OTHER, 300, 0x45, 0, 20.5)
        room["status"]["last_updated_ts"] = time.time()
        self.trv.components += [device(OTHER, 300), room]
        coordinator = await self.start(f"{OTHER}/69/0")
        await self.poll(coordinator)
        self.assertEqual(self.sent(), [20.5])
        await self.poll(coordinator, 7100)
        self.assertEqual((self.sent(), self.switched_back()), ([20.5, 20.5], 0))
        await self.poll(coordinator, 200)
        self.assertEqual((len(self.sent()), self.switched_back()), (2, 1))

    async def test_gateway_that_does_not_answer_is_no_reason_to_fail(self):
        coordinator = await self.start(f"{OTHER}/69/0")
        self.trv.temperature_sensors = AsyncMock(side_effect=ShellyRpcError("refused"))
        self.assertEqual(await self.poll(coordinator), 0)
        self.assertEqual(coordinator.data.target, 21.5)

    async def test_own_sensor_is_restored_once(self):
        self.report(20)
        await self.poll(await self.start("sensor.room"))
        coordinator = await self.start(None)
        thermostat = BluTrv(coordinator, MagicMock())
        self.assertEqual(coordinator.external_status, "switching back")
        self.trv.fail["Discover", None] = ShellyRpcError("lost", 520)
        with self.assertLogs(bridge.coordinator._LOGGER, "WARNING"):
            self.assertEqual(await self.poll(coordinator), 1)
        self.trv.fail.clear()
        self.assertEqual(self.trv.external, {ADDR: (20, client_module.UNCONFIRMED)})
        self.assertEqual(await self.poll(coordinator, 890), 0)
        self.assertEqual(coordinator.external_status, "switching back")
        self.assertEqual(await self.poll(coordinator, 20), 1)
        self.assertEqual(thermostat.extra_state_attributes, {
            "external_sensor": None, "external_temperature": None, "external_status": None})
        for coordinator in (coordinator, await self.start(None)):
            self.assertEqual(await self.poll(coordinator, 7201), 0)
        self.assertEqual((self.sent(), self.switched_back()), ([20], 1))

    async def test_nothing_happens_if_no_sensor_was_ever_chosen(self):
        coordinator = await self.start("")
        self.assertEqual(await self.poll(coordinator, 7201), 0)
        self.assertIsNone(BluTrv(coordinator, MagicMock()).extra_state_attributes)

    async def test_new_choice_replaces_the_old_one_at_once(self):
        coordinator = await self.start("sensor.room")
        self.report(17)
        self.report(22, entity="sensor.other")
        self.trv.fail["Connect", None] = ShellyRpcError("not found", -104)
        for _ in range(2):
            with self.assertLogs(bridge.coordinator._LOGGER, "WARNING"):  # not a repetition
                self.assertEqual(await self.poll(coordinator), 1)
            coordinator.async_update_listeners.reset_mock()
            coordinator.choose_external_sensor("sensor.other")
            coordinator.async_update_listeners.assert_called_once_with()
        self.trv.fail.clear()
        self.assertEqual(await self.poll(coordinator), 1)
        self.assertEqual(self.sent(), [22])

    async def test_choice_during_a_measurement_is_not_mixed_up(self):
        room = f"{OTHER}/69/0"
        for new in ("sensor.room", None):
            self.trv = FakeTrv()
            coordinator = await self.start(room)

            async def measure():
                coordinator.choose_external_sensor(new)
                return {room: client_module.GatewaySensor("Room", 17.0, time.time())}

            self.trv.temperature_sensors = measure
            self.assertEqual(await self.poll(coordinator), 0)
            self.assertEqual(coordinator.external_sensor, new)

    async def test_late_transfer_of_an_old_choice_is_taken_back(self):
        old, new = await self.start("sensor.room"), await self.start(None)
        await self.poll(new)
        self.report(17)
        await self.poll(old)  # was still running when the entry was reloaded
        self.assertEqual(self.sent(), [17])
        await self.poll(new)
        self.assertEqual((self.switched_back(), new.external_status), (2, None))


class ExternalSelectTest(TrvCase):
    def select(self, chosen=""):
        """The TRV is in the bathroom. The gateway also has a sensor called Hall."""
        hall = sensor("ab:cd:ef:ab:cd:ef", 301, 0x45, 0, 18)
        hall["config"]["name"] = "Hall"
        self.trv.components += [device("ab:cd:ef:ab:cd:ef", 300), hall]
        self.trv.sensors = self.trv._temperature_sensors(self.trv.components)
        self.registry = {}
        for entity, name, area, category, device_class in (
            ("sensor.shelf", "Shelf", "bath", None, "temperature"),
            ("sensor.door", "bath door", "bath", None, "temperature"),
            ("sensor.chip", "Chip", "bath", "diagnostic", "temperature"),
            ("sensor.air", "Air", "bath", None, "humidity"),
            ("sensor.attic", "Attic", "attic", None, "temperature"),
            ("sensor.nowhere", "No area", None, None, "temperature"),
            ("sensor.yaml", "Not registered", None, None, "temperature"),
        ):
            state = MagicMock(entity_id=entity, attributes={"device_class": device_class})
            state.name = name
            self.states[entity] = state
            if entity != "sensor.yaml":
                self.registry[entity] = MagicMock(area=area, entity_category=category)
        coordinator = self.coordinator(chosen)
        subentry = MagicMock(unique_id=ADDR, data={"trv_addr": ADDR})
        entry = MagicMock(entry_id="entry", subentries={"sub": subentry})
        entity = select.TrvExternalSensor(coordinator, entry, subentry)
        entity.hass, entity.registry_entry = coordinator.hass, MagicMock(area="bath")
        entity.hass.states.async_all = lambda domain: [
            state for key, state in self.states.items() if key.startswith(domain + ".")]
        patcher = patch.object(
            select.er, "async_get", return_value=MagicMock(async_get=self.registry.get))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.update = entity.hass.config_entries.async_update_subentry
        return entity

    async def test_sensors_of_the_gateway_and_of_the_area_are_offered(self):
        entity = self.select()
        self.assertEqual(entity.options, ["TRV's own sensor", "bath door", "Hall", "Shelf"])
        self.assertEqual(entity.current_option, "TRV's own sensor")
        for entity.registry_entry in (None, MagicMock(area=None)):
            self.assertEqual(entity.options, ["TRV's own sensor", "Hall"])

    async def test_current_choice_is_always_in_the_list(self):
        for chosen, name in (("sensor.shelf", "Shelf"), ("sensor.attic", "Attic"),
                             ("ab:cd:ef:ab:cd:ef/69/0", "Hall"), ("sensor.gone", "sensor.gone"),
                             (None, "TRV's own sensor")):
            entity = self.select(chosen)
            self.assertEqual(entity.current_option, name)
            self.assertIn(name, entity.options)
        entity = self.select("sensor.attic")
        del self.states["sensor.attic"]  # Home Assistant is starting
        self.registry["sensor.attic"].legacy_name = "Attic"
        self.assertEqual(entity.current_option, "Attic")

    async def test_every_trv_stores_its_own_choice(self):
        subentries = {key: MagicMock(unique_id=key, data={}) for key in ("one", "two")}
        entry, added = MagicMock(entry_id="entry", subentries=subentries), {}
        entry.runtime_data.trvs = {key: MagicMock(mac=key) for key in subentries}
        await select.async_setup_entry(MagicMock(), entry, lambda new, config_subentry_id: (
            added.update({config_subentry_id: entity for entity in new})))
        for key, entity in added.items():
            self.assertIs(entity._subentry, subentries[key])
            self.assertIs(entity.coordinator, entry.runtime_data.trvs[key])
        self.assertEqual(set(added), {"one", "two"})

    async def test_choice_is_stored(self):
        for chosen, option, stored in (
            ("", "Shelf", "sensor.shelf"), ("sensor.shelf", "Hall", "ab:cd:ef:ab:cd:ef/69/0"),
            ("sensor.shelf", "TRV's own sensor", None),
        ):
            entity = self.select(chosen)
            await entity.async_select_option(option)
            self.update.assert_called_once_with(entity._entry, entity._subentry, data={
                "trv_addr": ADDR, "external_sensor": stored})
        for chosen, option in (("sensor.shelf", "Shelf"), ("", "TRV's own sensor")):
            entity = self.select(chosen)
            await entity.async_select_option(option)
            self.update.assert_not_called()
        self.assertEqual(self.trv.called("BLE.Client."), [])

    async def test_sensors_with_the_same_name_can_be_told_apart(self):
        entity = self.select()
        self.states["sensor.shelf"].name = "Hall"
        self.states["sensor.door"].name = "TRV's own sensor"
        self.assertEqual(entity.options, [
            "TRV's own sensor", "Hall (ab:cd:ef:ab:cd:ef/69/0)", "Hall (sensor.shelf)",
            "TRV's own sensor (sensor.door)"])
        self.assertEqual(entity.current_option, "TRV's own sensor")
        await entity.async_select_option("Hall (sensor.shelf)")
        self.assertEqual(self.update.call_args.kwargs["data"]["external_sensor"], "sensor.shelf")

    async def test_sensors_come_from_the_read_that_is_needed_anyway(self):
        gateway = FakeGateway([device(ADDR), sensor(ADDR, 201, 0x45, 0, 21.5)])
        self.assertEqual(gateway.sensors, {})
        await gateway.read_trv(ADDR)
        self.assertEqual(list(gateway.sensors), [f"{ADDR}/69/0"])
        self.assertEqual(len(gateway.called("Shelly.GetComponents")), 1)


class ExternalDialogTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.flow = config_flow.TrvFlow()
        self.flow.hass = MagicMock()
        self.subentry = MagicMock(data={"trv_addr": ADDR})
        self.flow._get_reconfigure_subentry = lambda: self.subentry
        self.flow._get_entry = lambda: MagicMock(
            data={"host": "192.0.2.1"}, subentries={"sub": MagicMock(unique_id=ADDR)})
        self.room = f"{OTHER}/69/0"
        self.client = MagicMock(temperature_sensors=AsyncMock(return_value={
            f"{ADDR}/69/1": client_module.GatewaySensor("TRV", 19.8, 0),
            self.room: client_module.GatewaySensor("Living room", 21.3, 0),
            "x/69/0": client_module.GatewaySensor("Hall", None, 0)}))
        patcher = patch.object(config_flow, "shared_client", return_value=self.client)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def fields(self, user_input=None):
        form = await self.flow.async_step_external(user_input)
        self.assertEqual((form["type"], form["step_id"]), ("form", "external"))
        self.errors = form["errors"]
        return {str(field): (field.options["description"]["suggested_value"], selector)
                for field, selector in form["data_schema"].items()}

    async def test_menu_offers_pairing_and_the_sensor(self):
        menu = await self.flow.async_step_reconfigure()
        self.assertEqual(menu, {"type": "menu", "step_id": "reconfigure",
                                "menu_options": ["pair", "external"]})

    async def test_sensors_of_the_gateway_and_of_home_assistant_are_offered(self):
        fields = await self.fields()
        self.assertEqual((self.errors, list(fields)), ({}, ["gateway_sensor", "entity"]))
        self.assertEqual(fields["gateway_sensor"][1]["options"], [
            {"value": self.room, "label": "Living room (21.3 °C)"},
            {"value": "x/69/0", "label": "Hall"}])
        self.assertIs(fields["gateway_sensor"][1]["custom_value"], False)
        self.assertEqual(fields["entity"][1], {
            "filter": {"domain": "sensor", "device_class": "temperature"}})
        for sensors in ({"return_value": {}}, {"side_effect": ShellyRpcError("refused")}):
            self.client.temperature_sensors = AsyncMock(**sensors)
            self.assertEqual(list(await self.fields()), ["entity"])

    async def test_current_choice_is_shown(self):
        for chosen, gateway, entity in ((None, None, None), ("sensor.x", None, "sensor.x"),
                                        (self.room, self.room, None)):
            self.subentry.data["external_sensor"] = chosen
            fields = await self.fields()
            self.assertEqual((fields["gateway_sensor"][0], fields["entity"][0]), (gateway, entity))
            self.assertEqual(len(fields["gateway_sensor"][1]["options"]), 2)
        # Also if it is not on the gateway any more. Otherwise submitting would remove it.
        self.subentry.data["external_sensor"] = "gone/69/0"
        fields = await self.fields()
        self.assertIn({"value": "gone/69/0", "label": "gone/69/0"},
                      fields["gateway_sensor"][1]["options"])

    async def test_choice_is_stored_without_contacting_the_trv(self):
        for user_input, stored, reason in (
            ({"gateway_sensor": self.room}, self.room, "external_saved"),
            ({"entity": "sensor.x"}, "sensor.x", "external_saved"),
            ({}, None, "own_sensor_saved"),
        ):
            result = await self.flow.async_step_external(user_input)
            self.assertEqual(result, {"type": "abort", "reason": reason})
            self.assertEqual(self.subentry.data, {"trv_addr": ADDR, "external_sensor": stored})
        self.assertEqual(self.client.mock_calls, [])

    async def test_two_sensors_are_refused(self):
        fields = await self.fields({"gateway_sensor": self.room, "entity": "sensor.x"})
        self.assertEqual(self.errors, {"base": "only_one_sensor"})
        self.assertEqual([shown for shown, _ in fields.values()], [self.room, "sensor.x"])
        self.assertNotIn("external_sensor", self.subentry.data)


class ActionTest(unittest.IsolatedAsyncioTestCase):
    async def test_actions_fields_and_texts_match(self):
        register = bridge.service.async_register_platform_entity_service
        register.reset_mock()
        hass = MagicMock()
        self.assertTrue(await bridge.async_setup(hass, {}))
        base = pathlib.Path(bridge.__file__).parent
        texts = json.loads((base / "strings.json").read_text())
        actions = (base / "services.yaml").read_text()
        registered = {}
        for call in register.call_args_list:
            self.assertEqual(call.args[:2], (hass, "shelly_blu_trv_bridge"))
            self.assertEqual(call.kwargs["entity_domain"], "climate")
            self.assertTrue(callable(getattr(BluTrv, call.kwargs["func"])))
            registered[call.args[2]] = call.kwargs["schema"]
        self.assertEqual(set(registered), set(texts["services"]))
        self.assertEqual(set(registered), set(re.findall(r"^(\w+):", actions, re.M)))
        for name, schema in registered.items():
            fields = texts["services"][name]["fields"]
            block = re.search(rf"^{name}:\n((?:  .*\n|\n)*)", actions, re.M)[1]
            described = re.findall(r"^    (\w+):$", block.split("  fields:\n")[1], re.M)
            self.assertEqual({str(field) for field in schema}, set(fields))
            self.assertEqual(set(described), set(fields))
            self.assertTrue(all(field["name"] and field["description"] for field in fields.values()))
        self.assertEqual(set(texts["selector"]["weekday"]["options"]), set(settings.WEEK))
        self.assertEqual(re.findall(r"^            - (\w+)$", actions, re.M), list(settings.WEEK))
        self.assertEqual(bridge.RULE_ID[1], {"min": 0, "max": 9})
        schema = registered["set_schedule_rule"]
        self.assertEqual(schema["temperature"][1], {"min": 4, "max": 30})
        self.assertEqual(schema["days"][1], {"min": 1})


if __name__ == "__main__":
    unittest.main()
