"""HA configuration selector and diagnostic-only comparison sensor."""
from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError

from ..const import DOMAIN
from ..infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX, system_entity_id
from .comparison_history import ComparisonHistory
from .optimizer_comparison import (
    CONF_OPTIMIZER_MODE, MODE_SHADOW, MODES, configured_optimizer_mode,
)


def _system_device():
    return {
        "identifiers": {(DOMAIN, "marstek_venus_system")},
        "name": "Omnibattery System", "manufacturer": "Omnibattery",
        "model": "Multi-Battery System",
    }


class OptimizerModeSelect(SelectEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "optimizer_mode"
    _attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}optimizer_mode"
    _attr_icon = "mdi:compare"
    _attr_options = list(MODES)
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False

    def __init__(self, hass, entry, controller):
        self.hass = hass
        self.entry = entry
        self.controller = controller
        self.entity_id = system_entity_id("select", "optimizer_mode")

    @property
    def device_info(self):
        return _system_device()

    @property
    def current_option(self):
        return configured_optimizer_mode(self.controller)

    async def async_select_option(self, option):
        if option not in MODES:
            raise HomeAssistantError("Unknown optimizer mode")
        if option == self.current_option:
            return
        manager = self.controller._pricing_mgr
        lock = getattr(manager, "_dp_eval_lock", None)
        # Keep a live charge intact and avoid publishing an in-flight plan
        # under the wrong mode. A user can retry between charging slots.
        if getattr(self.controller, "_current_price_slot_active", False) or (
            lock is not None and lock.locked()
        ):
            raise HomeAssistantError("Wait for the current optimizer evaluation or grid charging slot to finish")
        data = dict(self.entry.data)
        data[CONF_OPTIMIZER_MODE] = option
        self.hass.config_entries.async_update_entry(self.entry, data=data)
        self.controller.invalidate_predictive_plan("optimizer mode changed")
        self.async_write_ha_state()


class OptimizerComparisonSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "optimizer_comparison"
    _attr_unique_id = f"{SYSTEM_UNIQUE_ID_PREFIX}optimizer_comparison"
    _attr_icon = "mdi:chart-line-variant"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = True
    # Recorder keeps light state, but never stores large forecast arrays.
    _unrecorded_attributes = frozenset({"comparison", "history"})

    def __init__(self, controller):
        self.controller = controller
        self.entity_id = system_entity_id("sensor", "optimizer_comparison")

    @property
    def device_info(self):
        return _system_device()

    @property
    def _manager(self):
        return getattr(self.controller, "_pricing_mgr", None)

    @property
    def native_value(self):
        if configured_optimizer_mode(self.controller) != MODE_SHADOW:
            return "disabled"
        manager = self._manager
        history = getattr(manager, "comparison_history", None)
        latest = getattr(history, "latest", None)
        plan = getattr(self.controller, "_dp_price_plan_diagnostics", None)
        if not isinstance(latest, dict):
            return "waiting"
        if not isinstance(plan, dict) or latest.get("evaluated_at") != plan.get("evaluated_at"):
            return "historical"
        return latest.get("status", "waiting")

    @property
    def extra_state_attributes(self):
        manager = self._manager
        history = getattr(manager, "comparison_history", None)
        plan = getattr(self.controller, "_dp_price_plan_diagnostics", None) or {}
        # An allocator fallback has no optimizer-specific price diagnostics.
        # Read the actual published planner marker instead of calling it waiting.
        decision = getattr(self.controller, "_last_decision_data", None)
        planner = decision.get("planner", "") if isinstance(decision, dict) else ""
        allocator = isinstance(planner, str) and planner.startswith("allocator:")
        return {
            "selected_mode": configured_optimizer_mode(self.controller),
            "active_optimizer": "allocator" if allocator else plan.get("optimizer_variant"),
            "fallback_reason": planner.partition(":")[2].strip() if allocator else plan.get("optimizer_fallback_reason"),
            "comparison": getattr(history, "latest", None),
            "history": ComparisonHistory._prune(getattr(history, "history", []), datetime.now(timezone.utc)),
            "currency": getattr(getattr(getattr(self, "hass", None), "config", None), "currency", "EUR"),
        }

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        status = getattr(self._manager, "evaluation_status", None)
        if status is not None:
            self.async_on_remove(status.subscribe(self.async_write_ha_state))
