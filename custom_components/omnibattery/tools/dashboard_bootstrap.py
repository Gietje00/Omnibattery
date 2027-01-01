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


def create_file(root):
    path = managed_path(root)
    if not path.exists():
        atomic(
            path, json.dumps(default_dashboard(), ensure_ascii=False, indent=2).encode()
        )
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
    path = await hass.async_add_executor_job(create_file, root)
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
