"""Local-only Shelly HTTP RPC client; no cloud access."""
from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
import json
import time

from aiohttp import ClientError, ClientSession, ClientTimeout

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    BTHOME_BATTERY, BTHOME_CURRENT, BTHOME_TARGET, DOMAIN, SERVICE_UUID, TARGET_UUID,
)

DEVICE_NOT_FOUND = -104
ALREADY_EXISTS = -106
# All TRVs are polled at about the same time. One read of the gateway serves them all:
# it drops connections when asked too much at once.
SHARE_READ_SECONDS = 5
# A TRV sends about every 9 seconds, and the gateway misses about half of that with its
# default radio window. A wider window makes the gateway itself hard to reach.
SCAN_SECONDS = 40
SCAN_GRACE_SECONDS = 10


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
        self._read: asyncio.Task | None = None
        self._read_started = 0.0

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

    async def _secure_connect(self, addr: str):
        params = {"addr": addr, "secure": True, "idle_timeout_ms": 10000}
        try:
            result = await self.rpc("BLE.Client.Connect", params)
        except ShellyRpcError as err:
            # Battery-powered devices may miss the window. Shelly advises a retry.
            if err.code != DEVICE_NOT_FOUND:
                raise
            result = await self.rpc("BLE.Client.Connect", params)
        if not isinstance(result, dict) or "secure" not in result.get("flags", []):
            raise ShellyRpcError("BLE connection was not confirmed secure")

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
                    "filters": [{"name": "SBTR-*"}],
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
                            addr = trv["addr"].lower()
                            is_new = addr not in found
                            _, best = found.get(addr, ("", trv["rssi"]))
                            found[addr] = (trv.get("local_name") or "BLU TRV",
                                           max(best, trv["rssi"]))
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


def shared_client(hass, host: str) -> ShellyClient:
    """Return the only client for a gateway. Its locks also hold for dialogs and reloads."""
    clients = hass.data.setdefault(DOMAIN, {})
    if host not in clients:
        clients[host] = ShellyClient(async_get_clientsession(hass), host)
    return clients[host]
