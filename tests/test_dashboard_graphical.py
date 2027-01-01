"""Rendering contract for the managed UI. These tests never address a real device."""

import json
import os
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.omnibattery.tools.dashboard_bootstrap import (
    charts_available,
    create_file,
    managed_path,
)
from custom_components.omnibattery.tools.dashboard_graphical import graphical
from custom_components.omnibattery.tools.dashboard_manage import read_restore
from custom_components.omnibattery.tools.dashboard_preview import MASTER, PREVIEW
from custom_components.omnibattery.tools.dashboard_v3 import (
    default_dashboard,
    native_dashboard,
)
from custom_components.omnibattery.tools.fleet_sensors import MeterSensor


def cards(cfg, path):
    return [
        c
        for v in cfg["views"]
        if v["path"] == path
        for s in v["sections"]
        for c in s["cards"]
    ]


def charts(cfg, path):
    return [c for c in cards(cfg, path) if c.get("type") == "custom:apexcharts-card"]


def test_standard_design():
    cfg = default_dashboard()
    assert [
        len(charts(cfg, p))
        for p in ("overzicht", "vandaag", "morgen", "besparing", "proefplanning")
    ] == [2, 5, 6, 10, 3]
    assert (
        len([c for c in cards(cfg, "besparing") if c["type"] == "statistics-graph"])
        == 5
    )
    assert {v["path"] for v in cfg["views"]} == {
        v["path"] for v in native_dashboard()["views"]
    }
    assert "switch.turn_on" not in str(cards(cfg, "proefplanning"))
    assert not any(
        key in str(cfg)
        for key in (
            "zendure_4000",
            "omni_energy_archive.",
            "meterkast_dynamische_stroomprijs",
            "kwh_meter_productievermogen",
            "dashboard-telefoon",
        )
    )
    for v in cfg["views"]:
        assert v["max_columns"] == 2
        for c in charts(cfg, v["path"]):
            assert c["layout"] == "classic"
            assert c["series"]
            assert "perform-action" not in str(c)
    for name in ("Slim laden", "Ontlaadreserve & prijzen"):
        card = next(c for c in cards(cfg, "instellingen") if c.get("title") == name)
        for row in card["entities"]:
            assert row["conditions"][0]["entity"] == row["row"]["entity"]
    for c in cards(cfg, "overzicht"):
        tap = c.get("card", {}).get("tap_action", {})
        if tap.get("perform_action", "").startswith("switch."):
            assert tap.get("confirmation") and tap["target"]["entity_id"] == MASTER


def test_reserve_tile_is_optional_and_migrates_only_the_default_group(tmp_path):
    cfg = default_dashboard()
    reserve = "binary_sensor.omnibattery_discharge_reserve_status"

    def group(data):
        return next(
            card
            for card in cards(data, "overzicht")
            if card.get("type") == "grid" and reserve in str(card)
        )

    wrapper = group(cfg)["cards"][1]
    assert wrapper["type"] == "conditional"
    assert wrapper["conditions"] == [
        {"condition": "state", "entity": reserve, "state": ["on", "off"]}
    ]
    assert wrapper["card"]["entity"] == reserve
    assert wrapper["card"]["icon_tap_action"] == {"action": "more-info"}
    legacy = json.loads(json.dumps(cfg))
    group(legacy)["cards"][1] = wrapper["card"]
    path = managed_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(legacy))
    create_file(tmp_path)
    assert json.loads(path.read_text()) == cfg
    assert read_restore(path.parent / "updates", cfg)[1] == legacy
    create_file(tmp_path)
    assert len(list((path.parent / "updates").glob("*.json"))) == 1
    group(legacy)["cards"][1]["name"] = "Eigen status"
    assert graphical(json.loads(json.dumps(legacy))) == legacy


def test_upgrade_backup_preserve_and_restore(tmp_path):
    cfg = native_dashboard()
    path = managed_path(tmp_path)
    path.parent.mkdir(parents=True)
    local = {"type": "markdown", "content": "handmatige aanpassing"}
    cfg["views"][0]["sections"][0]["cards"].append(local)
    cfg["views"].append({"path": "local", "title": "Eigen", "cards": [local]})
    path.write_text(json.dumps(cfg))
    create_file(tmp_path)
    upgraded = json.loads(path.read_text())
    assert len(charts(upgraded, "overzicht")) == 2
    edited = json.loads(path.read_text())
    edited["views"][0]["sections"][0]["cards"].append(local)
    assert graphical(json.loads(json.dumps(edited))) == edited
    assert local in cards(upgraded, "overzicht")
    assert upgraded["views"][-1] == cfg["views"][-1]
    create_file(tmp_path)
    assert json.loads(path.read_text()) == upgraded
    folder = path.parent / "updates"
    file, original = read_restore(folder, upgraded)
    assert original == cfg
    assert len(list(folder.glob("*.json"))) == 1
    file.rename(file.with_suffix(".restored"))
    path.write_text(json.dumps(original))
    create_file(tmp_path)
    assert json.loads(path.read_text()) == original


