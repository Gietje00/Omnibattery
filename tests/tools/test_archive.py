import sys, tempfile, shutil, sqlite3, os, unittest, json, time
from pathlib import Path
from contextlib import closing

ROOT = Path(__file__).resolve().parents[2]

from custom_components.omnibattery.tools.engine import Archive, Settings
from custom_components.omnibattery.tools.maintenance import (
    migrate,
    rollback,
    prepare_base,
    BUNDLE,
    PACKAGES,
)
from custom_components.omnibattery.tools.dashboard import patch

BASE = 1797000000


def ledger(ts, valid=True, load=1.0, pv=0.0, grid=1.0, stock=0.8, measured=None):
    return {
        "ts": ts,
        "valid": valid,
        "power_valid": True,
        "grid_kw": grid,
        "load_kw": load,
        "pv_kw": pv,
        "stock_ok": True,
        "stock": stock,
        "rates": [
            max(grid, 0) * 0.3,
            max(-grid, 0) * 0.1,
            max(load - pv, 0) * 0.3,
            max(pv - load, 0) * 0.1,
        ],
        "buy": 0.3,
        "sell": 0.1,
        "buckets": {"totaal": {"measured_s": measured}},
    }


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = Path(self.tmp.name)
        self.a = Archive(self.p / "energy.sqlite3")

    def test_batch_duplicate_and_price_provenance(self):
        rows = [ledger(BASE), ledger(BASE + 30)]
        self.assertEqual(
            self.a.ingest_many(
                rows, tariffs=[(BASE, BASE + 900, "buy", 0.3, BASE - 1)]
            ),
            2,
        )
        self.assertEqual(
            self.a.ingest_many(
                rows, tariffs=[(BASE, BASE + 900, "buy", 0.4, BASE + 1)]
            ),
            0,
        )
        with closing(self.a.connect()) as db:
            self.assertEqual(
                db.execute("select count(*) from samples").fetchone()[0], 2
            )
            self.assertEqual(
                db.execute("select count(*) from power_observations").fetchone()[0], 2
            )
            self.assertEqual(
                db.execute("select price from tariff_slots").fetchone()[0], 0.4
            )
        self.a.ingest_many([], tariffs=[(BASE, BASE + 900, "buy", 0.8, BASE + 30)])
        with closing(self.a.connect()) as db:
            self.assertEqual(
                db.execute("select price from tariff_slots").fetchone()[0], 0.4
            )

    def test_gap_episode_incremental(self):
        self.a.ingest_many(
            [ledger(BASE), ledger(BASE + 30, False), ledger(BASE + 60, False)]
        )
        self.a.recalculate(Settings())
        self.a.ingest_many(
            [ledger(BASE + 90, False), ledger(BASE + 120), ledger(BASE + 150)]
        )
        self.a.recalculate(Settings())
        r = self.a.report(BASE + 150)["periods"]["totaal"]
        self.assertEqual(r["resets"], 1)
        self.assertAlmostEqual(r["missing_hours"], 0.033, places=3)
        self.assertEqual(r["hours"], 0.008)
        self.a.recalculate(Settings(), force=True)
        self.assertEqual(self.a.report(BASE + 150)["periods"]["totaal"], r)

    def test_virtual_solar_battery(self):
        self.a.ingest_many(
            [
                ledger(BASE, load=0, pv=4, grid=-4),
                ledger(BASE + 30, load=4, pv=0, grid=4),
                ledger(BASE + 60, load=4, pv=0, grid=4),
            ]
        )
        self.a.recalculate(Settings())
        r = self.a.report(BASE + 60)["periods"]["totaal"]
        self.assertLess(r["costs"][2], r["costs"][3])
        self.assertGreaterEqual(r["costs"][2], 0)

    def test_backup_export(self):
        self.a.ingest_many([ledger(BASE), ledger(BASE + 30)])
        self.a.recalculate(Settings())
        b = self.a.backup(self.p / "backups", BASE)
        self.a.export(self.p / "export")
        self.assertTrue((self.p / "export/tariff_slots.csv").is_file())
        self.assertTrue((self.p / "export/power_observations.csv").is_file())
        with closing(sqlite3.connect(b)) as db:
            self.assertEqual(db.execute("pragma quick_check").fetchone()[0], "ok")

    def test_invalid_tariffs_keep_power(self):
        self.a.ingest_many([ledger(BASE, False), ledger(BASE + 30, False)])
        self.a.recalculate(Settings())
        r = self.a.report(BASE + 30)["periods"]["totaal"]
        self.assertIsNone(r["costs"][0])
        self.assertEqual(r["resets"], 1)
        with closing(self.a.connect()) as db:
            self.assertEqual(
                db.execute("select count(*) from power_observations").fetchone()[0], 2
            )


