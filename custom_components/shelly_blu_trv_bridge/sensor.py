"""Gateway diagnostic count; works before owning a TRV."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import PERCENTAGE
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import ShellyRpcError
from .const import DOMAIN
from .coordinator import TrvCoordinator


async def async_setup_entry(hass, entry, async_add_entities):
    data = entry.runtime_data
    async_add_entities([GatewayConnections(data.client, entry)])
    for subentry_id, trv in data.trvs.items():
        async_add_entities([TrvBattery(trv, entry)], config_subentry_id=subentry_id)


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


class TrvBattery(CoordinatorEntity[TrvCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_name = "Battery"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{coordinator.mac}_battery"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.battery if self.coordinator.data else None
