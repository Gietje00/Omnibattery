"""Contract, projection and view boundaries. No device or network access."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import pytest
import yaml
from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template
from homeassistant.util import dt as dt_util

from custom_components.omnibattery import ChargeDischargeController
from custom_components.omnibattery.tools import dashboard_charts as charts
from custom_components.omnibattery.tools.dashboard_compact import without_trial
from custom_components.omnibattery.tools.dashboard_graphical import (
    FORECAST,
    PRICES,
    _tariff_card,
    graphical,
)
from custom_components.omnibattery.tools.dashboard_manage import proposed
from custom_components.omnibattery.tools.dashboard_preview import MASTER, add_preview
from custom_components.omnibattery.tools.dashboard_v3 import (
    contract_card,
    default_dashboard,
    markdown,
    native_dashboard,
)
from custom_components.omnibattery.tools.forecast_view import forecast_info
from custom_components.omnibattery.tools.profile_options import (
    FLOOR_ENTITY,
    save_helpers,
)

ZONE = ZoneInfo("Europe/Amsterdam")
BUY = "sensor.omnibattery_inkoopprijs"
SOURCE = "sensor.omnibattery_nl_uurprijs_incl_btw"
CONFIRMED = "input_boolean.omni_tools_config_confirmed"
EXTRA = "input_number.omni_allin_opslag"
SOLAR = "sensor.solar_remaining"
TARIFFS = Path("custom_components/omnibattery/tools/bundled/omnibattery_tarieven.yaml")


def state(v, **attrs):
    return NS(state=str(v), attributes=attrs)


def periods(day, rate=-0.242):
    start = datetime.combine(day, datetime.min.time(), tzinfo=ZONE)
    stop = (start + timedelta(days=1)).astimezone(UTC)
    q = timedelta(minutes=15)
    out = []
    t = start.astimezone(UTC)
    while t < stop:
        out.append({"start": t.isoformat(), "end": (t + q).isoformat(), "value": rate})
        t += q
    return out


@pytest.mark.parametrize(
    ("day", "n"), [("2027-01-02", 96), ("2027-03-28", 92), ("2027-10-31", 100)]
)
def test_passive_timeline_needs_a_complete_tariff_day(day, n):
    midnight = datetime.fromisoformat(day).replace(tzinfo=ZONE)
    now = midnight - timedelta(hours=2)
    raw = periods(midnight.date())
    assert len(raw) == n
    states = {
        BUY: state(0, raw_tomorrow=raw, unit_of_measurement="€/kWh"),
        CONFIRMED: state("on"),
        SOLAR: state(0, unit_of_measurement="kWh"),
    }
    controller = NS(
        hass=NS(states=NS(get=states.get), config=NS(time_zone=ZONE.key)),
        config_entry=NS(
            data={"solar_forecast_remaining_sensor": SOLAR},
            options={"tools_enabled": True},
        ),
        predictive_charging_enabled=False,
        predictive_charging_mode="time_slot",
    )

    def hours():
        return ChargeDischargeController._daily_operation_extension_hours(
            controller, now
        )

    assert hours() == 24
    rows = [dict(r, solar_kwh=(0.5 if i == 42 else 0)) for i, r in enumerate(raw)]
    tl = {
        "local_date": now.date().isoformat(),
        "timeline_available": True,
        "sources": {"solar_forecast": "provider"},
        "extended_projection": rows,
    }
    info = forecast_info(controller, tl)
    assert info["solar_sensor"] == SOLAR and info["solar_tomorrow_kwh"] == 0.5
    assert datetime.fromisoformat(info["until"]) == midnight + timedelta(days=1)
    tl["sources"]["solar_forecast"] = "zero_fallback"
    assert forecast_info(controller, tl)["solar_tomorrow_kwh"] is None
    del rows[12]
    assert "aaneengesloten" in forecast_info(controller, tl)["message"]
    for bad in [
        raw[:-1],
        raw + [raw[-1]],
        raw[1:] + [dict(raw[0], value=None)],
        periods(now.date()),
        [],
    ]:
        states[BUY].attributes["raw_tomorrow"] = bad
        assert hours() == 12
        assert "prijzen" in forecast_info(controller, tl)["message"]
    states[BUY].attributes["raw_tomorrow"] = raw
    states[BUY].attributes["restored"] = True
    assert hours() == 12
    states[CONFIRMED] = state("off")
    states["input_text.omni_tools_price_source"] = state(SOURCE)
    states[EXTRA] = state(0.1244)
    states[SOURCE] = state(0, raw_tomorrow=raw, unit_of_measurement="EUR/kWh")
    assert hours() == 24
    states[SOURCE].attributes["price_in_cents"] = True
    assert hours() == 12
    assert not controller.predictive_charging_enabled


@pytest.mark.parametrize("factory", [default_dashboard, native_dashboard])
def test_trial_removal_survives_upgrades_preserving_controls(factory):
    cfg = factory()
    own = {"type": "markdown", "content": "Persoonlijke kaart"}
    cfg["views"][0]["sections"][0]["cards"].append(own)
    compact = without_trial(deepcopy(cfg))
    assert "proefplanning" not in str(compact).lower()
    assert "omni_tools_proeflading" not in str(compact)
    assert MASTER in str(compact) and "switch.omnibattery_predictive_charging" in str(
        compact
    )
    assert add_preview(deepcopy(compact)) == compact
    upgraded = proposed(compact, None, True, True)[0]
    assert "proefplanning" not in str(upgraded).lower()
    assert "Persoonlijke kaart" in str(upgraded)
    trial = next(v for v in cfg["views"] if v["path"] == "proefplanning")
    trial["sections"][0]["cards"].append(own)
    saved = deepcopy(cfg)
    with pytest.raises(ValueError):
        without_trial(cfg)
    assert cfg == saved


def test_upgrades_only_supplied_price_cards():
    cfg = default_dashboard()
    old = deepcopy(cfg)
    for view in old["views"]:
        view["path"]
        for sec in view["sections"]:
            for i, c in enumerate(sec["cards"]):
                for new, prev in [
                    (contract_card(), contract_card(legacy=True)),
                    (_tariff_card(), _tariff_card(legacy=True)),
                    (charts.prices("today"), charts.prices("today", legacy=True)),
                    (charts.prices("tomorrow"), charts.prices("tomorrow", legacy=True)),
                    (markdown(FORECAST + "\n\n" + PRICES), markdown(PRICES)),
                ]:
                    if c == new:
                        sec["cards"][i] = prev
    assert old != cfg
    custom = dict(contract_card(legacy=True), title="Eigen tarieven")
    for x in (old, cfg):
        x["views"][0]["sections"][0]["cards"].append(custom)
    assert graphical(old) == cfg
    assert graphical(deepcopy(cfg)) == cfg


async def test_contract_rollback():
    calls = []

    async def record(domain, service, data, **kwargs):
        calls.append((service, data["entity_id"]))
        if data.get("value") == 0.2:
            raise ValueError("unavailable")

    states = {FLOOR_ENTITY: state("off"), EXTRA: state(0.1, min=0, max=1)}
    hass = NS(states=NS(get=states.get), services=NS(async_call=record))
    with pytest.raises(ValueError):
        await save_helpers(hass, None, {FLOOR_ENTITY: True, EXTRA: 0.2})
    assert calls == [
        ("turn_on", FLOOR_ENTITY),
        ("set_value", EXTRA),
        ("set_value", EXTRA),
        ("turn_off", FLOOR_ENTITY),
    ]


async def test_floor_ha_live_and_both_days(tmp_path, request):
    # Home Assistant changes its process-wide timezone, including other tests.
    previous = dt_util.DEFAULT_TIME_ZONE
    request.addfinalizer(lambda: dt_util.set_default_time_zone(previous))
    hass = HomeAssistant(str(tmp_path))
    await hass.config.async_set_time_zone(ZONE.key)
    today = dt_util.now().date()
    raw = periods(today)
    tomorrow = periods(today + timedelta(days=1))
    tomorrow[3]["value"] = 0.121
    tomorrow[4]["value"] = None
    put = hass.states.async_set
    for key, value in {
        "input_text.omni_tools_price_source": SOURCE,
        CONFIRMED: "on",
        "input_boolean.omni_tarief_helpers_ingesteld": "on",
        "input_number.omni_export_btw_factor": "1.21",
        "input_number.omni_export_aftrek": "0.01",
        EXTRA: "0.1244",
    }.items():
        put(key, value)
    put(SOURCE, "-0.242", {"raw_today": raw, "raw_tomorrow": tomorrow})
    cfg = yaml.safe_load(TARIFFS.read_text())
    assert "initial" not in cfg["input_boolean"]["omni_export_floor_zero"]
    buy, sell = cfg["template"][0]["sensor"][:2]

    def render(t):
        return Template(t, hass).async_render()

    for switch, v in [("off", -0.21), ("on", 0), ("off", -0.21)]:
        put(FLOOR_ENTITY, switch)
        assert render(buy["state"]) == pytest.approx(-0.1176)
        assert render(sell["state"]) == v
        assert {r["value"] for r in render(sell["attributes"]["raw_today"])} == {v}
        future = render(sell["attributes"]["raw_tomorrow"])
        assert len(future) == len(tomorrow) - 1
        assert {r["value"] for r in future} == {v, 0.09}
    put("input_boolean.omni_tools_fresh_install", "on")
    put(CONFIRMED, "off")
    assert not render(sell["availability"])


def test_repeated_night_load_is_learned_once_without_a_charger():
    """Only total measured demand is provided. No EV telemetry or extra session."""
    from tests.test_consumption_profile import ProfileDay, _profile

    today = datetime(2027, 1, 1, tzinfo=ZONE).date()

    def forecast(days, energy):
        history = {}
        for i in range(1, days + 1):
            day = today - timedelta(days=i)
            load = [0.1] * 96
            load[4:12] = [0.1 + energy / 8] * 8
            history[day] = ProfileDay(day, load, [900] * 96, complete=True)
        tracker = _profile(history)
        tracker._hass.config.time_zone = ZONE.key
        tracker._today = lambda: today
        return tracker.forecast_for_date(today + timedelta(days=1))

    assert not forecast(6, 10).mature
    baseline, with_car = forecast(7, 0), forecast(7, 10)
    assert baseline.mature and with_car.mature
    assert with_car.energy_kwh - baseline.energy_kwh == pytest.approx(10)
    assert sum(with_car.intervals_kwh[4:12]) - sum(
        baseline.intervals_kwh[4:12]
    ) == pytest.approx(10)
