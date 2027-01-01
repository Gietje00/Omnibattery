"""Independent, conservative outage detection. No battery commands."""

from dataclasses import dataclass, field
from math import isfinite


def numeric(value):
    try:
        n = float(value)
        return n if isfinite(n) else None
    except (ValueError, TypeError):
        return None


@dataclass
class Outage:
    active: bool = False
    known: bool = False
    candidate: bool | None = None
    since: float = 0
    started: str | None = None
    levels: set = field(default_factory=set)

    def observe(self, signal, now, delay, recovery, soc=None, thresholds=()):
        """Monotonic clock; None is communication failure, never an outage."""
        events = []
        if signal is None:
            self.known = False
            self.candidate = None
            return events
        self.known = True
        if signal == self.active:
            self.candidate = None
        else:
            if self.candidate is not signal:
                self.candidate = signal
                self.since = now
            if now - self.since >= (delay if signal else recovery):
                self.active = signal
                self.candidate = None
                if signal:
                    self.levels.clear()
                    events.append("start")
                else:
                    events.append("recovery")
        # Never shed new loads on an ambiguous or recovering source.
        if self.active and signal is True:
            value = numeric(soc)
            if value is not None and 0 <= value <= 100:
                for key, limit in sorted(thresholds, key=lambda x: -x[1]):
                    if value <= limit and key not in self.levels:
                        self.levels.add(key)
                        events.append(key)
        return events


def grid_signal(state, down):
    if state not in ("on", "off") or down not in ("on", "off"):
        return None
    return state == down


def estimate_hours(stored, capacity, floor, power, power_unit):
    vals = [numeric(x) for x in (stored, capacity, floor, power)]
    if any(v is None for v in vals):
        return None
    s, c, f, p = vals
    if not (c > 0 and 0 <= f <= 100 and 0 <= s <= c * 1.05 and p > 0):
        return None
    if power_unit == "W":
        p /= 1000
    elif power_unit != "kW":
        return None
    # Usable stored energy, not a guarantee of AC runtime.
    return round(max(0, s - c * f / 100) / p, 2)
