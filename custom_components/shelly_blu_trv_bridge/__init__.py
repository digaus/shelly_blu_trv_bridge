"""Experimental local Shelly BLE client bridge for BLU TRV."""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import ShellyClient, ShellyRpcError, mac_address
from .const import CONF_TRV_ADDR, DOMAIN
from .coordinator import BridgeConfigEntry, BridgeData, TrvCoordinator

PLATFORMS = ["sensor", "climate"]


async def async_setup_entry(hass: HomeAssistant, entry: BridgeConfigEntry) -> bool:
    host = entry.data["host"]
    client = ShellyClient(async_get_clientsession(hass), host)
    devices = dr.async_get(hass)
    gateway = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, host)},
        name=f"Shelly BLE gateway {host}",
        manufacturer="Shelly", model="BLE GATT RPC gateway",
    )
    addr = entry.options.get(CONF_TRV_ADDR, entry.data.get(CONF_TRV_ADDR, ""))
    # A TRV whose address was removed or changed would otherwise stay as an
    # unavailable device that the user cannot delete.
    for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if device.id != gateway.id and (DOMAIN, mac_address(addr)) not in device.identifiers:
            devices.async_remove_device(device.id)
    coordinator = None
    if addr:
        try:
            await client.setup_trv(addr)
        except ShellyRpcError as err:
            raise ConfigEntryNotReady(str(err)) from err
        coordinator = TrvCoordinator(hass, entry, client, addr, gateway.id)
        # Not async_config_entry_first_refresh: a silent TRV must not take the
        # gateway sensor down with it.
        await coordinator.async_refresh()
    entry.runtime_data = BridgeData(client, coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BridgeConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
