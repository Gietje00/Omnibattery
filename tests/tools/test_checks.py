import sys, unittest, tempfile
from pathlib import Path
from datetime import datetime, date, timedelta, timezone
from zoneinfo import ZoneInfo

from custom_components.omnibattery.tools.checks import (
    validate_day,
    gap_episodes,
    timeline_totals,
    solar_estimate,
    tariff_status,
)
from custom_components.omnibattery.tools.dashboard import patch
from custom_components.omnibattery.tools.dashboard_manage import (
    save_journal,
    read_restore,
)


class Checks(unittest.TestCase):
    def test_dst(self):
        z = ZoneInfo("Europe/Amsterdam")
        for d, n in [
            (date(2026, 3, 29), 92),
            (date(2026, 10, 25), 100),
            (date(2026, 12, 12), 96),
        ]:
            start = datetime.combine(d, datetime.min.time(), tzinfo=z).timestamp()
            rows = [
                dict(
                    start=datetime.fromtimestamp(start + i * 900, z).isoformat(),
                    end=datetime.fromtimestamp(start + (i + 1) * 900, z).isoformat(),
                    value=-0.1,
                )
                for i in range(n)
            ]
            self.assertTrue(validate_day(rows, d, z)["complete"])
            self.assertFalse(validate_day(rows[:-1], d, z)["complete"])
            self.assertFalse(validate_day(rows + [rows[0]], d, z)["complete"])

    def test_gaps_and_totals(self):
        self.assertEqual(
            gap_episodes([(0, 30, 30), (30, 60, 30), (60, 90, 0), (90, 120, 30)])[
                "count"
            ],
            2,
        )
        self.assertEqual(
            timeline_totals(
                {
                    "series": {
                        "solar_actual_kwh": [0.2, None],
                        "solar_actual_coverage_s": [900, 0],
                    }
                }
            )["solar_kwh"],
            0.2,
        )

    def test_tariff_publication_status(self):
        ok = {"complete": True, "received": 96, "invalid": 0}
        empty = {"complete": False, "received": 0, "invalid": 0}
        partial = {"complete": False, "received": 1, "invalid": 0}
        q = dict(
            buy_raw_today=ok,
            sell_raw_today=ok,
            buy_raw_tomorrow=empty,
            sell_raw_tomorrow=empty,
        )
        self.assertEqual(tariff_status(q)[0], "morgen niet gepubliceerd")
        q["buy_raw_tomorrow"] = partial
        self.assertEqual(tariff_status(q)[0], "onvolledig")
        q["buy_raw_tomorrow"] = ok
        q["sell_raw_tomorrow"] = ok
        self.assertEqual(tariff_status(q)[0], "ok")

    def test_solar(self):
        rows = solar_estimate(
            {"hourly": {"time": ["2026-12-12T12:00"], "shortwave_radiation": [500]}},
            4,
            0.8,
            datetime(2026, 12, 12, 10, tzinfo=timezone.utc),
        )
        self.assertEqual(rows[0]["kwh"], 1.6)

    def test_dashboard_restore_guard(self):
        before = {"views": [{"path": "vandaag", "cards": []}]}
        after, _ = patch(before)
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)
            save_journal(p, before, after)
            self.assertEqual(read_restore(p, after)[1], before)
            with self.assertRaises(RuntimeError):
                read_restore(p, before)

    def test_projection_fields(self):
        before = {"views": [{"path": "morgen", "cards": []}]}
        after, _ = patch(before)
        self.assertEqual(patch(after)[0], after)
        c = next(
            c
            for c in after["views"][0]["cards"]
            if c.get("header", {}).get("title") == "Accuacties · geplande energie"
        )
        for s, k in zip(
            c["series"],
            (
                "grid_to_battery_kwh",
                "solar_to_battery_kwh",
                "discharge_from_battery_kwh",
            ),
        ):
            self.assertIn(k, s["data_generator"])
