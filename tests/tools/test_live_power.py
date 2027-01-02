"""Regression cases for the distinction between AC transfer and pack power."""

import sys
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import yaml
from jinja2.sandbox import ImmutableSandboxedEnvironment


from custom_components.omnibattery.tools.checks import numeric
from custom_components.omnibattery.tools.dashboard_live import FLOW, LEGACY, refine_live
from custom_components.omnibattery.tools.dashboard_manage import proposed
from custom_components.omnibattery.tools.dashboard_v3 import native_dashboard
from custom_components.omnibattery.tools.live_power import (
    AC_IN,
    AC_OUT,
    CELL,
    CHARGE,
    DISCHARGE,
    MODE,
    PACK,
    PV_FALLBACKS,
    PV_SOURCE,
    SOC,
    STATUS,
    Flow,
    cell_power,
    flow_status,
    watts,
)

PV = "sensor.kwh_meter_productievermogen"
HOME = "sensor.omnibattery_home_consumption"


def reading(value, unit="W"):
    return SimpleNamespace(state=str(value), attributes={"unit_of_measurement": unit})


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.data = {
            SOC: reading(97, "%"),
            PACK: reading(0),
            AC_IN: reading(0),
            AC_OUT: reading(525),
            PV: reading(525),
            HOME: reading(1156),
        }
        self.hass = SimpleNamespace(states=self.data)

    def flow(self):
        return flow_status(self.hass, cell_power(self.hass)[0])

    def test_passthrough_at_97_and_100(self):
        for soc in (97, 98, 100):
            self.data[SOC] = reading(soc, "%")
            self.assertEqual(self.flow(), Flow("Accu omzeild", 525, PV))
        self.assertEqual(self.data[HOME].state, "1156")

    def test_real_cell_power_beats_solar(self):
        self.data.update({PACK: reading(-150), AC_OUT: reading(675)})
        self.assertEqual(self.flow(), Flow("Ontladen", 150))
        self.data.update({PACK: reading(0.21, "kW"), AC_OUT: reading(315)})
        self.assertEqual(self.flow(), Flow("Laden", 210))
        self.data.update(
            {PACK: reading(-0.264, "kW"), PV: reading(0), AC_OUT: reading(264)}
        )
        self.assertEqual(self.flow(), Flow("Ontladen", 264))

    def test_thresholds_and_reserve(self):
        self.data[MODE] = reading("price_reserve_hold")
        for power in (0, -10, 10):
            self.data[PACK] = reading(power)
            self.assertEqual(self.flow().status, "Accu omzeild")
        self.data[PV] = reading(10)
        self.assertEqual(self.flow().status, "Vasthouden")
        self.data[PACK] = reading(-11)
        self.assertEqual(self.flow(), Flow("Ontladen", 11))
        self.data[PACK] = reading(11)
        self.assertEqual(self.flow(), Flow("Laden", 11))

    def test_invalid_is_not_zero_and_fallback_order(self):
        for invalid in [
            None,
            reading("unknown"),
            reading("unavailable"),
            reading(""),
            reading("nan"),
            reading("-inf"),
            reading(525, "kWh"),
        ]:
            self.assertIsNone(watts(invalid))
            self.data[PACK] = invalid
            self.assertIsNone(self.flow().status)
        self.data[CELL] = reading(-123)
        self.assertEqual(cell_power(self.hass), (-123, CELL))
        self.assertEqual(self.flow(), Flow("Ontladen", 123))
        self.data[PACK] = reading(0)
        self.assertEqual(cell_power(self.hass), (0, PACK))
        self.assertEqual(self.flow().status, "Accu omzeild")

    def test_passthrough_requires_both_directions_and_pv(self):
        for key, value in [
            (AC_IN, 11),
            (AC_IN, -1),
            (AC_IN, "unknown"),
            (AC_OUT, 10),
            (AC_OUT, "unavailable"),
            (PV, 0),
            (PV, "unknown"),
        ]:
            with self.subTest(key=key, value=value):
                self.setUp()
                self.data[key] = reading(value)
                self.assertEqual(self.flow(), Flow("In rust"))
        self.data[SOC] = reading("unknown")
        self.assertIsNone(self.flow().status)

    def test_configured_pv_and_device_fallback_are_never_summed(self):
        self.data[PV_FALLBACKS[0]] = reading(523)
        self.data[PV_SOURCE] = reading("sensor.pv")
        self.data["sensor.pv"] = reading(0.525, "kW")
        self.assertEqual(self.flow(), Flow("Accu omzeild", 525, "sensor.pv"))
        self.data["sensor.pv"] = reading(0)
        self.assertEqual(self.flow(), Flow("In rust"))
        self.data["sensor.pv"] = reading("unavailable")
        self.assertEqual(self.flow(), Flow("Accu omzeild", 523, PV_FALLBACKS[0]))


