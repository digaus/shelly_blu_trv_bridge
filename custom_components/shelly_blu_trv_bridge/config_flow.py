"""Gateway setup, and adding and pairing its BLU TRVs."""
from __future__ import annotations

import asyncio
from ipaddress import IPv4Address
import re

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict, SelectSelector, SelectSelectorConfig, SelectSelectorMode,
)

from .client import DEVICE_NOT_FOUND, ShellyRpcError, mac_address, shared_client
from .const import CONF_TRV_ADDR, DOMAIN, REQUIRED_METHODS, SUBENTRY_TRV
from .discovery import find_gateways, firmware_supported

ADDR_PATTERN = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}(?:,(?:p|rs|rn|rr))?$", re.I)


def valid_host(host: str) -> bool:
    try:
        IPv4Address(host)
    except ValueError:
        return False
    return True


class UnsupportedGateway(Exception):
    """The device cannot be a gateway. Holds the key of the error text and its firmware."""


async def check_gateway(hass, host: str) -> str:
    """Return the device ID of the gateway if it can be used."""
    methods, info = await shared_client(hass, host).gateway_info()
    if not firmware_supported(info["ver"]):
        raise UnsupportedGateway("old_firmware", info["ver"])
    if not REQUIRED_METHODS.issubset(set(methods.get("methods", []))):
        raise UnsupportedGateway("missing_methods", info["ver"])
    return info["id"]


class ShellyBluTrvFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self._found: dict[str, tuple[list[str], str]] | None = None

    async def async_step_user(self, user_input=None):
        errors, host, firmware = {}, None, ""
        if self._found is None:
            self._found = await find_gateways(self.hass)
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            if not valid_host(host):
                errors[CONF_HOST] = "invalid_host"
            else:
                try:
                    gateway_id = await check_gateway(self.hass, host)
                except UnsupportedGateway as err:
                    errors["base"], firmware = err.args
                except ShellyRpcError:
                    errors["base"] = "cannot_connect"
                else:
                    # Not the address: a gateway can have one for LAN and one for Wi-Fi,
                    # and two entries would exceed its limits.
                    await self.async_set_unique_id(gateway_id)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=f"Shelly BLE Gateway {host}", data={CONF_HOST: host},
                    )
        # The address too: a device that got another name from the user announces no ID.
        known = self._async_current_ids() | {
            entry.data[CONF_HOST] for entry in self._async_current_entries()}
        found = [(addresses[0], label) for name, (addresses, label) in self._found.items()
                 if known.isdisjoint({name, *addresses})]
        if host is None and len(found) == 1:
            host = found[0][0]
        field = str if not found else SelectSelector(SelectSelectorConfig(
            options=[SelectOptionDict(value=addr, label=label) for addr, label in found],
            custom_value=True, sort=True, mode=SelectSelectorMode.DROPDOWN,
        ))
        schema = vol.Schema({
            vol.Required(CONF_HOST, description={"suggested_value": host}): field,
        })
        return self.async_show_form(
            step_id="user", data_schema=schema, errors=errors,
            description_placeholders={"firmware": firmware},
        )

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        return {SUBENTRY_TRV: TrvFlow}


class TrvFlow(config_entries.ConfigSubentryFlow):
    """Add a TRV to the gateway ("user"), or pair an existing one ("reconfigure")."""

    def __init__(self):
        self._input: dict[str, str] = {}
        self._task: asyncio.Task | None = None
        self._error: ShellyRpcError | None = None

    def _client(self):
        return shared_client(self.hass, self._get_entry().data[CONF_HOST])

    async def _progress(self, step_id: str, start, done: str, failed: str):
        """Run a slow gateway call behind a progress dialog, then go on to a step."""
        if self._task is None:
            self._task = self.hass.async_create_task(start(), eager_start=False)
        if not self._task.done():
            return self.async_show_progress(
                step_id=step_id, progress_action=step_id, progress_task=self._task)
        task, self._task = self._task, None
        try:
            await task
        except ShellyRpcError as err:
            self._error = err
            return self.async_show_progress_done(next_step_id=failed)
        return self.async_show_progress_done(next_step_id=done)

    def _error_text(self) -> dict[str, str]:
        return {"error": str(self._error or "")}

    async def async_step_user(self, user_input=None):
        errors = {"base": "adding_failed"} if self._error else {}
        if user_input is not None:
            errors = {}
            addr = user_input[CONF_TRV_ADDR].strip().lower()
            self._input = {CONF_NAME: user_input[CONF_NAME].strip(), CONF_TRV_ADDR: addr}
            known = {trv.unique_id for trv in self._get_entry().subentries.values()}
            if not ADDR_PATTERN.fullmatch(addr):
                errors[CONF_TRV_ADDR] = "invalid_address"
            elif mac_address(addr) in known:
                errors[CONF_TRV_ADDR] = "already_added"
            else:
                return await self.async_step_adding()
        schema = vol.Schema({
            vol.Required(CONF_NAME, default=self._input.get(CONF_NAME, "BLU TRV")): str,
            vol.Required(CONF_TRV_ADDR, description={
                "suggested_value": self._input.get(CONF_TRV_ADDR)}): str,
        })
        return self.async_show_form(
            step_id="user", data_schema=schema, errors=errors,
            description_placeholders=self._error_text(),
        )

    async def async_step_adding(self, user_input=None):
        """The gateway looks for the TRV for about 30 seconds."""
        return await self._progress(
            "adding", lambda: self._client().setup_trv(self._input[CONF_TRV_ADDR]),
            done="added", failed="user")

    async def async_step_added(self, user_input=None):
        addr = self._input[CONF_TRV_ADDR]
        return self.async_create_entry(
            title=self._input[CONF_NAME] or mac_address(addr),
            data={CONF_TRV_ADDR: addr}, unique_id=mac_address(addr),
        )

    async def async_step_reconfigure(self, user_input=None):
        """Explain how to start pairing mode, and show why the last attempt failed."""
        if user_input is not None:
            return await self.async_step_pairing()
        errors = {}
        if self._error:
            not_found = self._error.code == DEVICE_NOT_FOUND
            errors["base"] = "trv_not_found" if not_found else "pairing_failed"
        return self.async_show_form(
            step_id="reconfigure", data_schema=vol.Schema({}), errors=errors,
            description_placeholders=self._error_text(),
        )

    async def async_step_pairing(self, user_input=None):
        """The gateway looks for the TRV for up to 59 seconds."""
        return await self._progress(
            "pairing",
            # Looked up only at the start: the TRV may be deleted in the meantime.
            lambda: self._client().pair(self._get_reconfigure_subentry().data[CONF_TRV_ADDR]),
            done="paired", failed="reconfigure")

    async def async_step_paired(self, user_input=None):
        return self.async_abort(reason="paired")
