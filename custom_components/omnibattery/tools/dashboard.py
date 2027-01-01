"""Generate a reviewable patch of the actual storage dashboard; never write .storage."""

from pathlib import Path
import json, copy, time

MISSING = {
    "switch.omnibattery_discharge_reserve": "binary_sensor.omnibattery_discharge_reserve_status",
    "number.omnibattery_predictive_safety_margin_kwh": "number.omnibattery_predictive_safety_margin_pct",
}
REMOVED = {
    "number.omnibattery_discharge_reserve_min_saving",
    "number.omnibattery_capacity_protection_limit",
    "input_boolean.omnibattery_goedkope_reserve",
    "input_number.omnibattery_reserve_doel_soc",
    "input_number.omnibattery_reserve_max_inkoopprijs",
    "input_number.omnibattery_reserve_min_besparing",
    "input_number.omnibattery_reserve_goedkoopste_deel",
}
SENSOR = "sensor.omnibattery_daily_operation_timeline"
# Explicitly only use a projected numeric SOC field; no calculated SOC from guessed energy.
SOC_JS = """const a=entity.attributes||{}; if(a.stale===true)return []; const rows=a.extended_projection; if(!Array.isArray(rows))return []; const num=v=>v!==null&&v!==undefined&&String(v).trim()!==''&&Number.isFinite(Number(v))?Number(v):null; const d=new Date();d.setHours(0,0,0,0);d.setDate(d.getDate()+1);const e=new Date(d);e.setDate(e.getDate()+1);return rows.flatMap(r=>{const t=Date.parse(r.end);const v=num(r.soc_end_pct);return Number.isFinite(t)&&t>d.getTime()&&t<=e.getTime()&&v!==null&&v>=0&&v<=100?[[t,v]]:[];});"""
GRID_JS = """const rows=entity.attributes.selected_hours; if(!Array.isArray(rows))return [];const d=new Date();d.setHours(0,0,0,0);d.setDate(d.getDate()+1);const e=new Date(d);e.setDate(e.getDate()+1);return rows.flatMap(r=>{const t=Date.parse(r.start);return Number.isFinite(t)&&t>=d.getTime()&&t<e.getTime()?[[t,1]]:[];});"""


def flow_js(key):
    return """const a=entity.attributes||{};if(a.stale===true)return [];const rows=a.extended_projection;if(!Array.isArray(rows))return [];const d=new Date();d.setHours(0,0,0,0);d.setDate(d.getDate()+1);const e=new Date(d);e.setDate(e.getDate()+1);return rows.flatMap(r=>{const t=Date.parse(r.start);const v=r[KEY];return Number.isFinite(t)&&t>=d.getTime()&&t<e.getTime()&&v!==null&&v!==undefined&&String(v).trim()!==''&&Number.isFinite(Number(v))&&Number(v)>=0?[[t,Number(v)]]:[];});""".replace(
        "KEY", json.dumps(key)
    )


def chart(title, entity, generator, color, kind="line"):
    return {
        "type": "custom:apexcharts-card",
        "graph_span": "24h",
        "span": {"start": "day", "offset": "+1d"},
        "header": {"show": True, "title": title, "show_states": False},
        "update_interval": "1min",
        "apex_config": {
            "chart": {"height": 200},
            "xaxis": {"labels": {"datetimeUTC": False, "format": "HH:mm"}},
            "noData": {"text": "Geen bevestigde plangegevens"},
        },
        "series": [
            {
                "entity": entity,
                "name": title,
                "type": kind,
                "color": color,
                "extend_to": False,
                "show": {"legend_value": False, "in_header": False},
                "data_generator": generator,
            }
        ],
    }


