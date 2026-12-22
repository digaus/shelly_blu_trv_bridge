"""Gateway setup and optional BLU TRV address."""
from __future__ import annotations

import re
import voluptuous as vol
from aiohttp import ClientSession

from homeassistant import config_entries
from homeassistant.const import CONF_HOST

from .client import ShellyClient, ShellyRpcError
from .const import CONF_TRV_ADDR, DOMAIN, REQUIRED_METHODS

HOST_PATTERN = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
ADDR_PATTERN = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}(?:,(?:p|rs|rn|rr))?$", re.I)


def valid_host(host: str) -> bool:
    if not HOST_PATTERN.fullmatch(host):
        return False
    return all(int(x) <= 255 for x in host.split("."))


async def check_gateway(hass, host: str):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
    client = ShellyClient(async_get_clientsession(hass), host)
    methods, _, _ = await client.gateway_info()
    if not REQUIRED_METHODS.issubset(set(methods.get("methods", []))):
        raise ValueError("missing_methods")


class ShellyBluTrvFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            addr = user_input.get(CONF_TRV_ADDR, "").strip().lower()
            if not valid_host(host):
                errors[CONF_HOST] = "invalid_host"
            elif addr and not ADDR_PATTERN.fullmatch(addr):
                errors[CONF_TRV_ADDR] = "invalid_address"
            else:
                await self.async_set_unique_id(host)
                self._abort_if_unique_id_configured()
                try:
                    await check_gateway(self.hass, host)
                except ValueError:
                    errors["base"] = "missing_methods"
                except ShellyRpcError:
                    errors["base"] = "cannot_connect"
                else:
                    return self.async_create_entry(
                        title=f"Shelly BLE Gateway {host}",
                        data={CONF_HOST: host, CONF_TRV_ADDR: addr},
                    )
        schema = vol.Schema({
            vol.Required(CONF_HOST): str,
            vol.Optional(CONF_TRV_ADDR, default=""): str,
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    def async_get_options_flow(config_entry):
        return ShellyBluTrvOptions(config_entry)


class ShellyBluTrvOptions(config_entries.OptionsFlowWithReload):
    def __init__(self, config_entry):
        self._config_entry = config_entry

    async def async_step_init(self, user_input=None):
        errors = {}
        if user_input is not None:
            addr = user_input.get(CONF_TRV_ADDR, "").strip().lower()
            if addr and not ADDR_PATTERN.fullmatch(addr):
                errors[CONF_TRV_ADDR] = "invalid_address"
            else:
                return self.async_create_entry(title="", data={CONF_TRV_ADDR: addr})
        current = self._config_entry.options.get(
            CONF_TRV_ADDR, self._config_entry.data.get(CONF_TRV_ADDR, ""))
        # Not a default: the frontend omits an emptied field, and a default would
        # then restore the old address.
        schema = vol.Schema({
            vol.Optional(CONF_TRV_ADDR, description={"suggested_value": current}): str,
        })
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
