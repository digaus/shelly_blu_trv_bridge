"""Reads the TRV values the gateway received by BTHome broadcast."""
from __future__ import annotations

from collections import Counter
from collections.abc import Coroutine
from dataclasses import dataclass, replace
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, UnitOfTemperature
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.unit_conversion import TemperatureConverter

from .client import UNCONFIRMED, ShellyClient, ShellyRpcError, TrvState, mac_address
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# Only asks the gateway over the LAN. The TRV itself is not contacted.
UPDATE_INTERVAL = timedelta(seconds=30)
MAX_BROADCAST_AGE = timedelta(minutes=15)
# After a write the gateway may still hold an older broadcast.
WRITTEN_TARGET_HOLD = timedelta(seconds=60)
# Every transfer below connects to the TRV: it costs battery, and one that fails keeps
# the gateway busy for a minute.
SETTINGS_RETRY_SECONDS = 60 * 60
EXTERNAL_RETRY_SECONDS = 15 * 60  # doubled with every failure
RETRY_MAX_SECONDS = 60 * 60
EXTERNAL_MIN_SECONDS = 5 * 60
# The TRV reports an error if it gets no external temperature for "a long time".
EXTERNAL_MAX_SECONDS = 30 * 60
EXTERNAL_MIN_CHANGE = 0.2
# Without a transfer for this long, do not show the external temperature as the one that
# the TRV regulates by.
EXTERNAL_SHOWN_SECONDS = 2 * EXTERNAL_MAX_SECONDS
# The TRV goes back to its own sensor if the last measurement is older. Regulating by an
# old low temperature would keep the valve open.
EXTERNAL_LOST_SECONDS = 2 * 60 * 60


