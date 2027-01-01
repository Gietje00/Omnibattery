import json, shutil, subprocess, unittest
from pathlib import Path
import yaml
from jinja2 import Environment
import sys

ROOT = Path(__file__).resolve().parents[2]
from custom_components.omnibattery.tools.dashboard import patch
from custom_components.omnibattery.tools import VERSION

BUNDLE = ROOT / "custom_components/omnibattery/tools/bundled"


class ConfigTests(unittest.TestCase):
    def test_yaml_and_templates(self):
        count = 0

        def walk(v):
            nonlocal count
            if isinstance(v, dict):
                for x in v.values():
                    walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)
            elif isinstance(v, str) and ("{{" in v or "{%" in v):
                Environment().parse(v)
                count += 1

        for f in BUNDLE.glob("*.yaml"):
            walk(yaml.safe_load(f.read_text()))
        self.assertGreater(count, 30)

    def test_js_syntax(self):
        if not shutil.which("node"):
            self.skipTest("Node not installed")
        cfg = {
            "views": [
                {
                    "path": "morgen",
                    "type": "sections",
                    "sections": [{"type": "grid", "cards": []}],
                },
                {
                    "path": "vandaag",
                    "cards": [
                        {
                            "type": "custom:apexcharts-card",
                            "header": {"title": "Zon & verbruik"},
                        }
                    ],
                },
            ]
        }
        new, _ = patch(cfg)
        count = 0

        def walk(v):
            nonlocal count
            if isinstance(v, dict):
                if "data_generator" in v:
                    subprocess.run(
                        [
                            "node",
                            "-e",
                            'new Function("entity","start","end",JSON.parse(process.argv[1]))',
                            json.dumps(v["data_generator"]),
                        ],
                        check=True,
                        capture_output=True,
                    )
                    count += 1
                for x in v.values():
                    walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)

        walk(new)
        self.assertGreaterEqual(count, 9)

    def test_manifest(self):
        m = json.loads(
            (ROOT / "custom_components/omnibattery/manifest.json").read_text()
        )
        self.assertEqual(m["domain"], "omnibattery")
        self.assertEqual(m["version"], VERSION)
        self.assertRegex(VERSION, r"^\d+\.\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
