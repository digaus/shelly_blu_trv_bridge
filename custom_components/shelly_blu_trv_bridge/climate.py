"""BLU TRV thermostat: values from BTHome broadcasts, setpoint written over GATT."""
from __future__ import annotations

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import TrvCoordinator


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, trv in entry.runtime_data.trvs.items():
        async_add_entities([BluTrv(trv, entry)], config_subentry_id=subentry_id)


class BluTrv(CoordinatorEntity[TrvCoordinator], ClimateEntity):
    _attr_has_entity_name = True
    _attr_name = None  # the device name
    _attr_hvac_modes = [HVACMode.HEAT]
    _attr_hvac_mode = HVACMode.HEAT
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = 4.0
    _attr_max_temp = 30.0
    _attr_target_temperature_step = 0.5

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{coordinator.mac}_trv"
        self._attr_device_info = coordinator.device_info

    # The coordinator has no data until the first successful update.
    @property
    def native_target_temperature(self) -> float | None:
        return self.coordinator.data.target if self.coordinator.data else None

    @property
    def native_current_temperature(self) -> float | None:
        return self.coordinator.data.current if self.coordinator.data else None

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Accept heat, the only mode. Scenes set the mode before the temperature."""

    async def async_set_temperature(self, **kwargs):
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is not None:
            await self.coordinator.write_target(float(temperature))
