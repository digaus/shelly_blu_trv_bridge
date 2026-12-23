"""Minimal stand-ins for Home Assistant, aiohttp and voluptuous.

They let the tests run with the standard library only. They do not check that the
integration works with a real Home Assistant.
"""
from enum import IntFlag
import sys
import types
from unittest.mock import AsyncMock, MagicMock


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module


class Entity:
    def __init_subclass__(cls, **kwargs):
        # Real names in Home Assistant 2026.11+. The old ones are removed in 2027.
        old = {"_attr_temperature_unit", "_attr_target_temperature", "_attr_current_temperature"}
        assert not old & set(vars(cls)), old & set(vars(cls))

    @property
    def available(self):
        return True


class DataUpdateCoordinator:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, hass, logger, *, config_entry, name, update_interval):
        self.hass, self.config_entry, self.name = hass, config_entry, name
        self.update_interval, self.data = update_interval, None
        self.async_refresh, self.async_update_listeners = AsyncMock(), MagicMock()
        self.last_update_success = True

    async def poll(self):
        """Store the result only once it is there, like the real refresh."""
        self.data = await self._async_update_data()

    def async_set_updated_data(self, data):
        self.data = data


class CoordinatorEntity(Entity):
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, coordinator):
        self.coordinator = coordinator

    @property
    def available(self):
        return self.coordinator.last_update_success


class ConfigEntry:
    def __class_getitem__(cls, item):
        return cls


class FlowHandler:
    cur_step = None

    def __init_subclass__(cls, **kwargs):
        pass

    def async_create_entry(self, **kwargs):
        return {"type": "create_entry", **kwargs}

    def async_show_form(self, **kwargs):
        return {"type": "form", **kwargs}

    def async_show_progress(self, *, step_id, progress_action, progress_task):
        return {"type": "progress", "step_id": step_id, "progress_action": progress_action}

    def async_show_progress_done(self, *, next_step_id):
        return {"type": "progress_done", "step_id": next_step_id}

    def async_show_menu(self, *, step_id, menu_options):
        return {"type": "menu", "step_id": step_id, "menu_options": menu_options}

    def async_abort(self, *, reason):
        return {"type": "abort", "reason": reason}


class ConfigFlow(FlowHandler):
    _async_current_ids = MagicMock(return_value=set())
    _async_current_entries = MagicMock(return_value=[])
    async_set_unique_id = AsyncMock()
    _abort_if_unique_id_configured = MagicMock()


class ConfigSubentryFlow(FlowHandler):
    """The tests provide _get_entry and _get_reconfigure_subentry."""

    def async_update_and_abort(self, entry, subentry, *, data_updates, reason):
        subentry.data = {**subentry.data, **data_updates}
        return self.async_abort(reason=reason)


class Marker(str):
    """A voluptuous key that remembers its arguments."""

    def __new__(cls, key, **options):
        marker = super().__new__(cls, key)
        marker.options = options
        return marker


class Schema(dict):
    """A voluptuous schema that remembers whether it accepts further fields."""

    def __init__(self, fields, extra=None):
        super().__init__(fields)
        self.extra = extra


HomeAssistantError = type("HomeAssistantError", (Exception,), {})


class UpdateFailed(HomeAssistantError):
    def __init__(self, *args, retry_after=None):
        super().__init__(*args)
        self.retry_after = retry_after


def DeviceInfo(*, identifiers, name=None, manufacturer=None, model=None, via_device_id=None):
    """Accepts only fields that exist and are not deprecated."""
    return {"identifiers": identifiers, "name": name, "via_device_id": via_device_id}


ConfigEntryNotReady = type("ConfigEntryNotReady", (HomeAssistantError,), {})

_module("aiohttp", ClientError=type("ClientError", (Exception,), {}),
        ClientSession=object, ClientTimeout=lambda total: total)
_module("voluptuous", ALLOW_EXTRA="allow", Schema=Schema, Required=Marker, Optional=Marker,
        All=lambda *checks: checks, Coerce=lambda kind: kind, Range=dict, Length=dict)
_module("homeassistant")
_module("homeassistant.components")
_module("homeassistant.components.binary_sensor", BinarySensorEntity=Entity,
        BinarySensorDeviceClass=MagicMock())
