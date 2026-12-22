"""Finds the Shelly devices on the network that can be a gateway, using mDNS."""
from __future__ import annotations

import asyncio
import re

from zeroconf import BadTypeInNameException, IPVersion
from zeroconf.asyncio import AsyncServiceInfo

from homeassistant.components import zeroconf

SERVICE_TYPE = "_shelly._tcp.local."
TYPE_PTR, CLASS_IN = 12, 1
REQUEST_TIMEOUT_MS = 3000
MIN_GENERATION = 3
MIN_FIRMWARE = (2, 3)


def firmware_supported(version: str | None) -> bool:
    """The BLE GATT client was added in 2.3.0. Its beta versions have it too."""
    match = re.match(r"(\d+)\.(\d+)", version or "")
    return match is not None and tuple(map(int, match.groups())) >= MIN_FIRMWARE


def _suitable(info: AsyncServiceInfo) -> bool:
    generation = info.decoded_properties.get("gen") or ""
    return (generation.isdecimal() and int(generation) >= MIN_GENERATION
            and firmware_supported(info.decoded_properties.get("ver")))


async def find_gateways(hass) -> dict[str, tuple[list[str], str]]:
    """Return addresses and label of each suitable device by announced name in lowercase.

    The name is the device ID, unless the user has given the device another one.
    Home Assistant always listens for Shelly devices, even if the official Shelly
    integration is not set up. So this reads what is already known, and asks the
    network only for suitable devices whose address has expired.
    """
    zc = (await zeroconf.async_get_async_instance(hass)).zeroconf
    names = {record.alias
             for record in zc.cache.async_all_by_details(SERVICE_TYPE, TYPE_PTR, CLASS_IN)}

    async def look_up(name: str) -> AsyncServiceInfo | None:
        try:
            info = AsyncServiceInfo(SERVICE_TYPE, name)
        except BadTypeInNameException:  # announced by some devices, ignored by Home Assistant too
            return None
        if not info.load_from_cache(zc) and (not info.properties or _suitable(info)):
            await info.async_request(zc, REQUEST_TIMEOUT_MS)
        return info

    gateways = {}
    for info in filter(None, await asyncio.gather(*map(look_up, names))):
        addresses = info.parsed_addresses(IPVersion.V4Only)
        if not addresses or not _suitable(info):
            continue
        name = info.get_name()
        properties = info.decoded_properties
        gateways[name.lower()] = (
            addresses, f"{name} ({addresses[0]}, Gen{properties['gen']}, {properties['ver']})")
    return gateways