def test_no_resource_and_renamed_switch(tmp_path):
    ids = {MASTER: "switch.group_custom", PREVIEW: "sensor.price_simulation"}
    path = create_file(tmp_path, ids=ids, charts=False)
    assert "custom:apexcharts-card" not in path.read_text()
    assert "Grafieken installeren" in path.read_text()
    create_file(tmp_path, ids=ids)
    data = path.read_text()
    assert "Grafieken installeren" not in data
    assert ids[MASTER] in data and MASTER not in data
    assert PREVIEW not in str(cards(json.loads(data), "proefplanning"))
    assert json.loads(data) == graphical(json.loads(data), ids)
    create_file(tmp_path, ids=ids, charts=False)
    assert path.read_text() == data


@pytest.mark.asyncio
async def test_resource_registry():
    from homeassistant.components.lovelace.const import LOVELACE_DATA

    resources = SimpleNamespace(
        async_get_info=AsyncMock(), async_items=Mock(return_value=[])
    )
    hass = SimpleNamespace(data={LOVELACE_DATA: SimpleNamespace(resources=resources)})
    assert not await charts_available(hass)
    resources.async_items.return_value = [
        {"url": "/hacsfiles/apexcharts-card/apexcharts-card.js?version=1"}
    ]
    assert await charts_available(hass)
    assert resources.async_get_info.await_count == 2


def test_display_meters_use_current_sources():
    states = {}

    def set_state(e, v, **attrs):
        states[e] = SimpleNamespace(state=v, attributes=attrs)

    hass = SimpleNamespace(states=SimpleNamespace(get=states.get))
    grid, pv = MeterSensor("grid"), MeterSensor("pv")
    for meter in (grid, pv):
        meter.hass = hass
        meter.async_write_ha_state = Mock()
        meter._refresh()
        assert meter.native_value is None
    set_state("input_text.omni_tools_grid_source", "sensor.test_grid")
    set_state("sensor.test_grid", "-1.42", unit_of_measurement="kW")
    grid._refresh()
    assert grid.native_value == -1420
    set_state("sensor.test_grid", 100, unit_of_measurement="kWh")
    grid._refresh()
    assert grid.native_value is None
    set_state("input_text.omni_tools_pv_source", "sensor.growatt_example_total_power")
    set_state("sensor.growatt_example_total_power", "298", unit_of_measurement="W")
    set_state("sun.sun", "below_horizon", elevation=-18)
    pv._refresh()
    assert pv.native_value == 298
    for i in [1, 2]:
        set_state(f"sensor.growatt_example_pv{i}_power", "0", unit_of_measurement="W")
    pv._refresh()
    assert pv.native_value == 0
    assert pv.extra_state_attributes["night_corrected"]
    assert states["sensor.growatt_example_total_power"].state == "298"


