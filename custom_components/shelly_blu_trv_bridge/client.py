"""Local-only Shelly HTTP RPC client; no cloud access."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from aiohttp import ClientError, ClientSession, ClientTimeout

from homeassistant.exceptions import HomeAssistantError

from .const import (
    BTHOME_BATTERY, BTHOME_CURRENT, BTHOME_TARGET, SERVICE_UUID, TARGET_UUID,
)

DEVICE_NOT_FOUND = -104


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


def mac_address(addr: str) -> str:
    """Drop the address type suffix, which only the GATT methods understand."""
    return addr.split(",")[0].lower()


class ShellyClient:
    def __init__(self, session: ClientSession, host: str):
        self._session = session
        self.host = host
        self._lock = asyncio.Lock()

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
        status = await self.rpc("BLE.GetStatus")
        return methods, info, status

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

    async def _bthome(self, addr: str):
        """Return the gateway's status of a BTHome device and of its sensors."""
        components = []
        while True:
            page = await self.rpc("Shelly.GetComponents", {
                "dynamic_only": True, "include": ["config", "status"],
                "offset": len(components),
            })
            components += page["components"]
            if not page["components"] or len(components) >= page["total"]:
                break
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

    async def setup_trv(self, addr: str) -> None:
        """Make the gateway keep the TRV's broadcast values. Adds only what is missing."""
        device, sensors = await self._bthome(addr)
        if device is None:
            await self.rpc("BTHome.AddDevice", {"config": {"addr": mac_address(addr)}})
            _, sensors = await self._bthome(addr)
        for obj_id, idx in (BTHOME_TARGET, BTHOME_CURRENT, BTHOME_BATTERY):
            if (obj_id, idx) not in sensors:
                await self.rpc("BTHome.AddSensor", {
                    "config": {"addr": mac_address(addr), "obj_id": obj_id, "idx": idx},
                })

    async def read_trv(self, addr: str) -> TrvState:
        """Read the last broadcast values from the gateway, without contacting the TRV."""
        device, sensors = await self._bthome(addr)
        if device is None:
            raise ShellyRpcError(f"TRV {mac_address(addr)} is not set up on the gateway")

        def value(key):
            return sensors.get(key, {}).get("value")

        return TrvState(
            target=value(BTHOME_TARGET),
            current=value(BTHOME_CURRENT),
            battery=value(BTHOME_BATTERY),
            last_seen=device.get("last_updated_ts") or 0,
            errors=tuple(device.get("errors") or ()),
        )

    async def write_target(self, addr: str, temperature: float) -> float:
        # Never write an arbitrary value to a valve.
        if not 4.0 <= temperature <= 30.0:
            raise ShellyRpcError("Target must be within 4.0..30.0 °C")
        target = round(temperature * 10)
        hex_data = target.to_bytes(2, "little", signed=True).hex()
        async with self._lock:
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
