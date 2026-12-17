"""Regression coverage for independent plan confirmations and price diagnostics."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.omnibattery.binary_sensor import PredictiveChargingStatusSensor
from custom_components.omnibattery.pricing import PriceSlot
from custom_components.omnibattery.pricing.engine import PricingManager, DynamicPricingEvaluationHorizon
from custom_components.omnibattery.pricing.evaluation_status import EvaluationStatus
from custom_components.omnibattery.pricing.optimizer import optimize_charge
from tests.test_binary_sensor import _predictive_controller
from tests.test_optimizer import _request
from tests.test_daily_discharge_threshold_horizon import manager as priced_manager, NOW, END

REMAINING = DynamicPricingEvaluationHorizon.REMAINING


@pytest.mark.asyncio
async def test_empty_plan_confirmed_and_errors_do_not_replace_last_success():
    manager = PricingManager(SimpleNamespace(), SimpleNamespace())
    status = manager.evaluation_status
    published = []
    unsubscribe = status.subscribe(lambda: published.append(status.attributes()))
    manager._evaluate_dynamic_pricing_unlocked = AsyncMock(return_value=("no_grid_charge", "cheaper_import", 0))
    await manager._evaluate_dynamic_pricing(horizon=REMAINING)
    confirmation = status.attributes()["evaluation_time"]
    assert [a["evaluation_status"] for a in published] == ["calculating", "no_grid_charge"]
    assert published[-1]["last_successful_selected_count"] == 0
    assert datetime.fromisoformat(confirmation) >= datetime.fromisoformat(published[0]["evaluation_started_at"])
    for outcome in ("missing_price_data", "waiting_forecast"):
        manager._evaluate_dynamic_pricing_unlocked.return_value = (outcome, "unavailable", None)
        await manager._evaluate_dynamic_pricing(horizon=REMAINING)
        assert status.attributes()["evaluation_time"] == confirmation
        assert status.attributes()["evaluation_status"] == outcome
    manager._evaluate_dynamic_pricing_unlocked.side_effect = ValueError("invalid input")
    with pytest.raises(ValueError):
        await manager._evaluate_dynamic_pricing(horizon=REMAINING)
    assert status.attributes()["evaluation_time"] == confirmation
    assert status.attributes()["evaluation_status"] == "error"
    assert status.attributes()["evaluation_reason"] == "ValueError"
    unsubscribe()


@pytest.mark.asyncio
async def test_cancelled_evaluation_is_not_confirmed():
    manager = PricingManager(SimpleNamespace(), SimpleNamespace())
    started = asyncio.Event()
    async def work(**kwargs):
        started.set()
        await asyncio.Future()
    manager._evaluate_dynamic_pricing_unlocked = work
    task = asyncio.create_task(manager._evaluate_dynamic_pricing(horizon=REMAINING))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    attrs = manager.evaluation_status.attributes()
    assert attrs["evaluation_status"] == "cancelled"
    assert "evaluation_time" not in attrs


@pytest.mark.asyncio
async def test_confirmation_restored_without_restoring_schedule(monkeypatch):
    store = SimpleNamespace(async_load=AsyncMock(), async_save=AsyncMock())
    monkeypatch.setattr("custom_components.omnibattery.pricing.evaluation_status.Store", lambda *a: store)
    store.async_load.return_value = None
    status = EvaluationStatus()
    await status.async_load(None, "entry")
    status.start("remaining")
    await status.finish("no_grid_charge", "no_eligible_slots", selected_count=0)
    saved = store.async_save.call_args.args[0]
    restart = EvaluationStatus()
    store.async_load.return_value = saved
    await restart.async_load(None, "entry")
    assert restart.attributes()["evaluation_time"] == saved["evaluation_time"]
    assert restart.attributes()["evaluation_status"] == "not_evaluated"
    assert "selected_hours" not in restart.attributes()


@pytest.mark.asyncio
async def test_existing_binary_sensor_confirms_empty_plan():
    ctrl = _predictive_controller(decision={}, chronological={})
    ctrl.predictive_charging_mode = "dynamic_pricing"
    ctrl.max_price_threshold = None
    ctrl._pricing_mgr = PricingManager(SimpleNamespace(), ctrl)
    status = ctrl._pricing_mgr.evaluation_status
    status.start("remaining")
    await status.finish("no_grid_charge", "no_eligible_slots", selected_count=0)
    attrs = PredictiveChargingStatusSensor(None, None, ctrl).extra_state_attributes
    assert attrs["evaluation_time"] == status.attributes()["evaluation_time"]
    assert attrs["selected_hours"] == []
    assert attrs["charging_needed"] is False


def test_price_diagnostics_distinguish_tomorrow_feed_from_candidates(monkeypatch):
    manager = priced_manager(monkeypatch, missing=123, round_trip_efficiency=0.8)
    published = manager.price_slots_between(NOW, END)
    end = NOW + timedelta(hours=12)
    candidates = [s for s in published if s.start < end]
    diag = manager._evaluation_input_diagnostics(NOW, end, end, candidates, candidates, {})
    assert diag["published_today"]["slots"] == 96
    assert diag["published_tomorrow"]["slots"] == 95
    assert diag["published_tomorrow"]["missing_hours"] == 0.25
    assert diag["candidate_tomorrow"]["slots"] < 95
    assert diag["round_trip_efficiency"] == 0.8
    assert diag["round_trip_efficiency_source"] == "configured"


@pytest.mark.parametrize("efficiency,price,expects_charge", [(0.8, 0.285, False), (0.9, 0.20, True)])
def test_two_day_winter_prices_respect_efficiency_and_never_force_charge(efficiency, price, expects_charge):
    # 19:00 today through midnight tomorrow. Start at minimum SOC; tomorrow
    # night's cheap slots must compete with the morning and evening peaks.
    prices = [0.354] * 5 + [price] * 6 + [0.354] * 18
    request = replace(_request(prices, slot_quarters=4, house=0.1, soc=10, cap=8,
                               usable=0, room=7.04, negative=False),
                      import_value_efficiency=efficiency)
    shift = datetime(2026, 12, 17, 19) - request.now
    request = replace(request, now=request.now + shift, horizon_end=request.horizon_end + shift,
        intervals=tuple(replace(i, start=i.start + shift, end=i.end + shift) for i in request.intervals),
        price_slots=tuple(PriceSlot(s.start + shift, s.end + shift, s.price) for s in request.price_slots))
    plan = optimize_charge(request).plan
    assert bool(plan.allocations) == expects_charge
    if expects_charge:
        assert all(a.slot.price == price and a.slot.start.date().isoformat() == "2026-12-18" for a in plan.allocations)


@pytest.mark.asyncio
async def test_real_empty_optimizer_branch_keeps_economic_reason():
    from tests.test_pricing_engine import _daily_average_manager, _hourly

    now = datetime(2026, 12, 17, 19)
    mgr = _daily_average_manager(now, _hourly(now, [0.35] * 5))
    mgr._extended_planning_end = lambda now: None
    mgr._build_chronological_plan = lambda **kwargs: pytest.fail("optimizer diagnostics replaced")

    async def optimize(**kwargs):
        kwargs["decision_data"].update(planner="optimizer", chronological_plan_reason="cheaper_import",
                                       cheaper_to_import_kwh=10.568, should_charge=False)
        return SimpleNamespace(allocations=[])
    mgr._async_build_dp_plan = optimize
    await mgr._evaluate_dynamic_pricing(horizon=DynamicPricingEvaluationHorizon.DAILY)
    attrs = mgr.evaluation_status.attributes()
    assert mgr._controller._dynamic_pricing_schedule is None
    assert attrs["evaluation_status"] == "no_grid_charge"
    assert attrs["evaluation_reason"] == "cheaper_import"
    assert attrs["evaluation_plan_diagnostics"]["cheaper_to_import_kwh"] == 10.568
    assert attrs["evaluation_time"]


@pytest.mark.asyncio
async def test_daily_without_remaining_sensor_can_use_extended_horizon():
    from tests.test_pricing_engine import _daily_average_manager, _hourly

    now = datetime(2026, 12, 17, 0, 5)
    mgr = _daily_average_manager(now, _hourly(now, [0.35] * 47))
    end = datetime(2026, 12, 19)
    mgr._extended_planning_end = lambda now: end
    mgr._controller._should_activate_grid_charging = AsyncMock(side_effect=AssertionError("legacy balance used"))
    mgr._evaluate_remaining_grid_charging = AsyncMock(return_value={
        "should_charge": False, "avg_soc": 80, "energy_deficit_kwh": 0,
        "avg_consumption_kwh": 0,
    })
    await mgr._evaluate_dynamic_pricing(horizon=DynamicPricingEvaluationHorizon.DAILY)
    mgr._evaluate_remaining_grid_charging.assert_awaited_once_with(now=now, horizon_end=end)
    assert mgr._controller._dp_planning_end == end
