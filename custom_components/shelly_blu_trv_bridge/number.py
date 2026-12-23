"""Numbers that are stored in the TRV."""
from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.helpers.entity import EntityCategory

from .entity import TrvSettingEntity
from .settings import MAX_BOOST_SECONDS


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, trv in entry.runtime_data.trvs.items():
        async_add_entities([TrvOffset(trv, entry), TrvBoostDuration(trv, entry)],
                           config_subentry_id=subentry_id)


class TrvNumber(TrvSettingEntity, NumberEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _raw_per_unit: float  # how the TRV counts

    @property
    def native_value(self) -> float | None:
        return None if self._value is None else self._value / self._raw_per_unit

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.apply(
            "set_value", self._setting, round(value * self._raw_per_unit))


class TrvOffset(TrvNumber):
    _key = _setting = "offset"
    _raw_per_unit = 10
    _attr_name = "Temperature offset"
    _attr_icon = "mdi:thermometer-plus"
    # Not TEMPERATURE: that would convert an offset to °F as if it were a temperature.
    _attr_device_class = NumberDeviceClass.TEMPERATURE_DELTA
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = -12.5
    _attr_native_max_value = 12.5
    _attr_native_step = 0.1


class TrvBoostDuration(TrvNumber):
    _key = _setting = "boost_time"
    _raw_per_unit = 60
    _attr_name = "Boost duration"
    _attr_icon = "mdi:timer-outline"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = 1
    _attr_native_max_value = MAX_BOOST_SECONDS // 60
    _attr_native_step = 1
