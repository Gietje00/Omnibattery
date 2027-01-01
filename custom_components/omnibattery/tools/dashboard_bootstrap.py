"""Create a dedicated managed YAML Lovelace dashboard when none exists.
Existing storage dashboards always win. No direct writes to .storage.
"""

from pathlib import Path
import json
from .maintenance import atomic
from .dashboard_v3 import default_dashboard

PATH = "dashboard-omnibattery"


def managed_path(root):
    return Path(root) / "omnibattery" / "dashboards" / "managed.json"


def create_file(root, controls=()):
    """Expose the actual per-device switches only on a fresh managed dashboard."""
    path = managed_path(root)
    if not path.exists():
        cfg = default_dashboard()
        if controls:
            for view in cfg["views"]:
                if view.get("path") == "omni-accus":
                    view["sections"][1]["cards"].append({
                        "type": "entities", "title": "OmniBattery-regeling per accu",
                        "show_header_toggle": False, "entities": list(controls),
                    })
        atomic(path, json.dumps(cfg, ensure_ascii=False, indent=2).encode())
    return path


async def ensure_dashboard(hass):
    from homeassistant.components.lovelace.const import LOVELACE_DATA
    from homeassistant.components.lovelace.dashboard import LovelaceYAML
    from homeassistant.components import frontend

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
        for unit in hass.data.get("omnibattery", {}).get(entry.entry_id, {}).get("coordinators", ()):
            if not unit.capabilities.has_rs485_control:
                continue
            entity_id = registry.async_get_entity_id(
                "switch", "omnibattery", f"{unit.device_key}_rs485_control_mode"
            )
            if entity_id and not registry.async_get(entity_id).disabled_by:
                controls.append({"entity": entity_id, "name": unit.name})
    path = await hass.async_add_executor_job(create_file, root, controls)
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
