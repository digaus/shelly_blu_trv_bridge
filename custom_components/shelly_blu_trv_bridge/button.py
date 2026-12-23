"""Pairing, calibrating and reading the settings from the TRV's device page."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.helpers.entity import EntityCategory

from .client import DEVICE_NOT_FOUND, ShellyRpcError
from .entity import TrvEntity


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, trv in entry.runtime_data.trvs.items():
        async_add_entities(
            [TrvPair(trv, entry), TrvCalibrate(trv, entry), TrvReadSettings(trv, entry)],
            config_subentry_id=subentry_id)


class TrvPair(TrvEntity, ButtonEntity):
    """The dialog behind the gear icon does the same."""

    _key = "pair"
    _attr_name = "Pair"
    _attr_icon = "mdi:link-variant-plus"
    _attr_entity_category = EntityCategory.CONFIG

    async def async_press(self) -> None:
        """Home Assistant shows an error as a message, but no progress."""
        try:
            await self.coordinator.client.pair(self.coordinator.addr)
        except ShellyRpcError as err:
            if err.code != DEVICE_NOT_FOUND:
                raise
            raise ShellyRpcError(
                "The gateway did not reach the TRV. Press the reset button of the TRV once, "
                "briefly, and then Pair right away", err.code) from err
        await self.coordinator.async_refresh()


class TrvCalibrate(TrvEntity, ButtonEntity):
    """The result appears in the binary sensor "Calibration" with one of the next updates."""

    _key = "calibrate"
    _attr_name = "Calibrate"
    _attr_icon = "mdi:tune-vertical"
    _attr_entity_category = EntityCategory.CONFIG

    async def async_press(self) -> None:
        await self.coordinator.apply("calibrate")


class TrvReadSettings(TrvEntity, ButtonEntity):
    _key = "read_settings"
    _attr_name = "Read settings"
    _attr_icon = "mdi:refresh"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    async def async_press(self) -> None:
        await self.coordinator.apply("read_settings")
