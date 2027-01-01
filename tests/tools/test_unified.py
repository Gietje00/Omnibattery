"""Migration safety and live household data on a four-battery installation."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

from custom_components.omnibattery.tools import dashboard_site, installation
from custom_components.omnibattery.tools.bootstrap import ACTIVE
from custom_components.omnibattery.tools.bridge import prepare
from custom_components.omnibattery.tools.live_power import CELL, PACK, cell_power
from custom_components.omnibattery.tools.profile_options import save_helpers
from custom_components.omnibattery.tools.upgrade import (
    NEW,
    OLD,
    prepare_packages,
    restore_packages,
)
from jinja2 import Environment


def old_install(root):
    (root / "configuration.yaml").write_text(
        "homeassistant:\n  packages: !include_dir_named packages\n"
    )
    folder = root / "packages"
    folder.mkdir()
    for name in ACTIVE:
        (folder / name).write_text(f"!include ../{OLD}{name}\n")
    return folder


def sensor(v, unit, **attrs):
    return NS(
        state=str(v),
        last_updated=datetime.now(timezone.utc),
        attributes={"unit_of_measurement": unit, **attrs},
    )


class Files(TestCase):
    def test_move_old_pointers_without_moving_database(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            f = old_install(root)
            a = root / "omni_energy_archive"
            a.mkdir()
            db = a / "energy.sqlite3"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("create table sentinel (n integer)")
                conn.execute("insert into sentinel values (42)")
            before = db.read_bytes()
            journal = Path(prepare_packages(root)["journal"])
            self.assertTrue(all(NEW in (f / n).read_text() for n in ACTIVE))
            self.assertEqual(db.read_bytes(), before)
            with closing(sqlite3.connect(journal / "energy.sqlite3")) as conn:
                self.assertEqual(
                    conn.execute("select n from sentinel").fetchone()[0], 42
                )
            restore_packages(root, journal)
            self.assertTrue(all(OLD in (f / n).read_text() for n in ACTIVE))

    def test_preserve_local_content_and_central_pointers(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            f = old_install(root)
            a = f / ACTIVE[0]
            a.write_text(
                "sensor:\n- platform: omni_energy_archive\ninput_number:\n  lokaal:\n    min: 0\n    max: 1\n"
            )
            central = root / "omnibattery" / "packages"
            central.mkdir(parents=True)
            name = ACTIVE[1]
            (f / name).write_text(f"!include ../omnibattery/packages/{name}\n")
            (central / name).write_text(f"!include ../../{OLD}{name}\n")
            report = prepare_packages(root)
            self.assertTrue(a.read_text().startswith("input_number:"))
            self.assertIn("lokaal:", a.read_text())
            self.assertIn(NEW, (central / name).read_text())
            a.write_text("# Local change")
            with self.assertRaises(ValueError):
                restore_packages(root, report["journal"])
            self.assertEqual(a.read_text(), "# Local change")

    def test_reject_other_archive_and_partial_setup(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            f = old_install(root)
            extra = f / "custom.yaml"
            extra.write_text("sensor:\n- platform: omni_energy_archive\n")
            with self.assertRaises(ValueError):
                prepare_packages(root)
            self.assertTrue(all(OLD in (f / n).read_text() for n in ACTIVE))
            extra.unlink()
            (f / ACTIVE[-1]).unlink()
            with self.assertRaises(ValueError):
                prepare_packages(root)
            self.assertIn(OLD, (f / ACTIVE[0]).read_text())

    def test_new_setup_has_no_second_integration(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "configuration.yaml").write_text("default_config:\n")
            prepare_packages(root)
            for name in ACTIVE:
                p = root / "packages" / name
                self.assertIn(NEW, p.read_text())
                source = Path(installation.__file__).parent / "bundled" / name
                self.assertNotIn("platform: omni_energy_archive", source.read_text())

    def test_fleet_tariffs_and_telemetry(self):
        phases = ["l1", "l1", "l2", "l3"]
        units = [
            NS(
                name=f"M{i}",
                phase=p,
                brand="marstek",
                battery_version="v3",
                is_available=True,
                data={
                    "battery_soc": 52 + i,
                    "battery_total_energy": 5.12,
                    "battery_power": 100,
                },
            )
            for i, p in enumerate(phases)
        ]
        data = {
            "batteries": [{"name": b.name, "brand": b.brand} for b in units],
            "three_phase_enabled": True,
            "consumption_sensor": "sensor.p1",
            "solar_production_sensor": "sensor.pv",
            "price_sensor": "sensor.omnibattery_inkoopprijs",
        }
        states = {
            PACK: sensor(100, "W"),
            CELL: sensor(400, "W"),
            "sensor.p1": sensor(803, "W"),
            "sensor.pv": sensor(1200, "W"),
            "sensor.spot": sensor(
                0.11,
                "€/kWh",
                raw_today=[
                    dict(
                        start="2026-01-02T00:00:00+01:00",
                        end="2026-01-02T00:15:00+01:00",
                        value=0.11,
                    )
                ],
            ),
        }
        for i in (1, 2, 3):
            data[f"phase_{i}_current_sensor"] = f"sensor.phase_{i}"
            data[f"phase_{i}_fuse_size"] = 25
            states[f"sensor.phase_{i}"] = sensor(10 + i, "A")
        for key, s in states.items():
            s.entity_id = key
        entry = NS(entry_id="core", data=data, options={})
        ctrl = NS(coordinators=units, _coordinator_delivered_power=lambda b: 100)
        hass = NS(
            config_entries=NS(async_entries=lambda _: [entry]),
            states=NS(get=states.get, async_all=lambda d: list(states.values())),
            data={"omnibattery": {"core": {"controller": ctrl}}},
        )
        info = installation.describe(hass)
        self.assertEqual(info["capacity_kwh"], 20.48)
        self.assertEqual(
            [x["phase"] for x in info["batteries"]], ["L1", "L1", "L2", "L3"]
        )
        self.assertEqual(info["phases"][0]["margin_a"], 14)
        self.assertEqual(installation.sources(hass)["grid"], "sensor.p1")
        self.assertEqual(installation.sources(hass)["price"], "sensor.spot")
        self.assertFalse(installation.valid_price(hass, data["price_sensor"]))
        self.assertEqual(cell_power(hass), (400, CELL))
        states.pop(CELL)
        self.assertEqual(cell_power(hass), (None, None))
        states["sensor.phase_1"].last_updated -= timedelta(seconds=30)
        units[0].is_available = False
        info = installation.describe(hass)
        self.assertIsNone(info["capacity_kwh"])
        self.assertIsNone(info["phases"][0]["margin_a"])
        self.assertEqual(info["online"], 3)
        self.assertIsNone(info["batteries"][0]["soc"])

    def test_site_cards_parse_and_render(self):
        env = Environment()
        for name in ("FLEET", "PHASES", "METERS", "EV", "SLOTS", "HISTORY"):
            template = env.from_string(getattr(dashboard_site, name))
            self.assertTrue(
                template.render(
                    state_attr=lambda *args: None, states=lambda e: "active"
                ).strip()
            )
        self.assertIn(
            "Marstek",
            env.from_string(dashboard_site.FLEET).render(
                states=lambda e: "4 / 4",
                state_attr=lambda e, k: {
                    "batteries": [
                        dict(
                            name="Accu",
                            phase="L1",
                            online=True,
                            soc=50,
                            model="v3",
                            brand="Marstek",
                            ac_w=100,
                        )
                    ],
                    "capacity_kwh": 20.48,
                }.get(k),
            ),
        )


class Migration(IsolatedAsyncioTestCase):
    async def test_preserve_options_and_backup_on_disable(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            old_install(root)
            old = NS(entry_id="old", options={"auto_import": True}, disabled_by=None)
            current = NS(entry_id="new", options={"pd": 23})

            async def executor(fn, *args):
                return fn(*args)

            manager = NS(
                async_entries=lambda domain: (
                    [old] if domain == "omni_energy_archive" else [current]
                ),
                async_set_disabled_by=AsyncMock(return_value=True),
            )
            hass = NS(
                config_entries=manager,
                config=NS(path=lambda: d),
                data={},
                async_add_executor_job=executor,
            )
            result = await prepare(hass, current)
            self.assertTrue(
                result["auto_import"]
                and result["tools_enabled"]
                and result["tools_migrated"]
            )
            self.assertEqual(result["pd"], 23)
            self.assertTrue(
                (
                    root / "omnibattery" / "migration_backups" / result["tools_backup"]
                ).exists()
            )
            manager.async_set_disabled_by.assert_awaited_once()

    async def test_tariff_update_reverts_partial_write(self):
        states = {
            "input_number.a": sensor(0.1, "€/kWh", min=0, max=1),
            "input_number.b": sensor(0.2, "€/kWh", min=0, max=1),
        }

        async def change(domain, service, data, **kwargs):
            if data["value"] == 0.9:
                raise ValueError("unavailable")
            states[data["entity_id"]].state = str(data["value"])

        hass = NS(states=NS(get=states.get), services=NS(async_call=change))
        with self.assertRaises(ValueError):
            await save_helpers(
                hass, None, {"input_number.a": 0.4, "input_number.b": 0.9}
            )
        self.assertEqual(states["input_number.a"].state, "0.1")
