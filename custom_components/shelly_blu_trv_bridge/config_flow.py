"""Gateway setup, and adding, pairing and configuring its BLU TRVs."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from ipaddress import IPv4Address
import re

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    EntityFilterSelectorConfig, EntitySelector, EntitySelectorConfig,
    SelectOptionDict, SelectSelector, SelectSelectorConfig, SelectSelectorMode,
)

from .client import DEVICE_NOT_FOUND, ShellyRpcError, mac_address, shared_client
from .const import CONF_EXTERNAL_SENSOR, CONF_TRV_ADDR, DOMAIN, REQUIRED_METHODS, SUBENTRY_TRV
from .discovery import find_gateways, firmware_supported

CONF_GATEWAY_SENSOR, CONF_ENTITY = "gateway_sensor", "entity"
ADDR_PATTERN = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}(?:,(?:p|rs|rn|rr))?$", re.I)


def valid_host(host: str) -> bool:
    try:
        IPv4Address(host)
    except ValueError:
        return False
    return True


def choice(options: list[tuple[str, str]], sort: bool = False, other: bool = True):
    """A field for one of the values, given with their labels, or for any other text."""
    if not options:
        return str
    return SelectSelector(SelectSelectorConfig(
        options=[SelectOptionDict(value=value, label=label) for value, label in options],
        custom_value=other, sort=sort, mode=SelectSelectorMode.DROPDOWN,
    ))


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
        schema = vol.Schema({
            vol.Required(CONF_HOST, description={"suggested_value": host}):
                choice(found, sort=True),
        })
        return self.async_show_form(
            step_id="user", data_schema=schema, errors=errors,
            description_placeholders={"firmware": firmware},
        )

    async def async_on_create_entry(self, result):
        """Go on with the dialog for the first TRV."""
        trv_flow = await self.hass.config_entries.subentries.async_init(
            (result["result"].entry_id, SUBENTRY_TRV),
            context={"source": config_entries.SOURCE_USER},
        )
        result["next_flow"] = (
            config_entries.FlowType.CONFIG_SUBENTRIES_FLOW, trv_flow["flow_id"])
        return result

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        return {SUBENTRY_TRV: TrvFlow}


class TrvFlow(config_entries.ConfigSubentryFlow):
    """Add a TRV to the gateway ("user"), or configure an existing one ("reconfigure")."""

    def __init__(self):
        self._scan: asyncio.Task | None = None
        self._searching = False
        self._found: dict[str, tuple[str, int]] = {}
        self._ready = asyncio.Event()  # a new TRV was found, or the search is over
        self._search_error: ShellyRpcError | None = None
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
        return {"error": str(self._error or self._search_error or "")}

    def _known(self) -> set[str]:
        return {trv.unique_id for trv in self._get_entry().subentries.values()}

    def _new_trvs(self) -> list[tuple[str, str]]:
        """Address and label of the found TRVs, the one with the strongest signal first."""
        known = self._known()
        return [(addr, f"{name} ({addr}, {rssi} dBm)") for addr, (name, rssi)
                in sorted(self._found.items(), key=lambda trv: trv[1][1], reverse=True)
                if mac_address(addr) not in known]

    async def _search(self):
        """Goes on in the background while the TRVs found so far can be chosen."""
        try:
            await self._client().find_trvs(self._found, self._update_list)
        except ShellyRpcError as err:
            self._search_error = err
        finally:
            self._searching = False
            self._update_list()

    @callback
    def _update_list(self):
        if self._searching and not self._new_trvs():
            return
        self._ready.set()
        # Reloading a form clears what was entered, so only the list is reloaded.
        if self.cur_step and self.cur_step["step_id"] == "found":
            self.async_notify_flow_changed()

    @callback
    def async_remove(self):
        """The dialog was closed or is done."""
        if self._scan:
            self._scan.cancel()

    async def async_step_searching(self, user_input=None):
        """Wait for the first new TRV, or for the end of the search."""
        return await self._progress("searching", self._ready.wait, done="user", failed="user")

    async def async_step_found(self, user_input=None):
        """Like the step "user", but its text says that the search is still running."""
        return await self.async_step_user(user_input)

    async def async_step_user(self, user_input=None):
        if self._scan is None:
            self._searching = True
            self._scan = self.hass.async_create_background_task(
                self._search(), "search for BLU TRVs")
        if not self._ready.is_set():
            return await self.async_step_searching()
        errors, found = {}, self._new_trvs()
        if user_input is not None:
            addr = self._input[CONF_TRV_ADDR] = user_input[CONF_TRV_ADDR].strip().lower()
            if not ADDR_PATTERN.fullmatch(addr):
                errors[CONF_TRV_ADDR] = "invalid_address"
            elif mac_address(addr) in self._known():
                errors[CONF_TRV_ADDR] = "already_added"
            else:
                self._scan.cancel()
                return await self.async_step_name()
        elif self._error:
            errors["base"] = "adding_failed"
        elif not found:
            errors["base"] = "search_failed" if self._search_error else "no_trv_found"
        only = found[0][0] if len(found) == 1 else None
        schema = vol.Schema({
            vol.Required(CONF_TRV_ADDR, description={
                "suggested_value": self._input.get(CONF_TRV_ADDR, only)}): choice(found),
        })
        return self.async_show_form(
            step_id="found" if self._searching else "user", data_schema=schema, errors=errors,
            description_placeholders=self._error_text(),
        )

    async def async_step_name(self, user_input=None):
        if user_input is not None:
            # The list was refreshed while it was submitted, so it is still shown.
            if CONF_TRV_ADDR in user_input:
                return await self.async_step_user(user_input)
            self._input[CONF_NAME] = user_input[CONF_NAME].strip()
            return await self.async_step_adding()
        return self.async_show_form(step_id="name", data_schema=vol.Schema({
            vol.Required(CONF_NAME, default=self._input.get(CONF_NAME, "BLU TRV")): str,
        }, extra=vol.ALLOW_EXTRA))

    async def async_step_adding(self, user_input=None):
        """The gateway looks for the TRV for about 30 seconds."""
        return await self._progress(
            "adding", lambda: self._client().setup_trv(self._input[CONF_TRV_ADDR]),
            done="added", failed="user")

    async def async_step_added(self, user_input=None):
        """Offer to pair the TRV, unless it was added before and still is."""
        with suppress(ShellyRpcError):
            if (await self._client().read_trv(self._input[CONF_TRV_ADDR])).paired:
                return await self.async_step_sensor()
        return self.async_show_menu(step_id="added", menu_options=["pairing", "sensor"])

    async def async_step_not_paired(self, user_input=None):
        return self.async_show_menu(
            step_id="not_paired", menu_options=["pairing", "sensor"],
            description_placeholders=self._error_text())

    async def async_step_sensor(self, user_input=None):
        """Offer to regulate by another sensor. Nothing chosen: the TRV keeps its own."""
        addr = self._input[CONF_TRV_ADDR]
        if user_input is None or len(user_input) > 1:
            return await self._sensor_form("sensor", addr, "", user_input)
        data = {CONF_TRV_ADDR: addr}
        if user_input:
            data[CONF_EXTERNAL_SENSOR] = next(iter(user_input.values()))
        return self.async_create_entry(
            title=self._input[CONF_NAME] or mac_address(addr),
            data=data, unique_id=mac_address(addr),
        )

    async def async_step_reconfigure(self, user_input=None):
        return self.async_show_menu(step_id="reconfigure", menu_options=["pair", "external"])

    async def async_step_pair(self, user_input=None):
        """Explain how to start pairing mode, and show why the last attempt failed."""
        if user_input is not None:
            return await self.async_step_pairing()
        errors = {}
        if self._error:
            not_found = self._error.code == DEVICE_NOT_FOUND
            errors["base"] = "trv_not_found" if not_found else "pairing_failed"
        return self.async_show_form(
            step_id="pair", data_schema=vol.Schema({}), errors=errors,
            description_placeholders=self._error_text(),
        )

    async def async_step_pairing(self, user_input=None):
        """The gateway looks for the TRV for up to 59 seconds."""
        if CONF_TRV_ADDR in self._input:  # a new one
            return await self._progress(
                "pairing", lambda: self._client().pair(self._input[CONF_TRV_ADDR]),
                done="sensor", failed="not_paired")
        return await self._progress(
            "pairing",
            # Looked up only at the start: the TRV may be deleted in the meantime.
            lambda: self._client().pair(self._get_reconfigure_subentry().data[CONF_TRV_ADDR]),
            done="paired", failed="pair")

    async def async_step_paired(self, user_input=None):
        return self.async_abort(reason="paired")

    async def async_step_external(self, user_input=None):
        """Choose the sensor that the TRV regulates by. The coordinator does the rest."""
        trv = self._get_reconfigure_subentry()
        if user_input is not None and len(user_input) < 2:
            # The entry reloads itself when this changes. None: back to the TRV's own.
            return self.async_update_and_abort(
                self._get_entry(), trv,
                data_updates={CONF_EXTERNAL_SENSOR: next(iter(user_input.values()), None)},
                reason="external_saved" if user_input else "own_sensor_saved")
        return await self._sensor_form(
            "external", trv.data[CONF_TRV_ADDR], trv.data.get(CONF_EXTERNAL_SENSOR) or "",
            user_input)

    async def _sensor_form(self, step_id: str, addr: str, current: str, refused):
        """Fields for a sensor of the gateway or of Home Assistant. Only one can be used."""
        shown = refused or {CONF_GATEWAY_SENSOR if "/" in current else CONF_ENTITY: current}
        try:
            sensors = await self._client().temperature_sensors()
        except ShellyRpcError:
            sensors = {}
        # Not those of TRVs. The new one can still be on the gateway from an earlier time.
        known = self._known() | {mac_address(addr)}
        options = [
            (key, sensor.name if sensor.value is None else f"{sensor.name} ({sensor.value} °C)")
            for key, sensor in sensors.items() if key.split("/")[0] not in known]
        if "/" in current and current not in dict(options):
            options.append((current, current))
        fields = {}
        if options:
            fields[vol.Optional(CONF_GATEWAY_SENSOR, description={
                "suggested_value": shown.get(CONF_GATEWAY_SENSOR)})] = choice(
                    options, sort=True, other=False)
        fields[vol.Optional(CONF_ENTITY, description={
            "suggested_value": shown.get(CONF_ENTITY) or None})] = EntitySelector(
                EntitySelectorConfig(filter=EntityFilterSelectorConfig(
                    domain="sensor", device_class="temperature")))
        return self.async_show_form(
            step_id=step_id, data_schema=vol.Schema(fields),
            errors={"base": "only_one_sensor"} if refused else {})