@pytest.mark.skipif(
    not shutil.which("node"),
    reason="Node is needed to exercise the Lovelace JavaScript",
)
def test_chart_values_and_gaps():
    cfg = default_dashboard()
    data = {
        path: charts(cfg, path)
        for path in ("overzicht", "proefplanning", "vandaag", "morgen", "besparing")
    }
    js = r"""
const charts=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const assert=require('node:assert/strict');
const t=Date.parse('2027-01-01T00:00:00+01:00'),q=900000,day=96*q;
Date.now=()=>t+4*q;
const block=i=>({start:new Date(t+i*q).toISOString(),end:new Date(t+(i+1)*q).toISOString()});
const states={};
const set=(key,state,attributes={})=>{states[key]={state,attributes};};
const src='sensor.omnibattery_nl_uurprijs_incl_btw';
set('sensor.omni_tools_accus','4 / 4',{min_soc:15});
set('input_text.omni_tools_price_source',src);
set('input_number.omni_allin_opslag','0.12');
set('input_boolean.omni_tools_config_confirmed','off');
set(src,'0.123',{unit_of_measurement:'EUR/kWh',raw_today:[{...block(0),value:-0.2},{...block(2),value:0}],raw_tomorrow:[{...block(96),value:0.1}]});
const timeline={local_date:'2027-01-01',current_index:4,
 operations:{actual_action_mask:[2,1,4,0],actual_charge_to_battery_kwh:[0.5],actual_soc_pct:[31,32,31,15],planned_soc_pct:[null,null,null,null,40],planned_action_mask:[null,null,null,null,2],planned_source:[null,null,null,null,'plan']},
 series:{actual_coverage_s:[900,900,900,900],consumption_actual_kwh:[0.25,0.5,0.75,1],consumption_actual_coverage_s:[900,900,900,900]},
 extended_projection:[0,1,2,3].map(i=>({...block(96+i),soc_end_pct:52+i,action_mask:2,consumption_kwh:0.75,solar_kwh:0.1,grid_to_battery_kwh:0.45}))};
set('sensor.omnibattery_daily_operation_timeline','2027-01-01',timeline);
const tr={generated:new Date(Date.now()).toISOString(),start_soc:48,with_prices:true,intervals:[{...block(4),p1:47,soc:49,action:'Netladen',car:1.75}]};
set('sensor.omni_tools_proefplanning','OK',tr);
let tested=0;
function run(path,c,s,empty=false){
 const series=charts[path][c].series[s],lo=path==='morgen'?t+day:t;
 if(!series.data_generator)return [];
 const fn=new Function('entity','hass','start','end',series.data_generator);
 const result=fn(empty?{}:states[series.entity]||{attributes:{points:[[t,0],[t+q,2]]}},{states:empty?{}:states},new Date(lo),new Date(lo+day));
 assert.ok(Array.isArray(result));
 let prev=-1;
 for(const [stamp,val] of result){
  assert.ok(Number.isFinite(stamp)&&stamp>=lo&&stamp<=lo+day&&stamp>prev);
  assert.ok(val===null||Number.isFinite(val));prev=stamp;
 }
 if(!empty)tested++;
 return result;
}
for(const [p,cs] of Object.entries(charts))cs.forEach((c,i)=>c.series.forEach((s,j)=>{run(p,i,j);run(p,i,j,true);}));
assert.ok(tested>60);
const first=(p,c,s)=>run(p,c,s)[0]?.[1];
assert.equal(first('vandaag',0,0),31);
assert.equal(first('vandaag',2,0),1);
assert.equal(new Map(run('vandaag',2,4)).get(t+3*q),1);
assert.equal(first('vandaag',3,0),1000);
assert.equal(first('vandaag',3,2),2000);
assert.equal(first('vandaag',4,2),2.5);
assert.equal(first('morgen',3,2),1800);
assert.equal(first('morgen',4,1),3);
assert.equal(first('morgen',5,0),0.45);
assert.equal(new Map(run('morgen',0,0)).get(t+day+q),52);
assert.equal(first('proefplanning',1,1),48);
assert.equal(first('proefplanning',2,0),1.75);
assert.equal(new Map(run('proefplanning',0,0)).get(t+4*q),1);
assert.ok(Math.abs(first('vandaag',1,0)+0.08)<1e-8);
assert.equal(new Map(run('vandaag',1,0)).get(t+q),null);
assert.deepEqual(run('vandaag',1,1),[]);
assert.equal(first('morgen',1,0),0.22);
states[src].attributes.price_in_cents=true;
assert.deepEqual(run('vandaag',1,0),[]);
set('input_boolean.omni_tools_config_confirmed','on');
set('sensor.omnibattery_terugleverprijs','0.02',{raw_today:[{...block(0),value:-0.04}]});
assert.equal(first('vandaag',1,1),-0.04);
set('input_boolean.omni_export_floor_zero','on');
assert.equal(first('vandaag',1,1),0);
states[src].attributes.price_in_cents=false;
set('input_number.omni_export_btw_factor','1.21');
set('input_number.omni_export_aftrek','0.01');
states[src].attributes.raw_tomorrow[0].value=-0.121;
assert.equal(first('morgen',1,1),0);
assert.ok(Math.abs(first('vandaag',1,0)+0.08)<1e-8);
assert.equal(new Map(run('vandaag',1,1)).get(t+q),null);
set('input_boolean.omni_export_floor_zero','off');
assert.ok(Math.abs(first('morgen',1,1)+0.11)<1e-8);
assert.equal(first('vandaag',1,1),-0.04);
timeline.stale=true;
assert.deepEqual(run('morgen',0,0),[]);
assert.deepEqual(run('morgen',2,0),[]);
assert.deepEqual(run('morgen',3,2),[]);
assert.equal(first('vandaag',0,0),31);
tr.generated='2026-01-01';
assert.deepEqual(run('proefplanning',1,1),[]);
"""
    subprocess.run(
        ["node", "-e", js],
        input=json.dumps(data),
        env={**os.environ, "TZ": "Europe/Amsterdam"},
        text=True,
        check=True,
        timeout=20,
    )
