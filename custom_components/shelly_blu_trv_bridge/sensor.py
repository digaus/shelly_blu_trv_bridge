"""Connections of the gateway, and temperatures, battery and schedule rules of the TRVs."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.helpers.entity import DeviceInfo, EntityCategory

from .client import ShellyRpcError
from .const import DOMAIN
from .entity import TrvEntity, TrvSettingEntity
from .settings import SCHEDULES


async def async_setup_entry(hass, entry, async_add_entities):
    data = entry.runtime_data
    async_add_entities([GatewayConnections(data.client, entry)])
    for subentry_id, trv in data.trvs.items():
        entities = [TrvBattery(trv, entry), TrvSchedule(trv, entry), TrvOwnTemperature(trv, entry)]
        if trv.external_sensor:  # the entry reloads when this choice changes
            entities.append(TrvExternalTemperature(trv, entry))
        async_add_entities(entities, config_subentry_id=subentry_id)


class GatewayConnections(SensorEntity):
    _attr_name = "BLE GATT connections"
    _attr_icon = "mdi:bluetooth-connect"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = "connections"
    _attr_should_poll = True

    def __init__(self, client, entry):
        self._client = client
        self._attr_unique_id = f"{entry.entry_id}_connections"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.data["host"])},
        )
        self._attr_available = False
        self._attr_native_value = None

    async def async_update(self):
        try:
            result = await self._client.connections()
            self._attr_native_value = len(result["conns"])
            self._attr_available = True
        except (ShellyRpcError, KeyError, TypeError):
            self._attr_available = False


class TrvTemperature(TrvEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS


class TrvOwnTemperature(TrvTemperature):
    """What the TRV measures close to the radiator, also if it regulates by another sensor."""

    _key = "own_temperature"
    _attr_name = "TRV temperature"

    @property
    def native_value(self) -> float | None:
        return self.coordinator.own_temperature


class TrvExternalTemperature(TrvTemperature):
    """What was last sent to the TRV. Unknown if it does not regulate by that."""

    _key = "external_temperature"
    _attr_name = "External temperature"

    @property
    def native_value(self) -> float | None:
        return self.coordinator.external_in_use


class TrvBattery(TrvEntity, SensorEntity):
    _key = "battery"
    _attr_name = "Battery"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.battery if self.coordinator.data else None


class TrvSchedule(TrvSettingEntity, SensorEntity):
    """Counts the enabled rules that are stored in the TRV. The attribute has them all."""

    _key = "schedule_rules"
    _setting = SCHEDULES
    _attr_name = "Schedule rules"
    _attr_icon = "mdi:calendar-clock"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> int | None:
        return None if self._value is None else sum(rule.enabled for rule in self._value)

    @property
    def extra_state_attributes(self) -> dict | None:
        return None if self._value is None else {
            "rules": [rule.as_dict() for rule in self._value]}
