"""Plan-attempt lifecycle, independent of the executable charging calendar."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from time import monotonic

from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)


class EvaluationStatus:
    """Expose the current attempt and persist only the last successful result.

    Restoring a confirmation does not restore executable charging instructions.
    """

    def __init__(self):
        self._store = None
        self._listeners = set()
        self._started = 0.0
        self._attrs = {"evaluation_status": "not_evaluated"}
        self._last_success = {}

    async def async_load(self, hass, entry_id):
        self._store = Store(hass, 1, f"omnibattery.{entry_id}.plan_confirmation")
        try:
            restored = await self._store.async_load()
            if isinstance(restored, dict) and isinstance(restored.get("evaluation_time"), str):
                self._last_success = restored
        except Exception:
            _LOGGER.exception("Could not restore OmniBattery plan confirmation")

    def subscribe(self, callback):
        self._listeners.add(callback)
        return lambda: self._listeners.discard(callback)

    def _notify(self):
        for callback in tuple(self._listeners):
            try:
                callback()
            except Exception:
                _LOGGER.exception("Could not publish OmniBattery plan status")

    def attributes(self):
        return {**self._last_success, **self._attrs}

    def start(self, horizon):
        self._started = monotonic()
        self._attrs = {
            "evaluation_status": "calculating",
            "evaluation_started_at": datetime.now(timezone.utc).isoformat(),
            "evaluation_horizon": horizon,
        }
        self._notify()

    def record_inputs(self, diagnostics):
        self._attrs["evaluation_input_diagnostics"] = dict(diagnostics)

    def record_plan(self, decision):
        # The decision is also updated by routine control cycles; snapshot the
        # actual evaluation, not the next live balance refresh.
        fields = (
            "planner", "chronological_plan_reason", "cheaper_to_import_kwh",
            "awaiting_prices_kwh", "deferred_grid_charge_kwh",
            "deferred_to_next_day", "planned_grid_charge_kwh",
            "solar_timeline_source", "solar_timeline_fallback_reason",
            "solar_remaining_raw_kwh", "solar_remaining_effective_kwh",
            "solar_forecast_original_source", "solar_profile_mature",
            "chronological_source", "deadline_shortfall_kwh",
        )
        self._attrs["evaluation_plan_diagnostics"] = {
            field: decision[field] for field in fields if field in decision
        }

    async def finish(self, status, reason, *, selected_count=None):
        finished = datetime.now(timezone.utc).isoformat()
        self._attrs.update(
            evaluation_status=status,
            evaluation_reason=reason,
            evaluation_finished_at=finished,
            evaluation_duration_seconds=round(monotonic() - self._started, 3),
        )
        if status in ("completed", "no_grid_charge"):
            self._last_success = {
                "evaluation_time": finished,
                "last_successful_evaluation": finished,
                "last_successful_evaluation_status": status,
                "last_successful_selected_count": selected_count,
            }
        self._notify()
        if status in ("completed", "no_grid_charge") and self._store is not None:
            try:
                await self._store.async_save(self._last_success)
            except Exception:
                _LOGGER.exception("Could not persist OmniBattery plan confirmation")
