"""Experimental local Shelly BLE client bridge for BLU TRV."""
from __future__ import annotations

import asyncio

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .client import shared_client
from .const import CONF_TRV_ADDR, DOMAIN
from .coordinator import BridgeConfigEntry, BridgeData, TrvCoordinator

PLATFORMS = ["binary_sensor", "button", "climate", "sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: BridgeConfigEntry) -> bool:
    # First, so that a TRV added or removed while this runs is not missed.
    entry.async_on_unload(entry.add_update_listener(_update_listener))
    host = entry.data["host"]
    client = shared_client(hass, host)
    gateway = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, host)},
        name=f"Shelly BLE gateway {host}",
        manufacturer="Shelly", model="BLE GATT RPC gateway",
    )
    trvs = {
        subentry_id: TrvCoordinator(
            hass, entry, client, subentry.data[CONF_TRV_ADDR], subentry.title, gateway.id)
        for subentry_id, subentry in entry.subentries.items()
    }
    # Not async_config_entry_first_refresh: one silent TRV must not take the others
    # down, and polling recovers sooner than a retried setup.
    await asyncio.gather(*(trv.async_refresh() for trv in trvs.values()))
    entry.runtime_data = BridgeData(client, trvs)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _update_listener(hass: HomeAssistant, entry: BridgeConfigEntry) -> None:
    hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: BridgeConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
