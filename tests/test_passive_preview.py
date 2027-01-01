"""Simulations receive a snapshot, never a controller or a service registry."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import jinja2
import pytest

from custom_components.omnibattery.pv_check import night_residual
from custom_components.omnibattery.tools.dashboard_bootstrap import create_file
from custom_components.omnibattery.tools.dashboard_preview import MASTER, add_preview
from custom_components.omnibattery.tools.dashboard_v3 import default_dashboard
from custom_components.omnibattery.tools.preview import Fleet, simulate, split_forecast
from custom_components.omnibattery.tools.preview_select import PreviewSelect
from custom_components.omnibattery.tools.preview_sensor import (
    CHOICE,
    TIMELINE,
    _input,
)

ZONE = "Europe/Amsterdam"
Z = ZoneInfo(ZONE)
Q = timedelta(minutes=15)
START = datetime(2027, 1, 1, 18, 11, 32, tzinfo=UTC)
F = Fleet(20.48, 69.5, 15, 95, 10, 10, 17.2, 0.85)
EV = {
    "phases": "l1+l2",
    "amps": 15,
    "start": "22:00:00",
    "departure": "07:00:00",
    "mode": "off",
}


def snapshot(now=START):
    local = now.astimezone(Z)
    midnight = (
        (local + timedelta(days=1))
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .astimezone(UTC)
    )
    tomorrow = [
        {
            "start": (midnight + Q * i).isoformat(),
            "end": (midnight + Q * (i + 1)).isoformat(),
            "consumption_kwh": 0.14,
            "solar_kwh": 0.0,
        }
        for i in range(48)
    ]
    tl = {
        "local_date": local.date().isoformat(),
        "interval_minutes": 15,
        "timeline_available": True,
        "stale": False,
        "series": {
            "consumption_forecast_kwh": [0.16] * 96,
            "solar_forecast_kwh": [0] * 96,
        },
        "generated_at": now.isoformat(),
        "extended_projection": tomorrow,
        "sources": {
            "consumption_forecast": "legacy_daily",
            "solar_forecast": "zero_fallback",
        },
    }
    prices = [
        {
            "start": (midnight + Q * i).isoformat(),
            "end": (midnight + Q * (i + 1)).isoformat(),
            "value": 0.04 if 12 <= i < 20 else 0.22,
        }
        for i in range(-100, 48)
    ]
    return tl, prices


def run(target=0, invalid=None):
    tl, raw = snapshot()
    if invalid:
        invalid(tl, raw)
    before = deepcopy((tl, raw))
    result = simulate(START, ZONE, tl, F, raw, 0.1244, EV, target)
    assert before == (tl, raw)
    return result


@pytest.mark.parametrize("target", [0, 8, 10, 12])
def test_ev_not_actuated(target):
    r = run(target)
    assert len(r["intervals"]) == 68 and r["with_prices"]
    assert abs(sum(i["car"] for i in r["intervals"]) - target) < 0.01
    if target:
        assert datetime.fromisoformat(r["ev_window"][0]).astimezone(Z).hour == 3
        assert datetime.fromisoformat(r["ev_window"][1]).astimezone(Z).hour == 5
        assert r["ev_grid_only"] is all(
            q["action"] == "Vasthouden" for q in r["intervals"] if q["car"]
        )
    else:
        assert r["ev_window"] is None
        assert r["ev_grid_only"] is False
    assert all(15 <= i["soc"] <= 95 and 15 <= i["p1"] <= 95 for i in r["intervals"])
    assert r["intervals"][0]["start"] == START.isoformat()
    json.dumps(r, allow_nan=False)


@pytest.mark.parametrize(
    "bad",
    [
        lambda t, p: p.clear(),
        lambda t, p: p.pop(),
        lambda t, p: p.append(p[-1]),
        lambda t, p: p[-1].update(value="NaN"),
    ],
)
def test_missing_price_does_not_invent_slots(bad):
    r = run(0, bad)
    assert not r["with_prices"] and r["grid_stored_kwh"] is None
    assert all(i["price"] is None and i["soc"] is None for i in r["intervals"])
    with pytest.raises(ValueError):
        run(8, bad)


@pytest.mark.parametrize(
    "bad",
    [
        lambda t, p: t.update(stale=True),
        lambda t, p: t["extended_projection"].pop(1),
        lambda t, p: t["series"].update(consumption_forecast_kwh=[None] * 96),
        lambda t, p: t.update(generated_at=(START - timedelta(minutes=6)).isoformat()),
    ],
)
def test_invalid_forecast_blocks_simulation(bad):
    with pytest.raises(ValueError):
        run(0, bad)


@pytest.mark.parametrize(
    "date,n",
    [
        (datetime(2027, 3, 28, 0, 0, tzinfo=Z), 92),
        (datetime(2027, 10, 31, 0, 0, tzinfo=Z), 100),
    ],
)
def test_dst(date, n):
    now = date.astimezone(UTC)
    t, _ = snapshot(now)
    rows = split_forecast(t, now, Z)
    assert len(rows) == n + 48
    assert all(b - a == Q for a, b, *_ in rows)


def st(state, **kw):
    return SimpleNamespace(state=str(state), attributes=kw)


def test_checked_source_and_unconfirmed_price():
    tl, raw = snapshot()
    pv = "sensor.growatt_inverter_total_power"
    rates = "sensor.omnibattery_nl_uurprijs_incl_btw"
    data = {
        TIMELINE: st("ok", **tl),
        CHOICE: st("8 kWh"),
        "sensor.omni_tools_accus": st(
            "ok", batteries=[{"soc": 69.5, "capacity_kwh": 5.12, "online": True}] * 4
        ),
        "input_text.omni_tools_price_source": st(rates),
        "input_number.omni_allin_opslag": st(0.1244),
        rates: st(0.115, raw_today=raw, unit_of_measurement="EUR/kWh"),
        "sun.sun": st("below_horizon", elevation=-22),
        pv: st(298, unit_of_measurement="W"),
    }
    for k, v in {
        "capacity": 20.48,
        "minimum": 15,
        "maximum": 95,
        "charge": 10,
        "discharge": 10,
        "efficiency": 0.85,
    }.items():
        data["input_number.omni_archief_" + k] = st(v)
    for i in [1, 2]:
        data[f"sensor.growatt_inverter_pv{i}_power"] = st(0, unit_of_measurement="W")
    hass = SimpleNamespace(
        config=SimpleNamespace(time_zone=ZONE), states=SimpleNamespace(get=data.get)
    )
    entry = SimpleNamespace(
        data={
            "batteries": [{}] * 4,
            "site_vehicle": EV,
            "max_contracted_power": 17200,
            "solar_production_sensor": pv,
        }
    )
    args, flags = _input(hass, entry)
    assert args[-1] == 8 and args[-3] == 0.1244 and args[3] == F
    assert flags["confirmed"] is False and any(
        "Growatt" in w for w in flags["warnings"]
    )
    assert night_residual(hass, pv)
    data["sun.sun"] = st("above_horizon", elevation=10)
    assert not night_residual(hass, pv)
    data["sun.sun"] = st("below_horizon", elevation=-11)
    data["sensor.growatt_inverter_pv2_power"] = st(18, unit_of_measurement="W")
    assert not night_residual(hass, pv)
    data[rates].attributes["unit_of_measurement"] = "ct/kWh"
    assert not _input(hass, entry)[0][4]
    data["sensor.omni_tools_accus"].attributes["batteries"][1]["online"] = False
    with pytest.raises(ValueError):
        _input(hass, entry)


def test_dashboard_updates_original_preserves_controls(tmp_path):
    cfg = default_dashboard()
    assert len([v for v in cfg["views"] if v["path"] == "proefplanning"]) == 1
    assert add_preview(deepcopy(cfg)) == cfg
    controls = [{"entity": f"switch.unit_{i}", "name": str(i)} for i in range(4)]
    path = create_file(tmp_path, controls, charts=False)
    old = json.loads(path.read_text())
    old["views"] = [v for v in old["views"] if v["path"] != "proefplanning"]
    for v in old["views"]:
        if v["path"] == "overzicht":
            del v["sections"][0]["cards"][:2]
        if v["path"] == "morgen":
            del v["sections"][0]["cards"][:1]
        if v["path"] == "omni-accus":
            del v["sections"][0]["cards"][:3]
    old["views"].append({"path": "custom", "cards": [{"title": "Bewaard"}]})
    path.write_text(json.dumps(old))
    create_file(tmp_path, controls, {MASTER: MASTER})
    updated = path.read_text()
    view = next(v for v in json.loads(updated)["views"] if v["path"] == "omni-accus")
    legacy = view["sections"][1]["cards"][-1]
    assert legacy["entities"] == controls
    assert legacy["visibility"] == [
        {"condition": "state", "entity": MASTER, "state": "unavailable"}
    ]
    for state, command in [
        ("off", "switch.turn_on"),
        ("on", "switch.turn_off"),
        ("unknown", "switch.turn_off"),
    ]:
        visible = [
            card["card"]["tap_action"]
            for card in view["sections"][0]["cards"][1:3]
            if state in card["conditions"][0]["state"]
        ]
        assert len(visible) == 1 and visible[0]["perform_action"] == command
        assert (
            visible[0]["confirmation"] and visible[0]["target"]["entity_id"] == MASTER
        )

    assert json.loads(updated)["views"][-1] == old["views"][-1]
    assert len(list((path.parent / "updates").glob("*.json"))) == 1
    create_file(tmp_path)
    assert path.read_text() == updated
    assert MASTER in updated and "switch.turn_on" in updated


def test_dashboard_templates_and_control_separation():
    cfg = default_dashboard()
    view = next(v for v in cfg["views"] if v["path"] == "proefplanning")
    assert MASTER not in str(view) and "perform-action" not in str(view)
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    for case in [{}, run(10), run(0, lambda t, r: r.clear())]:
        case.update(warnings=["Test"], confirmed=False, surcharge=0.1244)
        for group in view["sections"]:
            for card in group["cards"]:
                content = card.get("content")
                if content:
                    html = env.from_string(content).render(
                        state_attr=lambda e, k, case=case: case.get(k),
                        is_state=lambda *a: False,
                        as_datetime=datetime.fromisoformat,
                        as_local=lambda d: d.astimezone(Z),
                    )
                    assert html.strip() and "None" not in html
    assert PreviewSelect().current_option == "Geen extra lading"
