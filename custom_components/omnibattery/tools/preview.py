"""Replay a detached timeline with and without prices. No HA or device handles."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from ..pricing import PriceSlot
from ..pricing.chronological import ChronologicalEvaluationRequest, EnergyInterval
from ..pricing.optimizer_comparison import _replay
from ..site_plan import PHASE_CHOICES, next_window
from .checks import numeric


@dataclass(frozen=True)
class Fleet:
    capacity: float
    soc: float
    floor: float
    maximum: float
    charge: float
    discharge: float
    ceiling: float
    efficiency: float


def instant(x):
    t = datetime.fromisoformat(x) if isinstance(x, str) else x
    if not isinstance(t, datetime) or t.tzinfo is None:
        raise ValueError("Tijdzone ontbreekt")
    return t.astimezone(UTC)


def split_forecast(timeline, now, zone, *, truncate=False):
    """Read energy, never reuse the active charge calendar or any old target."""
    local = now.astimezone(zone)
    if (
        timeline.get("stale")
        or not timeline.get("timeline_available")
        or timeline.get("local_date") != local.date().isoformat()
        or timeline.get("interval_minutes") != 15
        or not -5
        <= (now - instant(timeline.get("generated_at"))).total_seconds()
        <= 300
    ):
        raise ValueError("Wacht op een actuele kwartierprognose.")
    series = timeline.get("series") or timeline
    load, pv = (
        series.get("consumption_forecast_kwh") or (),
        series.get("solar_forecast_kwh") or (),
    )
    if len(load) != 96 or len(pv) != 96:
        raise ValueError("De kwartierprognose is onvolledig.")
    rows = []
    cursor = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
    q = timedelta(minutes=15)
    while cursor.astimezone(zone).date() == local.date():
        when = cursor.astimezone(zone)
        idx = when.hour * 4 + when.minute // 15
        rows.append((cursor, cursor + q, load[idx], pv[idx]))
        cursor += q
    for row in (timeline.get("extended_projection") or ())[:100]:
        if not isinstance(row, dict):
            break
        try:
            aligned = (
                instant(row.get("start")) == cursor
                and instant(row.get("end")) == cursor + q
            )
        except (ValueError, TypeError, OverflowError):
            aligned = False
        if not aligned:
            if truncate:
                break
            raise ValueError("Prognose van morgen sluit niet aan.")
        rows.append(
            (cursor, cursor + q, row.get("consumption_kwh"), row.get("solar_kwh"))
        )
        cursor += q
    for index, row in enumerate(rows):
        if any(numeric(v) is None or float(v) < 0 for v in row[2:]):
            if truncate and index:
                return [(a, b, float(h), float(p)) for a, b, h, p in rows[:index]]
            raise ValueError("Verbruik of zon ontbreekt in de prognose.")
    if not rows:
        raise ValueError("Verbruik of zon ontbreekt in de prognose.")
    return [(a, b, float(h), float(p)) for a, b, h, p in rows]


def prices(raw, rows, extra):
    """Reject wrong dates, overlaps, gaps and missing values. Negative prices are valid."""
    if numeric(extra) is None:
        return None
    periods = []
    try:
        for item in raw:
            a, b = instant(item["start"]), instant(item["end"])
            p = numeric(item["value"])
            if p is None or (b - a).total_seconds() not in (900, 1800, 3600):
                return None
            if a.minute % 15 or a.second or a.microsecond:
                return None
            periods.append((a, b, p + extra))
    except (TypeError, KeyError, ValueError, OverflowError):
        return None
    result = []
    for a, b, *_ in rows:
        hit = [p for start, end, p in periods if start <= a and b <= end]
        if len(hit) != 1:
            return None
        result.append(hit[0])
    return result


def extra_load(rows, rates, vehicle, target, now, zone):
    ev = [0.0] * len(rows)
    if not target:
        return ev, None
    if not rates:
        raise ValueError("Volledige prijzen nodig voor de proeflading.")
    if (
        vehicle.get("phases") not in PHASE_CHOICES
        or not 6 <= int(vehicle.get("amps", 0)) <= 32
    ):
        raise ValueError("Controleer de fasen en laadstroom van de auto.")
    start, stop = next_window(
        now.astimezone(zone), vehicle["start"], vehicle["departure"]
    )
    maximum = 230 * int(vehicle["amps"]) * len(vehicle["phases"].split("+")) / 1000
    # Gentle two-hour example, longer if the configured outlet requires it.
    n = max(8, ceil(target * 4 / maximum))
    windows = [
        i
        for i in range(len(rows) - n + 1)
        if rows[i][0] >= now
        and rows[i][0].timestamp() >= start
        and rows[i + n - 1][1].timestamp() <= stop
    ]
    if not windows or rows[-1][1].timestamp() < stop:
        raise ValueError("Geen volledig laadvenster tot vertrek in de prognose.")
    first = min(windows, key=lambda i: sum(rates[i : i + n]))
    ev[first : first + n] = [target / n] * n
    return ev, [rows[first][0].isoformat(), rows[first + n - 1][1].isoformat()]


def simulate(now, timezone_name, timeline, fleet, raw, extra, vehicle, target):
    """Only numeric input and detached copies reach the optimizer worker."""
    from ..pricing.engine import PricingManager

    z = ZoneInfo(timezone_name)
    now = instant(now)
    rows = split_forecast(timeline, now, z)
    rates = prices(raw, rows, extra)
    ev, window = extra_load(rows, rates, vehicle, target, now, z)
    if not (
        0 <= fleet.soc <= 100
        and 0 <= fleet.floor < fleet.maximum <= 100
        and 0 < fleet.efficiency <= 1
        and min(fleet.charge, fleet.discharge, fleet.capacity, fleet.ceiling) > 0
    ):
        raise ValueError("Controleer capaciteit, vermogens en accugrenzen.")
    loads = []
    slots = []
    for i, (a, b, home, sun) in enumerate(rows):
        fraction = (b - max(now, a)).total_seconds() / 900
        loads.append(
            EnergyInterval(max(a, now), b, home * fraction + ev[i], sun * fraction)
        )
        slots.append(PriceSlot(a, b, rates[i] if rates else 0.0))
    usable = max(0, fleet.soc - fleet.floor) * fleet.capacity / 100
    room = max(0, fleet.maximum - fleet.soc) * fleet.capacity / 100
    req = ChronologicalEvaluationRequest(
        now=now,
        horizon_end=rows[-1][1],
        intervals=tuple(loads),
        price_slots=tuple(slots),
        total_required_kwh=max(
            0, sum(i.consumption_kwh - i.solar_kwh for i in loads) - usable
        ),
        effective_power_kw=fleet.charge,
        discharge_kw=fleet.discharge,
        grid_ceiling_kw=fleet.ceiling,
        usable_initial_kwh=usable,
        headroom_kwh=room,
        fleet_capacity_kwh=fleet.capacity,
        fleet_soc_pct=fleet.soc,
        import_value_efficiency=fleet.efficiency,
        grid_carries_load_while_charging=True,
        required_from_deadlines=True,
        hold_allowed=True,
        negative_price_charging=False,
        optimizer_mode="legacy",
    )
    no_actions = SimpleNamespace(
        sales=(), room_sales=(), allocations=(), holds=(), exports=(), trajectory=()
    )
    base, error = _replay(req, no_actions)
    if error or len(base["slots"]) != len(rows):
        raise ValueError("De P1-proef is onvolledig.")
    priced = None
    if rates:
        plan = PricingManager.evaluate_dynamic_pricing_plan(req).plan
        if plan.optimizer_variant == "legacy":
            priced, error = _replay(req, plan)
        if not priced or error or len(priced["slots"]) != len(rows):
            raise ValueError("De prijsproef kon niet volledig worden doorgerekend.")
    out = []
    for i, r in enumerate((priced or base)["slots"]):
        delta = r["usable_end_kwh"] - r["usable_start_kwh"]
        action = (
            "Netladen"
            if r["stored_charge_kwh"] > 0.00001
            else "Zonneladen"
            if delta > 0.0001
            else "Ontladen"
            if delta < -0.0001
            else "Vasthouden"
        )
        out.append(
            {
                "start": r["start"],
                "end": r["end"],
                "p1": round(base["trajectory"][i + 1]["soc"], 1),
                "soc": round(priced["trajectory"][i + 1]["soc"], 1) if priced else None,
                "action": action,
                "car": round(ev[i], 3),
                "price": round(rates[i], 6) if rates else None,
                "net": round(r["stored_charge_kwh"], 4),
            }
        )
    blocks = []
    for r in out:
        action = r["action"] + (" + auto" if r["car"] else "")
        if not blocks or blocks[-1]["action"] != action:
            blocks.append({"action": action, "start": r["start"]})
        blocks[-1].update(end=r["end"], soc=r["soc"], p1=r["p1"])
    # Attribute the whole session to the grid only when there is no other
    # modeled source during any of its quarters. Never infer a split from P1.
    car_grid_only = bool(target and priced) and all(
        loads[i].solar_kwh == 0
        and r["usable_end_kwh"] >= r["usable_start_kwh"]
        and r["stored_charge_kwh"] == 0
        for i, r in enumerate(priced["slots"])
        if ev[i]
    )
    return {
        "intervals": out,
        "blocks": blocks,
        "with_prices": bool(priced),
        "start_soc": round(fleet.soc, 1),
        "generated": now.isoformat(),
        "until": out[-1]["end"],
        "ev_window": window,
        "ev_target": target,
        "ev_grid_only": car_grid_only,
        "efficiency": round(100 * fleet.efficiency, 1),
        "grid_stored_kwh": round(priced["stored_charge_kwh"], 2) if priced else None,
    }
