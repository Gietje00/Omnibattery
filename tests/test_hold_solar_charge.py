"""Solar-only plan holds prioritize the physical house/P1 meter."""
import asyncio
from datetime import datetime, timedelta
import math
from types import SimpleNamespace

import pytest

from custom_components.omnibattery import ChargeDischargeController as Controller
from custom_components.omnibattery.control.residual_load import (
    hold_solar_charge_ceiling_w,
    limit_hold_charge_allocation,
)
from custom_components.omnibattery.tracking.daily_timeline import (
    ACTION_GRID_CHARGE,
    ACTION_SOLAR_CHARGE,
)
from tests.test_residual_load import _battery, _controller
from tests.nom_house import House, T0
from tests.test_control_sample_scheduling import _state
from tests.test_daily_operation_manager import _runtime_controller, MADRID


@pytest.mark.parametrize("grid,charge,expected", [
    (500, 300, 0),   # 600 W PV, 800 W house, 300 W charging
    (600, 900, 300), # reduce, instead of throwing away the real surplus
    (-400, 300, 700),
    (0, 300, 300),
    (-3, 0, 0),     # round down instead of importing
    (None, 300, 0),
    (math.nan, 300, 0),
])
def test_physical_ac_charge_ceiling(grid, charge, expected):
    c = _controller([_battery("AC", ac_power=-charge)])
    assert hold_solar_charge_ceiling_w(c, grid) == expected


def test_minimum_charge_power_does_not_override_house_priority():
    c = _controller([_battery("AC", ac_power=-900)])
    c.min_charge_power = 400
    assert hold_solar_charge_ceiling_w(c, 600) == 0


def test_dc_pv_and_manual_consumption_are_not_credited_as_ac_surplus():
    dc = _battery("DC", mppt_pv=True, battery_power=800)
    manual = _battery("manual", ac_power=-900)
    manual.battery_manual_mode_enabled = True
    c = _controller([dc, manual])
    assert hold_solar_charge_ceiling_w(c, 300) == 0
    assert hold_solar_charge_ceiling_w(c, -150) == 150


def test_observed_charge_and_unavailable_telemetry_are_not_credited():
    observed = _battery("observed", ac_power=-900)
    observed.capabilities.supports_power_setpoint = False
    offline = _battery("offline", ac_power=-900, available=False)
    c = _controller([observed, offline])
    assert hold_solar_charge_ceiling_w(c, 300) == 0


def test_rounded_distribution_never_exceeds_household_surplus():
    assert limit_hold_charge_allocation({"a": 55, "b": 55}, 105) == {"a": 55, "b": 50}


def _hold(house):
    c = house.controller
    c._global_discharge_blockers = {"price_reserve": {}}
    c._is_operation_allowed = lambda charging: charging
    c._operation_blockers_for_log = lambda charging: "price_reserve"
    return c


def test_import_during_hold_reduces_running_charge_even_inside_deadband():
    house = House(house=900, solar=1200, with_nom=False)
    c = _hold(house)
    c.first_execution = False
    c.deadband = 1000
    c.previous_power = 900
    house.marstek.data["ac_power"] = -900
    house.run(2)
    assert 0 < house.command <= 300
    assert c.previous_power == house.command


def test_hold_stops_charging_when_house_uses_all_solar():
    house = House(house=800, solar=600, with_nom=False)
    c = _hold(house)
    c.first_execution = False
    c.deadband = 1000
    c.previous_power = 300
    house.marstek.data["ac_power"] = -300
    house.run(2)
    assert house.command == 0


def test_first_cycle_with_excluded_load_cannot_create_grid_charge():
    house = House(house=800, solar=600, with_nom=False)
    c = _hold(house)
    c.first_execution = True
    c._external_loads.calculate_adjustment = lambda: 1000
    house.run(2)
    assert house.command == 0


def test_real_solar_surplus_is_still_absorbed_while_holding():
    house = House(house=600, solar=1200, with_nom=False)
    _hold(house)
    house.run(60)
    assert house.command == pytest.approx(600, abs=50)
    assert max(house.commands) <= 600


def test_final_guard_overrides_relay_dwell_and_minimum_power():
    house = House(house=800, solar=600, with_nom=False)
    c = _hold(house)
    c.first_execution = False
    c.previous_power = 300
    house.marstek.data["ac_power"] = -300
    c._apply_relay_dwell = lambda *a, **k: 900
    house.run(2)
    assert house.command == 0


def test_planned_net_charging_is_not_capped_at_zero_import():
    house = House(house=400, with_nom=False)
    _hold(house)
    house.start_grid_charge()
    house.run(20)
    assert house.command > 0


def _diary(grid, charge, *, direct=False, planned=False):
    battery = _battery("AC", ac_power=-charge, mppt_pv=direct)
    if direct:
        battery.data["mppt1_power"] = 800
        battery.capabilities.mppt_power_keys = ("mppt1_power",)
    c = _runtime_controller([battery], solar_power_kw=1.2, grid_active=planned)
    c._global_discharge_blockers = {"price_reserve": {}}
    c._consumption_tracker._daily_grid_last_power_kw = grid / 1000
    return Controller._daily_operation_runtime_decision(
        c, datetime(2026, 12, 17, 11, 0, tzinfo=MADRID), sample_duration_s=2
    )["action_mask"]


def test_diary_does_not_hide_unplanned_import_behind_solar_label():
    # 2 s at 500 W is under the historical quarter-hour 50 Wh threshold.
    assert _diary(500, 300) == ACTION_GRID_CHARGE
    assert _diary(300, 900) == ACTION_GRID_CHARGE | ACTION_SOLAR_CHARGE
    assert _diary(0, 600) == ACTION_SOLAR_CHARGE
    assert _diary(600, 600, planned=True) == ACTION_GRID_CHARGE


def test_direct_dc_solar_is_not_relabelled_grid_when_house_imports():
    assert _diary(500, 0, direct=True) == ACTION_SOLAR_CHARGE
    assert _diary(500, 300, direct=True) == ACTION_SOLAR_CHARGE | ACTION_GRID_CHARGE


def test_unchanged_p1_sample_does_not_keep_unsafe_charge_command():
    house = House(house=800, solar=600, with_nom=False)
    c = _hold(house)
    c.first_execution = False
    c.previous_power = 300
    c.deadband = 1000
    house.marstek.data["ac_power"] = -300
    house.holder["state"] = _state(500, T0)
    c._last_sensor_report_time = T0
    c._last_control_sample_value = 500
    asyncio.run(c._run_control_cycle(now=T0 + timedelta(seconds=2)))
    assert house.command == 0


def test_stale_p1_export_cannot_keep_a_hold_charge_running():
    house = House(house=0, solar=600, with_nom=False)
    c = _hold(house)
    c.first_execution = False
    c.previous_power = 300
    house.marstek.data["ac_power"] = -300
    house.holder["state"] = _state(-300, T0)
    c._last_sensor_report_time = T0
    c._last_control_sample_value = -300
    asyncio.run(c._run_control_cycle(now=T0 + timedelta(seconds=100)))
    assert house.command == 0


def test_missing_p1_stops_solar_charge():
    house = House(house=0, solar=600, with_nom=False)
    c = _hold(house)
    c.previous_power = 300
    house.marstek.data["ac_power"] = -300
    c._apply_meter_transform = lambda state: None
    c._log_consumption_sensor_issue = lambda state: None
    c._stop_all_batteries_for_block = Controller._stop_all_batteries_for_block.__get__(c)
    asyncio.run(c._run_control_cycle(now=T0))
    assert house.command == 0
    assert c.previous_power == 0
