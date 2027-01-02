"""Independent virtual clock, isolation from live controls and compact upgrades."""

import asyncio
import json
import shutil
import subprocess
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import Mock

import jinja2
import pytest

from custom_components.omnibattery.tools.dashboard_bootstrap import create_file
from custom_components.omnibattery.tools.dashboard_compact import without_trial
from custom_components.omnibattery.tools.dashboard_v3 import default_dashboard
from custom_components.omnibattery.tools.dashboard_virtual import SENSOR, virtual_view
from custom_components.omnibattery.tools.virtual import (
    Settings,
    advance,
    forecast,
    initial,
    present,
    price_map,
    validate_store,
)
from custom_components.omnibattery.tools.virtual_sensor import TIMELINE, VirtualSensor
from tests.test_passive_preview import START, ZONE, F, Q, Z, snapshot

CFG = Settings(F, "legacy", 0, None, None, False)
TICK = timedelta(seconds=15)


def plan(energy=4.1, settings=CFG, periods=None, change=None):
    tl, raw = snapshot()
    if change:
        change(tl)
    raw = raw[:periods]
    return forecast(
        START, ZONE, tl, settings, price_map(raw), price_map(raw), energy, energy
    )


def test_partial_last_day_and_full_horizon():
    short = plan(periods=100)
    assert len(short["intervals"]) == 20
    assert short["limited"] == "prices"
    midnight = START.replace(hour=23, minute=0, second=0)
    assert short["until"] == midnight.isoformat()
    first = short["intervals"][0]
    assert first["start"] == START.isoformat() and first["load_kw"] == pytest.approx(
        0.64
    )
    assert plan()["grid_charge"] > 0
    tl, raw = snapshot()
    for i in range(48, 96):
        times = {
            "start": (midnight + Q * i).isoformat(),
            "end": (midnight + Q * (i + 1)).isoformat(),
        }
        tl["extended_projection"].append(dict(times, consumption_kwh=0.14, solar_kwh=0))
        raw.append(dict(times, value=0.22))
    data = forecast(START, ZONE, tl, CFG, price_map(raw), {}, 4.1, 4.1)
    assert data["until"] == (midnight + timedelta(days=1)).isoformat()
    assert data["limited"] is None
    assert len(data["intervals"]) == 116


@pytest.mark.parametrize("mode", ["legacy", "improved", "shadow"])
def test_charges_only_when_beneficial(mode):
    settings = replace(CFG, mode=mode)
    low = plan(settings=settings)
    assert low["grid_charge"] > 0
    assert all(b["reason"] for b in low["blocks"])
    assert all(
        r["price"] == 0.04 for r in low["intervals"] if r["action"] == "Netladen"
    )
    assert all(
        15 - 1e-6 <= r[k] <= 95 + 1e-6 for r in low["intervals"] for k in ("soc", "p1")
    )
    high = plan(14.2, settings)
    assert high["grid_charge"] == 0 and "voorraad" in high["reason"]
    assert plan(settings=replace(settings, max_price=0.03))["grid_charge"] == 0


def test_pricing_gaps_and_bad_forecast_never_invent_data():
    t = START.replace(minute=0, second=0)
    row = {"start": t.isoformat(), "end": (t + Q * 4).isoformat(), "value": -0.1}
    raw = price_map([row])
    assert [raw[t + Q * i] for i in range(4)] == [-0.1] * 4
    assert price_map([row, row])[t] is None
    tl, _ = snapshot()
    with pytest.raises(ValueError, match="inkoopprijs"):
        forecast(START, ZONE, tl, CFG, {}, raw, 5, 5)
    tl["series"]["solar_forecast_kwh"][78] = None
    assert len(forecast(START, ZONE, tl, CFG, raw, raw, 5, 5)["intervals"]) == 2
    tl["stale"] = True
    with pytest.raises(ValueError):
        forecast(START, ZONE, tl, CFG, raw, raw, 5, 5)


def slot(start=START, target=None, hold=False):
    return {
        "start": start.isoformat(),
        "end": (start + Q).isoformat(),
        "price": 0.1,
        "sell": 0.015,
        "target": target,
        "hold": hold,
    }


def test_solar_reserve_and_grid_limit():
    state = initial(START, CFG)
    st = advance(state, START + TICK, Z, CFG, ([slot()], 1, 3), (1, 3))
    assert st["charged"] == pytest.approx(2 / 240)
    assert st["kwh"] == pytest.approx(state["kwh"] + 2 * F.efficiency**0.5 / 240)
    assert st["cost"] == pytest.approx(0, abs=1e-10)
    st = advance(state, START + TICK, Z, CFG, ([slot(hold=True)], 1, 0), (1, 0))
    assert st["kwh"] == pytest.approx(state["kwh"]) and st["p1_kwh"] < st["kwh"]
    assert st["cost"] == pytest.approx(0.1 / 240)
    now = present(st, START + TICK, CFG, (16, 0), slot(target=18))
    assert now["kw"] == pytest.approx(1.2) and now["grid"] == pytest.approx(17.2)


