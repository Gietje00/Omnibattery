"""Meter isolation, physical grid budgets, price selection and Ratio session lifecycle."""

from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

import pytest
from custom_components.omnibattery import site_options as opts
from custom_components.omnibattery import site_runtime as runtime
from custom_components.omnibattery.pricing.chronological import EnergyInterval
from custom_components.omnibattery.site_plan import (
    MeterCheck,
    Period,
    next_window,
    parse_curve,
    plan,
    reserve_grid,
    tariff,
)

ZONE = ZoneInfo("Europe/Amsterdam")
T = datetime(2026, 12, 12, 22, tzinfo=ZONE).timestamp()


def at(t):
    return datetime.fromtimestamp(t, ZONE)


def state(v, unit="W", t=T, **attrs):
    return NS(
        state=str(v),
        last_reported=at(t),
        last_updated=at(t),
        attributes={"unit_of_measurement": unit, **attrs},
    )


@pytest.mark.parametrize(
    ("day", "hours"), [("2026-03-28", 8), ("2026-10-24", 10), ("2026-12-01", 9)]
)
def test_night_and_clock_changes(day, hours):
    local = datetime.fromisoformat(day + "T20:00").replace(tzinfo=ZONE)
    first, end = next_window(local, "22:00:00", "07:00")
    assert end - first == hours * 3600
    assert next_window(at(first + 4 * 3600), "22:00", "07:00") == (first, end)
    assert next_window(at(end), "22:00", "07:00")[0] > end


def test_orders_and_grid_priority():
    rows = [
        Period(T + i * 900, T + (i + 1) * 900, p)
        for i, p in enumerate((0.33, -0.03, 0.10, 0.01))
    ]
    car = plan(T, (T, T + 3600), 2, 4, rows)
    assert car.slots == (rows[1], rows[3])
    assert car.cost == -0.02 and car.reference == 0.30 and not car.due
    battery = plan(
        T, (T, T + 3600), 2, 4, rows, busy=[(T + 900, T + 1800)], priority="battery"
    )
    assert battery.slots == (rows[2], rows[3])
    assert plan(T, (T, T + 3600), 2, 4, rows, running=True).due
    assert plan(T + 3600, (T, T + 3600), 1, 4, rows).shortfall == 1


def test_missing_conflicting_and_negative_prices():
    rows = parse_curve(
        [
            {"start": at(T), "end": at(T + 900), "value": -0.05},
            {"start": at(T), "end": at(T + 900), "value": 0.23},
            {"start": at(T), "end": at(T + 900), "value": "nan"},
            {},
        ],
        ZONE,
    )
    assert len(rows) == 2 and tariff(rows, T, T + 900) is None
    blocked = plan(T, (T, T + 900), 1, 4, rows)
    assert not blocked.due and not blocked.known_prices and blocked.cost is None
    urgent = plan(T, (T, T + 900), 1, 4, rows, late_without_prices=True)
    assert urgent.due and urgent.cost is None and urgent.reference is None
    assert not plan(T, (T, T + 3600), 1, 4, [], late_without_prices=True).due


def test_car_does_not_create_battery_drain_or_double_count_pv():
    items = (
        EnergyInterval(at(T), at(T + 900), 0.2, 0.4),
        EnergyInterval(at(T + 900), at(T + 1800), 0.5, 0.1),
    )
    first, second = reserve_grid(items, [Period(T, T + 900, 0.1)], 4, ZONE)
    assert first.grid_load_kwh == pytest.approx(1.0)
    assert first.solar_kwh == pytest.approx(0.2)
    assert first.consumption_kwh == 0.2 and first.optimizer_flow == (1.2, 0.4, 0)
    assert second is items[1]
    capped = EnergyInterval(at(T), at(T + 900), 0.2, 0.1, 0.8, (0.8, 0.1, 0.1))
    assert reserve_grid([capped], [Period(T, T + 450, 0.1)], 4, ZONE)[
        0
    ].optimizer_flow == (1.3, 0.1, 0.1)


def paired(check, n=6, varying=True):
    for i in range(n):
        when = T + i * 5
        w = i * 180 if varying else 0
        check.decide(when, (w, when), (w + 10, when), True, 300)


def test_comparison_requires_unique_synchronized_varying_measurements():
    check = MeterCheck()
    paired(check, 20, False)
    assert not check.agreed
    check = MeterCheck()
    for i in range(10):
        check.decide(T + i, (i * 200, T), (i * 200, T), True, 300)
    assert not check.agreed
    check = MeterCheck()
    paired(check)
    assert check.agreed
    assert not check.decide(T + 30, (500, T + 30), (500, T + 21), True, 300)
    assert not check.agreed
    assert not check.decide(T + 35, None, (500, T + 35), True, 300)


