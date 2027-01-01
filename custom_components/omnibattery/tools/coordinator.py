"""HA adapter shared by YAML services and the management config entry."""

import asyncio
from types import SimpleNamespace
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, EVENT_HOMEASSISTANT_STARTED
from datetime import timedelta, datetime, timezone
from .queue import ActionQueue, INSTALL, MAINTENANCE
from . import DOMAIN, VERSION

KEY = DOMAIN + "_tools_coordinator"


async def get_queue(hass):
    lock = hass.data.setdefault(KEY + "_lock", asyncio.Lock())
    async with lock:
        if KEY in hass.data:
            return hass.data[KEY]
        store = Store(hass, 1, "omni_tools_management")
        queue = ActionQueue(
            store.async_save,
            lambda coro: hass.async_create_background_task(
                coro, "OmniBattery Tools maintenance"
            ),
        )
        queue.restore(await store.async_load())
        hass.data[KEY] = queue

        async def shutdown(event):
            if not queue.closed:
                await queue.stop()

        queue.remove_shutdown = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, shutdown
        )
        return queue


async def admin(hass, context):
    if context is not None and context.user_id is not None:
        user = await hass.auth.async_get_user(context.user_id)
        if user is None or not user.is_admin:
            raise HomeAssistantError("Alleen beheerders mogen deze actie uitvoeren.")


def register(hass, queue, key, handler):
    queue.handlers[key] = handler

    async def service(call):
        await admin(hass, call.context)
        result = await asyncio.shield(queue.submit(key, call))
        if result["status"] != "Geslaagd":
            raise HomeAssistantError(result.get("detail", result["status"]))

    async_register_admin_service(hass, DOMAIN, key, service)


async def setup_management(hass, entry):
    queue = await get_queue(hass)

    async def reevaluate(call):
        entity = "sensor.omni_laadplanning_status"
        before = hass.states.get(entity)
        old = before.attributes.get("evaluation_time") if before else None
        context = getattr(call, "context", None)
        await hass.services.async_call(
            "script",
            "turn_on",
            {"entity_id": "script.omni_laadplanning_herberekenen"},
            blocking=True,
            context=context,
        )
        # A script.turn_on return is not proof of completion.
        for _ in range(135):
            if queue.closed:
                raise HomeAssistantError("Beheer is afgesloten.")
            state = hass.states.get(entity)
            if (
                state
                and state.state == "Laatst berekend"
                and state.attributes.get("evaluation_time")
                and state.attributes.get("evaluation_time") != old
            ):
                return "Evaluatie bevestigd: " + str(
                    state.attributes["evaluation_time"]
                )
            await asyncio.sleep(1)
        raise HomeAssistantError(
            "Geen nieuwe bevestigde evaluatietijd binnen 135 seconden."
        )

    register(hass, queue, "reevaluate", reevaluate)
    from .setup_checks import checks
    from .bootstrap import install_packages
    from .dashboard_bootstrap import ensure_dashboard
    from pathlib import Path

    async def packages(call):
        if hass.states.get("sensor.omnibattery_kosten_logboek") is not None:
            return {
                "message": "Actieve bestaande packages behouden",
                "restart_required": False,
            }
        return await hass.async_add_executor_job(
            install_packages, Path(hass.config.path())
        )

    async def validate(call):
        rows = checks(hass)
        missing = [
            x["label"] + ": " + x["detail"]
            for x in rows
            if x["required"] and not x["ok"]
        ]
        if missing:
            raise HomeAssistantError("; ".join(missing))
        return "Alle vereiste bronnen en registratiecontroles geslaagd."

    async def self_check(call):
        rows = checks(hass)
        missing = [x["label"] + ": " + x["detail"] for x in rows if not x["ok"]]
        return {"message": "Controle voltooid", "aandachtspunten": missing}

    for key, handler in (
        ("install_packages", packages),
        ("validate_setup", validate),
        ("self_check", self_check),
    ):
        register(hass, queue, key, handler)

    def plan_service(name, keys):
        async def handler(call):
            await admin(hass, call.context)
            try:
                queue.start_plan(name, keys, call)
            except RuntimeError as exc:
                raise HomeAssistantError(str(exc)) from exc

        return handler

    for key, name, keys in (
        ("start_setup", "Installatie", INSTALL),
        ("start_maintenance", "Onderhoud", MAINTENANCE),
    ):
        async_register_admin_service(hass, DOMAIN, key, plan_service(name, keys))
        entry.async_on_unload(lambda k=key: hass.services.async_remove(DOMAIN, k))

    async def initial(_event=None):
        try:
            result = await ensure_dashboard(hass)
            queue.results["_dashboard_bootstrap"] = {
                "status": "Geslaagd",
                "detail": str(result),
            }
        except Exception as exc:
            queue.results["_dashboard_bootstrap"] = {
                "status": "Mislukt",
                "detail": str(exc),
            }
        await queue.persist()
        # Configuration is installed explicitly by the combined options flow.

    if hass.is_running:
        hass.async_create_task(initial())
    else:
        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, initial)
        )

    async def schedule(_now):
        if queue.busy or queue.closed or not hass.is_running:
            return
        opt = hass.config_entries.async_get_entry(entry.entry_id).options
        if opt.get("auto_dashboard", False) and queue.handlers.get("apply_dashboard"):
            row = queue.results.get("apply_dashboard", {})
            marker = queue.results.get("_auto_dashboard", {})
            if marker.get("version") != VERSION:
                queue.results["_auto_dashboard"] = {
                    "version": VERSION,
                    "status": "Aangevraagd",
                }
                await queue.persist()
                queue.submit("apply_dashboard", SimpleNamespace(context=Context()))
                return
        if opt.get("auto_import", False) and "import_history" in queue.handlers:
            row = queue.results.get("import_history", {})
            last = row.get("requested") or row.get("started") or row.get("ended")
            try:
                due = (
                    datetime.now(timezone.utc) - datetime.fromisoformat(last)
                ).total_seconds() > 7 * 86400
            except (TypeError, ValueError):
                due = True
            if due:
                queue.submit("import_history", SimpleNamespace(context=Context()))

    entry.async_on_unload(
        async_track_time_interval(hass, schedule, timedelta(minutes=15))
    )
    return queue


def auto_backup_enabled(hass):
    entries = hass.config_entries.async_entries(DOMAIN)
    return next(
        (
            e.options.get("auto_backup", True)
            for e in entries
            if e.options.get("tools_enabled")
        ),
        True,
    )
