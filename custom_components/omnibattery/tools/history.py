"""Read-only cumulative archive graph: past days plus today's five-minute buckets."""

from math import ceil, isfinite


def cumulative_points(first, daily_rows, today_rows, today, now):
    """Use raw totals, not rounded chart values, and never count today twice.

    Daily rows: date, 10 aggregate columns, min(start), max(end).
    Today rows: bucket, max(end), 10 aggregate columns, min(start).
    Whole gaps are null; partly measured buckets represent measured costs only.
    """
    if first is None or first > now:
        return []
    total = [0.0] * 4
    points = {}
    cursor = first
    has_data = False

    def add(start, end, values):
        nonlocal cursor, has_data
        if start is None or end is None or end <= start or end > now:
            return
        if start > cursor + 0.001:
            points[int((cursor + start) * 500)] = [None] * 4
        if values[6] and all(x is not None and isfinite(x) for x in values[:4]):
            if not has_data:
                points[int(first * 1000)] = [0.0] * 4
                has_data = True
            for i, value in enumerate(values[:4]):
                total[i] += value
            points[int(end * 1000)] = [round(x, 4) for x in total]
        else:
            points[int(end * 1000)] = [None] * 4
        cursor = max(cursor, end)

    for day, *row in daily_rows:
        if day < today:
            add(row[10], row[11], row[:10])
    for _bucket, end, *row in today_rows:
        add(row[10], end, row[:10])
    return (
        [[stamp, *values] for stamp, values in sorted(points.items())]
        if has_data
        else []
    )


def graph_hours(first, now):
    """Round up with one hour margin, even between five-minute reports."""
    return (
        max(1, ceil((now - first) / 3600) + 1)
        if first is not None and first <= now
        else 1
    )
