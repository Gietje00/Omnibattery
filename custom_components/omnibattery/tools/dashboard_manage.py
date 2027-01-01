"""Explicit dashboard update via HA Lovelace API, never edit .storage."""

import copy
import hashlib
import json
import time
from pathlib import Path

from .dashboard import find_phone_path, patch
from .dashboard_bootstrap import PATH, charts_available, ensure_dashboard, managed_path
from .dashboard_v3 import refine_v3
from .live_power import CHARGE, DISCHARGE, STATUS
from .maintenance import archive_old_files, atomic, migrate


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def validate_config(value):
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("views"), list)
        or not any(
            v.get("path") == "vandaag" for v in value["views"] if isinstance(v, dict)
        )
    ):
        raise RuntimeError("Geen geldig OmniBattery-dashboard")
    return value


def save_journal(folder, before, after):
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"update-{time.time_ns()}.json"
    atomic(
        file,
        json.dumps(
            {"before": before, "after_hash": fingerprint(after)},
            ensure_ascii=False,
            indent=2,
        ).encode(),
    )
    return file


def read_restore(folder, current):
    entries = sorted(folder.glob("update-*.json"))
    if not entries:
        raise RuntimeError("Geen dashboard-back-up")
    file = entries[-1]
    journal = json.loads(file.read_text())
    if fingerprint(current) != journal["after_hash"]:
        raise RuntimeError(
            "Dashboard is gewijzigd sinds laatste update; herstel geweigerd"
        )
    return file, validate_config(journal["before"])


async def dashboard_info(hass):
    from homeassistant.components.lovelace.const import LOVELACE_DATA
    from homeassistant.components.lovelace.dashboard import (
        LovelaceStorage,
        LovelaceYAML,
    )

    data = hass.data.get(LOVELACE_DATA)
    dashboard = getattr(data, "dashboards", {}).get(PATH)
    if dashboard is None:
        await ensure_dashboard(hass)
        dashboard = getattr(data, "dashboards", {}).get(PATH)
    if isinstance(dashboard, LovelaceStorage):
        return dashboard, False
    if isinstance(dashboard, LovelaceYAML) and Path(dashboard.path) == managed_path(
        hass.config.path()
    ):
        return dashboard, True
    raise RuntimeError(
        "Geen beheerd OmniBattery-dashboard; persoonlijk YAML-dashboard blijft ongemoeid."
    )


def proposed(current, phone_path, managed, charts=False):
    if managed:
        updated = refine_v3(copy.deepcopy(current))
        if charts:
            from .dashboard_graphical import graphical

            return graphical(updated), ["Grafisch Energiecentrum bijgewerkt"]
        return updated, ["Beheerd native dashboard bijgewerkt"]
    return patch(current, phone_path)


def write_proposal(root, current, new, notes):
    folder = root / "omnibattery" / "dashboards"
    stamp = str(time.time_ns())
    path = folder / f"dashboard-voorstel-{stamp}.json"
    atomic(
        folder / f"dashboard-origineel-{stamp}.json",
        json.dumps(current, ensure_ascii=False, indent=2).encode(),
    )
    atomic(path, json.dumps(new, ensure_ascii=False, indent=2).encode())
    atomic(
        folder / f"dashboard-controle-{stamp}.txt", ("\n".join(notes) + "\n").encode()
    )
    return str(path)


async def prepare_dashboard_live(hass):
    root = Path(hass.config.path())
    dashboard, managed = await dashboard_info(hass)
    current = validate_config(copy.deepcopy(await dashboard.async_load(False)))
    phone = await hass.async_add_executor_job(find_phone_path, root)
    new, notes = await hass.async_add_executor_job(
        proposed, current, phone, managed, managed and await charts_available(hass)
    )
    validate_config(new)
    return await hass.async_add_executor_job(write_proposal, root, current, new, notes)


async def manage(hass, operation):
    root = Path(hass.config.path())
    if operation == "archive_old_files":
        plan = await hass.async_add_executor_job(archive_old_files, root)
        return {"plan": plan}
    if operation == "check_files":
        plan = await hass.async_add_executor_job(migrate, root)
        return {"plan": plan}
    dashboard, managed = await dashboard_info(hass)
    current = validate_config(copy.deepcopy(await dashboard.async_load(False)))
    folder = root / "omnibattery" / "dashboards" / "updates"
    if operation == "hide_preview":
        from .dashboard_compact import without_trial

        if not managed:
            raise RuntimeError("De compacte indeling vereist het beheerde dashboard.")
        new = validate_config(without_trial(copy.deepcopy(current)))
        if new == current:
            return {"message": "De proefplanning is al verwijderd."}
        notes = ["Proefplanning en voorbeeldlading verwijderd"]
        journal = await hass.async_add_executor_job(save_journal, folder, current, new)
    elif operation == "apply_dashboard":
        phone_path = await hass.async_add_executor_job(find_phone_path, root)
        new, notes = await hass.async_add_executor_job(
            proposed,
            current,
            phone_path,
            managed,
            managed and await charts_available(hass),
        )
        validate_config(new)
        required = [
            "sensor.omni_tools_" + x
            for x in ("actie", "stappenplan", "geschiedenis", "installatie")
        ]
        required.append("binary_sensor.omni_tools_stroomstoring")
        rendered = json.dumps(new)
        required.extend(key for key in (STATUS, CHARGE, DISCHARGE) if key in rendered)
        missing = [x for x in required if hass.states.get(x) is None]
        if missing:
            raise RuntimeError(
                "Dashboard niet gewijzigd; ontbrekende entiteiten: "
                + ", ".join(missing)
                + ". Controleer integratie en herstart."
            )
        if new == current:
            return {"message": "Dashboard al actueel"}
        journal = await hass.async_add_executor_job(save_journal, folder, current, new)
    elif operation == "restore_dashboard":
        journal, new = await hass.async_add_executor_job(read_restore, folder, current)
        notes = ["Vorige dashboardconfiguratie hersteld"]
    else:
        raise RuntimeError("Onbekende actie")
    if fingerprint(await dashboard.async_load(False)) != fingerprint(current):
        raise RuntimeError("Dashboard tussentijds gewijzigd; niets opgeslagen")
    if managed:

        def save_managed():
            path = managed_path(root)
            if fingerprint(json.loads(path.read_text())) != fingerprint(current):
                raise RuntimeError("Beheerd dashboard tussentijds gewijzigd.")
            atomic(path, json.dumps(new, ensure_ascii=False, indent=2).encode())

        await hass.async_add_executor_job(save_managed)
        await dashboard.async_load(True)
        dashboard._config_updated()
    else:
        await dashboard.async_save(new)
    if fingerprint(await dashboard.async_load(True)) != fingerprint(new):
        raise RuntimeError("Dashboardcontrole na opslaan mislukt; back-up behouden.")
    if operation == "restore_dashboard":
        await hass.async_add_executor_job(
            journal.rename, journal.with_suffix(".restored")
        )
    return {"journal": str(journal), "changes": notes}