def render(template, status, watts):
    state = {STATUS: status, SOC: "97", MODE: "normal"}
    return (
        ImmutableSandboxedEnvironment()
        .from_string(template)
        .render(
            states=lambda key: state.get(key, "unknown"),
            state_attr=lambda key, attr: (
                watts if (key, attr) == (STATUS, "vermogen_w") else None
            ),
            is_number=lambda v: numeric(v) is not None,
            is_state=lambda key, v: state.get(key) == v,
        )
        .strip()
    )


class LiveDashboardTests(unittest.TestCase):
    def test_native_fresh_and_managed(self):
        new = native_dashboard()
        self.assertNotIn("custom:", str(new))
        overview = new["views"][0]["sections"][0]["cards"]
        self.assertEqual(sum(STATUS in str(c) for c in overview), 1)
        for key in (CHARGE, DISCHARGE, HOME):
            self.assertIn(key, str(overview))
        today = next(v for v in new["views"] if v["path"] == "vandaag")
        self.assertIn(DISCHARGE, str(today))
        self.assertIn(DISCHARGE, str(new["views"][-1]))
        old = deepcopy(new)
        old["views"][0]["sections"][0]["cards"] = [
            {
                "type": "entities",
                "title": "Live energiestromen",
                "entities": [SOC, HOME, AC_IN, AC_OUT],
            },
        ]
        updated, _ = proposed(old, "/dashboard-telefoon/0", True)
        self.assertIn(STATUS, str(updated))
        self.assertEqual(proposed(updated, "/dashboard-telefoon/0", True)[0], updated)
        self.assertNotIn(STATUS, str(old))

    def test_existing_folded_header_native_tiles_and_custom_graph(self):
        source = """type: markdown
content: >-
  ## Zendure Energiecentrum

  **OmniBattery · SolarFlow 4000 Mix AC+ · 8 kWh**

  {% set c=states('sensor.omnibattery_system_charge_power')|float(0)
  %}

  {% set
  d=states('sensor.omnibattery_system_discharge_power')|float(0) %}
  {% set mode=states('sensor.omnibattery_integration_status') %}
  {% set r=state_attr('binary_sensor.omnibattery_discharge_reserve_status','state') %}
  {% if mode in ['unknown','unavailable'] %}**⚪ Status onbekend**
  {% elif c>30 %}**🟢 Laden · {{ c|round(0) }} W**
  {% elif d>30 %}**🔵 Ontladen · {{ d|round(0) }} W**
  {% elif mode=='price_reserve_hold' %}**🟠 Vasthouden voor duurdere
  uren**
  {% else %}**⚪ Stand-by / geen significant accuvermogen**{% endif
  %}

  Accu **{{ states('sensor.omnibattery_system_soc') }}%** · Alarm
  **{{ states('sensor.omnibattery_alarm_status') }}**

  Ontlaadreserve {{ r or 'Onbekend' }}
"""
        header = yaml.safe_load(source)
        cards = [
            header,
            {"type": "heading", "heading": "Live energiestromen"},
            {
                "type": "grid",
                "cards": [
                    {"type": "tile", "entity": HOME, "name": "Huisverbruik"},
                    {
                        "type": "tile",
                        "entity": AC_IN,
                        "name": "Accu laden",
                        "color": "green",
                    },
                    {
                        "type": "tile",
                        "entity": AC_OUT,
                        "name": "Accu ontladen",
                        "color": "blue",
                    },
                    {"type": "tile", "entity": PV, "name": "Zonnepanelen"},
                    {"type": "tile", "entity": AC_OUT, "name": "Omvormer"},
                ],
            },
            {"type": "custom:apexcharts-card", "series": [{"entity": AC_OUT}]},
        ]
        view = {
            "path": "overzicht",
            "type": "sections",
            "sections": [{"type": "grid", "column_span": 2, "cards": cards}],
        }
        original = {"views": [view, {"path": "vandaag", "cards": []}]}
        before = deepcopy(original)
        result, _ = proposed(original, "/dashboard-telefoon/0", False)
        self.assertEqual(original, before)
        section = result["views"][0]["sections"][0]
        self.assertEqual(section["column_span"], 2)
        _, content, _, grid, chart = section["cards"]
        text = render(content["content"], "Accu omzeild", 525)
        for part in (
            "SolarFlow 4000",
            "☀️ Accu omzeild · 525 W zon",
            "97%",
            "Alarm",
            "Ontlaadreserve",
        ):
            self.assertIn(part, text)
        self.assertNotIn(AC_OUT, content["content"])
        self.assertEqual(
            [x["entity"] for x in grid["cards"]], [HOME, CHARGE, DISCHARGE, PV, AC_OUT]
        )
        self.assertEqual(grid["cards"][2]["color"], "blue")
        self.assertEqual(chart, cards[-1])
        self.assertEqual(proposed(result, "/dashboard-telefoon/0", False)[0], result)

    def test_personal_text_is_not_overwritten(self):
        content = "## Zendure Energiecentrum\n" + LEGACY.replace("c>30", "c>80")
        cfg = {
            "views": [
                {
                    "path": "overzicht",
                    "cards": [{"type": "markdown", "content": content}],
                }
            ]
        }
        self.assertEqual(refine_live(deepcopy(cfg)), cfg)

    def test_status_rendering(self):
        for mode, value, label in [
            ("Laden", 1220, "Laden · 1.220 W"),
            ("Ontladen", 150, "Ontladen · 150 W"),
            ("Vasthouden", None, "Vasthouden voor duurdere uren"),
            ("In rust", None, "In rust"),
            ("unavailable", None, "Accustatus onbekend"),
            ("Accu omzeild", None, "Accustatus onbekend"),
        ]:
            self.assertIn(label, render(FLOW, mode, value))

    def test_existing_personal_cumulative_chart_keeps_its_generator(self):
        from custom_components.omnibattery.tools.dashboard_history import TODAY, TOTAL

        cards = [
            {
                "type": "custom:apexcharts-card",
                "header": {"title": TODAY},
                "series": [],
            },
            {
                "type": "custom:apexcharts-card",
                "header": {"title": TOTAL},
                "all_series_config": {"data_generator": "return [];"},
            },
        ]
        view = {"path": "besparing", "cards": cards}
        result, notes = proposed({"views": [view]}, "/dashboard-telefoon/0", False)
        self.assertEqual(result["views"][0]["cards"][-2:], cards)
        self.assertNotIn("Config Template Card", str(notes))


