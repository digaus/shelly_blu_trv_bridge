"""Local-only Shelly HTTP RPC client; no cloud access."""
from __future__ import annotations

import asyncio
import json
from aiohttp import ClientError, ClientSession, ClientTimeout

from .const import SERVICE_UUID, TARGET_UUID


class ShellyRpcError(Exception):
    """Device request failed."""


class ShellyClient:
    def __init__(self, session: ClientSession, host: str):
        self._session = session
        self.host = host
        self._lock = asyncio.Lock()

    async def rpc(self, method: str, params: dict | None = None):
        payload = {"id": 1, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            async with self._session.post(
                f"http://{self.host}/rpc", json=payload,
                timeout=ClientTimeout(total=70),
            ) as response:
                response.raise_for_status()
                data = await response.json(content_type=None)
        except (ClientError, asyncio.TimeoutError, ValueError) as err:
            raise ShellyRpcError(f"{method}: {err}") from err
        if not isinstance(data, dict):
            raise ShellyRpcError(f"{method}: invalid RPC envelope")
        if "error" in data:
            raise ShellyRpcError(f"{method}: {json.dumps(data['error'])}")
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
        result = await self.rpc("BLE.Client.Connect", {
            "addr": addr, "secure": True, "idle_timeout_ms": 60000,
        })
        if not isinstance(result, dict) or "secure" not in result.get("flags", []):
            raise ShellyRpcError("BLE connection was not confirmed secure")

    async def read_target(self, addr: str) -> float:
        async with self._lock:
            await self._secure_connect(addr)
            result = await self.rpc("BLE.Client.Read", {
                "addr": addr, "svc": SERVICE_UUID, "chr": TARGET_UUID,
            })
            if not isinstance(result, dict) or not isinstance(result.get("data"), str):
                raise ShellyRpcError("Target temperature read did not return hex data")
            raw = bytes.fromhex(result["data"])
            if len(raw) != 2:
                raise ShellyRpcError(f"Unexpected target temperature length: {len(raw)}")
            return int.from_bytes(raw, "little", signed=True) / 10.0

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
