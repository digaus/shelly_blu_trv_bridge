"""Local-only Shelly HTTP RPC client; no cloud access."""
from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
import json
import logging
import math
import struct
import time
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    BTHOME_BATTERY, BTHOME_CURRENT, BTHOME_TARGET, BTHOME_TEMPERATURES, DOMAIN,
    EXTERNAL_UUID, SERVICE_UUID, TARGET_UUID,
)
from .settings import (
    CALIBRATION_UUID, MAX_BOOST_SECONDS, MAX_RULES, READABLE, SCHEDULES, ScheduleRule,
    TrvSettings, decode, encode, rule_body,
)

_LOGGER = logging.getLogger(__name__)

DEVICE_NOT_FOUND = -104
ALREADY_EXISTS = -106
ATT_ERRORS = range(257, 512)  # of the TRV for one characteristic. 520: connection lost
# All TRVs are polled at about the same time. One read of the gateway serves them all:
# it drops connections when asked too much at once.
SHARE_READ_SECONDS = 5
# A TRV sends about every 9 seconds, and the gateway misses about half of that with its
# default radio window. A wider window makes the gateway itself hard to reach.
SCAN_SECONDS = 40
SCAN_GRACE_SECONDS = 10
TRV_NAME_PREFIX = "SBTR-"
# Reading the settings connects to the TRV and costs its battery.
SETTINGS_MAX_AGE_SECONDS = 24 * 60 * 60
CALIBRATION_SECONDS = 15  # up to 10, and the TRV answers nothing meanwhile
DEFAULT_BOOST_SECONDS = 30 * 60
# The TRV's RPC channel, see https://github.com/mongoose-os-libs/rpc-gatts.
RPC_DATA_UUID = "5f6d4f53-5f52-5043-5f64-6174615f5f5f"
RPC_CONTROL_UUIDS = ("5f6d4f53-5f52-5043-5f72-785f63746c5f",
                     "5f6d4f53-5f52-5043-5f74-785f63746c5f")
RPC_ANSWER_TRIES, RPC_ANSWER_PAUSE_SECONDS, RPC_ANSWER_MAX_BYTES = 10, 0.5, 1024
PROP_READ, PROP_WRITE = 0x02, 0x0C
MIN_MTU, ATT_HEADER = 23, 3
UNCONFIRMED = -math.inf


