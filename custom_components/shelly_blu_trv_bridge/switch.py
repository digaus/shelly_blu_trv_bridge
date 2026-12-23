"""Functions of the TRV that can be turned on and off."""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.helpers.entity import EntityCategory

from .entity import TrvSettingEntity
from .settings import (
    FLAG_ACCELERATED, FLAG_CHILD_LOCK, FLAG_FLIP_DISPLAY, FLAG_POWER_SAVING, FLAG_SILENT,
)

# Bit, unique ID, name, icon, enabled by default. Left out on purpose: "enable" (0) stops
# the regulation of the valve, which is not the same as turning the heating off.
FLAGS = (
    (FLAG_CHILD_LOCK, "child_lock", "Child lock", "mdi:account-lock", True),
    (FLAG_SILENT, "silent_mode", "Silent mode", "mdi:volume-off", True),
    (FLAG_FLIP_DISPLAY, "flip_display", "Flip display", "mdi:rotate-3d-variant", True),
    (FLAG_ACCELERATED, "accelerated_heating", "Accelerated heating", "mdi:fast-forward", False),
    (FLAG_POWER_SAVING, "power_saving", "Power saving", "mdi:leaf", False),
)


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, trv in entry.runtime_data.trvs.items():
        async_add_entities([TrvFlag(trv, entry, *flag) for flag in FLAGS],
                           config_subentry_id=subentry_id)


class TrvFlag(TrvSettingEntity, SwitchEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _setting = "flags"

    def __init__(self, coordinator, entry, bit, key, name, icon, enabled):
        self._bit, self._key = bit, key
        super().__init__(coordinator, entry)
        self._attr_name, self._attr_icon = name, icon
        self._attr_entity_registry_enabled_default = enabled

    @property
    def is_on(self) -> bool | None:
        return None if self._value is None else bool(self._value >> self._bit & 1)

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.apply("set_flag", self._bit, True)

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.apply("set_flag", self._bit, False)
