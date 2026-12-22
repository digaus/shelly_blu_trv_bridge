"""Shows whether the gateway is paired with the TRV, which setting a temperature needs."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import TrvCoordinator


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, trv in entry.runtime_data.trvs.items():
        async_add_entities([TrvPaired(trv, entry)], config_subentry_id=subentry_id)


class TrvPaired(CoordinatorEntity[TrvCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_name = "Paired"
    _attr_icon = "mdi:link-variant"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{coordinator.mac}_paired"
        self._attr_device_info = coordinator.device_info

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.paired if self.coordinator.data else None
