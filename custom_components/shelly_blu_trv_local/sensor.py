"""Gateway diagnostic count; works before owning a TRV."""
from __future__ import annotations

from datetime import timedelta
from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity import DeviceInfo

from .client import ShellyRpcError
from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([GatewayConnections(hass.data[DOMAIN][entry.entry_id], entry)])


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
            name=f"Shelly BLE gateway {entry.data['host']}",
            manufacturer="Shelly", model="BLE GATT RPC gateway",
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