def test_short_fallback_bounded_and_cancelled():
    for reason in ("timeout", "allow", "lost", "primary"):
        check = MeterCheck()
        paired(check)
        assert check.decide(T + 40, None, (600, T + 40), True, 300)
        if reason == "timeout":
            assert not check.decide(T + 626, None, (600, T + 626), True, 300)
        elif reason == "allow":
            assert not check.decide(T + 45, (600, T + 45), (600, T + 45), False, 300)
        elif reason == "lost":
            assert not check.decide(T + 45, None, None, True, 300)
        else:
            for i in range(3):
                now = T + 45 + 5 * i
                check.decide(now, (600, now), (600, now), True, 300)
        assert not check.fallback


def test_meter_divergence_and_units():
    check = MeterCheck()
    paired(check)
    for i in range(3):
        now = T + 30 + 5 * i
        check.decide(now, (1000, now), (-1000, now), True, 300)
    assert check.misses == 3 and not check.agreed
    assert not check.decide(T + 45, None, (900, T + 45), True, 300)
    assert runtime.sample(state("1.2", "kW"), T, invert=True) == (-1200, T)
    assert runtime.sample(state("1.2", "kWh"), T) is None
    assert runtime.sample(state(200), T + 16) is None
    assert runtime.sample(state(200, restored=True), T) is None


def installation(mode="auto"):
    ev = dict(
        mode=mode,
        power="sensor.wall",
        plug="binary_sensor.car",
        switch="switch.charge",
        price="sensor.price",
        target=2.0,
        start="22:00",
        departure="07:00",
        amps=16,
        phases="l1+l2",
        priority="car",
        solar=False,
        late=False,
        confirm=True,
    )
    data = dict(
        site_vehicle=ev,
        three_phase_enabled=True,
        excluded_devices=opts.set_exclusion([], ev),
        batteries=[dict(battery_phase=p) for p in ("l1", "l1", "l2", "l3")],
    )
    snapshots = {}
    for i in (1, 2, 3):
        data[f"phase_{i}_current_sensor"] = f"sensor.phase_{i}"
        data[f"phase_{i}_fuse_size"] = 25
        snapshots[f"l{i}"] = dict(
            configured=True, reading_a=2, base_a=2, limit_a=25, age_s=1
        )
    states = {
        "sensor.p1": state(500),
        ev["power"]: state(0),
        ev["plug"]: state("on", None),
        ev["switch"]: state("off", None),
        ev["price"]: state(
            0.2,
            "€/kWh",
            raw_today=[
                dict(start=at(T).isoformat(), end=at(T + 3600).isoformat(), value=0.2)
            ],
        ),
    }
    hass = NS(
        config=NS(time_zone=ZONE.key),
        states=NS(get=states.get, is_state=lambda k, v: states[k].state == v),
        services=NS(async_call=AsyncMock()),
    )
    ctrl = NS(
        hass=hass,
        primary_consumption_sensor="sensor.p1",
        consumption_sensor="sensor.p1",
        meter_inverted=False,
        offgrid_mode_enabled=False,
        manual_mode_enabled=False,
        max_contracted_power=13000,
        _unloading=False,
        schedule_control_cycle=Mock(),
        invalidate_predictive_plan=Mock(),
        coordinators=[NS(phase=b["battery_phase"]) for b in data["batteries"]],
        _phase_power_limiter=NS(
            enabled=True, all_snapshots=lambda: snapshots, _battery_power=lambda c: 0
        ),
    )
    with patch.object(runtime, "Store") as store:
        store.return_value.async_save = AsyncMock()
        site = runtime.Site(ctrl, NS(data=data, entry_id="test"))
    site.bindings_valid = lambda: True
    return site, states, snapshots


def test_exclusion_ownership_and_validation():
    site, states, snapshots = installation()
    ev = site.ev
    with patch.object(opts, "ratio_candidates", return_value=[ev]):
        assert opts.validate_site(site.hass, site.entry.data, ev) == {}
        assert "confirm" in opts.validate_site(
            site.hass, site.entry.data, {**ev, "confirm": False}
        )
        assert "base" in opts.validate_site(
            site.hass, {**site.entry.data, "phase_3_current_sensor": None}, ev
        )
    with patch.object(
        opts, "ratio_candidates", return_value=[{**ev, "switch": "switch.other"}]
    ):
        assert "switch" in opts.validate_site(site.hass, site.entry.data, ev)
    original = [{"power_sensor": "sensor.pool"}]
    managed = opts.set_exclusion(original, ev)
    assert len(managed) == 2 and opts.set_exclusion(managed, ev) == managed
    assert opts.set_exclusion(managed, {"mode": "off"}) == original
    with pytest.raises(ValueError):
        opts.set_exclusion([dict(power_sensor=ev["power"], exclusion_pct=50)], ev)