class PhoneCardTests(unittest.TestCase):
    def test_button_card_uses_shared_status_and_animations(self):
        import json
        import shutil
        import subprocess

        card = yaml.safe_load(
            (
                Path(__file__).resolve().parents[2] / "examples/OmniBattery-tegel.yaml"
            ).read_text()
        )
        self.assertEqual(card["entity"], SOC)
        self.assertIn(STATUS, card["triggers_update"])
        self.assertNotIn(AC_OUT, str(card))
        self.assertIn("animation-direction: reverse", card["extra_styles"])
        self.assertIn("prefers-reduced-motion", card["extra_styles"])
        if not shutil.which("node"):
            self.skipTest("Node not installed")
        script = """
        const assert = require('node:assert/strict');
        const c = JSON.parse(process.argv[1]);
        const body = new Function('states', c.custom_fields.body.trim().slice(3,-3));
        const nav = new Function('hass', c.tap_action.navigation_path.trim().slice(3,-3));
        const draw = (state, watts, soc=97) => body({
          [c.entity]: {state: String(soc)},
          'sensor.omni_tools_accustatus': {state, attributes: {vermogen_w: watts}}
        });
        for (const [mode, w, text, flow] of [
          ['Accu omzeild',525,'Accu omzeild · 525 W zon',''],
          ['Laden',300,'Laden met 300 W','omni-in'],
          ['Ontladen',150,'Ontladen met 150 W','omni-out'],
          ['Vasthouden',null,'Vasthouden voor duurdere uren',''],
          ['In rust',null,'In rust',''],
          ['unavailable',null,'Accustatus onbekend',''],
          ['Laden',null,'Accustatus onbekend','']
        ]) {
          const html = draw(mode, w);
          assert(html.includes(text) && html.includes('width:97%'));
          assert(html.includes('class="omni-fill ' + flow + '"'));
        }
        assert(draw('Laden',100,'unknown').includes('Accupercentage onbekend'));
        assert.equal(nav({}),'/dashboard-omnibattery/vandaag');
        assert.equal(nav({panels:{one:{component_name:'lovelace',title:'OmniBattery',url_path:'energie'}}}),'/energie/vandaag');
        """
        subprocess.run(["node", "-e", script, json.dumps(card)], check=True)