class ShellyRpcError(HomeAssistantError):
    """Device request failed. Home Assistant shows the message to the user."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TrvState:
    target: float | None
    current: float | None
    battery: int | None
    last_seen: float
    errors: tuple[str, ...] = ()
    paired: bool | None = None


@dataclass(frozen=True)
class GatewaySensor:
    name: str
    value: float | None
    last_seen: float


def mac_address(addr: str) -> str:
    """Drop the address type suffix, which only the GATT methods understand."""
    return addr.split(",")[0].lower()


class ShellyClient:
    def __init__(self, session: ClientSession, host: str):
        self._session = session
        self.host = host
        # The gateway allows two GATT client connections. Use one at a time: pairing
        # fails if the TRV is connected, and disconnecting ends every HTTP caller's
        # connection to it.
        self._connection_lock = asyncio.Lock()
        # The gateway adds one device at a time and rejects further requests.
        self._setup_lock = asyncio.Lock()
        self._waiting_writes: Counter[str] = Counter()  # by address
        self._pairing: set[str] = set()  # addresses
        # By address. Kept here, because reloading the entry must not read them again.
        self.settings: dict[str, TrvSettings] = {}
        # What each TRV regulates by, and since when: an external temperature, or None for
        # its own sensor. Missing: not known. UNCONFIRMED: it was not possible to change it.
        self.external: dict[str, tuple[float | None, float]] = {}
        self.measured_at: dict[str, float] = {}  # by the external sensor of each TRV
        self.not_before: dict[str, dict[str, float]] = {}  # pauses of failed transfers
        self._call_id = 0
        self._read: asyncio.Task | None = None
        self._read_started = 0.0

    @property
    def busy(self) -> bool:
        """Whether a TRV is being contacted."""
        return self._connection_lock.locked()

    async def rpc(self, method: str, params: dict | None = None):
        payload = {"id": 1, "method": method}
        if params is not None:
            payload["params"] = params
        # These wait for the TRV: connecting takes up to 59 s, and adding a device
        # the gateway cannot hear about 30 s. Everything else answers at once.
        slow = method.startswith("BLE.Client.") or method == "BTHome.AddDevice"
        timeout = 70 if slow else 10
        try:
            async with self._session.post(
                f"http://{self.host}/rpc", json=payload,
                timeout=ClientTimeout(total=timeout),
            ) as response:
                response.raise_for_status()
                data = await response.json(content_type=None)
        except (ClientError, asyncio.TimeoutError, ValueError) as err:
            # A plain TimeoutError has no text of its own.
            raise ShellyRpcError(f"{method}: {str(err) or type(err).__name__}") from err
        return self._result(method, data)

    @staticmethod
    def _result(method: str, data):
        """Return the result in a response of the gateway, or raise its error."""
        if not isinstance(data, dict):
            raise ShellyRpcError(f"{method}: invalid RPC envelope")
        if "error" in data:
            error = data["error"]
            code = error.get("code") if isinstance(error, dict) else None
            raise ShellyRpcError(f"{method}: {json.dumps(error)}", code)
        if "result" not in data:
            raise ShellyRpcError(f"{method}: missing result")
        return data["result"]

    async def gateway_info(self):
        methods = await self.rpc("Shelly.ListMethods")
        info = await self.rpc("Shelly.GetDeviceInfo")
        return methods, info

    async def connections(self):
        return await self.rpc("BLE.Client.ListConnections")

    async def _secure_connect(self, addr: str, retry: bool = True) -> dict:
        params = {"addr": addr, "secure": True, "idle_timeout_ms": 10000}
        try:
            result = await self.rpc("BLE.Client.Connect", params)
        except ShellyRpcError as err:
            # Battery-powered devices may miss the window. Shelly advises a retry.
            if err.code != DEVICE_NOT_FOUND or not retry:
                raise
            result = await self.rpc("BLE.Client.Connect", params)
        if not isinstance(result, dict) or "secure" not in result.get("flags", []):
            raise ShellyRpcError("BLE connection was not confirmed secure")
        return result

    async def _components(self) -> list[dict]:
        """Read all BTHome devices and sensors of the gateway."""
        components = []
        while True:
            page = await self.rpc("Shelly.GetComponents", {
                "dynamic_only": True, "include": ["config", "status"],
                "offset": len(components),
            })
            components += page["components"]
            if not page["components"] or len(components) >= page["total"]:
                return components

    def _shared_components(self):
        """Like _components, but join a read that is running or has just finished."""
        now = time.monotonic()
        if self._read is None or (
                self._read.done() and now - self._read_started > SHARE_READ_SECONDS):
            self._read, self._read_started = asyncio.create_task(self._components()), now
        # One caller being cancelled must not cancel the read for the others.
        return asyncio.shield(self._read)

    @staticmethod
    def _bthome(components: list[dict], addr: str):
        """Return the gateway's status of a BTHome device and of its sensors."""
        device, sensors = None, {}
        for component in components:
            config = component.get("config", {})
            if config.get("addr", "").lower() != mac_address(addr):
                continue
            if component["key"].startswith("bthomedevice:"):
                device = component["status"]
            elif component["key"].startswith("bthomesensor:"):
                sensors[config["obj_id"], config["idx"]] = component["status"]
        return device, sensors

    async def find_trvs(self, found: dict[str, tuple[str, int]],
                        on_new: Callable[[], None]) -> None:
        """Scan for TRVs in range of the gateway. Fills found with name and signal by
        address while it runs, and calls on_new for every new address.

        The gateway sends what it hears only over a WebSocket, and only to a caller
        that names itself (src). Closing the WebSocket ends the scan.
        """
        method, scan_id = "BLE.Client.Scan", None
        try:
            async with (asyncio.timeout(SCAN_SECONDS + SCAN_GRACE_SECONDS),
                        self._session.ws_connect(f"http://{self.host}/rpc") as socket):
                await socket.send_json({"id": 1, "src": DOMAIN, "method": method, "params": {
                    "duration_ms": SCAN_SECONDS * 1000,
                    "active": True,  # only an active scan delivers names
                    "filters": [{"name": f"{TRV_NAME_PREFIX}*"}],
                }})
                async for message in socket:
                    data = message.json()
                    if data.get("id") == 1:
                        scan_id = self._result(method, data)["scan_id"]
                    for event in data.get("params", {}).get("events", []):
                        if event.get("scan_id") != scan_id:
                            continue  # of another caller
                        if event["event"] == "client_scan_ended":
                            if "error" in event:
                                self._result(method, event)
                            return
                        if event["event"] == "client_scan_result":
                            trv = event["result"]
                            name = trv.get("local_name") or ""
                            # The gateway also reports devices without a name in spite of
                            # the filter. They can be anything, and even accept pairing.
                            if not name.startswith(TRV_NAME_PREFIX):
                                continue
                            addr = trv["addr"].lower()
                            is_new = addr not in found
                            _, best = found.get(addr, ("", trv["rssi"]))
                            found[addr] = (name, max(best, trv["rssi"]))
                            if is_new:
                                on_new()
                raise ClientError("connection closed")
        # A lost connection arrives as a message without JSON (TypeError). The others
        # are messages of an unexpected form: they must not leave the dialog waiting.
        except (ClientError, asyncio.TimeoutError, ValueError,
                TypeError, KeyError, AttributeError) as err:
            raise ShellyRpcError(f"{method}: {str(err) or type(err).__name__}") from err

    async def _add(self, method: str, addr: str, **config) -> None:
        try:
            await self.rpc(method, {"config": {"addr": mac_address(addr), **config}})
        except ShellyRpcError as err:
            # The gateway can add a sensor by itself after its components were read.
            if err.code != ALREADY_EXISTS:
                raise

    async def setup_trv(self, addr: str) -> None:
        """Make the gateway keep the TRV's broadcast values. Adds only what is missing."""
        async with self._setup_lock:
            device, sensors = self._bthome(await self._components(), addr)
            if device is None:
                await self._add("BTHome.AddDevice", addr)
                _, sensors = self._bthome(await self._components(), addr)
            for obj_id, idx in (BTHOME_TARGET, BTHOME_CURRENT, BTHOME_BATTERY):
                if (obj_id, idx) not in sensors:
                    await self._add("BTHome.AddSensor", addr, obj_id=obj_id, idx=idx)
            self._read = None  # an earlier read does not contain the TRV yet

    async def read_trv(self, addr: str) -> TrvState:
        """Read the last broadcast values from the gateway, without contacting the TRV."""
        device, sensors = self._bthome(await self._shared_components(), addr)
        if device is None:
            raise ShellyRpcError(f"TRV {mac_address(addr)} is not set up on the gateway. "
                                 "Remove it in Home Assistant and add it again")

        def value(key):
            return sensors.get(key, {}).get("value")

        return TrvState(
            target=value(BTHOME_TARGET),
            current=value(BTHOME_CURRENT),
            battery=value(BTHOME_BATTERY),
            last_seen=device.get("last_updated_ts") or 0,
            errors=tuple(device.get("errors") or ()),
            paired=device.get("paired"),
        )

    async def temperature_sensors(self) -> dict[str, GatewaySensor]:
        """Return the temperature sensors of all BTHome devices that the gateway knows."""
        names, sensors = {}, {}
        for component in await self._shared_components():
            config, status = component.get("config", {}), component.get("status", {})
            addr = config.get("addr", "").lower()
            if component["key"].startswith("bthomedevice:"):
                names[addr] = config.get("name")
            elif (component["key"].startswith("bthomesensor:")
                    and config.get("obj_id") in BTHOME_TEMPERATURES):
                sensors[addr, config["obj_id"], config["idx"]] = config.get("name"), status
        devices = Counter(addr for addr, _, _ in sensors)
        return {
            f"{addr}/{obj_id}/{idx}": GatewaySensor(
                name or (names.get(addr) or addr) + (f" #{idx + 1}" if devices[addr] > 1 else ""),
                status.get("value"), status.get("last_updated_ts") or 0)
            for (addr, obj_id, idx), (name, status) in sensors.items()}

    async def pair(self, addr: str) -> None:
        """Pair the gateway with the TRV, which must be in pairing mode."""
        if addr in self._pairing:  # by the dialog or the button
            raise ShellyRpcError("Pairing is already running. It can take up to a minute")
        self._pairing.add(addr)
        try:
            async with self._connection_lock:
                try:
                    await self.rpc("BLE.Client.Bond", {"addr": addr, "idle_timeout_ms": 10000})
                finally:  # also when the dialog is closed: the gateway would keep trying
                    await self._release(addr)
        finally:
            self._pairing.discard(addr)
        self._read = None  # an earlier read says that the TRV is not paired
        # It can have been reset before, so what it has is not certain any more.
        mac = mac_address(addr)
        self.settings.pop(mac, None)
        external, _ = self.external.pop(mac, (None, 0.0))
        if external is not None:
            self.external[mac] = external, UNCONFIRMED
        self.not_before.get(mac, {}).clear()

    async def _release(self, addr: str) -> None:
        """Close the connection now instead of after the idle time."""
        with suppress(ShellyRpcError):  # it closes by itself when idle
            await self.rpc("BLE.Client.Disconnect", {"addr": addr})

    async def write_target(self, addr: str, temperature: float) -> float | None:
        """Set and verify the target. None: skipped, because a newer one was waiting."""
        # Never write an arbitrary value to a valve.
        if not 4.0 <= temperature <= 30.0:
            raise ShellyRpcError("Target must be within 4.0..30.0 °C")
        target = round(temperature * 10)
        self._waiting_writes[addr] += 1
        try:
            await self._connection_lock.acquire()
        finally:
            self._waiting_writes[addr] -= 1
        try:
            # The lock serves callers in order, so any that still wait are newer.
            if self._waiting_writes[addr]:
                return None
            return await self._write(addr, target)
        finally:
            self._connection_lock.release()

    async def _write(self, addr: str, target: int) -> float:
        hex_data = target.to_bytes(2, "little", signed=True).hex()
        try:
            await self._secure_connect(addr)
            await self.rpc("BLE.Client.Write", {
                "addr": addr, "svc": SERVICE_UUID, "chr": TARGET_UUID,
                "data": hex_data,
            })
            result = await self.rpc("BLE.Client.Read", {
                "addr": addr, "svc": SERVICE_UUID, "chr": TARGET_UUID,
            })
            if not isinstance(result, dict) or not isinstance(result.get("data"), str):
                raise ShellyRpcError("Write succeeded but verification read failed")
            raw = bytes.fromhex(result["data"])
            if len(raw) != 2:
                raise ShellyRpcError("Unexpected verification length")
            actual = int.from_bytes(raw, "little", signed=True) / 10
            if actual != target / 10:
                raise ShellyRpcError(f"Target mismatch: wanted {target / 10}, read {actual}")
            return actual
        finally:
            await self._release(addr)

    @asynccontextmanager
    async def _connection(self, addr: str, retry: bool = True):
        """Wait for the turn, connect, and disconnect in any case."""
        async with self._connection_lock:
            try:
                yield await self._secure_connect(addr, retry)
            finally:
                await self._release(addr)

    async def _characteristics(self, addr: str) -> dict[str, dict]:
        """Return the characteristics that the connected TRV has, by UUID."""
        method = "BLE.Client.Discover"
        result = await self.rpc(method, {"addr": addr})
        try:
            return {item["chr"].lower(): item for item in result["results"]
                    if "dsc" not in item}
        except (KeyError, TypeError, AttributeError) as err:
            raise ShellyRpcError(f"{method}: unexpected response") from err

    @asynccontextmanager
    async def _settings(self, addr: str, retry: bool = True):
        """Connect and read all settings. Yields the handles for changing one of them."""
        async with self._connection(addr, retry):
            found = await self._characteristics(addr)
            handles = {name: found[uuid]["handle"] for name, uuid in
                       {**READABLE, "calibration": CALIBRATION_UUID}.items() if uuid in found}
            if not handles:
                raise ShellyRpcError("The TRV does not offer any of the known settings")
            values = {name: await self._read_value(addr, name, handles) for name in READABLE}
            if values["target"] is None:  # the bytes could be in another order
                values["flags"] = None
            now = time.monotonic()
            self.settings[mac_address(addr)] = TrvSettings(
                values, now, now + SETTINGS_MAX_AGE_SECONDS)
            yield handles

    async def _read_value(self, addr: str, name: str, handles: dict[str, int]) -> Any:
        """Return one value. None: the TRV lacks it, or it is not as documented."""
        if name not in handles:
            return None
        try:
            result = await self.rpc(
                "BLE.Client.Read", {"addr": addr, "handle": handles[name]})
            return decode(name, bytes.fromhex(result["data"]))
        except ShellyRpcError as err:
            if err.code not in ATT_ERRORS:
                raise
            problem = err
        except (ValueError, TypeError, KeyError) as err:
            problem = err
        _LOGGER.warning(
            "TRV %s: %s cannot be used: %s", mac_address(addr), name, problem)
        return None

    def _known(self, addr: str, name: str) -> Any:
        value = self.settings[mac_address(addr)].values[name]
        if value is None:
            raise ShellyRpcError(f"The TRV does not offer this ({name}), or its value cannot "
                                 "be used. The Home Assistant log then has the reason")
        return value

    async def _change(self, addr: str, handles: dict[str, int], name: str, data: bytes,
                      accepted: Callable[[Any], bool], assumed: Any = None) -> None:
        """Write a setting, read it back, and keep what the TRV really has now.

        If that fails, the next update reads all of them again. Until then the value before
        the change, or the assumed one, is shown if the connection was lost.
        """
        mac = mac_address(addr)
        known = self.settings[mac]
        self.settings[mac] = TrvSettings(
            {**known.values, name: assumed or known.values[name]}, time.monotonic(), 0.0)
        await self.rpc("BLE.Client.Write", {
            "addr": addr, "handle": handles[name], "data": data.hex()})
        actual = await self._read_value(addr, name, handles)
        is_accepted = actual is not None and accepted(actual)
        self.settings[mac] = TrvSettings(
            {**known.values, name: actual}, time.monotonic(),
            known.refresh_at if is_accepted else 0.0)
        if not is_accepted:
            raise ShellyRpcError(f"The TRV did not accept the change ({name})")

    async def _set(self, addr: str, handles: dict[str, int], name: str, value: int) -> None:
        if value != self._known(addr, name):
            await self._change(
                addr, handles, name, encode(name, value), lambda actual: actual == value)

    async def read_settings(self, addr: str, retry: bool = True) -> None:
        async with self._settings(addr, retry):
            pass

    async def set_value(self, addr: str, name: str, value: int) -> None:
        async with self._settings(addr) as handles:
            await self._set(addr, handles, name, value)

    async def set_flag(self, addr: str, bit: int, on: bool) -> None:
        """All flags share one number: change only this one in what the TRV has now."""
        async with self._settings(addr) as handles:
            flags = self._known(addr, "flags")
            await self._set(
                addr, handles, "flags", flags | 1 << bit if on else flags & ~(1 << bit))

    async def set_boost(self, addr: str, on: bool) -> None:
        """Open the valve completely for the time that is set in the TRV, or stop that."""
        async with self._settings(addr) as handles:
            active = self._known(addr, "boost") & 0xFF
            if not on and not active:
                return
            seconds = self.settings[mac_address(addr)].values["boost_time"]
            seconds = min(seconds or DEFAULT_BOOST_SECONDS, MAX_BOOST_SECONDS) if on else 0
            await self._change(
                addr, handles, "boost", struct.pack("<BH", 100 if on else 0, seconds),
                lambda boost: bool(boost & 0xFF) == on,
                # An open valve must not go unnoticed, and "none" must be able to end it.
                assumed=1 | seconds << 16 if on else None)

    async def calibrate(self, addr: str) -> None:
        async with self._settings(addr) as handles:
            if "calibration" not in handles:
                raise ShellyRpcError("The TRV does not offer a calibration")
            self._read_again(addr, CALIBRATION_SECONDS)
            await self.rpc("BLE.Client.Write", {
                "addr": addr, "handle": handles["calibration"], "data": "01"})

    def _read_again(self, addr: str, seconds: float) -> None:
        mac = mac_address(addr)
        self.settings[mac] = replace(self.settings[mac], refresh_at=time.monotonic() + seconds)

    async def set_rule(self, addr: str, enabled: bool, temperature: float, timespec: str,
                       rule_id: int | None = None) -> None:
        """Change a schedule rule, or add one. The TRV chooses the ID of a new one."""
        if not 4.0 <= temperature <= 30.0:
            raise ShellyRpcError("Target must be within 4.0..30.0 °C")
        wanted = ScheduleRule(-1, enabled, round(temperature, 1), timespec)

        def stored(rules):
            """The TRV keeps temperatures less exactly, so compare what is shown."""
            return any(rule_id in (None, rule.rule_id)
                       and {**rule.as_dict(), "rule_id": -1} == wanted.as_dict() for rule in rules)

        async with self._settings(addr) as handles:
            rules = self._known(addr, SCHEDULES)
            if rule_id is not None and rule_id not in {rule.rule_id for rule in rules}:
                raise ShellyRpcError(f"The TRV has no schedule rule {rule_id}")
            if stored(rules):  # an automation that adds a rule may run again
                return
            if rule_id is None and len(rules) >= MAX_RULES:
                raise ShellyRpcError(f"The TRV already has {MAX_RULES} schedule rules")
            command = b"\x01" if rule_id is None else bytes((2, rule_id))
            await self._change(addr, handles, SCHEDULES, command + rule_body(wanted), stored)

    async def remove_rule(self, addr: str, rule_id: int) -> None:
        async with self._settings(addr) as handles:
            rules = self.settings[mac_address(addr)].values[SCHEDULES]
            if SCHEDULES in handles and rules is None:
                # Possibly too long to be read. Removing rules is the way out of that, and
                # the TRV itself refuses an ID that it does not have.
                self._read_again(addr, 0)
                await self.rpc("BLE.Client.Write", {
                    "addr": addr, "handle": handles[SCHEDULES],
                    "data": bytes((3, rule_id)).hex()})
                return
            if rule_id not in {rule.rule_id for rule in self._known(addr, SCHEDULES)}:
                raise ShellyRpcError(f"The TRV has no schedule rule {rule_id}")
            await self._change(
                addr, handles, SCHEDULES, bytes((3, rule_id)),
                lambda rules: rule_id not in {rule.rule_id for rule in rules})

    async def set_external_temperature(self, addr: str, temperature: float) -> None:
        """Let the TRV regulate by this room temperature instead of its own sensor."""
        if not -10 <= temperature <= 50:
            raise ShellyRpcError("The external temperature must be within -10..50 °C")
        async with self._external_change(addr, temperature):
            await self.rpc("BLE.Client.Write", {
                "addr": addr, "svc": SERVICE_UUID, "chr": EXTERNAL_UUID,
                "data": round(temperature * 10).to_bytes(2, "little", signed=True).hex(),
            })

    async def clear_external_temperature(self, addr: str) -> None:
        """Let the TRV use its own sensor again. Documented only for its RPC channel."""
        async with self._external_change(addr, None) as connection:
            await self._call_trv(addr, connection.get("mtu") or MIN_MTU,
                                 "TRV.SetExternalTemperature", {"id": 0})

    @asynccontextmanager
    async def _external_change(self, addr: str, temperature: float | None):
        """These run in the background and are repeated, so connect without a retry."""
        async with self._connection(addr, retry=False) as connection:
            mac = mac_address(addr)
            # If this fails, the TRV may have the external temperature or not.
            before, _ = self.external.pop(mac, (None, 0.0))
            possible = before if temperature is None else temperature
            if possible is not None:
                self.external[mac] = possible, UNCONFIRMED
            yield connection
            self.external[mac] = temperature, time.monotonic()

    async def _call_trv(self, addr: str, mtu: int, method: str, params: dict) -> None:
        found = await self._characteristics(addr)
        controls = [found[uuid] for uuid in RPC_CONTROL_UUIDS if uuid in found]
        # Shelly's page for the TRV and the description of the channel name these two the
        # other way round, so go by what the TRV allows.
        lengths_out = [item for item in controls if item.get("props", 0) & PROP_WRITE]
        lengths_in = [item for item in controls if not item.get("props", 0) & PROP_WRITE
                      and item.get("props", 0) & PROP_READ]
        if RPC_DATA_UUID not in found or len(lengths_out) != 1 or len(lengths_in) != 1:
            raise ShellyRpcError("The TRV offers no RPC channel")
        data = found[RPC_DATA_UUID]["handle"]

        async def write(handle, raw):
            await self.rpc(
                "BLE.Client.Write", {"addr": addr, "handle": handle, "data": raw.hex()})

        async def read(handle):
            try:
                result = await self.rpc("BLE.Client.Read", {"addr": addr, "handle": handle})
                return bytes.fromhex(result["data"])
            except (ValueError, TypeError, KeyError) as err:
                raise ShellyRpcError(f"{method}: unexpected response") from err

        self._call_id += 1  # tells the answer from a late one to an earlier call
        frame = json.dumps({"id": self._call_id, "method": method, "params": params}).encode()
        await write(lengths_out[0]["handle"], len(frame).to_bytes(4, "big"))
        size = mtu - ATT_HEADER
        for start in range(0, len(frame), size):
            await write(data, frame[start:start + size])
        for _ in range(RPC_ANSWER_TRIES):
            length = int.from_bytes(await read(lengths_in[0]["handle"]), "big")
            if length:
                break
            await asyncio.sleep(RPC_ANSWER_PAUSE_SECONDS)
        else:
            raise ShellyRpcError(f"{method}: the TRV did not answer")
        if length > RPC_ANSWER_MAX_BYTES:
            raise ShellyRpcError(f"{method}: unexpected answer of {length} bytes")
        answer = b""
        while len(answer) < length:
            chunk = await read(data)
            if not chunk:
                raise ShellyRpcError(f"{method}: incomplete answer")
            answer += chunk
        try:
            answer = json.loads(answer)
        except ValueError as err:
            raise ShellyRpcError(f"{method}: unexpected response") from err
        if not isinstance(answer, dict) or answer.get("id") != self._call_id:
            raise ShellyRpcError(f"{method}: unexpected response")
        if answer.get("error"):
            self._result(method, answer)


def shared_client(hass, host: str) -> ShellyClient:
    """Return the only client for a gateway. Its locks also hold for dialogs and reloads."""
    clients = hass.data.setdefault(DOMAIN, {})
    if host not in clients:
        clients[host] = ShellyClient(async_get_clientsession(hass), host)
    return clients[host]