def test_no_repeat_on_completed_quota_or_restart():
    state = initial(START, CFG)
    row = slot(target=state["kwh"] + 0.002)
    prev = ([row], 1, 0)
    first = advance(state, START + TICK, Z, CFG, prev, (1, 0))
    assert first["completed"] == row["end"]
    assert present(first, START + TICK, CFG, (1, 0), row)["action"] == "Ontladen"
    again = advance(first, START + 2 * TICK, Z, CFG, prev, (1, 0))
    assert first["kwh"] > again["kwh"]
    # A manual top-up does not overwrite the ledger. Do not replay an outage.
    updated = replace(CFG, fleet=replace(F, soc=95))
    saved = json.loads(json.dumps(again))
    after = advance(saved, START + Q, Z, updated, None, (2, 0))
    assert after["kwh"] == saved["kwh"] and after["missing"] == 870
    with pytest.raises(ValueError):
        validate_store(after, replace(CFG, fleet=replace(F, capacity=30)))


def test_midnight_and_missing_tick_preserve_stock_only():
    t = START.replace(hour=22, minute=59, second=50)
    state = initial(t, CFG)
    previous = (
        [slot(t - Q + timedelta(seconds=10)), slot(t + timedelta(seconds=10))],
        1,
        0,
    )
    new = advance(state, t + TICK, Z, CFG, previous, (1, 0))
    assert new["load"] == pytest.approx(5 / 3600)
    assert new["seconds"] == 5 and new["missing"] == 0
    assert new["kwh"] == pytest.approx(state["kwh"] - 15 / 3600 / CFG.model.eff)
    gap = advance(new, t + 5 * TICK, Z, CFG, previous, (1, 0))
    assert gap["kwh"] == new["kwh"] and gap["missing"] == 60


def simulator():
    tl, prices = snapshot()

    def state(**kw):
        return NS(state="on", attributes=kw)

    units = [
        {
            "capacity_kwh": 5.12,
            "soc": 20,
            "floor": 15,
            "ceiling": 95,
            "charge_w": 2500,
            "discharge_w": 2500,
            "online": True,
        }
        for i in range(4)
    ]
    tariff = state(raw_today=prices, unit_of_measurement="€/kWh")
    registry = {
        "sensor.omni_tools_accus": state(batteries=units),
        TIMELINE: state(**tl),
        "input_boolean.omni_tools_config_confirmed": state(),
        "sensor.omnibattery_inkoopprijs": tariff,
        "sensor.omnibattery_terugleverprijs": tariff,
    }
    entry = NS(entry_id="e", data={"batteries": [{}] * 4})
    tracker = NS(
        _learning_gap_reason=lambda *_: None,
        _derive_home_power_kw_unclamped=lambda: 1,
        _read_total_solar_power_kw=lambda: 0,
    )
    ctrl = NS(
        config_entry=entry,
        _consumption_tracker=tracker,
        round_trip_efficiency=0.85,
        max_contracted_power=17200,
        min_arbitrage_margin=None,
        max_price_threshold=None,
        discharge_price_threshold=None,
        negative_price_charging_enabled=False,
    )

    async def execute(fn, *args):
        return fn(*args)

    sensor = VirtualSensor(entry)
    sensor.hass = NS(
        states=registry,
        config=NS(time_zone=ZONE),
        data={"omnibattery": {"e": {"controller": ctrl}}},
        async_add_executor_job=execute,
        services=Mock(),
    )
    return sensor, units, tracker


@pytest.mark.asyncio
async def test_adapter_ignores_live_switches_manual_soc_and_no_service_calls():
    sensor, units, tracker = simulator()
    before = deepcopy(sensor.entry.data)
    _, attrs = await sensor._sample(START)
    assert attrs["grid_charge"] > 0 and attrs["current"]["soc"] == pytest.approx(20)
    for unit in units:
        unit["soc"] = 90
    _, attrs = await sensor._sample(START + TICK)
    assert attrs["real_soc"] == pytest.approx(90) and attrs["current"]["soc"] < 20
    tracker._learning_gap_reason = lambda *_: "Accu zonder meting"
    with pytest.raises(ValueError, match="zonder meting"):
        await sensor._sample(START + 2 * TICK)
    assert not sensor.hass.services.mock_calls
    assert sensor.entry.data == before


