"""One explicit user command for a complete RS485 fleet. Never restore an ON request."""

from __future__ import annotations

import asyncio
import logging
import math
from contextlib import AsyncExitStack
from datetime import timedelta

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .drivers.base import KEY_RS485_CONTROL_MODE, can_take_setpoint
from .infra.entity_naming import SYSTEM_UNIQUE_ID_PREFIX, system_entity_id

_LOGGER = logging.getLogger(__name__)
UID = SYSTEM_UNIQUE_ID_PREFIX + "fleet_control"
PENDING = "fleet_release_pending"


def _key(b):
    return b.get("host"), b.get("port", 502), b.get("slave_id", 1)


def _identity(c):
    return c.host, c.port, c.slave_id


def _register(c):
    raw = (c.data or {}).get(KEY_RS485_CONTROL_MODE)
    for d in c.switch_definitions:
        if d["key"] == KEY_RS485_CONTROL_MODE:
            if raw == d["command_on"]:
                return True
            if raw == d["command_off"]:
                return False
    return None


def _recent(c, key):
    # A coordinator can keep old fields when a different register group succeeded.
    return any(
        key in keys and 0 <= (dt_util.utcnow() - stamp).total_seconds() <= 90
        for keys, stamp in c._last_update_times.items()
    )


def _check(c):
    if not c.is_available or not _recent(c, "battery_soc"):
        raise HomeAssistantError(f"{c.name} heeft geen recente accugegevens.")
    try:
        soc = float(c.data["battery_soc"])
        valid = (
            math.isfinite(soc)
            and 0 <= soc <= 100
            and 0 <= c.min_soc < c.max_soc <= 100
            and all(
                math.isfinite(w) and w > 0
                for w in (c.effective_max_charge_power, c.effective_max_discharge_power)
            )
        )
    except (TypeError, KeyError, ValueError):
        valid = False
    if not valid or c.driver.on_backup_power(c.data):
        raise HomeAssistantError(
            f"Controleer de laadgrenzen, accustand en noodstroom van {c.name}."
        )
    c._check_meter_before_control()


