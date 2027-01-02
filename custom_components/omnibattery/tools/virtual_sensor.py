"""One-way adapter for the virtual fleet. No services or control calendar."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import MATCH_ALL
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from ..const import DEFAULT_ROUND_TRIP_EFFICIENCY
from ..energy import measured_battery_efficiency
from ..pricing.optimizer_comparison import configured_optimizer_mode
from .checks import numeric
from .device import management_device_info
from .forecast_view import prices_for_preview
from .preview import Fleet, instant
from .preview_sensor import TIMELINE
from .virtual import (
    Settings,
    advance,
    forecast,
    initial,
    present,
    price_map,
    validate_store,
)

_LOGGER = logging.getLogger(__name__)
UID = "omni_tools_virtuele_planning"


def _attrs(hass, entity):
    s = hass.states.get(entity)
    if (
        s
        and not s.attributes.get("restored")
        and s.state not in ("unknown", "unavailable")
    ):
        return s.attributes
    return {}


def _fleet(rows, controller):
    def field(row, k):
        value = numeric(row.get(k))
        if value is None:
            raise ValueError("Niet alle accugrenzen en vermogens zijn beschikbaar.")
        return value

    cap = soc = floor = top = charge = discharge = 0.0
    for b in rows:
        c, level, lo, hi, p, q = (
            field(b, k)
            for k in (
                "capacity_kwh",
                "soc",
                "floor",
                "ceiling",
                "charge_w",
                "discharge_w",
            )
        )
        if min(c, p, q) <= 0 or not 0 <= level <= 100 or not 0 <= lo < hi <= 100:
            raise ValueError("Controleer de capaciteit, accugrenzen en vermogens.")
        cap += c
        soc += c * level
        floor += c * lo
        top += c * hi
        charge += p
        discharge += q
    if getattr(controller, "enable_system_power_limits", False):
        for direction in ("charge", "discharge"):
            n = numeric(getattr(controller, f"system_max_{direction}_power", 0))
            if n is None or n < 0:
                raise ValueError("Ongeldige systeemlimiet.")
            if n:
                if direction == "charge":
                    charge = min(charge, n)
                else:
                    discharge = min(discharge, n)
    grid = numeric(controller.max_contracted_power)
    if not grid or grid <= 0 or not cap:
        raise ValueError("Controleer netlimiet en accucapaciteit.")
    # Include read-only units in the same weighted estimate as a controlled fleet.
    efficiency = numeric(getattr(controller, "round_trip_efficiency", None))
    if efficiency is None:
        weight = total = 0
        for unit in controller.coordinators:
            eff = measured_battery_efficiency(unit)
            capacity = numeric(unit.data.get("battery_total_energy"))
            if eff is not None and capacity and capacity > 0:
                weight += capacity
                total += capacity * eff
        efficiency = total / weight if weight else DEFAULT_ROUND_TRIP_EFFICIENCY
    if not 0 < efficiency <= 1:
        raise ValueError("Ongeldig accurendement.")
    return Fleet(
        cap,
        soc / cap,
        floor / cap,
        top / cap,
        charge / 1000,
        discharge / 1000,
        grid / 1000,
        efficiency,
    )


def snapshot(hass, entry, now):
    ctrl = hass.data.get("omnibattery", {}).get(entry.entry_id, {}).get("controller")
    tracker = getattr(ctrl, "_consumption_tracker", None)
    rows = _attrs(hass, "sensor.omni_tools_accus").get("batteries") or []
    if (
        not tracker
        or not rows
        or len(rows) != len(entry.data.get("batteries", ()))
        or not all(b.get("online") for b in rows)
    ):
        raise ValueError("Wacht tot alle accu’s online zijn.")
    error = tracker._learning_gap_reason(now, monotonic())
    if error:
        raise ValueError(error)
    # This balance adds AC output back to P1 and removes manual AC charging.
    # It includes the car once. Never use raw grid import as home consumption.
    home = numeric(tracker._derive_home_power_kw_unclamped())
    solar = numeric(tracker._read_total_solar_power_kw())
    if solar is None and not ctrl.solar_production_sensor:
        solar = 0.0
    if home is None or home < -0.05 or solar is None or solar < 0:
        raise ValueError("Geen betrouwbare meting van verbruik of zonneproductie.")
    f = _fleet(rows, ctrl)
    cfg = Settings(
        f,
        configured_optimizer_mode(ctrl),
        max(0, numeric(ctrl.min_arbitrage_margin) or 0),
        numeric(ctrl.max_price_threshold),
        numeric(ctrl.discharge_price_threshold),
        bool(ctrl.negative_price_charging_enabled),
    )
    return cfg, (max(0.0, home), solar)


def _tariffs(hass):
    confirmed, source, extra = prices_for_preview(hass)

    def periods(data):
        return [
            r
            for key in ("raw_today", "raw_tomorrow")
            for r in data.get(key) or []
            if isinstance(r, dict)
        ]

    buy = price_map(periods(source), extra)
    feed = _attrs(hass, "sensor.omnibattery_terugleverprijs")
    sell = {}
    if (
        confirmed
        and feed.get("unit_of_measurement") in ("EUR/kWh", "€/kWh")
        and feed.get("price_in_cents") is not True
    ):
        sell = price_map(periods(feed))
    return buy, sell, confirmed


class VirtualSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_name = "Virtuele planning"
    _attr_unique_id = UID
    _attr_should_poll = False
    _attr_icon = "mdi:battery-clock-outline"
    _unrecorded_attributes = frozenset({MATCH_ALL})

    def __init__(self, entry):
        self.entry = entry
        self.entity_id = "sensor." + UID
        self._attr_device_info = management_device_info()
        self._attr_native_value = "Wacht op metingen"
        self._attr_extra_state_attributes = {}
        self._state = None
        self._plan = None
        self._previous = None
        self._task = None
        self._save_at = 0
        self._key = None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._store = Store(self.hass, 1, "omnibattery.virtual." + self.entry.entry_id)
        self._state = await self._store.async_load()
        self.async_on_remove(
            async_track_time_interval(self.hass, self._tick, timedelta(seconds=15))
        )
        self._tick()

    async def async_will_remove_from_hass(self):
        if self._task:
            self._task.cancel()
        if self._state:
            await self._store.async_save(self._state)
        await super().async_will_remove_from_hass()

    @callback
    def _tick(self, *_):
        if self._task is None or self._task.done():
            self._task = self.hass.async_create_task(self._update())

    async def _update(self):
        now = datetime.now(UTC)
        try:
            status, attrs = await self._sample(now)
        except Exception as exc:
            self._previous = self._plan = None
            status = "Gepauzeerd"
            attrs = {
                "reason": str(exc)[:155]
                if isinstance(exc, ValueError)
                else "Controleer de metingen en prognose."
            }
            if not isinstance(exc, ValueError):
                _LOGGER.exception("Virtuele accuplanning gepauzeerd")
        if self._state:
            attrs["ledger"] = self._state
            if monotonic() >= self._save_at:
                self._store.async_delay_save(lambda: self._state, 5)
                self._save_at = monotonic() + 60
        self._attr_native_value = status
        self._attr_extra_state_attributes = attrs
        self.async_write_ha_state()

    async def _sample(self, now):
        zone = self.hass.config.time_zone
        cfg, reading = snapshot(self.hass, self.entry, now)
        buy, sell, confirmed = _tariffs(self.hass)
        timeline = dict(_attrs(self.hass, TIMELINE))
        if (
            timeline.get("stale")
            or not timeline.get("timeline_available")
            or not -5
            <= (now - instant(timeline["generated_at"])).total_seconds()
            <= 300
        ):
            raise ValueError("Wacht op een actuele verbruiks- en zonneprognose.")
        f = cfg.fleet
        saved = self._state if self._state is not None else initial(now, cfg)
        validate_store(saved, cfg)
        state = advance(saved, now, ZoneInfo(zone), cfg, self._previous, reading)
        # Replan each minute, at price publication and at quarter boundaries.
        key = (
            int(now.timestamp() // 60),
            buy,
            sell,
            confirmed,
            len(timeline.get("extended_projection") or ()),
            replace(cfg, fleet=replace(f, soc=0)),
            state.get("completed"),
        )
        if not self._plan or self._key != key:
            self._plan = await self.hass.async_add_executor_job(
                forecast,
                now,
                zone,
                timeline,
                cfg,
                buy,
                sell,
                state["kwh"],
                state["p1_kwh"],
                state.get("completed"),
            )
            self._key = key
        plan = self._plan
        rows = plan["intervals"]
        if not instant(rows[0]["start"]) <= now < instant(rows[0]["end"]):
            raise ValueError("Wacht op de nieuwe berekening.")
        current = present(state, now, cfg, reading, rows[0])
        self._state = state
        self._previous = (rows, *reading)
        src = timeline.get("sources") or {}
        profile = _attrs(
            self.hass, "sensor.omnibattery_expected_home_consumption_profile"
        )
        return current["action"], dict(
            **plan,
            current=current,
            real_soc=f.soc,
            confirmed=confirmed,
            floor=f.floor,
            maximum=f.maximum,
            efficiency=f.efficiency,
            charge_limit=f.charge,
            discharge_limit=f.discharge,
            grid_limit=f.ceiling,
            load_source=src.get("consumption_forecast"),
            pv_source=src.get("solar_forecast"),
            profile_days=profile.get("total_profile_days"),
        )