def patch(cfg, phone_path="/dashboard-telefoon/0"):
    cfg = copy.deepcopy(cfg)
    notes = []

    def walk(v):
        if isinstance(v, list):
            out = []
            for i in v:
                if isinstance(i, str) and i in REMOVED:
                    notes.append("Verwijderd: " + i)
                    continue
                if isinstance(i, str) and i in MISSING:
                    notes.append(f"{i} -> {MISSING[i]}")
                    out.append(MISSING[i])
                    continue
                if isinstance(i, dict) and i.get("entity") in REMOVED:
                    notes.append("Verwijderd: " + i["entity"])
                    continue
                out.append(walk(i))
            return out
        if not isinstance(v, dict):
            return v
        old = v.get("entity")
        if old == "switch.omnibattery_discharge_reserve":
            # Keep card placement and name, remove toggle controls.
            if v.get("type") in (
                "tile",
                "button",
                "entity",
                "custom:button-card",
                None,
            ):
                n = {"entity": MISSING[old], "name": "Ontlaadreserve · status"}
                if v.get("type"):
                    n["type"] = "tile"
                    n["tap_action"] = {"action": "more-info"}
                if "grid_options" in v:
                    n["grid_options"] = v["grid_options"]
                notes.append("Ontlaadreserve omgezet naar alleen-lezen status")
                return n
        out = {}
        for k, x in v.items():
            if k == "entity" and isinstance(x, str) and x in MISSING:
                out[k] = MISSING[x]
                notes.append(f"{x} -> {out[k]}")
            else:
                out[k] = walk(x)
        if old == "number.omnibattery_predictive_safety_margin_kwh" and "name" in out:
            out["name"] = "Veiligheidsmarge zonneprognose (%)"
        return out

    cfg = walk(cfg)

    def exists(v, title):
        if isinstance(v, dict):
            return any(exists(x, title) for x in v.values())
        if isinstance(v, list):
            return any(exists(x, title) for x in v)
        return v == title

    def cards(view):
        if view.get("type") == "sections":
            sec = view.setdefault("sections", [])
            if not sec:
                sec.append({"type": "grid", "cards": []})
            return sec[0].setdefault("cards", [])
        return view.setdefault("cards", [])

    def all_cards(view):
        if view.get("type") == "sections":
            return [
                s.get("cards", [])
                for s in view.get("sections", [])
                if isinstance(s, dict)
            ]
        return [view.get("cards", [])]

    hourly = json.loads((Path(__file__).parent / "bundled" / "hourly.json").read_text())
    for view in cfg.get("views", []):
        name = view.get("path") or str(view.get("title", "")).lower()
        if name in ("vandaag", "morgen") and view.get("type") != "sections":
            if not exists(view, "Terug naar Telefoon"):
                cards(view).insert(
                    0,
                    {
                        "type": "button",
                        "name": "Terug naar Telefoon",
                        "icon": "mdi:arrow-left",
                        "show_state": False,
                        "tap_action": {
                            "action": "navigate",
                            "navigation_path": phone_path,
                        },
                        "hold_action": {"action": "none"},
                        "grid_options": {"columns": 6},
                    }
                    if view.get("type") == "sections"
                    else {
                        "type": "button",
                        "name": "Terug naar Telefoon",
                        "icon": "mdi:arrow-left",
                        "tap_action": {
                            "action": "navigate",
                            "navigation_path": phone_path,
                        },
                    },
                )
        if name == "vandaag":
            for group in all_cards(view):
                for i, c in enumerate(group):
                    if (
                        isinstance(c, dict)
                        and c.get("type") == "custom:apexcharts-card"
                        and str(c.get("header", {}).get("title", "")).startswith(
                            "Zon & verbruik"
                        )
                    ):
                        series = c.get("series", [])
                        modern = len(series) == 4 and all(
                            "actual_coverage_s" in str(x.get("data_generator", ""))
                            or "forecast_kwh" in str(x.get("data_generator", ""))
                            for x in series
                        )
                        if not modern:
                            group[i] = dict(
                                copy.deepcopy(hourly),
                                **(
                                    {"grid_options": c["grid_options"]}
                                    if "grid_options" in c
                                    else {}
                                ),
                            )
                            notes.append("Vandaag: uurcurve vervangen")
        if name == "morgen":
            group = cards(view)
            if not exists(view, "Accupercentage · gepland"):
                c = chart("Accupercentage · gepland", SENSOR, SOC_JS, "#65a30d")
                c["apex_config"]["yaxis"] = {"min": 0, "max": 100}
                group.append(c)
                notes.append(
                    "Morgen: SOC-curve toegevoegd; alleen bekende gepubliceerde waarden"
                )
            if (
                not exists(view, "Accuacties")
                and not exists(view, "Accuacties · geplande netlaadkwartieren")
                and not exists(view, "Accuacties · morgen")
            ):
                c = chart(
                    "Accuacties · geplande netlaadkwartieren",
                    "binary_sensor.omnibattery_predictive_charging_active",
                    GRID_JS,
                    "#16a34a",
                    "column",
                )
                c["apex_config"]["yaxis"] = {"min": 0, "max": 1, "show": False}
                group.append(c)
                notes.append(
                    "Morgen: netlaadkwartieren uit selected_hours; geen verzonnen ontlaadplanning"
                )
            if not exists(view, "Accuacties · geplande energie"):
                c = chart(
                    "Accuacties · geplande energie",
                    SENSOR,
                    flow_js("grid_to_battery_kwh"),
                    "#16a34a",
                    "column",
                )
                c["series"][0]["name"] = "Netladen"
                c["series"][0]["unit"] = "kWh"
                for key, label, color in [
                    ("solar_to_battery_kwh", "Zonneladen", "#eab308"),
                    ("discharge_from_battery_kwh", "Ontladen", "#3b82f6"),
                ]:
                    c["series"].append(
                        {
                            "entity": SENSOR,
                            "name": label,
                            "type": "column",
                            "color": color,
                            "unit": "kWh",
                            "extend_to": False,
                            "show": {"legend_value": False, "in_header": False},
                            "data_generator": flow_js(key),
                        }
                    )
                group.append(c)
                notes.append(
                    "Morgen: geplande energiestromen alleen indien expliciete velden aanwezig"
                )
        if name == "diagnostiek" and not exists(view, "OmniBattery Tools · diagnose"):
            cards(view).append(
                {
                    "type": "entities",
                    "title": "OmniBattery Tools · diagnose",
                    "entities": [
                        "sensor.omni_archief_compatibiliteit",
                        "sensor.omni_archief_status",
                        "sensor.omni_laadplanning_status",
                        "sensor.omnibattery_daily_cost",
                        "sensor.omnibattery_kosten_met_vandaag",
                        "number.omnibattery_round_trip_efficiency",
                    ],
                }
            )
    if __package__:
        from .dashboard_v2 import refine
    else:
        from dashboard_v2 import refine
    cfg = refine(cfg, phone_path, notes, SOC_JS, flow_js)
    if __package__:
        from .dashboard_v3 import refine_v3
    else:
        from dashboard_v3 import refine_v3
    cfg = refine_v3(cfg)
    if __package__:
        from .dashboard_history import refine_history
    else:
        from dashboard_history import refine_history
    cfg = refine_history(cfg)
    if exists(cfg, "sensor.omni_archief_grafiek_periode") and exists(
        cfg, "Cumulatieve kosten sinds installatie · 4 scenario’s"
    ):
        notes.append(
            "Kosten: vier scenario’s sinds eerste archiefmeting; Config Template Card vereist voor dynamisch bereik."
        )
    # report any complex JS, markdown, conditional or action references left untouched
    raw = json.dumps(cfg, ensure_ascii=False)
    if "sensor.omni_tools_accustatus" in raw:
        notes.append(
            "Live energiestromen gebruiken celvermogen. Doorgegeven zon wordt apart getoond."
        )
    for key in (*MISSING, *REMOVED):
        if key in raw:
            notes.append("HANDMATIG NAKIJKEN: " + key + " (complexe verwijzing)")
    return cfg, notes


