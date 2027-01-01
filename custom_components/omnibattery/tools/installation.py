"""Read the configured installation without accessing credentials or writing controls."""

from datetime import datetime, timezone

from ..drivers.registry import DEFAULT_BRAND, supports_legacy_pack
from .checks import numeric
from .setup_checks import SOURCES, source_id

TARIFFS = ("omni_allin_opslag", "omni_export_aftrek", "omni_export_btw_factor")
DERIVED = {"sensor.omnibattery_inkoopprijs", "sensor.omnibattery_terugleverprijs"}


def entries(hass):
    manager = getattr(hass, "config_entries", None)
    return list(manager.async_entries("omnibattery")) if manager else []


def legacy_pack_active(hass):
    devices = [b for e in entries(hass) for b in e.data.get("batteries", [])]
    return not devices or (
        len(devices) == 1 and supports_legacy_pack(devices[0].get("brand"))
    )


def sources(hass):
    """Offer suggestions only if there is just one unambiguous alternative."""
    current = {key: source_id(hass, key) for key in SOURCES}
    configs = entries(hass)
    if len(configs) != 1:
        return current
    config = {**configs[0].data, **configs[0].options}
    for key, field in (
        ("grid", "consumption_sensor"),
        ("pv", "solar_production_sensor"),
        ("price", "price_sensor"),
    ):
        old = hass.states.get("input_text.omni_tools_" + key + "_source")
        if old and old.state.startswith("sensor."):
            continue
        entity = config.get(field)
        if key == "price" and not valid_price(hass, entity):
            possible = [
                s.entity_id
                for s in hass.states.async_all("sensor")
                if s.attributes.get("raw_today") and valid_price(hass, s.entity_id)
            ]
            entity = possible[0] if len(possible) == 1 else None
        if entity and hass.states.get(entity):
            current[key] = entity
    return current


def valid_price(hass, entity):
    if not entity or entity in DERIVED:
        return False
    s = hass.states.get(entity)
    if not s or numeric(s.state) is None:
        return False
    a = s.attributes
    raw = a.get("raw_today")
    return (
        a.get("price_in_cents") is not True
        and (
            a.get("unit_of_measurement") in SOURCES["price"][1]
            or (a.get("price_in_cents") is False and a.get("unit") == "kWh")
        )
        and isinstance(raw, list)
        and bool(raw)
        and all(
            isinstance(r, dict)
            and r.get("start")
            and r.get("end")
            and numeric(r.get("value")) is not None
            for r in raw
        )
    )


def describe(hass):
    """Use the current controller's read-only data, never invoke a control cycle."""
    rows, phases = [], []
    now = datetime.now(timezone.utc)
    for entry in entries(hass):
        data = entry.data
        controller = (
            hass.data.get("omnibattery", {}).get(entry.entry_id, {}).get("controller")
        )
        units = list(getattr(controller, "coordinators", ()))
        configured = data.get("batteries", [])
        for i, config in enumerate(configured):
            name = config.get("name")
            unit = next((u for u in units if u.name == name), None)
            if not name and len(units) == len(configured) - i:
                unit = units[0]
            online = bool(unit and unit.is_available and unit.data)
            data_now = unit.data if online else {}
            get_power = getattr(controller, "_coordinator_delivered_power", None)
            watts = numeric(get_power(unit)) if online and get_power else None
            soc = numeric(data_now.get("battery_soc"))
            capacity = numeric(data_now.get("battery_total_energy"))
            rows.append(
                dict(
                    name=str(name or getattr(unit, "name", f"Accu {i + 1}")),
                    brand=str(
                        getattr(unit, "brand", config.get("brand", DEFAULT_BRAND))
                    ),
                    model=str(
                        getattr(
                            unit, "battery_version", config.get("battery_version", "")
                        )
                    ),
                    phase=str(
                        getattr(unit, "phase", None)
                        or config.get("battery_phase")
                        or "–"
                    ).upper(),
                    online=online,
                    floor=numeric(getattr(unit, "min_soc", config.get("min_soc"))),
                    ceiling=numeric(getattr(unit, "max_soc", config.get("max_soc"))),
                    charge_w=numeric(
                        getattr(
                            unit,
                            "configured_max_charge_power",
                            config.get("max_charge_power"),
                        )
                    ),
                    discharge_w=numeric(
                        getattr(
                            unit,
                            "configured_max_discharge_power",
                            config.get("max_discharge_power"),
                        )
                    ),
                    soc=round(soc, 1) if soc is not None and 0 <= soc <= 100 else None,
                    capacity_kwh=capacity if capacity and capacity > 0 else None,
                    ac_w=round(watts) if watts is not None else None,
                    cell_w=numeric(data_now.get("battery_power")),
                )
            )
            if unit:
                units.remove(unit)
        if data.get("three_phase_enabled"):
            for n in (1, 2, 3):
                sensor = data.get(f"phase_{n}_current_sensor")
                limit = numeric(data.get(f"phase_{n}_fuse_size"))
                state = hass.states.get(sensor) if sensor else None
                current = None
                if (
                    state
                    and state.attributes.get("unit_of_measurement") in ("A", "mA")
                    and not state.attributes.get("restored")
                ):
                    stamp = getattr(state, "last_reported", None) or state.last_updated
                    if stamp and 0 <= (now - stamp).total_seconds() <= 15:
                        current = numeric(state.state)
                        if current is not None:
                            current *= (
                                0.001
                                if state.attributes["unit_of_measurement"] == "mA"
                                else 1
                            )
                            if data.get("meter_inverted"):
                                current *= -1
                phases.append(
                    dict(
                        phase=f"L{n}",
                        current_a=current,
                        limit_a=limit,
                        margin_a=round(limit - abs(current), 2)
                        if current is not None and limit
                        else None,
                    )
                )
    total = sum(r["capacity_kwh"] or 0 for r in rows)
    return dict(
        batteries=rows,
        phases=phases,
        min_soc=max(r["floor"] for r in rows)
        if rows and all(r["floor"] is not None for r in rows)
        else None,
        online=sum(r["online"] for r in rows),
        capacity_kwh=round(total, 3)
        if rows and all(r["capacity_kwh"] for r in rows)
        else None,
    )