class TrvCoordinator(DataUpdateCoordinator[TrvState]):
    def __init__(self, hass, entry, client: ShellyClient, addr: str, title: str,
                 gateway_device_id: str, external_sensor: str | None = ""):
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"BLU TRV {title} ({mac_address(addr)})",
            update_interval=UPDATE_INTERVAL,
        )
        self.client, self.addr, self.mac = client, addr, mac_address(addr)
        self._written_target = 0.0
        self._replaced_targets: set[float] = set()
        self._hold_until = 0.0
        self._not_before = client.not_before[self.mac] = {}  # by job. Pairing clears it
        self._failures: Counter[str] = Counter()  # in a row, by job
        # An entity ID, or address/object ID/index of a BTHome sensor of the gateway. None:
        # there was one, so the TRV has to go back to its own sensor. Empty: never chosen.
        self.external_sensor = external_sensor
        if external_sensor == "" and client.external.get(self.mac, (None, 0.0))[0] is not None:
            self.external_sensor = None  # the TRV was removed and added again
        client.measured_at.setdefault(self.mac, time.monotonic())
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, self.mac)},
            name=title, manufacturer="Shelly", model="BLU TRV",
            via_device_id=gateway_device_id,
        )

    async def _async_update_data(self) -> TrvState:
        try:
            state = await self.client.read_trv(self.addr)
        except ShellyRpcError as err:
            raise UpdateFailed(str(err)) from err
        # For example a missing key, should the TRV encrypt its broadcasts.
        hint = f" (gateway reports: {', '.join(state.errors)})" if state.errors else ""
        if state.target is None:
            # Normal for a few seconds after the TRV was added to the gateway.
            raise UpdateFailed(
                f"The gateway has not received a temperature broadcast yet{hint}", retry_after=10
            )
        age = time.time() - state.last_seen
        if age > MAX_BROADCAST_AGE.total_seconds():
            raise UpdateFailed(f"No broadcast received for {age / 60:.0f} minutes{hint}")
        if state.paired:
            self._read_settings_if_due()
            if self.external_sensor != "":
                await self._update_external()
        if state.target in self._replaced_targets and time.monotonic() < self._hold_until:
            return replace(state, target=self._written_target)
        # The written target, or one set on the TRV itself since then.
        self._replaced_targets.clear()
        return state

    async def write_target(self, temperature: float) -> None:
        """Set the TRV's target and show it while broadcasts still hold a replaced one."""
        target = await self.client.write_target(self.addr, temperature)
        if target is None:  # skipped for a newer one
            return
        self._replaced_targets.add(self.data.target)
        self._replaced_targets.discard(target)
        self._written_target = target
        self._hold_until = time.monotonic() + WRITTEN_TARGET_HOLD.total_seconds()
        self.async_set_updated_data(replace(self.data, target=target))

    def setting(self, name: str) -> Any:
        """Return a setting as last read from the TRV, or None if it is not known."""
        settings = self.client.settings.get(self.mac)
        return settings.values[name] if settings else None

    @property
    def boost_active(self) -> bool:
        settings = self.client.settings.get(self.mac)
        return settings is not None and settings.boost_active(time.monotonic())

    async def apply(self, method: str, *args) -> None:
        """Call a method of the client that also reads the settings, and show them."""
        try:
            await getattr(self.client, method)(self.addr, *args)
        finally:  # a refused change can have read them too
            # The TRV was just in use, so do not wait because of an earlier failure.
            self._not_before.clear()
            self.async_update_listeners()

    def _start(self, job: str, call: Coroutine[Any, Any, None], retry_seconds: float) -> None:
        """Contact the TRV in the background: an update must not wait for that."""
        self._not_before[job] = time.monotonic() + min(
            retry_seconds * 2 ** self._failures[job], RETRY_MAX_SECONDS)
        self.config_entry.async_create_background_task(
            self.hass, self._run(job, call), f"{self.name} {job}")

    async def _run(self, job: str, call: Coroutine[Any, Any, None]) -> None:
        try:
            await call
        except ShellyRpcError as err:
            _LOGGER.log(logging.DEBUG if self._failures[job] else logging.WARNING,
                        "%s: %s failed and will be repeated: %s", self.name, job, err)
            self._failures[job] += 1
        else:
            self._failures[job] = 0
            self._not_before.pop(job, None)
        self.async_update_listeners()

    def _may_start(self, job: str) -> bool:
        """At most one of these is ahead of a new target temperature."""
        return not self.client.busy and time.monotonic() >= self._not_before.get(job, 0.0)

    def _read_settings_if_due(self) -> None:
        job = "reading the settings"
        settings = self.client.settings.get(self.mac)
        if self._may_start(job) and (
                settings is None or time.monotonic() >= settings.refresh_at):
            self._start(job, self.client.read_settings(self.addr, retry=False),
                        SETTINGS_RETRY_SECONDS)

    async def _measure(self, sensor: str) -> tuple[float, float] | None:
        """Return the temperature of a sensor in °C and its age, or None if it has none."""
        try:
            if "/" in sensor:
                source = (await self.client.temperature_sensors())[sensor]
                value, seen = float(source.value), source.last_seen
            else:
                state = self.hass.states.get(sensor)
                value = TemperatureConverter.convert(
                    float(state.state), state.attributes.get(ATTR_UNIT_OF_MEASUREMENT),
                    UnitOfTemperature.CELSIUS)
                seen = state.last_reported.timestamp()
        # Not found, no number, no temperature, or the gateway did not answer.
        except (KeyError, AttributeError, TypeError, ValueError, HomeAssistantError):
            return None
        return (round(value, 1), time.time() - seen) if -10 <= value <= 50 else None

    async def _update_external(self) -> None:
        """Let the TRV regulate by the chosen sensor, or by its own if that one is silent.

        Nothing else sends an external temperature or takes it back. A change of the choice
        reloads the entry, which first cancels what is still running for the old one.
        """
        measured = self.external_sensor and await self._measure(self.external_sensor)
        now, wanted = time.monotonic(), None
        if measured:
            self.client.measured_at[self.mac] = now - measured[1]
        if (self.external_sensor
                and now - self.client.measured_at[self.mac] < EXTERNAL_LOST_SECONDS):
            if not measured:
                return
            wanted = measured[0]
        if self.mac in self.client.external:
            current, since = self.client.external[self.mac]
            if wanted is None or current is None:
                if wanted == current:
                    return
            elif now - since < EXTERNAL_MIN_SECONDS or (
                    now - since < EXTERNAL_MAX_SECONDS
                    and round(abs(wanted - current), 1) < EXTERNAL_MIN_CHANGE):
                return
        job = "the external temperature"
        if self._may_start(job):
            self._start(job, self.client.clear_external_temperature(self.addr)
                        if wanted is None
                        else self.client.set_external_temperature(self.addr, wanted),
                        EXTERNAL_RETRY_SECONDS)

    @property
    def external_temperature(self) -> float | None:
        temperature, since = self.client.external.get(self.mac, (None, UNCONFIRMED))
        return None if since == UNCONFIRMED else temperature

    @property
    def external_in_use(self) -> float | None:
        """Return the external temperature if the TRV got it recently enough to use it."""
        if self.external_status == "active":
            temperature, since = self.client.external[self.mac]
            if time.monotonic() - since < EXTERNAL_SHOWN_SECONDS:
                return temperature
        return None

    @property
    def own_temperature(self) -> float | None:
        """Return what the TRV measures itself."""
        return self.data.current if self.data else None

    @property
    def current_temperature(self) -> float | None:
        """Return what the TRV regulates by: the external temperature or its own."""
        external = self.external_in_use
        return self.own_temperature if external is None else external

    @property
    def external_status(self) -> str | None:
        """Return None if the TRV uses its own sensor, as intended."""
        if self.external_sensor and self.external_temperature is not None:
            return "active"
        uses_own = self.client.external.get(self.mac, (0.0,))[0] is None
        if self.external_sensor:
            return "no value, own sensor used" if uses_own else "waiting"
        return None if uses_own else "switching back"


@dataclass
class BridgeData:
    client: ShellyClient
    trvs: dict[str, TrvCoordinator]  # by subentry ID


type BridgeConfigEntry = ConfigEntry[BridgeData]