_module("homeassistant.components.number", NumberEntity=Entity, NumberDeviceClass=MagicMock(),
        NumberMode=MagicMock())
_module("homeassistant.components.switch", SwitchEntity=Entity)
_module("homeassistant.components.select", SelectEntity=Entity)
_module("homeassistant.components.button", ButtonEntity=Entity)
_module("homeassistant.components.zeroconf", async_get_async_instance=AsyncMock())
sys.modules["homeassistant.components"].zeroconf = sys.modules[
    "homeassistant.components.zeroconf"]
_module("zeroconf", IPVersion=MagicMock(V4Only="V4Only"),
        BadTypeInNameException=type("BadTypeInNameException", (Exception,), {}))
_module("zeroconf.asyncio", AsyncServiceInfo=MagicMock())
_module("homeassistant.components.climate", ClimateEntity=Entity,
        ClimateEntityFeature=IntFlag("ClimateEntityFeature", "TARGET_TEMPERATURE PRESET_MODE"),
        HVACMode=MagicMock(), PRESET_BOOST="boost", PRESET_NONE="none")
_module("homeassistant.components.sensor", SensorEntity=Entity, SensorDeviceClass=MagicMock())
_module("homeassistant.config_entries", ConfigEntry=ConfigEntry, ConfigFlow=ConfigFlow,
        ConfigSubentryFlow=ConfigSubentryFlow, SOURCE_USER="user",
        FlowType=MagicMock(CONFIG_SUBENTRIES_FLOW="config_subentries_flow"))
sys.modules["homeassistant"].config_entries = sys.modules["homeassistant.config_entries"]
_module("homeassistant.const", ATTR_TEMPERATURE="temperature", CONF_HOST="host",
        CONF_NAME="name",
        PERCENTAGE="%", UnitOfTemperature=MagicMock(CELSIUS="°C"), UnitOfTime=MagicMock(),
        ATTR_UNIT_OF_MEASUREMENT="unit_of_measurement")
_module("homeassistant.core", HomeAssistant=object, callback=lambda function: function)
_module("homeassistant.exceptions", HomeAssistantError=HomeAssistantError,
        ConfigEntryNotReady=ConfigEntryNotReady)
_module("homeassistant.helpers")
_module("homeassistant.helpers.aiohttp_client", async_get_clientsession=MagicMock())
_module("homeassistant.helpers.config_validation", time="time", weekdays="weekdays",
        boolean="boolean", config_entry_only_config_schema=lambda domain: domain)
_module("homeassistant.helpers.service", async_register_platform_entity_service=MagicMock())
for _name in ("config_validation", "service"):
    setattr(sys.modules["homeassistant.helpers"], _name,
            sys.modules[f"homeassistant.helpers.{_name}"])
_module("homeassistant.helpers.device_registry", async_get=MagicMock())
sys.modules["homeassistant.helpers"].device_registry = sys.modules[
    "homeassistant.helpers.device_registry"]
_module("homeassistant.helpers.entity_registry", async_get=MagicMock(),
        async_get_effective_area_id=lambda hass, entry: entry.area,
        async_get_legacy_friendly_name=lambda hass, entry: entry.legacy_name)
sys.modules["homeassistant.helpers"].entity_registry = sys.modules[
    "homeassistant.helpers.entity_registry"]
_module("homeassistant.helpers.entity", DeviceInfo=DeviceInfo, EntityCategory=MagicMock())
_module("homeassistant.helpers.selector", SelectSelectorMode=MagicMock(),
        EntityFilterSelectorConfig=dict, EntitySelectorConfig=dict,
        EntitySelector=lambda config: config,
        SelectOptionDict=dict, SelectSelectorConfig=dict, SelectSelector=lambda config: config)
_module("homeassistant.helpers.update_coordinator", CoordinatorEntity=CoordinatorEntity,
        DataUpdateCoordinator=DataUpdateCoordinator, UpdateFailed=UpdateFailed)


class TemperatureConverter:
    @staticmethod
    def convert(value, unit, to_unit):
        if unit not in ("°C", "°F"):
            raise HomeAssistantError(f"{unit} is no temperature")
        return value if unit == to_unit else (value - 32) / 1.8


_module("homeassistant.util")
_module("homeassistant.util.unit_conversion", TemperatureConverter=TemperatureConverter)
