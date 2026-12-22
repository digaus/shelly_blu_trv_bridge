"""Experimental target-temperature-only local GATT TRV entity."""
from __future__ import annotations

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.helpers.entity import DeviceInfo

from .client import ShellyRpcError
from .const import CONF_TRV_ADDR, DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    addr = entry.options.get(CONF_TRV_ADDR, entry.data.get(CONF_TRV_ADDR, ""))
    if addr:
        async_add_entities([BluTrv(hass.data[DOMAIN][entry.entry_id], entry, addr)], update_before_add=False)


class BluTrv(ClimateEntity):
    _attr_name = "BLU TRV"
    _attr_should_poll = True
    _attr_hvac_modes = [HVACMode.HEAT]
    _attr_hvac_mode = HVACMode.HEAT
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = 4.0
    _attr_max_temp = 30.0
    _attr_target_temperature_step = 0.5

    def __init__(self, client, entry, addr):
        self._client, self._addr = client, addr
        self._attr_unique_id = f"{entry.entry_id}_{addr}_trv"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, addr)},
            name=f"Shelly BLU TRV {addr}", manufacturer="Shelly", model="BLU TRV",
            via_device=(DOMAIN, entry.data["host"]),
        )
        self._attr_available = False
        self._attr_target_temperature = None

    async def async_update(self):
        try:
            self._attr_target_temperature = await self._client.read_target(self._addr)
            self._attr_available = True
        except (ShellyRpcError, ValueError) as err:
            self._attr_available = False

    async def async_set_temperature(self, **kwargs):
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        self._attr_target_temperature = await self._client.write_target(
            self._addr, float(temperature)
        )
        self._attr_available = True
        self.async_write_ha_state()
