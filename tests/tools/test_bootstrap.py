import json, sys, tempfile, unittest
from pathlib import Path

from custom_components.omnibattery.tools.bootstrap import install_packages, ACTIVE
from custom_components.omnibattery.tools.dashboard_v3 import (
    default_dashboard,
    native_dashboard,
    refine_v3,
)
from custom_components.omnibattery.tools.dashboard_bootstrap import create_file


class BootstrapTests(unittest.TestCase):
    def test_new_and_existing(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)
            c = p / "configuration.yaml"
            c.write_text("default_config:\n")
            r = install_packages(p)
            self.assertTrue(r["restart_required"])
            self.assertIn("packages: !include_dir_named packages", c.read_text())
            self.assertTrue(all((p / "packages" / x).is_file() for x in ACTIVE))
            self.assertFalse(install_packages(p)["restart_required"])
            self.assertEqual(
                (Path(r["journal"]) / "configuration.yaml").read_text(),
                "default_config:\n",
            )

    def test_partial_preserved(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)
            (p / "packages").mkdir()
            (p / "configuration.yaml").write_text(
                "homeassistant:\n  packages: !include_dir_named packages\n"
            )
            f = p / "packages" / ACTIVE[0]
            f.write_text("local")
            with self.assertRaises(RuntimeError):
                install_packages(p)
            self.assertEqual(f.read_text(), "local")
            self.assertEqual(len(list((p / "packages").iterdir())), 1)

    def test_complex_config_not_overwritten(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)
            c = p / "configuration.yaml"
            c.write_text("homeassistant: !include local.yaml\n")
            with self.assertRaises(RuntimeError):
                install_packages(p)
            self.assertEqual(c.read_text(), "homeassistant: !include local.yaml\n")

    def test_fresh_dashboard_and_idempotence(self):
        import copy

        cfg = default_dashboard()
        self.assertEqual(refine_v3(copy.deepcopy(cfg)), cfg)
        self.assertIn("stroomstoring", [v["path"] for v in cfg["views"]])
        with tempfile.TemporaryDirectory() as t:
            path = create_file(t)
            self.assertEqual(json.loads(path.read_text()), cfg)
            path.write_text("local")
            create_file(t)
            self.assertEqual(path.read_text(), "local")

    def test_existing_switches_only_no_group_toggle(self):
        with tempfile.TemporaryDirectory() as t:
            rows = [{"entity": f"switch.test_{i}", "name": f"Battery {i}"} for i in range(4)]
            path = create_file(t, rows)
            view = next(v for v in json.loads(path.read_text())["views"] if v["path"] == "omni-accus")
            card = view["sections"][1]["cards"][-1]
            self.assertEqual(card["entities"], rows)
            self.assertFalse(card["show_header_toggle"])
            create_file(t)
            self.assertEqual(view, next(v for v in json.loads(path.read_text())["views"] if v["path"] == "omni-accus"))

    def test_price_controls_only_when_available(self):
        view = next(v for v in native_dashboard()["views"] if v["path"] == "instellingen")
        controls = next(c for s in view["sections"] for c in s["cards"] if c.get("title") == "OmniBattery")
        rows = [r for r in controls["entities"] if isinstance(r, dict)]
        self.assertEqual(len(rows), 2)
        for r in rows:
            self.assertEqual(r["type"], "conditional")
            self.assertEqual(r["conditions"][0]["entity"], r["row"]["entity"])
        self.assertEqual(rows[0]["conditions"][0]["state"], ["on", "off"])
        self.assertEqual(rows[1]["conditions"][0]["above"], 0)
