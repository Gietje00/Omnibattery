"""Read-only, instantaneous battery flow. AC output can include solar passthrough."""

import re
from dataclasses import dataclass

from ..drivers.registry import LEGACY_PACK_SENSOR as PACK
from ..drivers.registry import LEGACY_PV_SENSORS as PV_FALLBACKS
from .checks import numeric
from .installation import legacy_pack_active
from .setup_checks import source_id

CELL = "sensor.omnibattery_system_battery_cell_power"
AC_IN = "sensor.omnibattery_system_charge_power"
AC_OUT = "sensor.omnibattery_system_discharge_power"
SOC = "sensor.omnibattery_system_soc"
MODE = "sensor.omnibattery_integration_status"
PV_SOURCE = "input_text.omni_tools_pv_source"
DEADBAND_W = 10

STATUS = "sensor.omni_tools_accustatus"
CHARGE = "sensor.omni_tools_accu_laden"
DISCHARGE = "sensor.omni_tools_accu_ontladen"


def watts(state):
    """Normalise power only. Do not silently convert missing data or energy to zero."""
    if state is None:
        return None
    value = numeric(state.state)
    unit = state.attributes.get("unit_of_measurement")
    if value is None or unit not in ("W", "kW", None):
        return None
    return numeric(value * 1000) if unit == "kW" else value


def pv_sources(hass):
    """Use one live source at a time, never add two readings of the same panels."""
    source = source_id(hass, "pv")
    if source in (
        CHARGE,
        DISCHARGE,
        STATUS,
        PACK,
        CELL,
        AC_IN,
        AC_OUT,
    ) or not re.fullmatch(r"sensor\.[a-z0-9_]+", source):
        return PV_FALLBACKS
    return tuple(dict.fromkeys((source, *PV_FALLBACKS)))


def cell_power(hass):
    """The Zendure pack is signed (+ charge). Never substitute inverter output."""
    for entity_id in (
        (PACK, CELL)
        if legacy_pack_active(hass)
        else (CELL, "sensor.omni_tools_celvermogen")
    ):
        value = watts(hass.states.get(entity_id))
        if value is not None:
            return value if abs(value) > DEADBAND_W else 0.0, entity_id
    return None, None


@dataclass(frozen=True)
class Flow:
    status: str | None
    watts: float | None = None
    solar_source: str | None = None


def flow_status(hass, cell):
    get = hass.states.get
    soc = get(SOC)
    percent = numeric(soc.state) if soc is not None else None
    if cell is None or percent is None or not 0 <= percent <= 100:
        return Flow(None)
    if cell > 0:
        return Flow("Laden", cell)
    if cell < 0:
        return Flow("Ontladen", -cell)

    # A quiet pack alone is insufficient. Verify PV and AC direction, not a
    # fixed SOC limit (e.g. passthrough can already be active at 97%).
    incoming, outgoing = watts(get(AC_IN)), watts(get(AC_OUT))
    if (
        legacy_pack_active(hass)
        and incoming is not None
        and 0 <= incoming <= DEADBAND_W
        and outgoing is not None
        and outgoing > DEADBAND_W
    ):
        for entity_id in pv_sources(hass):
            pv = watts(get(entity_id))
            if pv is not None and pv >= 0:
                if pv > DEADBAND_W:
                    return Flow("Accu omzeild", pv, entity_id)
                break  # zero on the configured sensor is a valid measurement
    mode = get(MODE)
    if mode is not None and mode.state == "price_reserve_hold":
        return Flow("Vasthouden")
    return Flow("In rust")
