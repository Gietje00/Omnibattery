"""Shared plain device metadata, independent of HA Entity descriptors."""

from homeassistant.helpers.device_registry import DeviceInfo
from . import DOMAIN, VERSION


def management_device_info() -> DeviceInfo:
    """Return a fresh mapping; never read another Entity's _attr descriptor."""
    return DeviceInfo(
        identifiers={(DOMAIN, "management")},
        name="OmniBattery Energiecentrum",
        manufacturer="OmniBattery Tools",
        model="Energiearchief en beheer",
        sw_version=VERSION,
    )
