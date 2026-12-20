"""Pure side-by-side optimizer evaluation, with a common physical cost replay.

Only the returned active result may be published to the control calendar. The
other result is converted to a JSON DTO, never to a controller, slot or command.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import math

from .battery_model import BatteryModel
from .optimizer import _slot_groups
from ..const import DEFAULT_ROUND_TRIP_EFFICIENCY

MODE_LEGACY = "legacy"
MODE_SHADOW = "shadow"
MODE_IMPROVED = "improved"
MODES = (MODE_LEGACY, MODE_SHADOW, MODE_IMPROVED)
CONF_OPTIMIZER_MODE = "optimizer_mode"
DEFAULT_OPTIMIZER_MODE = MODE_LEGACY


def configured_optimizer_mode(controller) -> str:
    """A missing/invalid setting selects the old algorithm (safe upgrade)."""
    data = getattr(getattr(controller, "config_entry", None), "data", {}) or {}
    mode = data.get(CONF_OPTIMIZER_MODE, DEFAULT_OPTIMIZER_MODE)
    return mode if mode in MODES else DEFAULT_OPTIMIZER_MODE


def legacy_request(request):
    """Reproduce the v2.0.4 solver inputs, not a second control loop.

    The legacy interval fields still contain the original masked drain. Strip
    only the new physical-flow annotation so its optimization is identical to
    2.0.4, including existing price/SOC, weekly, reserve and safety gates.
    """
    return replace(request, intervals=tuple(
        replace(i, optimizer_flow=None) if i.optimizer_flow is not None else i
        for i in request.intervals
    ))


def validate_candidate(request, plan) -> None:
    """Reject nonsensical/malformed improved output before publishing a plan."""
    cap = request.usable_initial_kwh + request.headroom_kwh
    if not math.isfinite(cap) or cap < 0:
        raise ValueError("invalid_storage_capacity")
    previous = request.now
    for end, energy in plan.trajectory:
        if end <= previous or not math.isfinite(energy) or energy < -1e-6 or energy > cap + 1e-6:
            raise ValueError("invalid_optimizer_trajectory")
        previous = end
    seen = set()
    for allocation in plan.allocations:
        s = allocation.slot
        if (s in seen or s not in request.price_slots or s.end <= request.now
                or s.start >= request.horizon_end or not math.isfinite(allocation.planned_battery_kwh)
                or allocation.planned_battery_kwh <= 0):
            raise ValueError("invalid_optimizer_allocation")
        seen.add(s)


def _plan_data(request, plan):
    capacity = request.fleet_capacity_kwh
    floor = capacity * request.fleet_soc_pct / 100.0 - request.usable_initial_kwh
    return {
        "planned_trajectory": [
            {"time": end.isoformat(), "soc": round(100.0 * (floor + e) / capacity, 3)}
            for end, e in plan.trajectory
        ],
        "decisions": list(getattr(plan, "optimizer_slot_decisions", ())),
        "planned_charge_kwh": round(plan.allocated_kwh, 6),
        "replay": None,
    }


def _replay(request, plan):
    """Replay published quotas on the corrected model, not solver-internal cost.

    The same demand, solar, tariffs, import cap and SOC bounds are used for both
    plans. A booked quota that cannot fit in a cheap quarter stores less, as it
    would in the controller. Complex weekly/curtailment/export overrides whose
    execution depends on live guards are explicitly not priced here.
    """
    if request.full_by is not None or plan.sales or plan.room_sales:
        return None, "advanced_control_not_replayed"
    groups = _slot_groups(request)
    if not groups:
        return None, "no_priced_intervals"
    if groups[-1][2][-1] != request.horizon_end:
        # A partial known price horizon is still comparable only if both plans
        # terminate at exactly the same known endpoint; report it explicitly.
        if not plan.trajectory or plan.trajectory[-1][0] != groups[-1][2][-1]:
            return None, "price_horizon_mismatch"
    capacity = request.fleet_capacity_kwh
    initial = request.usable_initial_kwh
    floor = capacity * request.fleet_soc_pct / 100.0 - initial
    rte = request.import_value_efficiency or DEFAULT_ROUND_TRIP_EFFICIENCY
    model = BatteryModel(
        capacity_kwh=capacity, round_trip_efficiency=rte,
        floor_kwh=floor, usable_kwh=initial + request.headroom_kwh,
        soc_resolution_pct=request.soc_resolution_pct,
    )
    step = capacity * request.soc_resolution_pct / 100.0
    allocations = {a.slot: a for a in plan.allocations}
    holds, exports = set(plan.holds), set(plan.exports)
    e, cost, stored_total = initial, 0.0, 0.0
    trajectory = [{"time": request.now.isoformat(), "soc": round(100 * (floor + e) / capacity, 3)}]
    rows = []
    for slot, quarters, ends in groups:
        allocation = allocations.get(slot)
        target = None
        if allocation is not None:
            quota = allocation.planned_battery_kwh + (step if allocation.to_slot_end else 0.0)
            target = max(float(model.slot_target(e, quota)),
                         min(model.cap, request.floor_kwh))
        start_e, slot_cost, slot_stored = e, 0.0, 0.0
        for q, end in zip(quarters, ends):
            if slot in holds:
                q = replace(q, discharge_kwh=0.0)
            if slot in exports:
                q = replace(q, charge_kwh=0.0)
            add = float(model.charge_phase(q, e, target)[0]) if target is not None and q.grid_charge_allowed else 0.0
            e1, c = model.normal_step(q, e, target)
            if target is not None and e + add >= target - 1e-6:
                target = None
            e = float(e1)
            slot_cost += float(c)
            slot_stored += add
            trajectory.append({"time": end.isoformat(), "soc": round(100 * (floor + e) / capacity, 3)})
        cost += slot_cost
        stored_total += slot_stored
        rows.append({
            "start": max(slot.start, request.now).isoformat(),
            "end": ends[-1].isoformat(),
            "action": "charge_then_hold" if allocation and slot in holds else
                      "charge" if allocation else "hold" if slot in holds else
                      "export_solar" if slot in exports else "normal",
            "price": float(slot.price),
            "stored_charge_kwh": round(slot_stored, 6),
            "usable_start_kwh": round(start_e, 6),
            "usable_end_kwh": round(e, 6),
            "net_grid_cost": round(slot_cost, 6),
        })
    # Equal terminal energy has equal value. Without this adjustment, simply
    # emptying the battery at the end could look like fictitious savings.
    end_value = min((s.price for s, _q, _e in groups if s.price > 0), default=0.0) * model.eff
    return {
        "net_grid_cost": round(cost, 6),
        "terminal_energy_credit": round(end_value * e, 6),
        "adjusted_cost": round(cost - end_value * e, 6),
        "end_usable_kwh": round(e, 6),
        "stored_charge_kwh": round(stored_total, 6),
        "horizon_end": groups[-1][2][-1].isoformat(),
        "trajectory": trajectory,
        "slots": rows,
    }, None


def compare_optimizer_plans(request, legacy, improved):
    """Forecast comparison only, not a measured saving or control command."""
    left, right = _plan_data(request, legacy), _plan_data(request, improved)
    left["replay"], left_reason = _replay(request, legacy)
    right["replay"], right_reason = _replay(request, improved)
    reason = left_reason or right_reason
    if not reason and left["replay"]["horizon_end"] != right["replay"]["horizon_end"]:
        reason = "price_horizon_mismatch"
    comparable = reason is None
    return {
        "status": "ready" if comparable else "actions_only",
        "reason": reason,
        "evaluated_at": request.now.isoformat(),
        "horizon_end": request.horizon_end.isoformat(),
        "round_trip_efficiency": request.import_value_efficiency,
        "grid_ceiling_kw": request.grid_ceiling_kw,
        "legacy": left,
        "improved": right,
        "estimated_adjusted_saving": round(
            left["replay"]["adjusted_cost"] - right["replay"]["adjusted_cost"], 6
        ) if comparable else None,
    }
