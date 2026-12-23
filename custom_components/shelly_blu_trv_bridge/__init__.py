"""Experimental local Shelly BLE client bridge for BLU TRV."""
from __future__ import annotations

import asyncio

import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    config_validation as cv, device_registry as dr, service,
)

from .client import shared_client
from .const import CONF_EXTERNAL_SENSOR, CONF_TRV_ADDR, DOMAIN
from .coordinator import BridgeConfigEntry, BridgeData, TrvCoordinator
from .settings import MAX_RULES

PLATFORMS = ["binary_sensor", "button", "climate", "number", "select", "sensor", "switch"]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
RULE_ID = vol.All(vol.Coerce(int), vol.Range(min=0, max=MAX_RULES - 1))


async def async_setup(hass: HomeAssistant, config) -> bool:
    """Register the actions, which Home Assistant wants before any entry is loaded."""
    for name, schema in (
        ("set_schedule_rule", {
            vol.Required("time"): cv.time,
            vol.Required("temperature"): vol.All(vol.Coerce(float), vol.Range(min=4, max=30)),
            vol.Optional("days"): vol.All(cv.weekdays, vol.Length(min=1)),
            vol.Optional("enabled"): cv.boolean,
            vol.Optional("rule_id"): RULE_ID,
        }),
        ("remove_schedule_rule", {vol.Required("rule_id"): RULE_ID}),
    ):
        service.async_register_platform_entity_service(
            hass, DOMAIN, name, entity_domain="climate", schema=schema, func=f"async_{name}")
    return True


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
            hass, entry, client, subentry.data[CONF_TRV_ADDR], subentry.title, gateway.id,
            subentry.data.get(CONF_EXTERNAL_SENSOR, ""))
        for subentry_id, subentry in entry.subentries.items()
    }
    # Not async_config_entry_first_refresh: one silent TRV must not take the others
    # down, and polling recovers sooner than a retried setup.
    await asyncio.gather(*(trv.async_refresh() for trv in trvs.values()))
    entry.runtime_data = BridgeData(client, trvs)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _update_listener(hass: HomeAssistant, entry: BridgeConfigEntry) -> None:
    """Reload the entry, but not for another external sensor.

    A reload makes all TRVs unavailable for a moment. An automation that chooses a sensor
    and then sets a temperature would lose the temperature.
    """
    trvs = entry.runtime_data.trvs if hasattr(entry, "runtime_data") else {}
    changes = [
        (trvs[subentry_id], sensor) for subentry_id, subentry in entry.subentries.items()
        if subentry_id in trvs
        and (sensor := subentry.data.get(CONF_EXTERNAL_SENSOR))
        != (trvs[subentry_id].external_sensor or None)]
    if changes and trvs.keys() == entry.subentries.keys():
        for trv, sensor in changes:
            trv.choose_external_sensor(sensor)
    else:
        hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: BridgeConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
