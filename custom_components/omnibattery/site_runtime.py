"""One optional site controller per entry. The wallbox keeps its own load balancing."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .site_options import RATIO, ratio_candidates, valid_exclusion
from .site_plan import (
    QUARTER,
    MeterCheck,
    next_window,
    parse_curve,
    plan,
    reserve_grid,
    stamp,
    tariff,
    value,
)

_LOGGER = logging.getLogger(__name__)


def fresh(state, now, max_age=130):
    if not state or state.attributes.get("restored"):
        return False
    when = getattr(state, "last_reported", None) or getattr(state, "last_updated", None)
    return bool(when and 0 <= now - when.timestamp() <= max_age)


def sample(state, now, max_age=15, invert=False):
    if not fresh(state, now, max_age):
        return None
    watts = value(state.state)
    when = getattr(state, "last_reported", None) or state.last_updated
    unit = state.attributes.get("unit_of_measurement")
    if watts is None or unit not in ("W", "kW") or not when:
        return None
    return watts * (1000 if unit == "kW" else 1) * (
        -1 if invert else 1
    ), when.timestamp()


class Site:
    def __init__(self, ctrl, entry):
        self.ctrl, self.hass, self.entry = ctrl, ctrl.hass, entry
        self.ev = entry.data.get("site_vehicle", {})
        self.meter = entry.data.get("site_meter", {})
        self.auto = self.ev.get("mode") == "auto" and bool(self.ev.get("confirm"))
        self.has_ev = self.ev.get("mode") in ("auto", "shadow")
        self.ct = self.meter.get("meter") if self.meter.get("mode") != "off" else None
        self.zone = ZoneInfo(self.hass.config.time_zone)
        self.check = MeterCheck()
        self.store = Store(self.hass, 1, "omnibattery.site." + entry.entry_id)
        self.record = {}
        self.slots = ()
        self.kw = 0.0
        self.demand = {}
        self.attrs = {}
        self.status = "Opstarten"
        self.last_command = None
        self.command_time = 0.0
        self.awaiting_power_since = None
        self.last_sample = None
        self.last_key = None
        self.listener = None
        self.lock = asyncio.Lock()
        self.closed = False
        self.last_warning = False
        self.delay_until = 0
        self.fault = False
        self.next_attempt = 0
        self.failure_count = 0
        self.last_heartbeat = 0.0
        self.cached_prices = []
        self.price_key = None
        self.ready_since = None

    @property
    def alternate(self):
        return self.ct if self.check.fallback else None

    def meter_tick(self, now):
        c = self.ctrl
        get = self.hass.states.get
        main = sample(get(c.primary_consumption_sensor), now, invert=c.meter_inverted)
        ct = (
            sample(get(self.ct), now, invert=self.meter.get("invert"))
            if self.ct
            else None
        )
        was = self.alternate
        allow = bool(
            self.meter.get("mode") == "fallback"
            and self.meter.get("confirm")
            and self.ct != c.primary_consumption_sensor
            and not c.offgrid_mode_enabled
        )
        self.check.decide(now, main, ct, allow, self.meter.get("tolerance", 300))
        if was != self.alternate:
            c._reset_consumption_source_tracking()
            c.first_execution = True
            c.previous_sensor = None
            c.error_integral = c.previous_error = c.derivative_filtered = 0.0
            c.schedule_control_cycle()
            _LOGGER.warning("Automatic grid meter selection: %s", c.consumption_sensor)
        mismatch = self.check.misses >= 3
        if mismatch and not self.last_warning:
            _LOGGER.warning(
                "Independent meters disagree across repeated readings (delta %s W). Check the CT location and sign.",
                self.check.delta,
            )
        self.last_warning = mismatch
        self.attrs.update(
            primary_w=main[0] if main else None,
            ct_w=ct[0] if ct else None,
            delta_w=self.check.delta,
            ct_configured=bool(self.ct),
            qualified=self.check.agreed,
            mismatch=mismatch,
            fallback=bool(self.alternate),
            grid_source=c.consumption_sensor,
        )
        return ct if self.alternate else main

    def unsafe_meter(self, now):
        """Do not wait for the slow general watchdog while a backup meter is selected."""
        backup = (
            self.ct
            and self.meter.get("mode") == "fallback"
            and self.meter.get("confirm")
        )
        if self.ctrl.offgrid_mode_enabled or not (backup or self.auto):
            return False
        return sample(self.hass.states.get(self.ctrl.consumption_sensor), now) is None

    def grid_intervals(self, intervals):
        if not self.auto or self.ev.get("priority") == "battery":
            return intervals
        return reserve_grid(intervals, self.slots, self.kw, self.zone)

    def publish_plan(self, slots, kw):
        self.slots = tuple(slots)
        self.kw = kw
        key = (
            tuple((int(s.start) // QUARTER, int(s.end)) for s in slots),
            round(kw, 2),
        )
        if self.auto and key != self.last_key and (slots or self.last_key is not None):
            self.ctrl.invalidate_predictive_plan("EV booking changed")
            self.ctrl.schedule_control_cycle()
        self.last_key = key

    def prices(self, now, end):
        entity = self.ev.get("price")
        if entity:
            state = self.hass.states.get(entity)
            if (
                not state
                or state.state in ("unknown", "unavailable")
                or state.attributes.get("unit_of_measurement")
                not in ("EUR/kWh", "€/kWh")
            ):
                return []
            key = (entity, state.last_updated, int(now) // QUARTER)
            if key != self.price_key:
                raw = [
                    r
                    for field in ("raw_today", "raw_tomorrow")
                    for r in state.attributes.get(field) or ()
                    if isinstance(r, dict)
                ]
                self.cached_prices = parse_curve(raw, self.zone)
                self.price_key = key
            return self.cached_prices
        manager = getattr(self.ctrl, "_pricing_mgr", None)
        if not manager:
            return []

        wall = datetime.fromtimestamp(end, self.zone).replace(tzinfo=None)
        try:
            rows = manager.get_future_price_slots(horizon_end=wall)
        except (ValueError, KeyError, TypeError, AttributeError):
            return []
        return parse_curve(rows or (), self.zone)

    def account(self, now, watts, curve):
        """Integrate observed AC energy only. Long gaps must not create free or phantom kWh."""
        rec = self.record
        previous = self.last_sample
        self.last_sample = (now, watts, curve)
        if previous is None:
            return
        then, power, prior_curve = previous
        if now == then:
            return
        if watts is None or power is None or not 0 < now - then <= 90:
            rec["gap"] = True
            return
        while then < now and power > 0:
            end = min(now, (int(then) // QUARTER + 1) * QUARTER)
            kwh = power * (end - then) / 3600000
            rate = tariff(prior_curve, then, end)
            if rate is None:
                rate = tariff(curve, then, end)
            rec["energy"] += kwh
            if rate is None:
                rec["unpriced"] += kwh
            else:
                rec["cost"] += kwh * rate
            then = end

    def finish(self):
        rec = self.record
        if rec.get("connected"):
            rec["history"] = [
                *rec.get("history", []),
                {
                    k: v
                    for k, v in rec.items()
                    if k not in ("history", "connected", "owned")
                },
            ][-30:]
        self.last_sample = None
        self.record = {"connected": False, "history": rec.get("history", [])}
        self.last_command = None
        self.awaiting_power_since = None
        self.next_attempt = self.failure_count = 0
        self.ready_since = None
        self.publish_plan((), 0)

    def phase_data(self):
        limiter = self.ctrl._phase_power_limiter
        snapshots = limiter.all_snapshots() if limiter.enabled else {}
        self.attrs["phases"] = {
            p: {
                k: s.get(k)
                for k in ("reading_a", "limit_a", "charge_budget_w", "reason")
            }
            for p, s in snapshots.items()
        }
        return snapshots

    def ready(self, phases, snapshots, already, grid):
        """Check pre-start room without relying on batteries to offset EV current."""
        c = self.ctrl
        if not grid or c.manual_mode_enabled or c.offgrid_mode_enabled or self.fault:
            return "Geen geldige netmeting of regeling gepauzeerd"
        if self.last_warning:
            return "Afwijking tussen netmeters"
        required = set(phases) | {getattr(x, "phase", None) for x in c.coordinators}
        if any(not getattr(x, "is_available", True) for x in c.coordinators):
            return "Accutelemetrie ontbreekt"
        sensors = [snapshots.get(p, {}).get("sensor") for p in required]
        if any(sensors) and len(set(sensors)) != len(required):
            return "Dubbele fasemeting"
        for p in required:
            s = snapshots.get(p, {})
            if (
                not s.get("configured")
                or s.get("degraded")
                or s.get("reason") == "disabled"
                or s.get("age_s") is None
                or s["age_s"] > 15
                or s["age_s"] < 0
                or value(s.get("reading_a")) is None
                or not value(s.get("limit_a"))
            ):
                return "Onbekende of verouderde fasemeting"
            if s["reading_a"] >= s["limit_a"] or s["limit_a"] <= 0:
                return "Stroomlimiet bereikt"
        if not already:
            for p in phases:
                s = snapshots[p]
                if max(s["reading_a"], s["base_a"]) + self.ev["amps"] > s["limit_a"]:
                    return "Wacht op vrije ruimte per fase"
            if (
                max(
                    grid[0],
                    grid[0]
                    - sum(
                        c._phase_power_limiter._battery_power(x) for x in c.coordinators
                    ),
                )
                + self.ev["amps"] * len(phases) * 230
                > c.max_contracted_power
            ):
                return "Wacht op vrije ruimte voor netafname"
        if already and grid[0] > c.max_contracted_power:
            return "Netlimiet bereikt"
        return ""

    def reserve_amps(self, phase):
        return self.demand.get(phase, 0.0) if self.auto else 0.0

    def bindings_valid(self):
        return any(
            all(d.get(k) and d[k] == self.ev.get(k) for k in RATIO)
            for d in ratio_candidates(self.hass)
        )

    async def command(self, now, wanted, active):
        """Use only the verified Ratio session switch, never override electrical limits."""
        if not self.auto or self.closed or self.ctrl._unloading:
            return
        if not self.bindings_valid():
            self.status = "Controleer de Ratio-entiteiten"
            return
        switch = self.ev["switch"]
        state = self.hass.states.get(switch)
        if not state or state.state not in ("on", "off"):
            self.status = "Ratio niet bereikbaar"
            return
        if wanted and not fresh(state, now):
            self.status = "Verouderde status van de laadpaal"
            return
        if wanted == active and not (not wanted and self.record.get("owned")):
            return
        if self.last_command is wanted and now < self.next_attempt:
            return
        if wanted and (self.failure_count >= 3 or now < self.delay_until):
            self.status = "Wacht op bevestiging van Ratio"
            return
        if wanted and self.record.get("owned") and self.last_command is True:
            if now - self.command_time >= 180:
                self.status = "Geen laadvermogen bevestigd door Ratio"
            return
        self.last_command, self.command_time = wanted, now
        self.next_attempt = now + 90
        try:
            async with asyncio.timeout(15):
                await self.hass.services.async_call(
                    "switch",
                    "turn_on" if wanted else "turn_off",
                    {"entity_id": switch},
                    blocking=True,
                )
        except Exception as exc:
            self.failure_count += 1
            self.status = "Ratio-opdracht niet bevestigd"
            self.next_attempt = now + min(600, 60 * self.failure_count)
            _LOGGER.warning("Ratio command failed (%s)", type(exc).__name__)
        else:
            self.record["owned"] = wanted
            self.awaiting_power_since = now if wanted else None
            self.failure_count = 0
            if not wanted:
                self.delay_until = now + 90
            self.store.async_delay_save(lambda: self.record, 1)

    async def update_ev(self, now, grid, snapshots):
        ev, c = self.ev, self.ctrl
        get = self.hass.states.get
        cable = get(ev["plug"])
        power_state = get(ev["power"])
        reading = sample(power_state, now, 130)
        power = reading[0] if reading and reading[0] >= 0 else None
        switch_state = get(ev["switch"]) if ev.get("switch") else None
        # The Ratio API may have no session object before the first start.
        # Only a recent explicit OFF from the same charger can stand in for it.
        if (
            self.auto
            and fresh(power_state, now)
            and power_state.state == "unknown"
            and fresh(switch_state, now)
            and switch_state.state == "off"
            and not self.record.get("owned")
        ):
            power = 0.0
        self.attrs.update(
            mode=ev["mode"],
            power_w=power,
            plugged=None,
            target_kwh=ev["target"],
            priority=ev["priority"],
            vehicle_phases=ev["phases"],
        )
        self.demand = {}
        if (
            not cable
            or cable.state not in ("on", "off")
            or (self.auto and not fresh(cable, now))
        ):
            self.status = "Verbinding auto onbekend"
            self.ready_since = None
            if self.record.get("connected"):
                self.record["gap"] = True
            self.last_sample = None
            self.publish_plan((), 0)
            if self.record.get("owned"):
                await self.command(now, False, True)
            return
        if cable.state == "off":
            self.status = "Geen auto aangesloten"
            self.attrs["plugged"] = False
            if self.record.get("connected"):
                self.account(now, power, self.prices(now, now + QUARTER))
                self.finish()
                await self.store.async_save(self.record)
            return
        self.attrs["plugged"] = True
        local = datetime.fromtimestamp(now, self.zone)
        rec = self.record
        if not rec.get("connected"):
            first, end = next_window(local, ev["start"], ev["departure"])
            rec.update(
                connected=True,
                started=now,
                start=first,
                end=end,
                energy=0.0,
                cost=0.0,
                unpriced=0.0,
                gap=False,
                owned=False,
                reference=None,
            )
            self.store.async_delay_save(lambda: self.record, 1)
        end = rec["end"]
        curve = self.prices(now, max(end, now + QUARTER))
        self.account(now, power, curve)
        phases = ev["phases"].split("+")
        nominal = 230 * ev["amps"] * len(phases) / 1000.0
        remaining = max(0.0, ev["target"] - rec["energy"])
        busy = [
            (stamp(s.start, self.zone), stamp(s.end, self.zone))
            for s in getattr(
                getattr(c, "_dynamic_pricing_schedule", None), "selected_slots", ()
            )
        ]
        running = bool(power and power > 80)
        if running:
            self.awaiting_power_since = None
        # The grid meter usually picks up the car within seconds. The wallbox
        # can still be reporting the pre-start session for a full cloud poll.
        # Avoid applying a *second* start budget while awaiting confirmation.
        # All live overload, stale-meter and off-grid checks still run.
        pending = self.awaiting_power_since is not None
        timed_out = pending and not 0 <= now - self.awaiting_power_since < 130
        pending = pending and not timed_out
        proposal = plan(
            now,
            (rec["start"], end),
            remaining,
            nominal,
            curve,
            busy=busy,
            priority=ev["priority"],
            late_without_prices=ev["late"],
            running=(running or rec.get("owned", False))
            and self.last_command is True
            and int(self.command_time) // QUARTER == int(now) // QUARTER,
        )
        if (
            rec["reference"] is None
            and proposal.reference is not None
            and rec["energy"] < 0.005
        ):
            rec["reference"] = proposal.reference
        complete = remaining <= 0.005
        self.publish_plan(proposal.slots if not complete else (), nominal)
        wanted = proposal.due and not complete and now < end
        if ev.get("solar") and grid and now < rec["start"] and not complete:
            # Remove batteries from the meter and allow the EV's own measured draw.
            net = grid[0] - sum(
                c._phase_power_limiter._battery_power(x) for x in c.coordinators
            )
            # We cannot command a current setpoint. Only start with enough
            # export for the full configured draw. While running, compare the
            # measured draw with the remaining export after subtracting storage.
            wanted = net <= 0 if running or pending else -net >= nominal * 1000
        checking_space = False
        ready = self.ready(phases, snapshots, running or pending, grid)
        pending_empty = (
            pending and fresh(power_state, now) and power_state.state == "unknown"
        )
        if power is None and not pending_empty:
            ready = "Geen recente meting van de lader"
        if timed_out:
            ready = "Geen laadvermogen bevestigd door Ratio"
        if self.auto:
            if not fresh(switch_state, now) or switch_state.state not in ("on", "off"):
                ready = "Geen recente status van de lader"
            # Leave room for a start, even before the slow cloud reading catches up.
            if (
                wanted
                and not running
                and grid
                and (power is not None or pending_empty)
                and not timed_out
                and not self.last_warning
                and not c.offgrid_mode_enabled
                and not c.manual_mode_enabled
            ):
                self.demand = dict.fromkeys(phases, ev["amps"])
            if not self.bindings_valid() or not any(
                d.get("power_sensor") == ev["power"] and valid_exclusion(d)
                for d in self.entry.data.get("excluded_devices", [])
            ):
                ready = "Controleer de lader en de uitsluiting"
                self.demand = {}
            if wanted and not (running or pending) and not ready:
                if self.ready_since is None:
                    self.ready_since = now
                if now - self.ready_since < 10:
                    checking_space = True
                    ready = "Controleer vrije ruimte"
            else:
                self.ready_since = None
        self.status = ready or (
            "Laaddoel bereikt"
            if complete
            else "Vertrektijd verstreken"
            if now >= end
            else "Wacht op laadvermogen van Ratio"
            if pending and wanted
            else "Laden"
            if running and wanted
            else "Laadblok actief"
            if wanted
            else "Wacht op prijzen"
            if not proposal.known_prices and not proposal.ready
            else "Wacht op laadblok"
        )
        iso = lambda t: datetime.fromtimestamp(t, self.zone).isoformat(
            timespec="seconds"
        )
        self.attrs.update(
            departure=iso(end),
            energy_kwh=round(rec["energy"], 3),
            estimated_cost=round(rec["cost"], 3),
            unpriced_kwh=round(rec["unpriced"], 3),
            gap=rec["gap"],
            remaining_kwh=round(remaining, 3),
            shortfall_kwh=round(proposal.shortfall, 3),
            complete_prices=proposal.known_prices,
            cost_remaining=proposal.cost,
            reference_cost=rec["reference"],
            saving_estimate=(
                round(rec["reference"] - rec["cost"] - proposal.cost, 3)
                if rec["reference"] is not None
                and proposal.cost is not None
                and not rec["unpriced"]
                and not rec["gap"]
                else None
            ),
            pending_start=bool(pending and wanted and not ready),
            planned=bool(wanted),
            permitted=bool(wanted and not ready),
            slots=[
                {"start": iso(s.start), "end": iso(s.end), "price": s.price}
                for s in self.slots
            ],
        )
        if self.auto:
            active = running or self.hass.states.is_state(ev["switch"], "on")
            if not checking_space:
                await self.command(now, wanted and not ready, active)
                if timed_out:
                    self.delay_until = max(
                        self.delay_until, (int(now) // QUARTER + 1) * QUARTER
                    )
        else:
            self.status = "Schaduw · " + self.status
        if now - self.last_heartbeat >= 60:
            self.store.async_delay_save(lambda: self.record, 5)
            self.last_heartbeat = now

    async def refresh(self, *_):
        if self.closed or self.lock.locked() or self.ctrl._unloading:
            return
        async with self.lock:
            now = dt_util.utcnow().timestamp()
            self.attrs = {}
            old = self.demand
            try:
                self.fault = False
                grid = self.meter_tick(now)
                snapshots = self.phase_data()
                self.status = (
                    "Afwijking netmeters"
                    if self.last_warning
                    else "Reservemeter actief"
                    if self.alternate
                    else "Netmeters vergelijken"
                )
                if self.has_ev:
                    await self.update_ev(now, grid, snapshots)
                self.attrs["last_sessions"] = self.record.get("history", [])[-5:]
            except Exception:
                self.fault = True
                self.demand = {}
                self.status = "Regeling gepauzeerd wegens fout"
                self.publish_plan((), 0)
                _LOGGER.exception("Site planning failed")
                if self.auto and self.record.get("owned"):
                    await self.command(now, False, True)
            if old != self.demand and self.auto:
                self.ctrl._phase_safety_pending = True
                self.ctrl.schedule_control_cycle()
            if self.listener and not self.closed:
                self.listener()

    async def start(self):
        if self.has_ev:
            self.record = await self.store.async_load() or {}
            if self.record.get("connected"):
                self.record["gap"] = True
        self.entry.async_on_unload(
            async_track_time_interval(self.hass, self.refresh, timedelta(seconds=5))
        )
        if self.has_ev:
            watched = [self.ev[k] for k in ("plug", "power", "price") if self.ev.get(k)]
            self.entry.async_on_unload(
                async_track_state_change_event(self.hass, watched, self.refresh)
            )

    async def close(self):
        if self.closed:
            return
        self.closed = True
        async with self.lock:
            if self.auto and self.record.get("owned") and self.bindings_valid():
                try:
                    async with asyncio.timeout(10):
                        await self.hass.services.async_call(
                            "switch",
                            "turn_off",
                            {"entity_id": self.ev["switch"]},
                            blocking=True,
                        )
                    self.record["owned"] = False
                except Exception:
                    _LOGGER.warning(
                        "Could not confirm charger stop on unload. Check the wallbox."
                    )
            if self.has_ev:
                try:
                    await self.store.async_save(self.record)
                except Exception:
                    _LOGGER.exception("Could not save final charger state")


class SiteSensor(SensorEntity):
    _attr_name = "OmniBattery laadregie"
    _attr_should_poll = False
    _attr_icon = "mdi:ev-station"
    _unrecorded_attributes = frozenset({"slots", "phases", "last_sessions"})

    def __init__(self, site):
        self.site = site
        self._attr_unique_id = site.entry.entry_id + "_site"
        self.entity_id = "sensor.omnibattery_laadregie"

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.site.listener = self.async_write_ha_state
        self.async_on_remove(lambda: setattr(self.site, "listener", None))

    @property
    def native_value(self):
        return self.site.status

    @property
    def extra_state_attributes(self):
        return self.site.attrs
