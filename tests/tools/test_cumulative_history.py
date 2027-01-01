import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


from custom_components.omnibattery.tools.engine import Archive
from custom_components.omnibattery.tools.dashboard_history import (
    refine_history,
    TODAY,
    TOTAL,
    LEGACY,
    title,
)
from custom_components.omnibattery.tools.compatibility import (
    timeline_contract,
    SERIES,
    OPERATIONS,
    PROJECTION,
)


class CumulativeTests(unittest.TestCase):
    def test_full_archive_today_once_gaps_negative_and_no_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Archive(Path(tmp) / "energy.sqlite3", "UTC")
            start = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
            now = start + 120 * 86400 + 900

            def result(t, duration, amount, gap=False):
                day = datetime.fromtimestamp(t, timezone.utc).date().isoformat()
                return (
                    t,
                    t + duration,
                    day,
                    0 if gap else duration,
                    duration if gap else 0,
                    0 if gap else amount,
                    0 if gap else amount * 2,
                    0 if gap else amount * 3,
                    0 if gap else amount * 4,
                    0,
                    0,
                    10,
                    0,
                )

            rows = [
                result(start + i * 86400, 86400, -0.5 if i == 10 else 0.123456, i == 20)
                for i in range(120)
            ]
            rows += [
                result(now - 900, 300, 1),
                result(now - 600, 300, 0, True),
                result(now - 300, 300, 2),
            ]
            with closing(archive.connect()) as db, db:
                db.execute("INSERT INTO samples(ts,valid) VALUES(?,1)", (start,))
                db.executemany(
                    "INSERT INTO results VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows
                )
            report = archive.report(now)
            pts = report["graphs"]["cumulatief"]
            self.assertEqual(pts[0], [int(start * 1000), 0, 0, 0, 0])
            self.assertGreater(len(pts), 90)
            self.assertEqual(len(report["graphs"]["dag"]), 90)
            self.assertEqual(pts[-1][0], int(now * 1000))
            self.assertEqual(pts[-1][1:], report["periods"]["totaal"]["costs"])
            self.assertIn(
                [int((start + 21 * 86400) * 1000), None, None, None, None], pts
            )
            self.assertIn([int((now - 300) * 1000), None, None, None, None], pts)
            self.assertEqual(len({p[0] for p in pts}), len(pts))
            self.assertGreater(report["history_hours"], 120 * 24)
            with closing(archive.connect()) as db:
                self.assertEqual(
                    db.execute("SELECT * FROM results ORDER BY start").fetchall(), rows
                )

    def test_empty_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Archive(Path(tmp) / "energy.sqlite3", "UTC")
            self.assertEqual(a.report(1797000000)["graphs"]["cumulatief"], [])

    def test_dashboard_order_and_idempotence(self):
        from copy import deepcopy

        day = {
            "type": "custom:apexcharts-card",
            "header": {"title": TODAY},
            "series": [],
        }
        legacy = {"type": "custom:apexcharts-card", "header": {"title": LEGACY}}
        old = {
            "type": "custom:apexcharts-card",
            "header": {"title": TOTAL},
            "graph_span": "90d",
        }
        other = {"type": "markdown", "content": "Persoonlijk"}
        daily = {
            "type": "custom:apexcharts-card",
            "header": {"title": "Dagkosten · laatste 90 dagen"},
        }
        cfg = {
            "views": [
                {
                    "path": "besparing",
                    "type": "sections",
                    "sections": [
                        {"cards": [legacy, other]},
                        {"cards": [day, old, daily]},
                    ],
                }
            ]
        }
        refine_history(cfg)
        cards = cfg["views"][0]["sections"][0]["cards"]
        self.assertEqual([title(x) for x in cards[:3]], [LEGACY, TODAY, TOTAL])
        self.assertEqual(cards[2]["type"], "custom:config-template-card")
        self.assertIn("grafiek_periode", cards[2]["card"]["graph_span"])
        self.assertEqual(len(cards[2]["card"]["series"]), 4)
        self.assertEqual(cards[-1], other)
        self.assertEqual(cfg["views"][0]["sections"][1]["cards"], [daily])
        before = deepcopy(cfg)
        self.assertEqual(refine_history(cfg), before)

    def test_timeline_contract(self):
        attrs = {
            "schema_version": 1,
            "interval_minutes": 15,
            "series": {k: [] for k in SERIES},
            "operations": {k: [] for k in OPERATIONS},
            "extended_projection": [],
        }
        report = timeline_contract(attrs)
        self.assertEqual(report["timeline_contract_missing"], [])
        self.assertFalse(report["projection_published"])
        attrs["extended_projection"] = [{k: 0 for k in PROJECTION}]
        self.assertEqual(timeline_contract(attrs)["projection_optional_missing"], [])
        del attrs["operations"]["actual_soc_pct"]
        self.assertIn(
            "operations.actual_soc_pct",
            timeline_contract(attrs)["timeline_contract_missing"],
        )
