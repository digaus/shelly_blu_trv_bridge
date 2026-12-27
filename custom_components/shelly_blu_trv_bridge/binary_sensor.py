"""Pairing with the gateway, and the problems that the TRV reports."""
from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass, BinarySensorEntity,
)
from homeassistant.helpers.entity import EntityCategory

from .entity import TrvEntity, TrvSettingEntity

# Bit, unique ID, name, enabled by default
ERRORS = (
    (0, "not_calibrated", "Calibration", True),
    (1, "not_mounted", "Mounting", True),
    (2, "battery_low", "Battery power", True),
    (3, "external_missing", "External temperature missing", False),
)


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, trv in entry.runtime_data.trvs.items():
        async_add_entities(
            [TrvPaired(trv, entry), *(TrvProblem(trv, entry, *error) for error in ERRORS)],
            config_subentry_id=subentry_id)


class TrvPaired(TrvEntity, BinarySensorEntity):
    """Setting a temperature and everything about the settings needs this."""

    _key = "paired"
    _attr_name = "Paired"
    _attr_icon = "mdi:link-variant"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.paired if self.coordinator.data else None


class TrvProblem(TrvSettingEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _setting = "errors"

    def __init__(self, coordinator, entry, bit, key, name, enabled):
        self._bit, self._key = bit, key
        super().__init__(coordinator, entry)
        self._attr_name = name
        self._attr_entity_registry_enabled_default = enabled

    @property
    def is_on(self) -> bool | None:
        return None if self._value is None else bool(self._value >> self._bit & 1)
