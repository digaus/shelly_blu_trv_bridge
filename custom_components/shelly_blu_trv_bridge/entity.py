"""Base classes of everything that belongs to a TRV."""
from __future__ import annotations

from typing import Any

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import TrvCoordinator


class TrvEntity(CoordinatorEntity[TrvCoordinator]):
    _attr_has_entity_name = True
    _key: str  # makes the unique ID

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{coordinator.mac}_{self._key}"
        self._attr_device_info = coordinator.device_info


class TrvSettingEntity(TrvEntity):
    """Shows what was last read from the TRV itself, not from its broadcasts."""

    _setting: str

    @property
    def _value(self) -> Any:
        return self.coordinator.setting(self._setting)

    @property
    def available(self) -> bool:
        return super().available and self._value is not None
