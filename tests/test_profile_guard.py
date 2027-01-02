"""Loss of battery power must not teach the profile to charge a phantom EV."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template

from custom_components.omnibattery.drivers.base import ReadGroup
from custom_components.omnibattery.infra.coordinator import (
    MarstekVenusDataUpdateCoordinator,
)
from custom_components.omnibattery.pricing.engine import PricingManager
from custom_components.omnibattery.sensor import ConsumptionProfileCaptureSensor
from custom_components.omnibattery.tools.dashboard_graphical import graphical
from custom_components.omnibattery.tools.dashboard_v3 import default_dashboard
from custom_components.omnibattery.tracking import consumption_tracker as ct
from tests.test_consumption_profile import _day, _profile
from tests.test_consumption_tracker import _battunit, _make_home_tracker, _w
from tests.test_coordinator_critical_telemetry import _coordinator

ZONE = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2027, 1, 2, 2, 5, tzinfo=ZONE)


def profile_at(when):
    profile = _profile()
    profile._hass.config.time_zone = ZONE.key
    profile._now = lambda: when
    profile.configuration_fingerprint = lambda: "test"
    profile.request_save = lambda: None
    return profile


def fleet(grid=4500, ac=-1000):
    batteries = [_battunit(ac) for _ in range(4)]
    for unit in batteries:
        unit.battery_manual_mode_enabled = True
        unit._profile_power_reports = {"ac_power": 100.0}
    tr = _make_home_tracker({"sensor.grid": _w(grid)}, batteries)
    tr._hass.config = SimpleNamespace(time_zone=ZONE.key)
    tr._consumption_profile = tr.consumption_profile = profile_at(NOW)
    tr._controller._consumption_tracker = tr
    tr._controller._household_energy_accumulator = 0.0
    tr._controller._daily_consumption_history = []
    tr._household_last_accumulation_time = None
    tr._vacation_periods = []
    return tr


async def sample(monkeypatch, tr, seconds):
    monkeypatch.setattr(ct.dt_util, "now", lambda: NOW + timedelta(seconds=seconds))
    monkeypatch.setattr(ct, "monotonic", lambda: 100.0 + seconds)
    await tr.accumulate_household_consumption()


@pytest.mark.parametrize(
    ("grid", "ac", "load"),
    [
        (4500, -1000, 0.5),  # manual charging
        (8200, -1000, 4.2),  # including a real 3.7 kW car on the meter
        (0, 125, 0.5),  # manual discharge to zero grid import
        (-500, 250, 0.5),  # net export
    ],
)
async def test_manual_battery_and_car_are_accounted_once(monkeypatch, grid, ac, load):
    tr = fleet(grid, ac)
    await sample(monkeypatch, tr, 0)
    await sample(monkeypatch, tr, 60)
    p = tr.consumption_profile
    assert tr._controller._household_energy_accumulator == pytest.approx(load / 60)
    assert p.days[0].energy_kwh[8] == pytest.approx(load / 60)
    assert p.learning_guard_diagnostics()["excluded_quarters_today"] == 0


async def test_gap_breaks_integration_and_recovery_does_not_bill_it(monkeypatch):
    tr = fleet()
    unit = tr._controller.coordinators[1]
    await sample(monkeypatch, tr, 0)
    await sample(monkeypatch, tr, 10)
    unit.is_available = False
    await sample(monkeypatch, tr, 20)
    await sample(monkeypatch, tr, 30)
    assert tr._derive_home_power_kw() == pytest.approx(1.5)
    assert tr._household_last_accumulation_time is None
    assert tr.consumption_profile._last_sample_time is None
    sensor = ConsumptionProfileCaptureSensor(tr._controller)
    attrs = sensor.extra_state_attributes
    assert attrs["learning_guard"] == "Accu 2 onbereikbaar"
    assert attrs["excluded_quarters_today"] == 1
    assert attrs["interval_coverage_s"][8] == 10
    unit.is_available = True
    await sample(monkeypatch, tr, 40)
    await sample(monkeypatch, tr, 50)
    assert tr._controller._household_energy_accumulator == pytest.approx(
        0.5 * 20 / 3600
    )
    assert sensor.extra_state_attributes["interval_coverage_s"][8] == 20
    assert "hersteld" in sensor.extra_state_attributes["learning_guard"]
    assert (
        tr.consumption_profile._training_interval(tr.consumption_profile.days[0], 8)
        is None
    )


@pytest.mark.parametrize(
    "problem",
    [
        "empty",
        "nan",
        "stale",
        "partial",
        "offline",
        "meter",
        "stale_meter",
        "missing_unit",
    ],
)
async def test_unsafe_inputs_are_visible_even_before_first_capture(
    monkeypatch, problem
):
    tr = fleet()
    unit = tr._controller.coordinators[0]
    if problem == "empty":
        unit.data = {}
    elif problem == "nan":
        unit.data["ac_power"] = float("nan")
    elif problem == "stale":
        unit._profile_power_reports["ac_power"] = 20
    elif problem == "partial":
        unit._profile_power_reports = {"battery_power": 100}
    elif problem == "offline":
        unit.is_available = False
    elif problem == "meter":
        tr._hass.states._mapping.clear()
    elif problem == "stale_meter":
        tr._hass.states.get("sensor.grid").last_reported = NOW - timedelta(seconds=70)
    else:
        tr._controller.config_entry = SimpleNamespace(data={"batteries": [{}] * 4})
        tr._controller.coordinators.pop()
    await sample(monkeypatch, tr, 0)
    sensor = ConsumptionProfileCaptureSensor(tr._controller)
    assert sensor.native_value is None
    assert sensor.extra_state_attributes["excluded_quarters_today"] == 1
    assert sensor.extra_state_attributes["last_exclusion_at"] == NOW.isoformat()
    assert tr._controller._household_energy_accumulator == 0


async def test_partial_poll_cannot_refresh_an_old_ac_register():
    co, _ = _coordinator(critical_succeeds=True)
    co._profile_power_reports = {}
    co.driver.read_groups = [ReadGroup("high", ("battery_soc", "ac_power"))]
    co.driver.read_telemetry = AsyncMock(
        side_effect=[
            {"battery_soc": 50, "ac_power": -1000},
            {"battery_soc": 51},
            {"battery_soc": 52, "ac_power": 0},
        ]
    )
    for fresh in (True, False, True):
        co._last_update_times.clear()
        await MarstekVenusDataUpdateCoordinator._async_update_data(co)
        assert ("ac_power" in co._profile_power_reports) is fresh
        assert co._is_connected
        if not fresh:
            assert co.data["ac_power"] == -1000  # physical data untouched


async def test_backfill_reload_forecast_and_legacy_do_not_reintroduce_bad_bins():
    day = NOW.date()
    p = profile_at(NOW)
    p.observe_learning_guard(NOW, "Accu 3 onbereikbaar")
    p.observe_learning_guard(NOW + timedelta(minutes=11), "Accu 3 onbereikbaar")
    p._merge_backfilled_day(day, _day(day, 0.1))
    p._days[day].energy_kwh[8:10] = [8, 8]
    import json

    payload = json.loads(json.dumps(p._store_payload()))
    payload["learning_exclusions"].extend([None, ["bad"], [10**100, "bad"]])
    tr = fleet()
    ctrl = tr._controller
    ctrl._daily_consumption_history = [(day - timedelta(days=1), 18), (day, 56)]
    current = NOW + timedelta(days=1)
    restored = tr.consumption_profile = tr._consumption_profile = profile_at(current)
    restored._store = SimpleNamespace(async_load=AsyncMock(return_value=payload))
    assert await tr.load_consumption_profile()
    assert ctrl._daily_consumption_history == [(day - timedelta(days=1), 18)]
    assert restored.current_day_capture(day)["interval_energy_kwh"][8] == 8
    assert restored._training_interval(restored.days[0], 7) == 0.1
    assert restored._training_interval(restored.days[0], 8) is None
    assert restored._training_interval(restored.days[0], 9) is None
    assert restored._training_interval(restored.days[0], 10) == 0.1
    assert restored.daily_energy_for_date(day) is None
    assert await tr.backfill_home_from_history(day) is None
    assert restored.learning_guard_diagnostics()["excluded_quarters_retained"] == 2
    assert restored.learning_guard_diagnostics()["excluded_quarters_today"] == 0
    ctrl._daily_home_energy_date = ctrl._household_accumulator_date = day
    ctrl._daily_home_energy_kwh = 99
    ctrl._household_energy_accumulator = 3
    assert PricingManager._get_consumed_today_kwh(ctrl, NOW) == (
        0,
        False,
        "excluded_intervals",
    )
    for i in range(1, 9):
        old = day - timedelta(days=i)
        restored.add_day(_day(old, 0.1))
    forecast = restored.forecast_for_date(current.date())
    assert forecast.mature
    assert forecast.intervals_kwh[8:10] == pytest.approx([0.1, 0.1])
    restored._prune(day + timedelta(days=29))
    assert not restored.has_blocked_intervals(day)


async def test_guard_does_not_replace_local_dashboard_cards(tmp_path):
    cfg = default_dashboard()
    title = "Beveiliging verbruiksprofiel"
    section = next(v for v in cfg["views"] if v["path"] == "diagnostiek")["sections"][0]
    section["cards"] = [c for c in section["cards"] if c.get("title") != title]
    mine = {"type": "markdown", "content": "eigen tekst"}
    section["cards"].append(mine)
    graphical(graphical(cfg))
    assert mine in section["cards"]
    cards = [c for c in section["cards"] if c.get("title") == title]
    assert len(cards) == 1
    hass = HomeAssistant(str(tmp_path))
    card = Template(cards[0]["content"], hass)
    assert "Wacht op metingen" in card.async_render()
    p = profile_at(NOW)
    entity = "sensor.omnibattery_consumption_profile_capture"
    p.observe_learning_guard(NOW, None)
    hass.states.async_set(entity, "0.5", p.learning_guard_diagnostics())
    assert "vandaag **0**" in card.async_render()
    p.observe_learning_guard(NOW, "Accu 3 onbereikbaar")
    hass.states.async_set(entity, "0.5", p.learning_guard_diagnostics())
    result = card.async_render()
    assert "Accu 3 onbereikbaar" in result and "vandaag **1**" in result


def test_guard_crosses_midnight_and_stops_before_clean_boundary():
    start = NOW.replace(hour=23, minute=59)
    p = profile_at(start)
    p.observe_learning_guard(start, "Accu 1 onbereikbaar")
    p.observe_learning_guard(start + timedelta(minutes=31), None)
    assert set(p._blocked[start.date()]) == {95}
    assert set(p._blocked[start.date() + timedelta(days=1)]) == {0, 1}


def test_missing_hour_is_skipped_and_repeated_hour_blocks_only_shared_bin():
    spring = datetime(2027, 3, 28, 1, 59, tzinfo=ZONE)
    p = profile_at(spring)
    p.observe_learning_guard(spring, "Accu 1 onbereikbaar")
    p.observe_learning_guard(spring.replace(hour=3, minute=1), None)
    assert set(p._blocked[spring.date()]) == {7, 12}
    autumn = datetime(2027, 10, 31, 2, 1, tzinfo=ZONE)
    p = profile_at(autumn)
    p.observe_learning_guard(autumn, "Accu 1 onbereikbaar")
    p.observe_learning_guard(autumn.replace(minute=2), None)
    p.observe_learning_guard(autumn.replace(fold=1), "Accu 1 onbereikbaar")
    assert set(p._blocked[autumn.date()]) == {8}


async def test_daily_capture_skips_an_unsafe_day_but_preserves_counters(monkeypatch):
    tr = fleet()
    monkeypatch.setattr(ct, "local_now", lambda: NOW)
    tr.save_consumption_history = AsyncMock()
    tr._controller._household_energy_accumulator = 25.0
    yesterday = NOW.date() - timedelta(days=1)
    tr._controller._daily_consumption_history = [(yesterday, 12)]
    tr.consumption_profile.observe_learning_guard(NOW, "Accu 1 onbereikbaar")
    await tr.capture_daily_consumption()
    assert tr._controller._household_energy_accumulator == 25.0
    assert tr._controller._daily_consumption_history == [(yesterday, 12)]


async def test_older_profile_store_loads_without_any_exclusions():
    p = profile_at(NOW)
    day = NOW.date() - timedelta(days=1)
    p.add_day(_day(day, 0.1))
    old = p._store_payload()
    old.pop("learning_exclusions")
    restored = profile_at(NOW)
    restored._store = SimpleNamespace(async_load=AsyncMock(return_value=old))
    assert await restored.async_load()
    assert restored.daily_energy_for_date(day) == pytest.approx(9.6)
    assert restored.learning_guard_diagnostics()["excluded_quarters_retained"] == 0


async def test_loss_after_scheduled_snapshot_cannot_enter_the_daily_average(
    monkeypatch,
):
    tr = fleet()
    tr.save_consumption_history = AsyncMock()
    tr._controller._daily_consumption_history = [
        (NOW.date() - timedelta(days=1), 18),
        (NOW.date(), 42),
    ]
    tr._controller.coordinators[1].is_available = False
    await sample(monkeypatch, tr, 0)
    await sample(monkeypatch, tr, 1)
    assert tr._controller._daily_consumption_history == [
        (NOW.date() - timedelta(days=1), 18)
    ]
    tr.save_consumption_history.assert_awaited_once()
