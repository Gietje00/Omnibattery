"""Config-entry outage sensor; local, independent of maintenance queue."""

import asyncio
from collections import deque
from datetime import datetime, timezone, timedelta
from time import monotonic
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import callback, Context
from homeassistant.helpers.event import (
    async_track_time_interval,
    async_track_state_change_event,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.exceptions import HomeAssistantError
from .outage import Outage, grid_signal, estimate_hours, numeric
from .device import management_device_info
from .coordinator import admin
from . import DOMAIN

KEY = DOMAIN + "_outage"


def stamp():
    return datetime.now(timezone.utc).isoformat()


async def async_setup_entry(hass, entry, async_add_entities):
    sensor = GridOutage(entry)
    hass.data[KEY] = sensor
    async_add_entities([sensor])

    async def simulate(call):
        await admin(hass, call.context)
        await sensor.simulate()

    async_register_admin_service(hass, DOMAIN, "simulate_outage", simulate)
    entry.async_on_unload(lambda: hass.services.async_remove(DOMAIN, "simulate_outage"))

    @callback
    def remove_sensor():
        hass.data.pop(KEY, None)

    entry.async_on_unload(remove_sensor)


class GridOutage(BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_name = "Stroomstoring"
    _attr_unique_id = "omni_tools_outage_v1"
    _attr_should_poll = False
    _attr_device_info = management_device_info()
    _attr_device_class = "problem"
    _unrecorded_attributes = frozenset({"history", "simulation"})

    def __init__(self, entry):
        self.entry_id = entry.entry_id
        self.entity_id = "binary_sensor.omni_tools_stroomstoring"
        self.machine = Outage()
        self.history = []
        self.simulation = None
        self.signature = None
        self.pending = deque()
        self.worker = None
        self.lock = asyncio.Lock()
        self.last_state = None
        self._outage_enabled = False
        self._attr_available = False
        self._attr_is_on = False
        self._attr_extra_state_attributes = {}
        self.storage_error = None
        self.stopped = False

    def options(self):
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        return entry.options if entry else {}

    def source(self, opt):
        source = opt.get("outage_source")
        return self.hass.states.get(source) if source else None

    def read(self, entity):
        state = self.hass.states.get(entity) if entity else None
        return state.state if state else None

    async def async_added_to_hass(self):
        self.store = Store(self.hass, 1, "omni_tools_outages")
        try:
            old = await self.store.async_load() or {}
            self.signature = old.get("signature")
            self.machine.active = bool(old.get("active"))
            self.machine.started = old.get("started")
            self.machine.levels = set(old.get("levels", []))
            self.history = list(old.get("history", []))[-100:]
            for r in self.history:
                if r.get("status") in ("Wachtrij", "Bezig"):
                    r["status"] = "Onderbroken"
                    r["detail"] = "Herstart; niet automatisch herhaald."
        except Exception as exc:
            self.storage_error = str(exc)
        self.async_on_remove(
            async_track_time_interval(self.hass, self.tick, timedelta(seconds=1))
        )
        # Every source transition resets the debounce even between timer ticks.
        self.unsub = None
        self.watched = None
        self.async_on_remove(self.remove_watch)
        await self.tick()

    async def async_will_remove_from_hass(self):
        self.stopped = True
        async with self.lock:
            for _, _, row, _, _ in self.pending:
                row.update(
                    status="Onderbroken", detail="Integratie ontladen; niet uitgevoerd."
                )
            self.pending.clear()
            await self.save()
        await super().async_will_remove_from_hass()

    @callback
    def remove_watch(self):
        self.stopped = True
        if self.unsub:
            self.unsub()
            self.unsub = None

    @callback
    def source_changed(self, event):
        old = event.data.get("old_state")
        new = event.data.get("new_state")
        if (old.state if old else None) == (new.state if new else None):
            return
        self.machine.candidate = None
        self.hass.async_create_task(self.tick())

    async def save(self):
        try:
            await self.store.async_save(
                {
                    "signature": self.signature,
                    "active": self.machine.active,
                    "started": self.machine.started,
                    "levels": sorted(self.machine.levels),
                    "history": self.history[-100:],
                }
            )
            self.storage_error = None
            return True
        except Exception as exc:
            self.storage_error = str(exc)
            return False

    def append(self, event, status, detail=None):
        row = {"event": event, "time": stamp(), "status": status, "detail": detail}
        self.history.append(row)
        self.history = self.history[-100:]
        return row

    async def simulate(self):
        async with self.lock:
            opt = self.options()
            self.simulation = {
                "time": stamp(),
                "dry_run": True,
                "source": opt.get("outage_source"),
                "source_state": self.read(opt.get("outage_source")),
                "actions": {
                    k: opt.get("outage_script_" + k)
                    for k in ("start", "level1", "level2", "level3", "recovery")
                },
                "message": "Alleen controle van de configuratie; geen apparaten, triggers of scripts uitgevoerd.",
            }
            self.append("simulation", "Geslaagd", "Droge test; geen acties uitgevoerd.")
            await self.save()
            self.publish(opt)

    async def tick(self, _now=None):
        if self.stopped:
            return
        async with self.lock:
            opt = self.options()
            source = opt.get("outage_source")
            if source != self.watched:
                if self.unsub:
                    self.unsub()
                    self.unsub = None
                self.watched = source
                if source:
                    self.unsub = async_track_state_change_event(
                        self.hass, [source], self.source_changed
                    )
            signature = [source, opt.get("outage_when", "off")]
            if self.signature != signature:
                if self.machine.active:
                    self.append(
                        "config",
                        "Controleren",
                        "Detectiebron gewijzigd tijdens storing; geen automatisch herstel.",
                    )
                self.machine = Outage()
                self.signature = signature
                for _, _, row, _, _ in self.pending:
                    row.update(status="Overgeslagen", detail="Detectiebron gewijzigd.")
                self.pending.clear()
                await self.save()
            self._outage_enabled = bool(
                opt.get("outage_enabled") and source and source != self.entity_id
            )
            source_state = self.source(opt)
            signal = (
                grid_signal(
                    source_state.state
                    if source_state and not source_state.attributes.get("restored")
                    else None,
                    signature[1],
                )
                if self._outage_enabled and self.hass.is_running
                else None
            )
            self.last_state = signal
            soc = numeric(self.read("sensor.omnibattery_system_soc"))
            thresholds = [
                ("level" + str(i), float(opt.get("outage_level" + str(i), default)))
                for i, default in ((1, 50), (2, 25), (3, 15))
            ]
            events = self.machine.observe(
                signal,
                monotonic(),
                int(opt.get("outage_delay", 5)),
                int(opt.get("outage_recovery_delay", 60)),
                soc,
                thresholds,
            )
            for ev in events:
                if ev == "start":
                    self.machine.started = stamp()
                duration = None
                if ev == "recovery" and self.machine.started:
                    try:
                        duration = round(
                            (
                                datetime.now(timezone.utc)
                                - datetime.fromisoformat(self.machine.started)
                            ).total_seconds()
                        )
                    except (TypeError, ValueError):
                        pass
                script = opt.get("outage_script_" + ev)
                row = self.append(
                    ev,
                    "Wachtrij" if script else "Geslaagd",
                    "Geen script geselecteerd" if not script else script,
                )
                row.update(
                    soc=soc,
                    incident_started=self.machine.started,
                    duration_seconds=duration,
                )
                # Persist the transition before triggering automation. On persistence
                # failure do not silently repeat hardware actions after restart.
                if not await self.save():
                    row.update(
                        status="Mislukt",
                        detail="Statusopslag mislukt; geen script uitgevoerd.",
                    )
                    continue
                self.hass.bus.async_fire(
                    "omni_tools_outage",
                    {
                        "phase": ev,
                        "soc": soc,
                        "started": self.machine.started,
                        "duration_seconds": duration,
                    },
                )
                if script:
                    self.pending.append(
                        (ev, script, row, self.machine.started, tuple(signature))
                    )
            self.publish(opt)
            if self.pending and (self.worker is None or self.worker.done()):
                self.worker = self.hass.async_create_background_task(
                    self.run_actions(), "OmniBattery Tools outage actions"
                )

    async def run_actions(self):
        while self.pending and not self.stopped:
            async with self.lock:
                ev, script, row, incident, signature = self.pending.popleft()
                opt = self.options()
                source = self.source(opt)
                signal = (
                    grid_signal(
                        source.state
                        if source and not source.attributes.get("restored")
                        else None,
                        opt.get("outage_when", "off"),
                    )
                    if self.hass.is_running
                    else None
                )
                expected = ev != "recovery"
                if (
                    not opt.get("outage_enabled")
                    or not self._outage_enabled
                    or tuple(self.signature) != signature
                    or self.machine.started != incident
                    or self.machine.active != expected
                    or signal is not expected
                ):
                    row.update(
                        status="Overgeslagen",
                        detail="Netstatus of instellingen gewijzigd; geen verouderde actie.",
                    )
                    await self.save()
                    self.publish(opt)
                    continue
                if not script.startswith(
                    "script."
                ) or not self.hass.services.has_service(
                    "script", script.split(".", 1)[1]
                ):
                    row.update(status="Mislukt", detail="Script niet beschikbaar.")
                    await self.save()
                    self.publish(opt)
                    continue
                row.update(status="Bezig", detail=script)
                if not await self.save():
                    row.update(
                        status="Mislukt",
                        detail="Statusopslag mislukt; script niet gestart.",
                    )
                    self.publish(opt)
                    continue
                self.publish(opt)
            try:
                # A direct named script service waits for the script sequence,
                # unlike script.turn_on. User-defined scripts remain authoritative.
                await self.hass.services.async_call(
                    "script",
                    script.split(".", 1)[1],
                    {},
                    blocking=True,
                    context=Context(),
                )
                status, detail = "Geslaagd", script
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                status, detail = "Mislukt", str(exc)[:500]
            async with self.lock:
                row.update(status=status, detail=detail, ended=stamp())
                await self.save()
                self.publish(self.options())

    @callback
    def publish(self, opt):
        m = self.machine
        self._attr_is_on = m.active
        self._attr_available = self._outage_enabled and (m.known or m.active)

        def kwh(entity):
            s = self.hass.states.get(entity)
            v = numeric(s.state) if s else None
            if v is None:
                return None
            u = s.attributes.get("unit_of_measurement")
            return v / 1000 if u == "Wh" else v if u == "kWh" else None

        load = self.hass.states.get(
            opt.get("outage_load") or "sensor.omnibattery_system_discharge_power"
        )
        stored = kwh("sensor.omnibattery_system_stored_energy")
        capacity = kwh("sensor.omnibattery_system_total_energy")
        overview = self.hass.states.get("sensor.omni_tools_accus")
        floor = overview.attributes.get("min_soc") if overview else None
        hours = (
            estimate_hours(
                stored,
                capacity,
                floor,
                load.state if load else None,
                load.attributes.get("unit_of_measurement") if load else None,
            )
            if m.active and m.known
            else None
        )
        attrs = {
            "enabled": self._outage_enabled,
            "source": opt.get("outage_source"),
            "source_valid": m.known,
            "source_state": self.read(opt.get("outage_source")),
            "confirmed_outage": m.active,
            "status": "Uitgeschakeld"
            if not self._outage_enabled
            else "Bron onbekend; geen nieuwe acties"
            if not m.known
            else "Herstel bevestigen"
            if m.active and m.candidate is False
            else "Stroomstoring"
            if m.active
            else "Storing bevestigen"
            if m.candidate is True
            else "Netstroom beschikbaar",
            "started": m.started if m.active else None,
            "soc": numeric(self.read("sensor.omnibattery_system_soc")),
            "stored_kwh": stored,
            "estimated_hours": hours,
            "load_entity": load.entity_id if load else None,
            "load": load.state if load else None,
            "load_unit": load.attributes.get("unit_of_measurement") if load else None,
            "levels": sorted(m.levels),
            "last": dict(self.history[-1]) if self.history else None,
            "history": [dict(x) for x in self.history[-20:]],
            "simulation": self.simulation,
            "storage_error": self.storage_error,
            "pending_actions": len(self.pending),
        }
        self._attr_extra_state_attributes = attrs
        # A one-second detection timer must not create one-second Recorder writes.
        payload = (self._attr_available, self._attr_is_on, attrs)
        if not self.stopped and payload != getattr(self, "_published", None):
            self._published = payload
            self.async_write_ha_state()