class FleetControl(SwitchEntity):
    """Permission and readback are separate. A partial release needs another OFF."""

    _attr_has_entity_name = True
    _attr_name = "OmniBattery-regeling"
    _attr_should_poll = False
    _attr_unique_id = UID
    _attr_icon = "mdi:battery-sync"

    def __init__(self, entry, units):
        self._attr_device_info = {"identifiers": {(DOMAIN, "marstek_venus_system")}}
        self.entry = entry
        self.units = tuple(units)
        self.entity_id = system_entity_id("switch", "fleet_control")
        self._lock = asyncio.Lock()
        self._stopping = False
        self._busy = False
        self._error = None
        pending = {_key(b) for b in entry.data.get("batteries", ()) if b.get(PENDING)}
        for c in self.units:
            if c.rs485_user_disabled and _identity(c) in pending:
                c._release_pending = True

    @classmethod
    def supported(cls, entry, units):
        return bool(units) and all(
            getattr(getattr(c, "capabilities", None), "has_rs485_control", False)
            is True
            and can_take_setpoint(c)
            for c in units
        )

    def _complete(self):
        configured = [_key(b) for b in self.entry.data.get("batteries", ())]
        return len(configured) == len(self.units) == len(set(configured)) and set(
            configured
        ) == {_identity(c) for c in self.units}

    @property
    def requested(self):
        return any(not c.rs485_user_disabled or c._release_pending for c in self.units)

    @property
    def is_on(self):
        if self._busy or not self._complete():
            return None
        if not self.requested:
            return False
        return True if self.is_fully_enabled() else None

    @property
    def extra_state_attributes(self):
        states = []
        for c in self.units:
            readback = (
                _register(c)
                if c.is_available and _recent(c, KEY_RS485_CONTROL_MODE)
                else None
            )
            if c._release_pending:
                status = "Vrijgave onbevestigd"
            elif not c.is_available:
                status = "Offline"
            elif readback is None:
                status = "Wacht op terugmelding"
            elif c.rs485_user_disabled:
                status = "Extern actief" if readback else "Alleen uitlezen"
            else:
                status = "OmniBattery" if readback else "Overname onbevestigd"
            states.append({"name": c.name, "status": status, "register": readback})
        return {
            "batteries": states,
            "confirmed": sum(r["status"] == "OmniBattery" for r in states),
            "total": len(self.entry.data.get("batteries", ())),
            "complete": self._complete(),
            "busy": self._busy,
            "can_release": self.requested,
            "last_error": self._error,
        }

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_time_interval(self.hass, self._publish, timedelta(seconds=5))
        )
        for c in self.units:
            self.async_on_remove(c.async_add_listener(self._publish))

    @callback
    def _publish(self, *_):
        if self.hass is not None and self.entity_id is not None:
            self.async_write_ha_state()

    def _save(self, active, pending):
        """One config-entry update. No partially enabled fleet survives a restart."""
        data = dict(self.entry.data)
        rows = [dict(b) for b in data["batteries"]]
        ids = {_identity(c) for c in self.units}
        if active and not self._complete():
            raise HomeAssistantError("De lijst met accu’s is gewijzigd.")
        for b in rows:
            if _key(b) in ids:
                b["rs485_user_disabled"] = not active
                if _key(b) in pending:
                    b[PENDING] = True
                else:
                    b.pop(PENDING, None)
        data["batteries"] = rows
        self.units[0].hass.config_entries.async_update_entry(self.entry, data=data)

    async def _release(self, targets):
        # Block commands and reconnects on *all* selected units before any await.
        if not targets:
            return
        failed = []
        for c in targets:
            c.rs485_user_disabled = c._release_pending = True
        try:
            self._save(False, {_identity(c) for c in targets})
        except Exception:
            _LOGGER.exception("Kon het begin van de vrijgave niet opslaan")

        async def release_one(c):
            try:
                async with asyncio.timeout(25), c.lock:
                    if (
                        await c.driver.set_rs485_control(False)
                        and await c.driver.get_rs485_control() is False
                    ):
                        c._release_pending = False
                        return
            except Exception:
                _LOGGER.exception("Vrijgave niet bevestigd voor %s", c.name)
            failed.append(c)

        await asyncio.gather(*(release_one(c) for c in targets))
        self._save(False, {_identity(c) for c in failed})
        if failed:
            raise HomeAssistantError(
                "Controleer de vrijgave en probeer opnieuw uit te zetten bij "
                + ", ".join(c.name for c in failed)
            )

    async def _activate(self):
        if self.is_fully_enabled():
            return
        if self.requested:
            raise HomeAssistantError(
                "Zet de gedeeltelijke regeling eerst gezamenlijk uit."
            )
        if not self._complete():
            raise HomeAssistantError("Niet alle ingestelde accu’s zijn beschikbaar.")
        for c in self.units:
            _check(c)
        attempted = []
        try:
            async with asyncio.timeout(50):
                # Before any hardware changes, verify every device is reachable and free.
                for c in self.units:
                    if (
                        not await c.async_reconnect_fresh()
                        or await c.rs485_control_enabled() is not False
                    ):
                        raise HomeAssistantError(
                            f"{c.name} is onbereikbaar of al in externe bediening."
                        )
                for c in self.units:
                    async with c.lock:
                        if (
                            self._stopping
                            or await c.driver.get_rs485_control() is not False
                        ):
                            raise HomeAssistantError(
                                f"Overname afgebroken bij {c.name}."
                            )
                        c._check_meter_before_control()
                        self._save(False, {_identity(u) for u in [*attempted, c]})
                        attempted.append(c)
                        await c._prepare_rs485_locked()
                # No per-device write permission was granted before this barrier.
                for c in self.units:
                    if (
                        not c.is_available
                        or await c.rs485_control_enabled() is not True
                    ):
                        raise HomeAssistantError(f"Geen bevestiging van {c.name}.")
                for c in self.units:
                    c._check_meter_before_control()
                if self._stopping:
                    raise HomeAssistantError("Inschakelen geannuleerd.")
                self._save(True, set())
                for c in self.units:
                    c.rs485_user_disabled = False
        except BaseException:
            if attempted:
                await self._release(attempted)
            raise

    def is_fully_enabled(self):
        return self._complete() and all(
            not c.rs485_user_disabled
            and not c._release_pending
            and c.is_available
            and _recent(c, KEY_RS485_CONTROL_MODE)
            and _register(c) is True
            for c in self.units
        )

    async def _set(self, enable):
        if self._lock.locked():
            if enable:
                raise HomeAssistantError("Schakelen is al bezig.")
            self._stopping = True
        async with self._lock, AsyncExitStack() as stack:
            self._busy, self._error, self._stopping = True, None, False
            self._publish()
            try:
                for c in self.units:
                    await stack.enter_async_context(c.rs485_transition_lock)
                if enable:
                    await self._activate()
                else:
                    await self._release(
                        [
                            c
                            for c in self.units
                            if not c.rs485_user_disabled or c._release_pending
                        ]
                    )
                    if not self._complete():
                        raise HomeAssistantError(
                            "Controleer de ontbrekende accu’s handmatig."
                        )
            except Exception as exc:
                self._error = (
                    str(exc)
                    if isinstance(exc, HomeAssistantError)
                    else "Schakelen mislukt. Controleer alle accu’s."
                )
                raise HomeAssistantError(self._error) from exc
            finally:
                self._busy = False
                self._publish()
                for c in self.units:
                    if self.hass is not None:
                        self.hass.async_create_task(c.async_request_refresh())

    async def async_turn_on(self, **kwargs):
        await self._set(True)

    async def async_turn_off(self, **kwargs):
        await self._set(False)

    async def async_toggle(self, **kwargs):
        await self._set(not (self.requested or self._busy))