def find_phone_path(config):
    phone_path = "/dashboard-telefoon/0"
    dashboards = Path(config) / ".storage" / "lovelace_dashboards"
    if dashboards.is_file():
        items = json.loads(dashboards.read_text()).get("data", {}).get("items", [])
        found = [
            x.get("url_path")
            for x in items
            if str(x.get("title", "")).casefold() == "telefoon" and x.get("url_path")
        ]
        if len(found) == 1:
            phone_path = "/" + found[0] + "/0"
    return phone_path


def export_dashboard(config):
    source = Path(config) / ".storage" / "lovelace.dashboard_omnibattery"
    data = json.loads(source.read_text())
    cfg = data["data"]["config"]
    phone_path = find_phone_path(config)
    new, notes = patch(cfg, phone_path)
    notes.append("Terugknop Telefoon: " + phone_path + " (controleer route)")
    folder = Path(config) / "omnibattery" / "dashboards"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = str(time.time_ns())
    path = folder / f"dashboard-voorstel-{stamp}.json"
    (folder / f"dashboard-origineel-{stamp}.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2)
    )
    path.write_text(json.dumps(new, ensure_ascii=False, indent=2))
    (folder / f"dashboard-controle-{stamp}.txt").write_text("\n".join(notes) + "\n")
    return str(path)
