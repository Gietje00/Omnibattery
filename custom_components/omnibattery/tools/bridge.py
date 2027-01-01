"""Shared HA lifecycle for the energy centre. The controller always owns its entry."""

import asyncio
import logging
from pathlib import Path

from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import entity_sources
from homeassistant.helpers.service import async_register_admin_service

from . import ARCHIVE_KEY, DOMAIN, LEGACY_DOMAIN, OWNER_KEY
from .coordinator import KEY, setup_management
from .management import ACTIONS
from .upgrade import prepare_packages, restore_packages

_LOGGER = logging.getLogger(__name__)
SERVICES = {action.key for action in ACTIONS} | {"validate_setup"}


def previous_entry(hass):
    old = hass.config_entries.async_entries(LEGACY_DOMAIN)
    if len(old) > 1:
        raise ValueError("Er zijn meerdere oude Tools-installaties.")
    return old[0] if old else None


async def prepare(hass, entry):
    """Called only after explicit admin confirmation in the options flow."""
    lock = hass.data.setdefault(OWNER_KEY + "_lock", asyncio.Lock())
    async with lock:
        if any(
            e.entry_id != entry.entry_id and e.options.get("tools_enabled")
            for e in hass.config_entries.async_entries(DOMAIN)
        ):
            raise ValueError(
                "Het energiecentrum is al gekoppeld aan een andere installatie."
            )
        old = previous_entry(hass)
        legacy_queue = hass.data.get(LEGACY_DOMAIN + "_coordinator")
        if legacy_queue and legacy_queue.busy:
            raise ValueError("Wacht tot de oude onderhoudstaak klaar is.")
        root = Path(hass.config.path())
        report = await hass.async_add_executor_job(prepare_packages, root)
        if old is not None and old.disabled_by is None:
            try:
                disabled = await hass.config_entries.async_set_disabled_by(
                    old.entry_id, ConfigEntryDisabler.USER
                )
                if not disabled:
                    # Older Tools can return a sensor from an unload callback.
                    # HA has then persisted the disabler but reports a failed
                    # unload. Never start another writer in this HA process.
                    if old.disabled_by != ConfigEntryDisabler.USER:
                        raise ValueError(
                            "De losse Tools konden niet worden uitgeschakeld."
                        )
                    _LOGGER.warning(
                        "Losse Tools uitgeschakeld. Herstart vereist om het oude archief af te sluiten"
                    )
                    hass.data[OWNER_KEY + "_restart"] = True
            except BaseException:
                journal = Path(report["journal"])
                if await hass.async_add_executor_job((journal / "changes.json").exists):
                    await hass.async_add_executor_job(restore_packages, root, journal)
                if old.disabled_by is not None:
                    await hass.config_entries.async_set_disabled_by(old.entry_id, None)
                raise
        return {
            **(dict(old.options) if old else {}),
            **entry.options,
            "tools_enabled": True,
            "tools_migrated": bool(old or LEGACY_DOMAIN in hass.data),
            "tools_backup": Path(report["journal"]).name,
        }


def migrate_entities(hass, entry):
    """Move unloaded entities before HA adds the new platform. Preserve IDs and custom names."""
    registry = er.async_get(hass)
    candidates = [e for e in registry.entities.values() if e.platform == LEGACY_DOMAIN]
    active = entity_sources(hass)
    for record in candidates:
        if record.entity_id in active or registry.async_get_entity_id(
            record.domain, DOMAIN, record.unique_id
        ):
            raise ValueError(f"Dubbele of actieve entiteit {record.entity_id}.")
        previous = hass.states.get(record.entity_id)
        if previous is not None and not previous.attributes.get("restored"):
            raise ValueError(f"Entiteit nog actief: {record.entity_id}.")
    for record in candidates:
        if hass.states.get(record.entity_id) is not None:
            hass.states.async_remove(record.entity_id)
        registry.async_update_entity_platform(
            record.entity_id,
            DOMAIN,
            new_config_entry_id=entry.entry_id,
            new_device_id=None,
        )


async def start(hass, entry):
    if getattr(entry, "options", {}).get("tools_enabled") is not True:
        return
    try:
        if hass.data.get(OWNER_KEY):
            raise ValueError("Er draait al een energiecentrum.")
        old = previous_entry(hass)
        if (
            (old and old.disabled_by is None)
            or LEGACY_DOMAIN in hass.data
            or hass.data.get(OWNER_KEY + "_restart")
        ):
            raise ValueError(
                "Het oude archief is nog actief. Controleer de packages en herstart Home Assistant."
            )
        migrate_entities(hass, entry)
        hass.data[OWNER_KEY] = entry.entry_id
        await setup_management(hass, entry)
        if entry.options.get("tools_migrated"):
            # Preserve automations and dashboards built with the original service IDs.
            for name in SERVICES:
                if hass.services.has_service(LEGACY_DOMAIN, name):
                    continue

                async def forward(call, key=name):
                    await hass.services.async_call(
                        DOMAIN,
                        key,
                        dict(call.data),
                        blocking=True,
                        context=call.context,
                    )

                async_register_admin_service(hass, LEGACY_DOMAIN, name, forward)
                entry.async_on_unload(
                    lambda key=name: hass.services.async_remove(LEGACY_DOMAIN, key)
                )
        hass.data.pop(OWNER_KEY + "_error", None)
    except Exception:
        hass.data[OWNER_KEY + "_error"] = True
        _LOGGER.exception(
            "Energiecentrum kon niet starten. De accuregeling blijft actief"
        )
        await stop(hass, entry)


async def add_platform(hass, entry, add, platform):
    if hass.data.get(OWNER_KEY) != entry.entry_id:
        return
    try:
        if platform == "sensor":
            from . import sensor

            await sensor.async_setup_entry(hass, entry, add)
            await sensor.async_setup_platform(hass, {}, add)
        elif platform == "binary_sensor":
            from . import binary_sensor

            await binary_sensor.async_setup_entry(hass, entry, add)
        elif platform == "button":
            from . import button

            await button.async_setup_entry(hass, entry, add)
    except Exception:
        hass.data[OWNER_KEY + "_error"] = True
        _LOGGER.exception("Energiecentrum kon het platform %s niet laden", platform)


async def stop(hass, entry):
    if hass.data.get(OWNER_KEY) != entry.entry_id:
        return
    try:
        queue = hass.data.pop(KEY, None)
        if queue:
            if not queue.closed:
                queue.remove_shutdown()
                await queue.stop()
            if queue.task and not queue.task.done():
                # Do not let a long non-I/O confirmation delay a battery shutdown.
                # The archive itself serialises SQL jobs under its own lock.
                try:
                    async with asyncio.timeout(3):
                        await asyncio.shield(queue.task)
                except TimeoutError:
                    _LOGGER.warning("Onderhoud is nog bezig tijdens afsluiten")
        close = hass.data.pop(ARCHIVE_KEY + "_unload", None)
        if close:
            await close()
    except Exception:
        _LOGGER.exception("Energiecentrum kon niet volledig afsluiten")
    finally:
        for name in SERVICES - {"simulate_outage", "start_setup", "start_maintenance"}:
            if hass.services.has_service(DOMAIN, name):
                hass.services.async_remove(DOMAIN, name)
        hass.data.pop(OWNER_KEY, None)
