"""Choice of the sensor that the TRV regulates by, on its device page."""
from __future__ import annotations

from collections import Counter

from homeassistant.components.select import SelectEntity
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory

from .const import CONF_EXTERNAL_SENSOR
from .entity import TrvEntity

OWN_SENSOR = "TRV's own sensor"


async def async_setup_entry(hass, entry, async_add_entities):
    for subentry_id, trv in entry.runtime_data.trvs.items():
        async_add_entities([TrvExternalSensor(trv, entry, entry.subentries[subentry_id])],
                           config_subentry_id=subentry_id)


class TrvExternalSensor(TrvEntity, SelectEntity):
    """A list cannot be searched here, so it has only what is likely to be meant.

    The dialog behind the gear icon offers everything.
    """

    _key = "external_sensor"
    _attr_name = "External sensor"
    _attr_icon = "mdi:home-thermometer"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, entry, subentry):
        super().__init__(coordinator, entry)
        self._entry, self._subentry = entry, subentry

    @property
    def _choices(self) -> dict[str, str | None]:
        """The sensors by the text that is shown for them. None: the TRV's own."""
        trvs = {trv.unique_id for trv in self._entry.subentries.values()}
        names = {key: sensor.name for key, sensor in self.coordinator.client.sensors.items()
                 if key.split("/")[0] not in trvs}
        names.update(self._sensors_in_the_same_area())
        chosen = self.coordinator.external_sensor
        if chosen and chosen not in names:  # with the dialog, or it is gone
            names[chosen] = self._name_of(chosen)
        uses = Counter([OWN_SENSOR, *names.values()])
        return {OWN_SENSOR: None, **{
            name if uses[name] == 1 else f"{name} ({key})": key
            for key, name in sorted(names.items(), key=lambda item: item[1].lower())}}

    def _name_of(self, sensor: str) -> str:
        if state := self.hass.states.get(sensor):
            return state.name
        # Not loaded yet if Home Assistant is starting. This is the name it will have.
        entry = er.async_get(self.hass).async_get(sensor)
        return entry and er.async_get_legacy_friendly_name(self.hass, entry) or sensor

    def _sensors_in_the_same_area(self) -> dict[str, str]:
        area = self.registry_entry and er.async_get_effective_area_id(
            self.hass, self.registry_entry)
        if not area:
            return {}
        registry = er.async_get(self.hass)
        return {
            state.entity_id: state.name for state in self.hass.states.async_all("sensor")
            if state.attributes.get("device_class") == "temperature"
            and (entry := registry.async_get(state.entity_id))
            # Others measure the temperature of a device, not of the room.
            and entry.entity_category is None
            and er.async_get_effective_area_id(self.hass, entry) == area}

    @property
    def options(self) -> list[str]:
        return list(self._choices)

    @property
    def current_option(self) -> str:
        chosen = self.coordinator.external_sensor or None
        return next(name for name, key in self._choices.items() if key == chosen)

    async def async_select_option(self, option: str) -> None:
        """Only store it, like the dialog. The listener of the entry does the rest."""
        if option != self.current_option:  # a scene sets it every time
            self.hass.config_entries.async_update_subentry(self._entry, self._subentry, data={
                **self._subentry.data, CONF_EXTERNAL_SENSOR: self._choices[option]})
