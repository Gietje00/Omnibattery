"""Cross-check a Growatt total only when the matching string readings agree."""

import math


def night_residual(hass, entity):
    """Distinguish phantom production from missing telemetry, without editing the meter."""
    if not (
        isinstance(entity, str)
        and entity.startswith("sensor.growatt_")
        and entity.endswith("_total_power")
    ):
        return False

    def power(name):
        s = hass.states.get(name)
        if not s or s.attributes.get("restored"):
            return None
        if s.attributes.get("unit_of_measurement") not in ("W", "kW"):
            return None
        return float(s.state)

    try:
        sun = hass.states.get("sun.sun")
        if not sun or sun.state != "below_horizon" or sun.attributes.get("restored"):
            return False
        if not float(sun.attributes["elevation"]) <= -6:
            return False
        total = power(entity)
        stem = entity.removesuffix("_total_power")
        return (
            total is not None
            and math.isfinite(total)
            and total > 0
            and all(power(f"{stem}_pv{n}_power") == 0 for n in (1, 2))
        )
    except (ValueError, KeyError, TypeError):
        return False