async def test_shadow_never_controls_car_or_battery():
    site, states, snapshots = installation("shadow")
    with patch.object(runtime.dt_util, "utcnow", return_value=at(T)):
        await site.refresh()
    assert site.status.startswith("Schaduw") and site.attrs["planned"]
    assert not site.fault and not site.reserve_amps("l1")
    assert not site.ctrl.invalidate_predictive_plan.called
    assert site.grid_intervals([]) == []
    await site.close()
    site.hass.services.async_call.assert_not_called()


async def test_start_then_stop_on_phase_limit_or_outage():
    for reason in ("limit", "stale", "grid", "offgrid", "switch"):
        site, states, snapshots = installation()
        for delta in (0, 5, 10):
            with patch.object(runtime.dt_util, "utcnow", return_value=at(T + delta)):
                await site.refresh()
        call = site.hass.services.async_call
        assert not site.fault
        assert call.await_count == 1 and call.await_args.args[1] == "turn_on"
        assert site.reserve_amps("l1") == site.reserve_amps("l2") == 16
        assert site.reserve_amps("l3") == 0
        states[site.ev["power"]] = state(7200, t=T + 11)
        states[site.ev["switch"]] = state("on", None, t=T + 11)
        if reason == "limit":
            snapshots["l1"]["reading_a"] = 25
        if reason == "stale":
            snapshots["l2"]["age_s"] = 16
        if reason == "grid":
            states.pop("sensor.p1")
        if reason == "offgrid":
            site.ctrl.offgrid_mode_enabled = True
        if reason == "switch":
            states[site.ev["switch"]] = state("on", None, t=T - 150)
        with patch.object(runtime.dt_util, "utcnow", return_value=at(T + 11)):
            await site.refresh()
        assert call.await_count == 2 and call.await_args.args[1] == "turn_off"
        assert not site.fault and not site.attrs["permitted"] and not site.demand


async def test_no_start_with_too_little_headroom_stale_telemetry_or_corrupt_binding():
    for reason in (
        "phase",
        "total",
        "outage",
        "source",
        "conflict",
        "telemetry",
        "cable",
        "manual",
    ):
        site, states, snapshots = installation()
        if reason == "phase":
            snapshots["l1"]["base_a"] = 11
        if reason == "total":
            site.ctrl.max_contracted_power = 7000
        if reason == "outage":
            site.ctrl.offgrid_mode_enabled = True
        if reason == "source":
            site.bindings_valid = lambda: False
        if reason == "conflict":
            site.entry.data["excluded_devices"] = []
        if reason == "telemetry":
            states[site.ev["power"]] = state(0, t=T - 150)
        if reason == "cable":
            states[site.ev["plug"]] = state("on", None, t=T - 150)
        if reason == "manual":
            site.ctrl.manual_mode_enabled = True
        for delta in (0, 11):
            with patch.object(runtime.dt_util, "utcnow", return_value=at(T + delta)):
                await site.refresh()
        assert not site.fault and not site.hass.services.async_call.called


async def test_session_cost_split_and_disconnect():
    site, states, snapshots = installation("shadow")
    await site.update_ev(T, (400, T), snapshots)
    curve = [Period(T, T + 900, 0.2), Period(T + 900, T + 1800, 0.4)]
    site.last_sample = None
    site.account(T + 870, 3600, curve)
    site.account(T + 930, 3600, curve)
    assert site.record["energy"] == pytest.approx(0.06)
    assert site.record["cost"] == pytest.approx(0.018)
    site.account(T + 1250, 7200, curve)
    assert site.record["gap"] and site.record["energy"] == pytest.approx(0.06)
    states[site.ev["plug"]] = state("off", None, t=T + 1255)
    await site.update_ev(T + 1255, None, snapshots)
    assert not site.record["connected"] and len(site.record["history"]) == 1
    assert not site.slots


async def test_failure_does_not_spam_retries_and_shadow_has_no_stop_command():
    site, _, _ = installation()
    site.hass.services.async_call.side_effect = TimeoutError()
    await site.command(T, True, False)
    await site.command(T + 3, True, False)
    assert site.failure_count == 1 and site.hass.services.async_call.await_count == 1
    await site.close()
    await site.close()
    assert site.store.async_save.await_count == 1


