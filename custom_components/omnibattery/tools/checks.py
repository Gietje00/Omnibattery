"""Independent validation and diagnostics; does not rewrite measured history."""

from datetime import datetime, timedelta, timezone
from math import isfinite


def numeric(v):
    try:
        if isinstance(v, bool):
            return None
        n = float(v)
        return n if isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def validate_day(rows, day, zone):
    lo = datetime.combine(day, datetime.min.time(), tzinfo=zone).timestamp()
    hi = datetime.combine(
        day + timedelta(days=1), datetime.min.time(), tzinfo=zone
    ).timestamp()
    intervals = []
    invalid = 0
    for r in rows if isinstance(rows, list) else []:
        try:
            a = datetime.fromisoformat(r["start"])
            b = datetime.fromisoformat(r["end"])
            if a.tzinfo is None or b.tzinfo is None:
                raise ValueError()
            s, e = a.timestamp(), b.timestamp()
            if (
                s < lo
                or e > hi
                or e - s != 900
                or (s - lo) % 900
                or numeric(r["value"]) is None
            ):
                raise ValueError()
            intervals.append((s, e))
        except (ValueError, TypeError, KeyError, AttributeError):
            invalid += 1
    cursor = lo
    gaps = overlap = 0
    for s, e in sorted(intervals):
        if s > cursor:
            gaps += s - cursor
        if s < cursor:
            overlap += max(0, min(cursor, e) - s)
        cursor = max(cursor, e)
    gaps += hi - cursor
    return {
        "complete": not (invalid or gaps or overlap),
        "expected": int((hi - lo) / 900),
        "received": len(intervals),
        "invalid": invalid,
        "missing_minutes": round(gaps / 60, 2),
        "overlap_minutes": round(overlap / 60, 2),
    }


def timeline_totals(attrs):
    series = attrs.get("series") or {}
    result = {}
    for name in ("solar", "consumption"):
        a = series.get(name + "_actual_kwh") or []
        b = series.get(name + "_actual_coverage_s") or []
        pairs = [(numeric(x), numeric(y)) for x, y in zip(a, b)]
        pairs = [
            (x, y)
            for x, y in pairs
            if x is not None and x >= 0 and y is not None and 0 < y <= 900
        ]
        result[name + "_kwh"] = round(sum(x for x, y in pairs), 4) if pairs else None
        result[name + "_coverage_h"] = round(sum(y for x, y in pairs) / 3600, 3)
    return result


def gap_episodes(rows, limit=20):
    episodes = []
    current = None
    for a, b, missing in rows:
        if not missing:
            if current:
                episodes.append(current)
                current = None
            continue
        if current and abs(a - current[1]) < 0.001:
            current[1] = b
        else:
            if current:
                episodes.append(current)
            current = [a, b]
    if current:
        episodes.append(current)
    return {
        "count": len(episodes),
        "hours": round(sum(b - a for a, b in episodes) / 3600, 3),
        "recent": [
            {"start": a, "end": b, "minutes": round((b - a) / 60, 2)}
            for a, b in episodes[-limit:]
        ],
    }


def solar_estimate(payload, kwp, factor, now):
    hourly = payload["hourly"]
    times = hourly["time"]
    vals = hourly["shortwave_radiation"]
    if len(times) != len(vals) or not 0 < kwp <= 100 or not 0 < factor <= 1:
        raise ValueError("Ongeldige PV-configuratie")
    rows = []
    for t, v in zip(times, vals):
        end = datetime.fromisoformat(t).replace(tzinfo=timezone.utc)
        start = end - timedelta(hours=1)
        n = numeric(v)
        if end > now and n is not None and n >= 0:
            rows.append(
                {
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "kwh": round(n / 1000 * kwp * factor, 4),
                }
            )
    return rows


def tariff_status(quality):
    today = [quality[x] for x in ("buy_raw_today", "sell_raw_today")]
    tomorrow = [quality[x] for x in ("buy_raw_tomorrow", "sell_raw_tomorrow")]
    if not all(x["complete"] for x in today):
        return (
            "onvolledig",
            "Vandaag mist geldige kwartieren; controleer tijdzone, eenheden, gaten en overlap.",
        )
    if all(x["complete"] for x in tomorrow):
        return "ok", "Vandaag en morgen volledig."
    if all(x["received"] == 0 and x["invalid"] == 0 for x in tomorrow):
        return (
            "morgen niet gepubliceerd",
            "Vandaag volledig; wacht op publicatie van morgen.",
        )
    return (
        "onvolledig",
        "Morgen heeft gedeeltelijke, ongeldige of overlappende kwartieren.",
    )
