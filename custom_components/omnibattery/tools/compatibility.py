"""Read-only contract diagnostics for OmniBattery 3.0.0 (timeline schema 1)."""

import json
from collections.abc import Mapping

TESTED_VERSION = "3.0.0"
SERIES = (
    "solar_actual_kwh",
    "consumption_actual_kwh",
    "solar_actual_coverage_s",
    "consumption_actual_coverage_s",
    "actual_coverage_s",
    "solar_forecast_kwh",
    "consumption_forecast_kwh",
)
OPERATIONS = (
    "actual_action_mask",
    "planned_action_mask",
    "planned_source",
    "actual_soc_pct",
    "planned_soc_pct",
    "actual_charge_to_battery_kwh",
    "actual_discharge_from_battery_kwh",
)
PROJECTION = (
    "start",
    "end",
    "action_mask",
    "soc_end_pct",
    "solar_kwh",
    "consumption_kwh",
    "grid_to_battery_kwh",
    "solar_to_battery_kwh",
    "discharge_from_battery_kwh",
)


def installed_version(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("version") if data.get("domain") == "omnibattery" else None
    except (OSError, ValueError, AttributeError):
        return None


def timeline_contract(attrs):
    """An empty future projection is not a schema error; it may not be published yet."""
    attrs = attrs or {}
    missing = []
    if attrs.get("schema_version") != 1:
        missing.append("schema_version=1")
    if attrs.get("interval_minutes") != 15:
        missing.append("interval_minutes=15")
    for group, keys in (("series", SERIES), ("operations", OPERATIONS)):
        values = attrs.get(group)
        for key in keys:
            if not isinstance(values, Mapping) or not isinstance(
                values.get(key), (list, tuple)
            ):
                missing.append(group + "." + key)
    rows = attrs.get("extended_projection")
    fields = set()
    if isinstance(rows, (list, tuple)):
        for row in rows:
            if isinstance(row, Mapping):
                fields.update(row)
    else:
        missing.append("extended_projection")
    return {
        "timeline_contract_missing": missing,
        "projection_optional_missing": sorted(set(PROJECTION) - fields)
        if fields
        else [],
        "projection_published": bool(fields),
        "timeline_stale": attrs.get("stale") is True,
    }
