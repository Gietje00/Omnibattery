"""Independent, read-only-to-HA energy archive. Standard library only."""

import calendar
from bisect import bisect_right
import csv
import json
import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from .history import cumulative_points, graph_hours

LEDGER = "sensor.omnibattery_kosten_logboek"
PRICE_IDS = ("sensor.omnibattery_inkoopprijs", "sensor.omnibattery_terugleverprijs")
VERSION = 1
ALGORITHM = 2
MAX_GAP = 75


@dataclass(frozen=True)
class Settings:
    buy: float = 0.28
    sell: float = 0.10
    fee: float = 0
    capacity: float = 8
    minimum: float = 10
    maximum: float = 98
    charge: float = 4
    discharge: float = 4
    efficiency: float = 0.85
    stock_value: float = 0.35

    def validate(self):
        if not all(math.isfinite(x) for x in asdict(self).values()):
            raise ValueError("Niet-eindige instelling")
        if not (
            0 <= self.minimum < self.maximum <= 100
            and self.capacity > 0
            and self.charge > 0
            and self.discharge > 0
            and 0 < self.efficiency <= 1
            and self.stock_value >= 0
        ):
            raise ValueError("Ongeldige accugrenzen, vermogens of rendement")
        return self


def number(x):
    try:
        f = float(x)
        return f if math.isfinite(f) else None
    except (ValueError, TypeError, OverflowError):
        return None


def sample(ledger):
    if not isinstance(ledger, dict):
        return None
    ts = number(ledger.get("ts"))
    if ts is None or ts < 946684800 or ts > 4102444800:
        return None
    g, h, p = [number(ledger.get(k)) for k in ("grid_kw", "load_kw", "pv_kw")]
    rates = ledger.get("rates")
    rates = (
        [number(x) for x in rates[:4]]
        if isinstance(rates, list) and len(rates) >= 4
        else [None] * 4
    )
    valid = bool(
        ledger.get("valid") is True
        and None not in [g, h, p, *rates]
        and h >= 0
        and p >= 0
    )
    stock = number(ledger.get("stock")) if ledger.get("stock_ok") is True else None
    if stock is not None and stock < 0:
        stock = None
    # Infer historical tariffs from the exact rates used in the original ledger.
    # With zero flow a tariff is unobservable, and is stored as NULL, not zero.
    buy = sell = None
    if valid:
        for power, rate in ((max(g, 0), rates[0]), (max(h - p, 0), rates[2])):
            if power > 1e-8:
                buy = rate / power
                break
        for power, rate in ((max(-g, 0), rates[1]), (max(p - h, 0), rates[3])):
            if power > 1e-8:
                sell = rate / power
                break
    if buy is None:
        buy = number(ledger.get("buy"))
    if buy is None:
        buy = number(ledger.get("_archive_buy"))
    if sell is None:
        sell = number(ledger.get("sell"))
    if sell is None:
        sell = number(ledger.get("_archive_sell"))
    buckets = ledger.get("buckets") or {}
    total = buckets.get("totaal") or {} if isinstance(buckets, dict) else {}
    measured = number(total.get("measured_s")) if isinstance(total, dict) else None
    return (ts, int(valid), g, h, p, *rates, stock, buy, sell, measured)