class MigrationTests(unittest.TestCase):
    def test_migration_rollback(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)
            (p / "packages").mkdir()
            (p / "configuration.yaml").write_text(
                "homeassistant:\n  packages: !include_dir_named packages\n"
            )
            for name in PACKAGES:
                shutil.copy2(BUNDLE / "original" / name, p / "packages" / name)
            changed = p / "packages" / PACKAGES[0]
            changed.write_text(changed.read_text() + "# lokaal\n")
            (p / "omnibattery_161_reparatie").mkdir()
            (p / "omnibattery_161_reparatie" / "old.py").write_text("pass")
            old = p / "omni_energy_archive"
            a = Archive(old / "energy.sqlite3")
            a.ingest(ledger(BASE))
            a.recalculate(Settings())
            plan = migrate(p)
            self.assertTrue((p / "omnibattery_161_reparatie").exists())
            self.assertTrue(any("lokale versie" in i for i in plan))
            outcome = migrate(p, True)
            j = Path(next(i[9:] for i in outcome if i.startswith("JOURNAL: ")))
            self.assertFalse((p / "omnibattery_161_reparatie").exists())
            self.assertIn(
                "# lokaal", (p / "omnibattery/packages" / PACKAGES[0]).read_text()
            )
            self.assertIn("!include", (p / "packages" / PACKAGES[0]).read_text())
            dest = prepare_base(p)
            self.assertEqual(dest, p / "omnibattery/data")
            self.assertTrue(old.is_symlink())
            self.assertEqual(prepare_base(p), dest)
            with closing(sqlite3.connect(dest / "energy.sqlite3")) as db:
                self.assertEqual(
                    db.execute("select count(*) from samples").fetchone()[0], 1
                )
            rollback(p, j)
            self.assertTrue((p / "omnibattery_161_reparatie").exists())
            self.assertIn("# lokaal", changed.read_text())
            self.assertTrue((old / "energy.sqlite3").exists())

    def test_dependency_blocks_move(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)
            (p / "packages").mkdir()
            (p / "configuration.yaml").write_text(
                "homeassistant:\n  packages: !include_dir_named packages\n# omnibattery_161_reparatie\n"
            )
            (p / "omnibattery_161_reparatie").mkdir()
            self.assertTrue(any("OVERSLAAN" in i for i in migrate(p)))

    def test_refuse_two_databases(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)
            (p / "omni_energy_archive").mkdir()
            (p / "omnibattery/data").mkdir(parents=True)
            with self.assertRaises(RuntimeError):
                prepare_base(p)


class DashboardTests(unittest.TestCase):
    def test_preserve_layout_and_idempotent(self):
        config = {
            "title": "Origineel",
            "views": [
                {
                    "title": "Vandaag",
                    "path": "vandaag",
                    "type": "sections",
                    "sections": [
                        {
                            "type": "grid",
                            "cards": [
                                {
                                    "type": "tile",
                                    "entity": "switch.omnibattery_discharge_reserve",
                                },
                                {"type": "markdown", "content": "Mijn tekst"},
                            ],
                        }
                    ],
                },
                {
                    "title": "Morgen",
                    "path": "morgen",
                    "type": "sections",
                    "sections": [{"type": "grid", "cards": []}],
                },
            ],
        }
        new, notes = patch(config)
        again, _ = patch(new)
        self.assertEqual(new, again)
        self.assertEqual(
            config["views"][0]["sections"][0]["cards"][0]["entity"],
            "switch.omnibattery_discharge_reserve",
        )
        self.assertIn("Mijn tekst", json.dumps(new))
        self.assertIn("Accupercentage · gepland", json.dumps(new, ensure_ascii=False))


class RealHistory(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("OMNI_TEST_DB"), "private local database not in repository"
    )
    def test_real_history_unchanged(self):
        source = Path(os.environ["OMNI_TEST_DB"])
        with tempfile.TemporaryDirectory() as t:
            target = Path(t) / "db.sqlite3"
            with (
                closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src,
                closing(sqlite3.connect(target)) as dst,
            ):
                src.backup(dst)
            a = Archive(target)
            with closing(a.connect()) as db:
                before = db.execute(
                    "select count(*),sum(valid),min(ts),max(ts) from samples"
                ).fetchone()
                old = db.execute(
                    "select sum(actual),sum(no_battery),sum(fixed_virtual),sum(fixed_no),sum(seconds),sum(missing),sum(reset) from results"
                ).fetchone()
                settings = a.get(db, "settings")
                settings = {
                    k: v for k, v in settings.items() if k not in ("zone", "algorithm")
                }
                sample_rows = db.execute("select * from samples order by ts").fetchall()
            a.recalculate(Settings(**settings), force=True)
            with closing(a.connect()) as db:
                new = db.execute(
                    "select sum(actual),sum(no_battery),sum(fixed_virtual),sum(fixed_no),sum(seconds),sum(missing),sum(reset) from results"
                ).fetchone()
                self.assertEqual(
                    db.execute("select * from samples order by ts").fetchall(),
                    sample_rows,
                )
                self.assertEqual(
                    db.execute("pragma integrity_check").fetchone()[0], "ok"
                )
            for x, y in zip(old[:6], new[:6]):
                self.assertAlmostEqual(x, y, places=6)
            self.assertLessEqual(new[6], old[6])
            print("\nREAL DATA", before, "before", old, "after", new)


if __name__ == "__main__":
    unittest.main()
