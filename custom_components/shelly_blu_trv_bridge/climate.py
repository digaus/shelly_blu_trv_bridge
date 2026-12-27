"""BLU TRV thermostat: values from BTHome broadcasts, setpoint written over GATT."""
from __future__ import annotations

from datetime import time

from homeassistant.components.climate import (
    PRESET_BOOST, PRESET_NONE, ClimateEntity, ClimateEntityFeature, HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature

from .entity import TrvEntity
from .settings import WEEK, timespec


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, trv in entry.runtime_data.trvs.items():
        async_add_entities([BluTrv(trv, entry)], config_subentry_id=subentry_id)


class BluTrv(TrvEntity, ClimateEntity):
    _key = "trv"
    _attr_name = None  # the device name
    _attr_hvac_modes = [HVACMode.HEAT]
    _attr_hvac_mode = HVACMode.HEAT
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.PRESET_MODE)
    _attr_preset_modes = [PRESET_NONE, PRESET_BOOST]
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    # Shown while it is still being written: that connects to the TRV and takes a while.
    _pending_target: float | None = None
    _target_request = 0

    # The limits that are set in the TRV, within those of the client.
    @property
    def _limits(self) -> tuple[float, float]:
        low = (self.coordinator.setting("min_target") or 40) / 10
        high = min(30.0, (self.coordinator.setting("max_target") or 300) / 10)
        return (low, high) if low < high else (4.0, 30.0)

    @property
    def min_temp(self) -> float:
        return self._limits[0]

    @property
    def max_temp(self) -> float:
        return self._limits[1]

    @property
    def preset_mode(self) -> str:
        return PRESET_BOOST if self.coordinator.boost_active else PRESET_NONE

    @property
    def extra_state_attributes(self) -> dict | None:
        if self.coordinator.external_sensor == "":
            return None
        return {"external_sensor": self.coordinator.external_sensor,
                "external_temperature": self.coordinator.external_temperature,
                "external_status": self.coordinator.external_status,
                "trv_temperature": self.coordinator.own_temperature}

    # The coordinator has no data until the first successful update.
    @property
    def native_target_temperature(self) -> float | None:
        if self._pending_target is not None:
            return self._pending_target
        return self.coordinator.data.target if self.coordinator.data else None

    @property
    def native_current_temperature(self) -> float | None:
        return self.coordinator.current_temperature

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Accept heat, the only mode. Scenes set the mode before the temperature."""

    async def async_set_temperature(self, **kwargs):
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        self._target_request += 1
        request = self._target_request
        self._pending_target = float(temperature)
        self.async_write_ha_state()
        try:
            await self.coordinator.write_target(float(temperature))
        finally:
            # Only the newest request ends it. If that one failed, the old target is back.
            if request == self._target_request:
                self._pending_target = None
                self.async_write_ha_state()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        boost = preset_mode == PRESET_BOOST
        # A scene sets the preset every time. Do not connect to the TRV just for that.
        if boost or self.coordinator.boost_active:
            await self.coordinator.apply("set_boost", boost)

    async def async_set_schedule_rule(
        self, time: time, temperature: float, days: list[str] = WEEK, enabled: bool = True,
        rule_id: int | None = None,
    ) -> None:
        await self.coordinator.apply(
            "set_rule", enabled, temperature, timespec(time, days), rule_id)

    async def async_remove_schedule_rule(self, rule_id: int) -> None:
        await self.coordinator.apply("remove_rule", rule_id)