def test_real_phase_limiter_reserves_once_for_two_batteries_on_l1():
    from tests.test_phase_power_limit import FakeCoordinator, _limiter, _state

    site, _, _ = installation()
    readings = {"sensor.l1": _state(3), "sensor.l2": _state(4), "sensor.l3": _state(5)}
    limiter = _limiter(
        readings,
        [FakeCoordinator(f"M{i}", p) for i, p in enumerate(("l1", "l1", "l2", "l3"))],
    )
    limiter.controller._site = site
    site.demand = {"l1": 16, "l2": 16}
    snapshots = limiter.all_snapshots()
    assert [s["charge_budget_a"] for s in snapshots.values()] == [6, 5, 20]
    site.demand = {}
    readings.update({"sensor.l1": _state(19), "sensor.l2": _state(20)})
    assert [s["charge_budget_a"] for s in limiter.all_snapshots().values()] == [
        6,
        5,
        20,
    ]


async def test_solar_start_requires_nominal_surplus_and_available_batteries():
    site, states, snapshots = installation()
    site.ev.update(solar=True, start="23:00")
    await site.update_ev(T, (-3000, T), snapshots)
    assert not site.attrs["planned"]
    site.ctrl.coordinators[0].is_available = False
    await site.update_ev(T + 1, (-8000, T + 1), snapshots)
    assert not site.attrs["permitted"]
    assert not site.hass.services.async_call.called
    site.ctrl.coordinators[0].is_available = True
    for d in (2, 12):
        await site.update_ev(T + d, (-8000, T + d), snapshots)
    assert site.hass.services.async_call.await_args.args[1] == "turn_on"


def test_named_ratio_entities_require_one_physical_device():
    site, _, _ = installation()
    entities = {}
    for key, (domain, suffix) in opts.RATIO.items():
        entities[key] = NS(
            platform="ratio",
            domain=domain,
            unique_id="serial_" + suffix,
            entity_id=site.ev[key],
            device_id="first",
            disabled_by=None,
        )
    with patch.object(opts.er, "async_get", return_value=NS(entities=entities)):
        assert runtime.Site.bindings_valid(site)
        entities["plug"].device_id = "second"
        assert not runtime.Site.bindings_valid(site)
        entities["plug"].device_id = "first"
        entities["power"].disabled_by = "user"
        assert not runtime.Site.bindings_valid(site)


async def test_price_publication_changes_plan_without_changing_cable():
    site, states, snapshots = installation("shadow")
    states.pop(site.ev["price"])
    await site.update_ev(T, (400, T), snapshots)
    assert not site.slots and not site.attrs["planned"]
    states[site.ev["price"]] = state(
        0.1,
        "€/kWh",
        raw_today=[
            dict(start=at(T).isoformat(), end=at(T + 3600).isoformat(), value=0.1)
        ],
    )
    await site.update_ev(T + 5, (400, T + 5), snapshots)
    assert site.attrs["planned"] and site.attrs["cost_remaining"] == 0.2
    site.hass.services.async_call.assert_not_called()


@pytest.mark.parametrize("initial", ["0", "unknown"])
async def test_fast_meter_can_see_the_car_before_the_cloud(initial):
    """The P1 already includes the car. A second 16 A start budget would stop a valid session."""
    site, states, snapshots = installation()
    states[site.ev["power"]] = state(initial)
    for d in (0, 10):
        await site.update_ev(T + d, (500, T + d), snapshots)
    call = site.hass.services.async_call
    assert call.await_count == 1 and call.await_args.args[1] == "turn_on"
    for phase in ("l1", "l2"):
        snapshots[phase].update(reading_a=18, base_a=18)
    await site.update_ev(T + 15, (7860, T + 15), snapshots)
    assert call.await_count == 1 and site.attrs["permitted"]
    assert site.reserve_amps("l1") == 16
    states[site.ev["power"]] = state(7360, t=T + 65)
    states[site.ev["switch"]] = state("on", None, t=T + 65)
    await site.update_ev(T + 65, (7860, T + 65), snapshots)
    assert call.await_count == 1 and site.attrs["permitted"]
    assert site.reserve_amps("l1") == 0


@pytest.mark.parametrize("failure", ["overload", "meter", "timeout", "stale"])
async def test_pending_start_does_not_bypass_hard_limits(failure):
    site, states, snapshots = installation()
    for d in (0, 10):
        await site.update_ev(T + d, (500, T + d), snapshots)
    now = T + (145 if failure == "timeout" else 15)
    for entity in ("power", "plug", "switch"):
        states[site.ev[entity]].last_reported = at(now)
    if failure == "overload":
        snapshots["l1"].update(reading_a=26)
    if failure == "stale":
        states[site.ev["power"]] = state(0, t=now - 140)
    await site.update_ev(now, None if failure == "meter" else (500, now), snapshots)
    call = site.hass.services.async_call
    assert call.await_count == 2 and call.await_args.args[1] == "turn_off"