def test_upgrade_keeps_compact_dashboard_and_custom_tabs(tmp_path):
    old = without_trial(default_dashboard())
    old["views"] = [v for v in old["views"] if v["path"] != "virtueel"]
    old["views"].append({"path": "eigen", "title": "Eigen", "cards": []})
    for sec in old["views"][0]["sections"]:
        sec["cards"] = [c for c in sec["cards"] if "/virtueel" not in str(c)]
    path = create_file(tmp_path)
    path.write_text(json.dumps(old))
    create_file(tmp_path)
    new = json.loads(path.read_text())
    assert new["views"][-1] == old["views"][-1]
    assert (
        "/virtueel" in str(new["views"][0]) and "proefplanning" not in str(new).lower()
    )
    assert [v["path"] for v in new["views"]].count("virtueel") == 1
    assert (path.parent / "updates").is_dir()
    assert json.loads(create_file(tmp_path).read_text()) == new


@pytest.mark.asyncio
async def test_virtual_cards_render_and_scripts_are_read_only():
    sensor, _, _ = simulator()
    _, attrs = await sensor._sample(START)
    attrs["ledger"] = sensor._state
    view = virtual_view(True)
    assert not any(
        token in str(view)
        for token in (
            "tap_action",
            "perform_action",
            "switch.",
            "callService",
            "script.",
        )
    )
    cards = [c for sec in view["sections"] for c in sec["cards"]]
    for data in (attrs, {"reason": "Even geduld"}, {}):
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)

        def attr(entity, k, data=data):
            assert entity == SENSOR
            return data.get(k)

        env.globals.update(
            as_datetime=datetime.fromisoformat,
            as_timestamp=lambda x, *_: (
                x.timestamp()
                if isinstance(x, datetime)
                else datetime.fromisoformat(x).timestamp()
            ),
            now=lambda: START.astimezone(Z),
            as_local=lambda x: x.astimezone(Z),
            state_attr=attr,
        )
        rendered = [
            env.from_string(c["content"]).render()
            for c in cards
            if c["type"] == "markdown"
        ]
        if data == attrs:
            assert (
                "Netladen" in str(rendered)
                and "kWh" in str(rendered)
                and "02-01 12:00" in rendered[-1]
            )
        else:
            assert "gepauzeerd" in rendered[0]
    js = [x["data_generator"] for c in cards for x in c.get("series", [])]
    assert len(js) == 15
    if shutil.which("node"):
        await asyncio.to_thread(
            subprocess.run,
            [
                "node",
                "-e",
                """
const [a,js] = JSON.parse(require("fs").readFileSync(0,"utf8"));
const stamp = Date.parse(a.generated);
Date.now = () => stamp;
for(const src of js){
  const read = new Function("entity","start","end","hass",src);
  const pts=read({attributes:a},new Date(stamp-3600000),new Date(stamp+86400000),{});
  if (!pts.length || pts.some(([t,v])=>!Number.isFinite(t)||(v!==null&&!Number.isFinite(v)))) throw Error(src);
}""",
            ],
            input=json.dumps([attrs, js]),
            text=True,
            check=True,
        )


@pytest.mark.asyncio
async def test_persistence_with_home_assistant_store(tmp_path):
    """First real load, HA lifecycle save, then a different real charge on rejoin."""
    from unittest.mock import patch

    from homeassistant.core import HomeAssistant

    from custom_components.omnibattery.tools import virtual_sensor

    hass = HomeAssistant(str(tmp_path))
    sensor, units, _ = simulator()
    fake = sensor.hass
    hass.data.update(fake.data)
    hass.config.time_zone = ZONE
    for name, item in fake.states.items():
        hass.states.async_set(name, item.state, item.attributes)
    sensor.hass = hass
    with (
        patch.object(virtual_sensor, "datetime") as clock,
        patch.object(VirtualSensor, "async_write_ha_state"),
    ):
        clock.now.return_value = START
        await sensor.async_added_to_hass()
        await sensor._task
        assert sensor.native_value == "Ontladen", sensor.extra_state_attributes.get(
            "reason"
        )
        clock.now.return_value = START + TICK
        await sensor._update()
        saved = deepcopy(sensor.extra_state_attributes["ledger"])
        assert saved["seconds"] == 15
        await sensor.async_will_remove_from_hass()
        sensor._call_on_remove_callbacks()
        hass.states.async_set(
            "sensor.omni_tools_accus",
            "on",
            {"batteries": [{**u, "soc": 80} for u in units]},
        )
        replacement = VirtualSensor(sensor.entry)
        replacement.hass = hass
        clock.now.return_value = START + TICK * 4
        await replacement.async_added_to_hass()
        await replacement._task
        attrs = replacement.extra_state_attributes
        assert attrs["real_soc"] == pytest.approx(80)
        assert attrs["ledger"]["kwh"] == saved["kwh"]
        assert attrs["ledger"]["missing"] == 45
        await replacement.async_will_remove_from_hass()
        replacement._call_on_remove_callbacks()
    await hass.async_block_till_done()
