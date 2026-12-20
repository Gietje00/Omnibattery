"""Versioned optimizer selection and a read-only common-input replay."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import json
import math

import pytest

from custom_components.omnibattery.pricing.engine import PricingManager
from custom_components.omnibattery.pricing.optimizer import optimize_charge
from custom_components.omnibattery.pricing.optimizer_comparison import (
    DEFAULT_OPTIMIZER_MODE, compare_optimizer_plans, configured_optimizer_mode,
    legacy_request, validate_candidate,
)
from custom_components.omnibattery.pricing.comparison_history import ComparisonHistory
from custom_components.omnibattery.pricing.comparison_entities import OptimizerModeSelect
from tests.test_optimizer import _request


def _case(mode="shadow"):
    req = _request([0.3129, 0.3129, 0.40, 0.40, 0.40, 0.40],
                   house=[0.6, 0.6, 0.6, 0.6, 0.6, 0.6],
                   cap=8.0, soc=12.0, usable=0.0, room=6.88, power=4.0, discharge=4.0)
    intervals = tuple(
        replace(i, consumption_kwh=0.0, optimizer_flow=(0.6, 0.0, 0.0)) if index < 2 else i
        for index, i in enumerate(req.intervals)
    )
    return replace(req, intervals=intervals, grid_ceiling_kw=4.6,
                   import_value_efficiency=0.9, hold_allowed=True, optimizer_mode=mode)


def test_default_and_invalid_mode_keep_previous_optimizer():
    assert configured_optimizer_mode(SimpleNamespace()) == DEFAULT_OPTIMIZER_MODE == "legacy"
    for value in ("unknown", None, [], 123):
        c = SimpleNamespace(config_entry=SimpleNamespace(data={"optimizer_mode": value}))
        assert configured_optimizer_mode(c) == "legacy"


def test_shadow_returns_only_legacy_control_plan_and_rerates_both_physically():
    req = _case()
    legacy = optimize_charge(legacy_request(req)).plan
    candidate = optimize_charge(req).plan
    active = PricingManager.evaluate_dynamic_pricing_plan(req).plan
    assert active.optimizer_variant == "legacy"
    assert active.allocations == legacy.allocations
    assert active.holds == legacy.holds
    assert active.trajectory == legacy.trajectory
    assert req.intervals[0].optimizer_flow == (0.6, 0.0, 0.0)
    comp = active.optimizer_comparison
    assert comp == compare_optimizer_plans(req, legacy, candidate)
    assert comp["status"] == "ready"
    l, r = comp["legacy"]["replay"], comp["improved"]["replay"]
    assert l["horizon_end"] == r["horizon_end"]
    # Physical ceiling leaves 0.55 kWh AC, not the old 1 kWh charger-only assumption.
    assert l["stored_charge_kwh"] <= 2 * 0.55 * math.sqrt(0.9) + 1e-6
    assert r["stored_charge_kwh"] <= 2 * 0.55 * math.sqrt(0.9) + 1e-6
    assert comp["estimated_adjusted_saving"] == pytest.approx(l["adjusted_cost"] - r["adjusted_cost"])
    assert l["net_grid_cost"] != pytest.approx(legacy.optimizer_cost + l["terminal_energy_credit"])
    json.dumps(comp, allow_nan=False)


def test_candidate_failure_does_not_change_active_legacy_plan(monkeypatch):
    from custom_components.omnibattery.pricing import engine
    req = _case()
    baseline = optimize_charge(legacy_request(req)).plan
    real = engine.optimize_charge
    def fail_candidate(r):
        if r.intervals[0].optimizer_flow is not None:
            raise RuntimeError("shadow failed")
        return real(r)
    monkeypatch.setattr(engine, "optimize_charge", fail_candidate)
    active = PricingManager.evaluate_dynamic_pricing_plan(req).plan
    assert active.allocations == baseline.allocations
    assert active.optimizer_variant == "legacy"
    assert active.optimizer_comparison["status"] == "error"
    assert active.optimizer_comparison["estimated_adjusted_saving"] is None


def test_improved_mode_falls_back_to_old_optimizer_when_candidate_raises(monkeypatch):
    from custom_components.omnibattery.pricing import engine
    req = _case("improved")
    real = engine.optimize_charge
    calls=[]
    def solver(r):
        calls.append(r)
        if r.intervals[0].optimizer_flow is not None:
            raise RuntimeError("failed")
        return real(r)
    monkeypatch.setattr(engine, "optimize_charge", solver)
    active = PricingManager.evaluate_dynamic_pricing_plan(req).plan
    assert len(calls) == 2
    assert active.optimizer_variant == "legacy"
    assert active.optimizer_fallback_reason == "optimizer_error"


def test_improved_plan_validation_rejects_out_of_bounds_soc():
    req = _case("improved")
    plan = optimize_charge(req).plan
    plan.trajectory = ((req.intervals[0].end, 9.0),)
    with pytest.raises(ValueError, match="invalid_optimizer_trajectory"):
        validate_candidate(req, plan)


def test_legacy_and_improved_modes_run_one_plan(monkeypatch):
    from custom_components.omnibattery.pricing import engine
    real = engine.optimize_charge
    for mode in ("legacy", "improved"):
        calls = []
        def solver(r):
            calls.append(r)
            return real(r)
        monkeypatch.setattr(engine, "optimize_charge", solver)
        plan = PricingManager.evaluate_dynamic_pricing_plan(_case(mode)).plan
        assert len(calls) == 1
        assert plan.optimizer_variant == mode
        assert getattr(plan, "optimizer_comparison", None) is None


def test_complex_plan_is_not_given_unverified_cost_comparison():
    req = _case()
    old = optimize_charge(legacy_request(req)).plan
    new = optimize_charge(req).plan
    old.sales = ((req.price_slots[0], 1.0),)
    snapshot = compare_optimizer_plans(req, old, new)
    assert snapshot["status"] == "actions_only"
    assert snapshot["estimated_adjusted_saving"] is None
    assert snapshot["reason"] == "advanced_control_not_replayed"


async def test_history_bounded_without_restoring_commands():
    manager = ComparisonHistory()
    now = datetime.now(timezone.utc)
    manager.history = [{"recorded_at": (now - timedelta(days=4)).isoformat()}]
    await manager.async_record({"status": "ready", "estimated_adjusted_saving": 0.25})
    assert len(manager.history) == 1
    assert manager.latest["estimated_adjusted_saving"] == 0.25
    assert manager.history[0]["estimated_adjusted_saving"] == 0.25
    assert "allocations" not in manager.latest


async def test_selector_does_not_change_mode_during_grid_charge():
    from homeassistant.exceptions import HomeAssistantError
    controller = SimpleNamespace(
        config_entry=SimpleNamespace(data={"optimizer_mode":"shadow"}),
        _pricing_mgr=SimpleNamespace(_dp_eval_lock=None), _current_price_slot_active=True,
    )
    selector = SimpleNamespace(controller=controller,current_option="shadow")
    with pytest.raises(HomeAssistantError):
        await OptimizerModeSelect.async_select_option(selector,"improved")


async def test_selector_changes_only_config_and_invalidates_plan():
    from unittest.mock import Mock
    entry = SimpleNamespace(data={"optimizer_mode": "shadow", "unrelated_setting": 42})
    def update_entry(target, *, data):
        target.data = data
    config_entries = SimpleNamespace(async_update_entry=Mock(side_effect=update_entry))
    controller = SimpleNamespace(config_entry=entry, _pricing_mgr=SimpleNamespace(_dp_eval_lock=None),
        _current_price_slot_active=False, invalidate_predictive_plan=Mock())
    selector = SimpleNamespace(controller=controller, entry=entry, current_option="shadow",
        hass=SimpleNamespace(config_entries=config_entries), async_write_ha_state=Mock())
    await OptimizerModeSelect.async_select_option(selector, "improved")
    assert entry.data == {"optimizer_mode": "improved", "unrelated_setting": 42}
    assert configured_optimizer_mode(controller) == "improved"
    controller.invalidate_predictive_plan.assert_called_once()
    selector.async_write_ha_state.assert_called_once()


def test_allocator_fallback_visible_in_sensor_without_optimizer_diagnostics():
    from custom_components.omnibattery.pricing.comparison_entities import OptimizerComparisonSensor
    history = ComparisonHistory()
    now = datetime.now(timezone.utc)
    history.history = [{"recorded_at": (now - timedelta(days=4)).isoformat()}]
    controller = SimpleNamespace(config_entry=SimpleNamespace(data={"optimizer_mode": "improved"}),
        _pricing_mgr=SimpleNamespace(comparison_history=history), _last_decision_data={"planner": "allocator: optimizer_error"},
        _dp_price_plan_diagnostics=None)
    attrs = OptimizerComparisonSensor(controller).extra_state_attributes
    assert attrs["active_optimizer"] == "allocator"
    assert attrs["fallback_reason"] == "optimizer_error"
    assert attrs["history"] == []
