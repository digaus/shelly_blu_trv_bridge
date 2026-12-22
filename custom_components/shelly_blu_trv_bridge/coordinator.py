"""Reads the TRV values the gateway received by BTHome broadcast."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import ShellyClient, ShellyRpcError, TrvState, mac_address
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Only asks the gateway over the LAN. The TRV itself is not contacted.
UPDATE_INTERVAL = timedelta(seconds=30)
MAX_BROADCAST_AGE = timedelta(minutes=15)
# After a write the gateway may still hold an older broadcast.
WRITTEN_TARGET_HOLD = timedelta(seconds=60)


class TrvCoordinator(DataUpdateCoordinator[TrvState]):
    def __init__(self, hass, entry, client: ShellyClient, addr: str, gateway_device_id: str):
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"BLU TRV {addr}",
            update_interval=UPDATE_INTERVAL,
        )
        self.client, self.addr, self.mac = client, addr, mac_address(addr)
        self._written_target: float | None = None
        self._hold_until = 0.0
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, self.mac)},
            name=f"Shelly BLU TRV {self.mac}", manufacturer="Shelly", model="BLU TRV",
            via_device_id=gateway_device_id,
        )

    async def _async_update_data(self) -> TrvState:
        try:
            state = await self.client.read_trv(self.addr)
        except ShellyRpcError as err:
            raise UpdateFailed(str(err)) from err
        # For example a missing key, should the TRV encrypt its broadcasts.
        hint = f" (gateway reports: {', '.join(state.errors)})" if state.errors else ""
        if state.target is None:
            # Normal for a few seconds after the TRV was added to the gateway.
            raise UpdateFailed(
                f"The gateway has not received a temperature broadcast yet{hint}", retry_after=10
            )
        age = time.time() - state.last_seen
        if age > MAX_BROADCAST_AGE.total_seconds():
            raise UpdateFailed(f"No broadcast received for {age / 60:.0f} minutes{hint}")
        if self._written_target is not None:
            if state.target != self._written_target and time.monotonic() < self._hold_until:
                return replace(state, target=self._written_target)
            self._written_target = None
        return state

    async def write_target(self, temperature: float) -> None:
        """Set the TRV's target and show it until a broadcast confirms it."""
        target = await self.client.write_target(self.addr, temperature)
        self._written_target = target
        self._hold_until = time.monotonic() + WRITTEN_TARGET_HOLD.total_seconds()
        self.async_set_updated_data(replace(self.data, target=target))


@dataclass
class BridgeData:
    client: ShellyClient
    coordinator: TrvCoordinator | None


type BridgeConfigEntry = ConfigEntry[BridgeData]
