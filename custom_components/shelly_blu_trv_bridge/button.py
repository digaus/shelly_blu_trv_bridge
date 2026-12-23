"""Pairs the gateway with the TRV from the device page. The dialog does the same."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import DEVICE_NOT_FOUND, ShellyRpcError
from .coordinator import TrvCoordinator


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, trv in entry.runtime_data.trvs.items():
        async_add_entities([TrvPair(trv, entry)], config_subentry_id=subentry_id)


class TrvPair(CoordinatorEntity[TrvCoordinator], ButtonEntity):
    _attr_has_entity_name = True
    _attr_name = "Pair"
    _attr_icon = "mdi:link-variant-plus"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{coordinator.mac}_pair"
        self._attr_device_info = coordinator.device_info

    async def async_press(self) -> None:
        """Home Assistant shows an error as a message, but no progress."""
        try:
            await self.coordinator.client.pair(self.coordinator.addr)
        except ShellyRpcError as err:
            if err.code != DEVICE_NOT_FOUND:
                raise
            raise ShellyRpcError(
                "The gateway did not reach the TRV. Press the reset button of the TRV once, "
                "briefly, and then Pair right away", err.code) from err
        await self.coordinator.async_refresh()
