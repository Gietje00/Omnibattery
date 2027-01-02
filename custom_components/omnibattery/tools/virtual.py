"""Independent virtual fleet. Only snapshots and numbers enter this module."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from zoneinfo import ZoneInfo

from ..pricing import PriceSlot
from ..pricing.battery_model import BatteryModel, Quarter
from ..pricing.chronological import ChronologicalEvaluationRequest, EnergyInterval
from ..pricing.engine import PricingManager
from .checks import numeric
from .preview import Fleet, instant, split_forecast

MAX_GAP = 45
EPS = 1e-7


@dataclass(frozen=True)
class Settings:
    fleet: Fleet
    mode: str
    margin: float
    max_price: float | None
    min_price: float | None
    negative: bool

    @property
    def model(self):
        f = self.fleet
        return BatteryModel(
            f.capacity,
            f.efficiency,
            f.floor * f.capacity / 100,
            (f.maximum - f.floor) * f.capacity / 100,
        )


def price_map(raw, extra=0):
    """Expand actual UTC periods. No averaging, extending or filling a gap."""
    values = {}
    if numeric(extra) is None:
        return values
    for row in raw:
        try:
            t, u = (instant(row[k]) for k in ("start", "end"))
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        v = numeric(row.get("value"))
        length = (u - t).total_seconds()
        if length not in (900, 1800, 3600) or t.timestamp() % 900:
            # Even a partially overlapping malformed period makes a price ambiguous.
            for k in range(min(100, max(0, int(length // 900) + 2))):
                a = t.replace(
                    minute=t.minute // 15 * 15, second=0, microsecond=0
                ) + timedelta(minutes=15 * k)
                if a < u:
                    values[a] = None
            continue
        while t < u:
            values[t] = None if v is None or t in values else numeric(v + extra)
            t += timedelta(minutes=15)
    return values


def _flow(settings, energy, house, solar, hours, slot, *, p1=False, completed=None):
    """Single model for forecast and elapsed time. All powers below are AC."""
    f, model = settings.fleet, settings.model
    hold = not p1 and slot["hold"]
    target = None if p1 or slot["end"] == completed else slot["target"]
    q = Quarter(
        house_kwh=house,
        solar_kwh=solar,
        hours=hours,
        import_price=slot["price"],
        export_price=slot["sell"] or 0,
        grid_charge_allowed=target is not None,
        ceiling_kwh=f.ceiling * hours,
        charge_kwh=f.charge * hours,
        discharge_kwh=0 if hold else f.discharge * hours,
    )
    e = energy - model.floor_kwh
    to = None if target is None else target - model.floor_kwh
    charged, busy = (0, 0) if to is None else map(float, model.charge_phase(q, e, to))
    after, cost = model.normal_step(q, e, to)
    # A quota can finish before the interval ends. Account for both phases.
    left = float(after) - e - charged
    ac = charged / model.eff + (left / model.eff if left > 0 else left * model.eff)
    net = house - solar + ac
    grid_charge = max(0.0, charged / model.eff - max(0, solar - house) * busy)
    stored = float(after) + model.floor_kwh
    if grid_charge > EPS:
        action = "Netladen"
    elif ac > EPS:
        action = "Zonneladen"
    elif ac < -EPS:
        action = "Ontladen"
    elif house > solar + EPS and float(after) <= EPS:
        action = "Minimum"
    elif house > solar + EPS and hold:
        action = "Vasthouden"
    else:
        action = "Rust"
    return {
        "kwh": stored,
        "soc": 100 * stored / f.capacity,
        "action": action,
        "battery_kw": ac / hours,
        "grid_kw": net / hours,
        "grid_charge": grid_charge,
        "cost": None if slot["sell"] is None and net < -EPS else float(cost),
        "complete": to is not None and e + charged >= to - EPS,
    }


def _why(row, cfg):
    act = row["action"]
    if act == "Netladen":
        if row["price"] < 0:
            return "Negatief inkooptarief"
        return "Nu laden voor duurdere uren"
    if act == "Vasthouden":
        if cfg.min_price is not None and row["price"] <= cfg.min_price:
            return "Onder de ontlaadgrens"
        return "Voorraad bewaren voor duurdere uren"
    return {
        "Zonneladen": "Zon levert meer dan het huis vraagt",
        "Minimum": "Ondergrens bereikt",
        "Ontladen": "Netafname beperken",
        "Rust": "Geen ruimte of geen vraag",
    }[act]


def _blocks(rows, cfg):
    blocks = []
    for row in rows:
        reason = _why(row, cfg)
        if not blocks or (blocks[-1]["action"], blocks[-1]["reason"]) != (
            row["action"],
            reason,
        ):
            blocks.append(
                {
                    "start": row["start"],
                    "action": row["action"],
                    "reason": reason,
                    "low": row["price"],
                    "high": row["price"],
                    "net_kwh": 0.0,
                }
            )
        b = blocks[-1]
        b.update(
            end=row["end"],
            soc=row["soc"],
            kwh=row["kwh"],
            low=min(b["low"], row["price"]),
            high=max(b["high"], row["price"]),
            net_kwh=b["net_kwh"] + row["grid_charge"],
        )
    return blocks


def forecast(now, zone, timeline, cfg, buy, sell, energy, p1_energy, completed=None):
    """Project both virtual stores. Never read a real plan or a switch state."""
    now = instant(now)
    z = ZoneInfo(zone)
    rows = split_forecast(timeline, now, z, truncate=True)
    intervals, slots = [], []
    f, model = cfg.fleet, cfg.model
    for a, b, load, pv in rows:
        if buy.get(a) is None:
            break
        t = max(now, a)
        part = (b - t).total_seconds() / 900
        home, sun = load * part, pv * part
        intervals.append(EnergyInterval(t, b, home, sun))
        slots.append(PriceSlot(a, b, buy[a]))
    if not slots:
        raise ValueError("Geen eenduidige inkoopprijs voor het huidige kwartier.")
    until = slots[-1].end
    missing = len(slots) < len(rows)
    data = tuple(
        i.with_battery_idle()
        if cfg.min_price is not None
        and s.price <= cfg.min_price
        and i.consumption_kwh > i.solar_kwh
        else i
        for i, s in zip(intervals, slots)
    )
    usable = energy - model.floor_kwh
    req = ChronologicalEvaluationRequest(
        now=now,
        horizon_end=until,
        intervals=data,
        price_slots=tuple(s for s in slots if s.end.isoformat() != completed),
        price_curve=tuple(slots),
        total_required_kwh=max(
            0, sum(i.consumption_kwh - i.solar_kwh for i in data) - usable
        ),
        effective_power_kw=min(f.charge, f.ceiling),
        discharge_kw=f.discharge,
        grid_ceiling_kw=f.ceiling,
        usable_initial_kwh=usable,
        headroom_kwh=model.cap - usable,
        fleet_capacity_kwh=f.capacity,
        fleet_soc_pct=100 * energy / f.capacity,
        import_value_efficiency=f.efficiency,
        import_value_margin=cfg.margin,
        max_price_threshold=cfg.max_price,
        negative_price_charging=cfg.negative,
        export_prices={
            s.start: sell[s.start] for s in slots if sell.get(s.start) is not None
        },
        required_from_deadlines=True,
        grid_carries_load_while_charging=True,
        hold_allowed=True,
        optimizer_mode=cfg.mode,
    )
    plan = PricingManager.evaluate_dynamic_pricing_plan(req).plan
    if (
        plan.optimizer_variant not in ("legacy", "improved")
        or plan.sales
        or plan.room_sales
    ):
        raise ValueError("De prijsplanner gaf geen bruikbaar virtueel plan.")
    quotas = {a.slot: a for a in plan.allocations}
    out = []
    start_kwh, p1_start = energy, p1_energy
    for i, s in zip(intervals, slots):
        allocation = quotas.get(s)
        target = None
        if (
            allocation
            and s.end.isoformat() != completed
            and (cfg.max_price is None or s.price <= cfg.max_price)
        ):
            quota = allocation.planned_battery_kwh
            if allocation.to_slot_end:
                quota += f.capacity * req.soc_resolution_pct / 100
            target = (
                float(model.slot_target(energy - model.floor_kwh, quota))
                + model.floor_kwh
            )
        duration = (i.end - i.start).total_seconds() / 3600
        row = {
            "start": i.start.isoformat(),
            "end": i.end.isoformat(),
            "price": s.price,
            "sell": sell.get(s.start),
            "target": target,
            "hold": s in plan.holds
            or (cfg.min_price is not None and s.price <= cfg.min_price),
            "load_kw": i.consumption_kwh / duration,
            "solar_kw": i.solar_kwh / duration,
        }
        args = (i.consumption_kwh, i.solar_kwh, duration, row)
        live = _flow(cfg, energy, *args)
        other = _flow(cfg, p1_energy, *args, p1=True)
        energy, p1_energy = live["kwh"], other["kwh"]
        row.update(
            **live,
            p1=other["soc"],
            p1_kwh=p1_energy,
            p1_cost=other["cost"],
            p1_grid_kw=other["grid_kw"],
        )
        out.append(row)
    blocks = _blocks(out, cfg)
    reason = {
        "cheaper_to_import": "Rechtstreeks inkopen is voordeliger na laadverlies.",
        "price_threshold": "De prijzen liggen boven het ingestelde laadplafond.",
        "no_eligible_slots": "Geen toegestaan laadmoment binnen de bekende uren.",
    }.get(plan.reason)
    if not any(b["action"] == "Netladen" for b in blocks):
        if all(r["grid_kw"] <= EPS for r in out):
            reason = "De virtuele voorraad en de verwachte zon dekken het verbruik tot het einde van dit plan."
        elif not reason:
            reason = "De planner kiest binnen deze periode geen extra netlading."
    return {
        "intervals": out,
        "blocks": blocks,
        "generated": now.isoformat(),
        "until": until.isoformat(),
        "start_kwh": start_kwh,
        "p1_start": p1_start,
        "start_soc": 100 * start_kwh / f.capacity,
        "p1_start_soc": 100 * p1_start / f.capacity,
        "reason": reason,
        "limited": "prices"
        if missing
        else "forecast"
        if until.astimezone(z).date() <= now.astimezone(z).date() + timedelta(days=1)
        else None,
        "forecast_load": sum(i.consumption_kwh for i in intervals),
        "forecast_solar": sum(i.solar_kwh for i in intervals),
        "grid_charge": sum(r["grid_charge"] for r in out),
        "variant": plan.optimizer_variant,
    }


def initial(now, cfg):
    """Seed once. A later manual charge cannot top up the virtual battery."""
    f = cfg.fleet
    energy = f.capacity * f.soc / 100
    return {
        "since": now.isoformat(),
        "at": now.isoformat(),
        "capacity": f.capacity,
        "kwh": energy,
        "p1_kwh": energy,
    }


def validate_store(state, cfg):
    f = cfg.fleet
    if numeric(state.get("capacity")) != f.capacity:
        raise ValueError(
            "Accucapaciteit gewijzigd. De eerdere virtuele stand is bewaard."
        )
    for key in ("kwh", "p1_kwh"):
        energy = numeric(state.get(key))
        if energy is None or not 0 <= energy <= f.capacity:
            raise ValueError("Controleer de opgeslagen virtuele accustand.")
        if (
            not cfg.model.floor_kwh - EPS
            <= energy
            <= cfg.model.floor_kwh + cfg.model.cap + EPS
        ):
            raise ValueError("De virtuele stand ligt buiten de ingestelde accugrenzen.")


def _day(state, now, zone):
    day = now.astimezone(zone).date().isoformat()
    if state.get("day") != day:
        state.update(
            day=day,
            history=[],
            seconds=0.0,
            missing=0.0,
            load=0.0,
            solar=0.0,
            charged=0.0,
            discharged=0.0,
            imported=0.0,
            exported=0.0,
            cost=0.0,
            p1_cost=0.0,
            p1_import=0.0,
            p1_export=0.0,
        )


def advance(state, now, zone, cfg, previous, reading):
    """Apply only previously published decisions, never future hindsight.

    No integration through a restart, stale input or lost tick. Split at
    tariff boundaries, keeping the absolute SOC quota for the whole slot.
    """
    validate_store(state, cfg)
    then = instant(state["at"])
    if then > now:
        raise ValueError("De klok loopt achter op de vorige meting.")
    state = dict(state)
    _day(state, now, zone)
    day_start = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    state["at"] = now.isoformat()
    state.pop("current", None)
    seconds = (now - then).total_seconds()
    missing = (now - max(then, instant(day_start))).total_seconds()
    if previous and reading is not None and 0 < seconds <= MAX_GAP:
        actions, last_load, last_solar = previous
        home = (reading[0] + last_load) / 2
        solar = (reading[1] + last_solar) / 2
        for slot in actions[:2]:
            if then >= now or instant(slot["start"]) > then:
                break
            stop = min(now, instant(slot["end"]))
            if stop <= then:
                continue
            h = (stop - then).total_seconds() / 3600
            params = home * h, solar * h, h, slot
            live = _flow(cfg, state["kwh"], *params, completed=state.get("completed"))
            if live["complete"]:
                state["completed"] = slot["end"]
            other = _flow(cfg, state["p1_kwh"], *params, p1=True)
            state.update(kwh=live["kwh"], p1_kwh=other["kwh"])
            if then >= instant(day_start):
                state["seconds"] += h * 3600
                missing -= h * 3600
                state["load"] += home * h
                state["solar"] += solar * h
                state["charged"] += max(0, live["battery_kw"]) * h
                state["discharged"] += max(0, -live["battery_kw"]) * h
                for flow, key in ((live, "cost"), (other, "p1_cost")):
                    state[key] = (
                        state[key] + flow["cost"]
                        if state[key] is not None and flow["cost"] is not None
                        else None
                    )
                state["imported"] += max(0, live["grid_kw"]) * h
                state["exported"] += max(0, -live["grid_kw"]) * h
                state["p1_import"] += max(0, other["grid_kw"]) * h
                state["p1_export"] += max(0, -other["grid_kw"]) * h
            then = stop
    state["missing"] += max(0, missing)
    return state


def present(state, now, cfg, reading, row):
    """Instantaneous virtual AC power, not a second integration step."""
    h = 1 / 3600
    home, solar = reading
    args = home * h, solar * h, h, row
    live = _flow(cfg, state["kwh"], *args, completed=state.get("completed"))
    base = _flow(cfg, state["p1_kwh"], *args, p1=True)
    view = {
        "action": live["action"],
        "kw": live["battery_kw"],
        "grid": live["grid_kw"],
        "p1_grid": base["grid_kw"],
        "price": row["price"],
        "home": home,
        "pv": solar,
        "soc": 100 * state["kwh"] / cfg.fleet.capacity,
        "p1_soc": 100 * state["p1_kwh"] / cfg.fleet.capacity,
    }
    point = {
        "end": now.isoformat(),
        "soc": view["soc"],
        "p1": view["p1_soc"],
        "kwh": state["kwh"],
        "gap": state["missing"],
    }
    history = list(state["history"])
    if history and int(instant(history[-1]["end"]).timestamp() // 900) == int(
        now.timestamp() // 900
    ):
        history.pop()
    history.append(point)
    state["history"] = history[-100:]
    return view