class Archive:
    def __init__(self, path, timezone="Europe/Amsterdam"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.zone = ZoneInfo(timezone)
        with closing(self.connect()) as db, db:
            ver = db.execute("PRAGMA user_version").fetchone()[0]
            if ver not in (0, VERSION):
                raise ValueError("Onbekende databaseversie; niet gewijzigd")
            db.executescript("""
            CREATE TABLE IF NOT EXISTS samples(ts REAL PRIMARY KEY, valid INTEGER NOT NULL, grid REAL, load REAL, pv REAL, ai REAL, ae REAL, ni REAL, ne REAL, stock REAL, buy REAL, sell REAL, measured REAL);
            CREATE TABLE IF NOT EXISTS power_observations(ts REAL PRIMARY KEY, grid REAL NOT NULL, load REAL NOT NULL, pv REAL NOT NULL, stock REAL, buy REAL, sell REAL);
            CREATE TABLE IF NOT EXISTS tariff_slots(start REAL NOT NULL, end REAL NOT NULL, side TEXT NOT NULL, price REAL NOT NULL, observed REAL NOT NULL, PRIMARY KEY(start,end,side));
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS legacy(ts REAL PRIMARY KEY, ledger TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS results(start REAL PRIMARY KEY, end REAL NOT NULL, day TEXT NOT NULL, seconds REAL NOT NULL, missing REAL NOT NULL, actual REAL NOT NULL, no_battery REAL NOT NULL, fixed_virtual REAL NOT NULL, fixed_no REAL NOT NULL, actual_stock REAL, virtual_stock REAL NOT NULL, virtual_soc REAL NOT NULL, reset INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS result_day ON results(day);
            """)
            db.execute(f"PRAGMA user_version={VERSION}")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=20000")
        return db

    @staticmethod
    def get(db, k, default=None):
        row = db.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    @staticmethod
    def put(db, k, v):
        db.execute(
            "INSERT OR REPLACE INTO meta VALUES (?,?)",
            (k, json.dumps(v, allow_nan=False)),
        )

    def ingest(self, ledger, snapshot=False):
        return bool(self.ingest_many([ledger], snapshot))

    def ingest_many(self, ledgers, snapshot=False, tariffs=()):
        added = 0
        with closing(self.connect()) as db, db:
            for ledger in ledgers:
                row = sample(ledger)
                if row is None:
                    continue
                added += int(self._insert(db, row))
                if (
                    ledger.get("power_valid") is True
                    and None not in row[2:5]
                    and row[3] >= 0
                    and row[4] >= 0
                ):
                    db.execute(
                        "INSERT OR IGNORE INTO power_observations VALUES (?,?,?,?,?,?,?)",
                        (
                            row[0],
                            *row[2:5],
                            row[9],
                            number(ledger.get("buy")),
                            number(ledger.get("sell")),
                        ),
                    )
                if snapshot:
                    db.execute(
                        "INSERT OR IGNORE INTO legacy VALUES (?,?)",
                        (row[0], json.dumps(ledger, default=str)),
                    )
            for start, end, side, price, observed in tariffs:
                if (
                    side not in ("buy", "sell")
                    or not all(
                        number(x) is not None for x in (start, end, price, observed)
                    )
                    or not 0 < end - start <= 3600
                ):
                    continue
                # Preserve first observed tariff once interval has started; forecasts may be refreshed before start.
                db.execute(
                    "INSERT INTO tariff_slots VALUES (?,?,?,?,?) ON CONFLICT(start,end,side) DO UPDATE SET price=excluded.price, observed=excluded.observed WHERE tariff_slots.observed < excluded.observed AND tariff_slots.observed < tariff_slots.start AND tariff_slots.price != excluded.price",
                    (start, end, side, price, observed),
                )
        return added

    def _insert(self, db, row):
        changed = db.execute(
            "INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", row
        ).rowcount
        if not changed and (row[10] is not None or row[11] is not None):
            db.execute(
                "UPDATE samples SET buy=COALESCE(buy,?),sell=COALESCE(sell,?) WHERE ts=?",
                (row[10], row[11], row[0]),
            )
        if changed and row[0] <= self.get(db, "processed", -1):
            self.put(db, "dirty", True)
        return bool(changed)

    def migrate(self, recorder, incremental=False):
        """Only SELECT from the standard SQLite recorder; idempotent imports."""
        recorder = Path(recorder).resolve()
        if not recorder.is_file():
            raise FileNotFoundError(
                "Recorder SQLite niet gevonden; bestaande archiefdata behouden"
            )
        if recorder == self.path.resolve():
            raise ValueError("Recorder en archief moeten verschillen")
        count = seen = 0
        with closing(self.connect()) as meta:
            cutoff = self.get(meta, "recorder_import_through", 0) if incremental else 0
        through = cutoff
        with closing(
            sqlite3.connect(recorder.as_uri() + "?mode=ro", uri=True, timeout=10)
        ) as src:
            src.execute("PRAGMA query_only=ON")
            # Schema used by recent HA versions. No DDL or writes on recorder.
            q = """SELECT s.last_updated_ts,a.shared_attrs FROM states s JOIN states_meta m ON s.metadata_id=m.metadata_id JOIN state_attributes a ON s.attributes_id=a.attributes_id WHERE m.entity_id=? AND s.last_updated_ts>=? ORDER BY s.last_updated_ts,s.state_id"""
            # Optional exact historical price state when a zero flow makes a rate
            # impossible to infer. Never use a price recorded after the sample.
            price_series = []
            for entity in PRICE_IDS:
                entries = []
                try:
                    price_q = """SELECT s.last_updated_ts,s.state,a.shared_attrs FROM states s JOIN states_meta m ON s.metadata_id=m.metadata_id LEFT JOIN state_attributes a ON s.attributes_id=a.attributes_id WHERE m.entity_id=? ORDER BY s.last_updated_ts,s.state_id"""
                    for ts, value, attrs in src.execute(price_q, (entity,)):
                        try:
                            unit = json.loads(attrs or "{}").get("unit_of_measurement")
                        except (ValueError, TypeError):
                            unit = None
                        if number(ts) is not None:
                            entries.append(
                                (
                                    float(ts),
                                    number(value)
                                    if unit in ("€/kWh", "EUR/kWh")
                                    else None,
                                )
                            )
                except sqlite3.OperationalError:
                    # Old or minimal recorder schema: rate-derived values still work.
                    entries = []
                price_series.append(([x[0] for x in entries], entries))
            cursor = src.execute(q, (LEDGER, max(0, cutoff - 300)))
            with closing(self.connect()) as db, db:
                first = last = None
                for recorded_at, raw in cursor:
                    if number(recorded_at) is not None:
                        through = max(through, float(recorded_at))
                    try:
                        ledger = json.loads(raw).get("ledger")
                    except (ValueError, TypeError, AttributeError):
                        continue
                    row = sample(ledger)
                    if row is None:
                        continue
                    for (times, entries), key in zip(
                        price_series, ("_archive_buy", "_archive_sell")
                    ):
                        ix = bisect_right(times, row[0]) - 1
                        if ix >= 0:
                            ledger[key] = entries[ix][1]
                    row = sample(ledger)
                    seen += 1
                    count += int(self._insert(db, row))
                    if first is None:
                        first = (row[0], ledger)
                    if (
                        last
                        and datetime.fromtimestamp(last[0], self.zone).date()
                        != datetime.fromtimestamp(row[0], self.zone).date()
                    ):
                        db.execute(
                            "INSERT OR IGNORE INTO legacy VALUES (?,?)",
                            (last[0], json.dumps(last[1], default=str)),
                        )
                    last = (row[0], ledger)
                for item in (first, last):
                    if item:
                        db.execute(
                            "INSERT OR IGNORE INTO legacy VALUES (?,?)",
                            (item[0], json.dumps(item[1], default=str)),
                        )
                self.put(db, "recorder_import_through", through)
                previous_import = self.get(db, "migration", {})
                self.put(
                    db,
                    "migration",
                    {
                        "read": seen
                        if not incremental or not cutoff
                        else previous_import.get("read", 0) + seen,
                        "added": count,
                        "status": "ok"
                        if seen or previous_import.get("read")
                        else "geen logboekhistorie gevonden",
                        "incremental": bool(incremental and cutoff),
                    },
                )
        return {"read": seen, "added": count}

    def recalculate(self, settings, force=False):
        """Incremental between samples; full deterministic replay on tariff change/backfill."""
        settings.validate()
        fingerprint = asdict(settings) | {
            "zone": str(self.zone),
            "algorithm": ALGORITHM,
        }
        floor = settings.capacity * settings.minimum / 100
        ceiling = settings.capacity * settings.maximum / 100
        eta = math.sqrt(settings.efficiency)
        with closing(self.connect()) as db, db:
            rebuild = (
                force
                or self.get(db, "dirty", False)
                or self.get(db, "settings") != fingerprint
            )
            if rebuild:
                db.execute("DELETE FROM results")
                self.put(db, "processed", -1)
                self.put(db, "virtual_energy", floor)
                self.put(db, "dirty", False)
                self.put(db, "in_gap", False)
            in_gap = self.get(db, "in_gap", False)
            processed = self.get(db, "processed", -1)
            energy = self.get(db, "virtual_energy", floor)
            previous = None
            if processed >= 0:
                previous = db.execute(
                    "SELECT * FROM samples WHERE ts=?", (processed,)
                ).fetchone()
            for current in db.execute(
                "SELECT * FROM samples WHERE ts>? ORDER BY ts", (processed,)
            ):
                if previous is not None:
                    a, b = previous[0], current[0]
                    elapsed = b - a
                    good = 0 < elapsed <= MAX_GAP and previous[1] and current[1]
                    if good and previous[12] is not None and current[12] is not None:
                        good = abs(current[12] - previous[12] - elapsed) <= 0.25
                    if not good:
                        # One gap marker, never fabricate zero-cost consumption.
                        energy = floor
                        reset = int(not in_gap)
                        in_gap = True
                        start = a
                        while start < b - 1e-7:
                            local = datetime.fromtimestamp(start, self.zone)
                            midnight = (
                                (local + timedelta(days=1))
                                .replace(hour=0, minute=0, second=0, microsecond=0)
                                .timestamp()
                            )
                            end = min(b, midnight)
                            db.execute(
                                "INSERT INTO results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (
                                    start,
                                    end,
                                    local.date().isoformat(),
                                    0,
                                    end - start,
                                    0,
                                    0,
                                    0,
                                    0,
                                    None,
                                    0,
                                    energy / settings.capacity * 100,
                                    reset,
                                ),
                            )
                            reset = 0
                            start = end
                    else:
                        in_gap = False
                        _, _, g, h, p, ai, ae, ni, ne, stock, *_ = previous
                        delta = (
                            (current[9] - stock) * settings.stock_value
                            if stock is not None and current[9] is not None
                            else None
                        )
                        # Split at UTC-aligned 5 min boundaries (local NL also aligned); DST-safe.
                        start = a
                        while start < b - 1e-7:
                            end = min(b, (math.floor(start / 300) + 1) * 300)
                            hours = (end - start) / 3600
                            local = datetime.fromtimestamp(start, self.zone)
                            demand = (h - p) * hours
                            before = energy
                            if demand < 0:
                                charge = min(
                                    -demand,
                                    settings.charge * hours,
                                    max(0, ceiling - energy) / eta,
                                )
                                energy += charge * eta
                                virtual = demand + charge
                            else:
                                discharge = min(
                                    demand,
                                    settings.discharge * hours,
                                    max(0, energy - floor) * eta,
                                )
                                energy -= discharge / eta
                                virtual = demand - discharge
                            month_start = local.replace(
                                day=1, hour=0, minute=0, second=0, microsecond=0
                            )
                            month_end = month_start + timedelta(
                                days=calendar.monthrange(local.year, local.month)[1]
                            )
                            fee = (
                                settings.fee
                                * (end - start)
                                / (month_end.timestamp() - month_start.timestamp())
                            )

                            def cost(net):
                                return (
                                    max(net, 0) * settings.buy
                                    - max(-net, 0) * settings.sell
                                    + fee
                                )

                            db.execute(
                                "INSERT INTO results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (
                                    start,
                                    end,
                                    local.date().isoformat(),
                                    end - start,
                                    0,
                                    (ai - ae) * hours,
                                    (ni - ne) * hours,
                                    cost(virtual),
                                    cost(demand),
                                    None
                                    if delta is None
                                    else delta * (end - start) / elapsed,
                                    (energy - before) * settings.stock_value,
                                    energy / settings.capacity * 100,
                                    0,
                                ),
                            )
                            start = end
                previous = current
                processed = current[0]
            self.put(db, "in_gap", in_gap)
            self.put(db, "processed", processed)
            self.put(db, "virtual_energy", energy)
            self.put(db, "settings", fingerprint)

    def report(self, now):
        local = datetime.fromtimestamp(now, self.zone)
        today = local.date()
        monday = today.fromordinal(today.toordinal() - today.weekday())
        with closing(self.connect()) as db:
            first, last, count = db.execute(
                "SELECT min(ts),max(ts),count(*) FROM samples"
            ).fetchone()
            # Daily aggregate, historical summaries independent of HA retention.
            columns = "sum(actual),sum(no_battery),sum(fixed_virtual),sum(fixed_no),sum(actual_stock),sum(virtual_stock),sum(seconds),sum(missing),sum(CASE WHEN actual_stock IS NULL THEN seconds ELSE 0 END),sum(reset)"
            daily_rows = list(
                db.execute(
                    "SELECT day,"
                    + columns
                    + ",min(start),max(end) FROM results GROUP BY day ORDER BY day"
                )
            )

            def totals(lower=None, upper=None):
                rows = [
                    r[1:]
                    for r in daily_rows
                    if (lower is None or r[0] >= lower)
                    and (upper is None or r[0] <= upper)
                ]
                return tuple(
                    sum(values) if values else None
                    for i in range(10)
                    for values in [[r[i] for r in rows if r[i] is not None]]
                )

            def result(row):
                a, n, v, f, stock, vs, sec, miss, smiss, resets = row
                if not sec:
                    return {
                        "costs": [None] * 4,
                        "saving_battery": None,
                        "saving_contract": None,
                        "saving_total": None,
                        "saving_contract_without": None,
                        "corrected": None,
                        "virtual_corrected": None,
                        "hours": 0,
                        "missing_hours": round((miss or 0) / 3600, 3),
                        "stock_missing_hours": 0,
                        "resets": resets or 0,
                    }
                return {
                    "costs": [round(x, 4) for x in (a, n, v, f)],
                    "saving_battery": round(n - a, 4),
                    "saving_contract": round(v - a, 4),
                    "saving_total": round(f - a, 4),
                    "saving_contract_without": round(f - n, 4),
                    "corrected": round(n - a + stock, 4)
                    if stock is not None and not smiss
                    else None,
                    "virtual_corrected": round(f - v + vs, 4)
                    if not miss and not resets
                    else None,
                    "hours": round(sec / 3600, 3),
                    "missing_hours": round((miss or 0) / 3600, 3),
                    "stock_missing_hours": round((smiss or 0) / 3600, 3),
                    "resets": resets or 0,
                }

            periods = {}
            for k, lower in [
                ("vandaag", today.isoformat()),
                ("week", monday.isoformat()),
                ("maand", today.replace(day=1).isoformat()),
                ("jaar", today.replace(month=1, day=1).isoformat()),
                ("totaal", None),
            ]:
                periods[k] = result(totals(lower, today.isoformat() if lower else None))
            # Graphs: period sums, null on gaps; UTC timestamps avoid DST ambiguity.
            graphs = {k: [] for k in ("vandaag", "dag", "week", "maand", "jaar")}
            cum = [0.0] * 4
            today_rows = list(
                db.execute(
                    "SELECT CAST(start/300 AS INTEGER)*300,max(end),"
                    + columns
                    + ",min(start) FROM results WHERE day=? GROUP BY 1 ORDER BY 1",
                    (today.isoformat(),),
                )
            )
            for bucket, end, *row in today_rows:
                r = result(row[:10])
                if r["hours"]:
                    cum = [x + y for x, y in zip(cum, row[:4])]
                    graphs["vandaag"].append(
                        [int(min(end, now) * 1000), *[round(x, 3) for x in cum]]
                    )
                else:
                    graphs["vandaag"].append(
                        [
                            int(min(end, bucket + 300, now) * 1000),
                            None,
                            None,
                            None,
                            None,
                        ]
                    )
            # Day/month/year summaries use local dates; week aggregates in Python (ISO weeks).
            daily = {}
            for day, *row in daily_rows:
                r = result(row[:10])
                daily[day] = r["costs"] if r["hours"] else [None] * 4
            for group in ("dag", "week", "maand", "jaar"):
                bins = {}
                for day, vals in daily.items():
                    d = datetime.fromisoformat(day)
                    key = (
                        d
                        if group == "dag"
                        else d.fromordinal(d.toordinal() - d.weekday())
                        if group == "week"
                        else d.replace(day=1)
                        if group == "maand"
                        else d.replace(month=1, day=1)
                    )
                    if key not in bins:
                        bins[key] = [None] * 4
                    for i, x in enumerate(vals):
                        if x is not None:
                            bins[key][i] = (bins[key][i] or 0) + x
                limit = {"dag": 90, "week": 52, "maand": 36, "jaar": 10}[group]
                graphs[group] = [
                    [
                        int(k.replace(tzinfo=self.zone).timestamp() * 1000),
                        *[round(x, 3) if x is not None else None for x in v],
                    ]
                    for k, v in sorted(bins.items())[-limit:]
                ]
            graphs["cumulatief"] = cumulative_points(
                first, daily_rows, today_rows, today.isoformat(), now
            )
            solar_today = 0.0
            solar_seconds = 0.0
            day_start = datetime.combine(
                today, datetime.min.time(), tzinfo=self.zone
            ).timestamp()
            previous = None
            for row in db.execute(
                "SELECT ts,valid,pv,measured FROM samples WHERE ts>=? AND ts<=? ORDER BY ts",
                (day_start - MAX_GAP, now),
            ):
                if previous is not None:
                    dt = row[0] - previous[0]
                    good = 0 < dt <= MAX_GAP and previous[1] and row[1]
                    if good and previous[3] is not None and row[3] is not None:
                        good = abs(row[3] - previous[3] - dt) <= 0.25
                    if good and previous[2] is not None:
                        elapsed = max(0, row[0] - max(previous[0], day_start))
                        solar_today += previous[2] * elapsed / 3600
                        solar_seconds += elapsed
                previous = row
            return {
                "solar_today_kwh": round(solar_today, 4) if solar_seconds else None,
                "solar_coverage_hours": round(solar_seconds / 3600, 3),
                "periods": periods,
                "graphs": graphs,
                "history_hours": graph_hours(first, now),
                "first": first,
                "last": last,
                "count": count,
                "migration": self.get(db, "migration", {}),
                "backup": self.get(db, "backup"),
                "export": self.get(db, "export"),
                "virtual_soc": round(
                    self.get(db, "virtual_energy", 0)
                    / self.get(db, "settings", {"capacity": 8})["capacity"]
                    * 100,
                    2,
                ),
                "tariff_slots": db.execute(
                    "SELECT count(*) FROM tariff_slots"
                ).fetchone()[0],
                "power_observations": db.execute(
                    "SELECT count(*) FROM power_observations"
                ).fetchone()[0],
                "size_bytes": sum(
                    p.stat().st_size
                    for p in (self.path, Path(str(self.path) + "-wal"))
                    if p.exists()
                ),
            }

    def measurement_checks(self, now):
        from .checks import gap_episodes

        day = (
            datetime.fromtimestamp(now, self.zone)
            .replace(hour=0, minute=0, second=0, microsecond=0)
            .timestamp()
        )
        with closing(self.connect()) as db:
            gaps = gap_episodes(
                db.execute("SELECT start,end,missing FROM results ORDER BY start")
            )
            energy = dict.fromkeys(
                ("import_kwh", "export_kwh", "load_kwh", "solar_kwh"), 0.0
            )
            sec = 0.0
            prev = None
            for row in db.execute(
                "SELECT ts,grid,load,pv FROM power_observations WHERE ts>=? AND ts<=? ORDER BY ts",
                (day - MAX_GAP, now),
            ):
                if prev and 0 < row[0] - prev[0] <= MAX_GAP:
                    dt = max(0, row[0] - max(day, prev[0]))
                    sec += dt
                    for k, v in zip(
                        energy, (max(prev[1], 0), max(-prev[1], 0), prev[2], prev[3])
                    ):
                        energy[k] += v * dt / 3600
                prev = row
            # Diagnostic of current-day PV surplus; never change samples or replay.
            surplus = 0.0
            covered = 0.0
            intervals = 0
            prev = None
            for row in db.execute(
                "SELECT ts,valid,load,pv,measured FROM samples WHERE ts>=? AND ts<=? ORDER BY ts",
                (day - MAX_GAP, now),
            ):
                if prev:
                    dt = row[0] - prev[0]
                    good = 0 < dt <= MAX_GAP and prev[1] and row[1]
                    if good and prev[4] is not None and row[4] is not None:
                        good = abs(row[4] - prev[4] - dt) <= 0.25
                    if good and prev[2] is not None and prev[3] is not None:
                        elapsed = max(0, row[0] - max(day, prev[0]))
                        covered += elapsed
                        if prev[3] > prev[2]:
                            surplus += (prev[3] - prev[2]) * elapsed / 3600
                            intervals += 1
                prev = row
            return {
                "virtual_solar_surplus": {
                    "kwh": round(surplus, 4) if covered else None,
                    "intervals": intervals,
                    "coverage_h": round(covered / 3600, 3),
                    "period": "vandaag",
                },
                "gaps": gaps,
                "independent_power_today": {
                    k: round(v, 4) if sec else None for k, v in energy.items()
                },
                "independent_coverage_h": round(sec / 3600, 3),
            }

    def backup(self, directory, now):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        name = (
            "archive-"
            + datetime.fromtimestamp(now, self.zone).strftime("%Y%m%d-%H%M%S")
            + ".sqlite3"
        )
        target = directory / name
        temp = target.with_suffix(".tmp")
        with closing(self.connect()) as src, closing(sqlite3.connect(temp)) as dst:
            src.backup(dst)
            check = dst.execute("PRAGMA quick_check").fetchone()[0]
            if check != "ok":
                raise RuntimeError(check)
        temp.replace(target)
        for old in sorted(directory.glob("archive-*.sqlite3"))[:-14]:
            old.unlink()
        with closing(self.connect()) as db, db:
            self.put(db, "backup", str(target))
        return target

    def export(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            for table in (
                "samples",
                "results",
                "legacy",
                "tariff_slots",
                "power_observations",
            ):
                target = directory / (table + ".csv")
                tmp = target.with_suffix(".tmp")
                with tmp.open("w", encoding="utf-8", newline="") as f:
                    q = db.execute(f"SELECT * FROM {table} ORDER BY 1")
                    w = csv.writer(f)
                    w.writerow([c[0] for c in q.description])
                    w.writerows(q)
                tmp.replace(target)
        with closing(self.connect()) as db:
            tmp = directory / "energy_intervals.tmp"
            with tmp.open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(
                    [
                        "start_utc_epoch",
                        "end_utc_epoch",
                        "grid_import_kwh",
                        "grid_export_kwh",
                        "load_kwh",
                        "pv_kwh",
                        "battery_charge_ac_est_kwh",
                        "battery_discharge_ac_est_kwh",
                        "buy_eur_kwh",
                        "sell_eur_kwh",
                        "valid",
                    ]
                )
                prev = None
                for cur in db.execute("SELECT * FROM samples ORDER BY ts"):
                    if prev is not None:
                        dt = cur[0] - prev[0]
                        ok = 0 < dt <= MAX_GAP and prev[1] and cur[1]
                        if ok and prev[12] is not None and cur[12] is not None:
                            ok = abs(cur[12] - prev[12] - dt) <= 0.25
                        if ok:
                            g, h, p = prev[2:5]
                            hours = dt / 3600
                            battery = g + p - h
                            w.writerow(
                                [
                                    prev[0],
                                    cur[0],
                                    max(g, 0) * hours,
                                    max(-g, 0) * hours,
                                    h * hours,
                                    p * hours,
                                    max(battery, 0) * hours,
                                    max(-battery, 0) * hours,
                                    prev[10],
                                    prev[11],
                                    1,
                                ]
                            )
                        else:
                            w.writerow(
                                [
                                    prev[0],
                                    cur[0],
                                    None,
                                    None,
                                    None,
                                    None,
                                    None,
                                    None,
                                    None,
                                    None,
                                    0,
                                ]
                            )
                    prev = cur
            tmp.replace(directory / "energy_intervals.csv")
        with closing(self.connect()) as db, db:
            (directory / "simulation_settings.json").write_text(
                json.dumps(self.get(db, "settings", {}), indent=2), encoding="utf-8"
            )
            self.put(db, "export", str(directory))
        return directory
