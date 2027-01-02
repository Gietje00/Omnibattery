"""Create a dedicated managed YAML Lovelace dashboard when none exists.
Existing storage dashboards always win. No direct writes to .storage.
"""

import json
from pathlib import Path

from .dashboard_graphical import fallback_dashboard, graphical, install_hint
from .dashboard_v3 import add_learning_guard, default_dashboard, upgrade_contract_card
from .maintenance import atomic

PATH = "dashboard-omnibattery"


def managed_path(root):
    return Path(root) / "omnibattery" / "dashboards" / "managed.json"


async def charts_available(hass):
    """Check the dashboard resource registry without fetching or installing code."""
    from homeassistant.components.lovelace.const import LOVELACE_DATA

    resources = getattr(hass.data.get(LOVELACE_DATA), "resources", None)
    if resources is None:
        return False
    await resources.async_get_info()
    return any(
        "apexcharts-card" in str(item.get("url", "")).lower()
        for item in resources.async_items() or []
    )


def create_file(root, controls=(), ids=None, charts=True):
    """Keep local cards. Prefer the verified group switch when it is registered."""
    path = managed_path(root)
    from .dashboard_preview import MASTER, add_preview, bind_entities

    def show_group(cfg):
        master = (ids or {}).get(MASTER)
        if not master or not controls:
            return
        # Only the standard card created by this integration gets a fallback rule.
        for view in cfg["views"]:
            if view.get("path") != "omni-accus":
                continue
            for section in view.get("sections", []):
                for card in section.get("cards", []):
                    if (
                        card.get("type") == "entities"
                        and card.get("title") == "OmniBattery-regeling per accu"
                        and card.get("entities") == list(controls)
                        and "visibility" not in card
                    ):
                        card["visibility"] = [
                            {
                                "condition": "state",
                                "entity": master,
                                "state": "unavailable",
                            }
                        ]

    if path.exists() and not path.is_symlink():
        from copy import deepcopy

        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if (
                not isinstance(old, dict)
                or old.get("title") != "OmniBattery Energiecentrum"
            ):
                return path
            updated = add_preview(deepcopy(old))
            if not charts:
                from .dashboard_virtual import add_virtual

                add_virtual(updated, ids=ids)
                upgrade_contract_card(updated)
                add_learning_guard(updated)
            if updated != old:
                bind_entities(updated, ids or {})
            if charts:
                # A deliberate restore to the basic layout survives a restart.
                from .dashboard_manage import fingerprint

                restored = sorted((path.parent / "updates").glob("update-*.restored"))
                if not restored or fingerprint(old) != fingerprint(
                    json.loads(restored[-1].read_text(encoding="utf-8"))["before"]
                ):
                    updated = graphical(updated, ids)
            elif "custom:apexcharts-card" not in str(updated):
                for view in updated.get("views", []):
                    if view.get("path") == "overzicht" and view.get("sections"):
                        cards = view["sections"][0].setdefault("cards", [])
                        if install_hint() not in cards:
                            cards.append(install_hint())
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            return path
        if old != updated:
            from .dashboard_manage import save_journal

            show_group(updated)
            save_journal(path.parent / "updates", old, updated)
            atomic(path, json.dumps(updated, ensure_ascii=False, indent=2).encode())
    elif not path.exists():
        cfg = bind_entities(
            default_dashboard() if charts else fallback_dashboard(), ids or {}
        )
        if controls:
            for view in cfg["views"]:
                if view.get("path") == "omni-accus":
                    view["sections"][1]["cards"].append(
                        {
                            "type": "entities",
                            "title": "OmniBattery-regeling per accu",
                            "show_header_toggle": False,
                            "entities": list(controls),
                        }
                    )
        show_group(cfg)
        atomic(path, json.dumps(cfg, ensure_ascii=False, indent=2).encode())
    return path


async def ensure_dashboard(hass):
    from homeassistant.components import frontend
    from homeassistant.components.lovelace.const import LOVELACE_DATA
    from homeassistant.components.lovelace.dashboard import LovelaceYAML

    data = hass.data.get(LOVELACE_DATA)
    if data is None:
        raise RuntimeError("Lovelace nog niet beschikbaar.")
    if PATH in data.dashboards:
        return {"message": "Bestaand dashboard behouden"}
    if frontend.async_panel_exists(hass, PATH):
        raise RuntimeError("Dashboardpad is al in gebruik; niets overschreven.")
    root = Path(hass.config.path())
    from homeassistant.helpers import entity_registry as er

    # Resolve the current IDs, including entities renamed by their owner.
    registry = er.async_get(hass)
    controls = []
    for entry in hass.config_entries.async_entries("omnibattery"):
        for unit in (
            hass.data.get("omnibattery", {})
            .get(entry.entry_id, {})
            .get("coordinators", ())
        ):
            if not unit.capabilities.has_rs485_control:
                continue
            entity_id = registry.async_get_entity_id(
                "switch", "omnibattery", f"{unit.device_key}_rs485_control_mode"
            )
            if entity_id and not registry.async_get(entity_id).disabled_by:
                controls.append({"entity": entity_id, "name": unit.name})
    from ..fleet_control import UID
    from .dashboard_preview import MASTER, PREVIEW, SESSIONS

    ids = {}
    for original, uid in (
        (MASTER, UID),
        (PREVIEW, "omni_tools_proefplanning"),
        (SESSIONS, "omni_tools_proeflading"),
        ("sensor.omni_tools_virtuele_planning", "omni_tools_virtuele_planning"),
    ):
        eid = registry.async_get_entity_id(original.split(".")[0], "omnibattery", uid)
        if eid and not registry.async_get(eid).disabled_by:
            ids[original] = eid
    charts = await charts_available(hass)
    path = await hass.async_add_executor_job(create_file, root, controls, ids, charts)
    conf = {
        "title": "OmniBattery Energiecentrum",
        "icon": "mdi:home-battery",
        "show_in_sidebar": True,
        "require_admin": True,
        "mode": "yaml",
        "filename": str(path.relative_to(root)),
    }
    dashboard = LovelaceYAML(hass, PATH, conf)
    await dashboard.async_load(False)
    frontend.async_register_built_in_panel(
        hass,
        "lovelace",
        frontend_url_path=PATH,
        require_admin=True,
        show_in_sidebar=True,
        sidebar_title=conf["title"],
        sidebar_icon=conf["icon"],
        config={"mode": "yaml"},
    )
    data.dashboards[PATH] = dashboard
    return {
        "message": "Nieuw beheerd dashboard aangemaakt",
        "path": "/" + PATH + "/beheer",
        "mode": "yaml",
    }
