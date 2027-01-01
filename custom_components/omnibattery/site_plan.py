"""Shared battery/vehicle planning. Pure, timezone-aware, no HA or I/O."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from math import isfinite

QUARTER = 900
PHASE_CHOICES = ("l1", "l2", "l3", "l1+l2", "l1+l3", "l2+l3", "l1+l2+l3")


def value(x) -> float | None:
    try:
        n = float(x)
        return n if isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None


def stamp(x, zone) -> float:
    d = x if isinstance(x, datetime) else datetime.fromisoformat(x)
    return (d if d.tzinfo else d.replace(tzinfo=zone)).timestamp()


def next_window(now: datetime, start: str, departure: str) -> tuple[float, float]:
    """The next departure in local time. Arithmetic within the window uses UTC seconds."""
    a, b = time.fromisoformat(start), time.fromisoformat(departure)
    if a == b or a.tzinfo or b.tzinfo:
        raise ValueError("Invalid charging window")
    day = now.date()
    end = datetime.combine(day, b, now.tzinfo)
    if end.timestamp() <= now.timestamp():
        end += timedelta(days=1)
    first = datetime.combine(end.date() - timedelta(days=int(a > b)), a, now.tzinfo)
    return first.timestamp(), end.timestamp()


@dataclass(frozen=True)
class Period:
    start: float
    end: float
    price: float | None

    def hours(self):
        return (self.end - self.start) / 3600


def parse_curve(rows: Iterable, zone) -> list[Period]:
    """Reject ambiguous units upstream. Ignore broken slots, never treat missing as free."""
    result = set()
    for row in rows:
        try:
            if isinstance(row, dict):
                a, b, p = row["start"], row["end"], row.get("value", row.get("price"))
            else:
                a, b, p = row.start, row.end, row.price
            x, y, rate = stamp(a, zone), stamp(b, zone), value(p)
            if rate is not None and 0 < y - x <= 3600:
                result.add(Period(x, y, rate))
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OSError,
            OverflowError,
        ):
            continue
    return sorted(result, key=lambda x: x.start)


def tariff(curve: list[Period], start: float, end: float) -> float | None:
    rates = {r.price for r in curve if r.start <= start and r.end >= end}
    return rates.pop() if len(rates) == 1 else None


@dataclass(frozen=True)
class Plan:
    slots: tuple[Period, ...]
    ready: bool
    known_prices: bool
    shortfall: float
    cost: float | None
    reference: float | None
    due: bool


def cost(slots, kw, target):
    total = 0.0
    for s in slots:
        if target <= 1e-8:
            break
        if s.price is None:
            return None
        add = min(target, s.hours() * kw)
        total += add * s.price
        target -= add
    return round(total, 5) if target <= 1e-8 else None


def plan(
    now,
    window,
    remaining,
    kw,
    prices,
    *,
    busy=(),
    priority="car",
    late_without_prices=False,
    running=False,
) -> Plan:
    """Reserve time for the requested AC energy. Prefer continuity on equal prices.

    Unknown prices are never compared as zero. Delay until publication, unless
    the user opted into departure-first charging when there is no slack.
    """
    if not isfinite(kw) or kw <= 0 or not isfinite(remaining) or remaining < 0:
        raise ValueError("Invalid energy or available power")
    a, b = window
    t = max(now, a)
    if not 0 < b - a <= 26 * 3600:
        raise ValueError("Invalid schedule")
    rows = []
    while t < b:
        end = min((int(t) // QUARTER + 1) * QUARTER, b)
        rows.append(Period(t, end, tariff(prices, t, end)))
        t = end
    available = sum(s.hours() for s in rows) * kw
    urgent = available < remaining + kw * 0.25
    complete = all(s.price is not None for s in rows)

    # Start with published prices only. An optional deadline takes precedence.
    def key(s):
        contested = priority == "battery" and any(
            x < s.end and y > s.start for x, y in busy
        )
        return (
            not (running and s.start == now),
            contested,
            s.price is None,
            s.price or 0,
            s.start,
        )

    selected = []
    left = remaining
    for slot in sorted(rows, key=key):
        if left <= 0.005:
            break
        if slot.price is None and not (late_without_prices and urgent):
            continue
        selected.append(slot)
        left -= kw * slot.hours()
    selected.sort(key=lambda s: s.start)
    return Plan(
        tuple(selected),
        left <= 0.005,
        complete,
        max(0.0, left),
        cost(selected, kw, remaining),
        cost(rows, kw, remaining),
        bool(selected and selected[0].start <= now < selected[0].end),
    )


def reserve_grid(intervals, slots, kw, zone):
    """Add the car to physical import, without creating household battery demand."""
    if not slots or not kw:
        return intervals
    result = []
    for item in intervals:
        a, b = stamp(item.start, zone), stamp(item.end, zone)
        hours = sum(max(0.0, min(b, s.end) - max(a, s.start)) for s in slots) / 3600
        if hours <= 0:
            result.append(item)
            continue
        load = hours * kw
        house, sun, permitted = item.optimizer_flow or (
            item.grid_load_kwh,
            item.solar_kwh,
            max(0.0, item.consumption_kwh - item.solar_kwh),
        )
        # The EV consumes PV surplus first. The legacy allocator sees the
        # remaining surplus and a grid-only load, not a second house.
        solar_to_ev = min(load, max(0.0, item.solar_kwh - item.grid_load_kwh))
        result.append(
            replace(
                item,
                house_load_kwh=item.grid_load_kwh + load - solar_to_ev,
                solar_kwh=item.solar_kwh - solar_to_ev,
                optimizer_flow=(
                    house + load,
                    sun,
                    min(permitted, max(0.0, house - sun)),
                ),
            )
        )
    return result


class MeterCheck:
    """Qualify two independent, synchronous meter streams before automatic failover."""

    def __init__(self):
        self.matches = 0
        self.misses = 0
        self.previous = (0.0, 0.0)
        self.last_good = 0.0
        self.since = 0.0
        self.fallback = False
        self.agreed = False
        self.delta = None
        self.low = self.high = None

    def decide(self, now, main, backup, allow, tolerance):
        # Samples are tuples of (signed watts, HA publication timestamp).
        self.delta = None
        if not allow:
            self.fallback = False
        if backup is None:
            self.agreed = self.fallback = False
            self.matches = self.misses = 0
            return False
        if main is None:
            self.matches = 0
            if not self.fallback:
                self.fallback = bool(
                    allow and self.agreed and 0 <= now - self.last_good <= 35
                )
            self.fallback = self.fallback and allow and 0 <= now - self.last_good <= 600
            if not self.fallback:
                self.agreed = False
            return self.fallback
        if abs(main[1] - backup[1]) > 4:
            self.agreed = self.fallback = False
            self.matches = 0
            return False
        self.delta = round(main[0] - backup[0], 1)
        if main[1] > self.previous[0] and backup[1] > self.previous[1]:
            self.previous = main[1], backup[1]
            if abs(self.delta) > tolerance:
                self.misses += 1
                self.agreed = self.fallback = False
                self.matches = 0
            else:
                if not self.matches or now - self.last_good > 20:
                    self.since = now
                    self.low = self.high = main[0]
                    self.matches = 0
                self.low, self.high = min(self.low, main[0]), max(self.high, main[0])
                self.matches += 1
                self.misses = 0
                self.last_good = now
                self.agreed = (
                    self.matches >= 6
                    and now - self.since >= 25
                    and self.high - self.low >= max(250, tolerance * 2)
                )
                if self.matches >= 3:
                    self.fallback = False
        return self.fallback and allow
