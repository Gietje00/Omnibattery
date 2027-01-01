"""Pure mapping and dispatch for management buttons; no archive ownership."""

from dataclasses import dataclass

from . import DOMAIN


@dataclass(frozen=True)
class Action:
    key: str
    name: str
    icon: str
    domain: str = DOMAIN
    service: str = ""
    entity_id: str | None = None

    @property
    def target_service(self):
        return self.service or self.key


ACTIONS = (
    Action("apply_dashboard", "Dashboard bijwerken", "mdi:update"),
    Action("restore_dashboard", "Dashboard herstellen", "mdi:history"),
    Action(
        "prepare_dashboard", "Dashboardvoorstel genereren", "mdi:file-document-edit"
    ),
    Action(
        "reevaluate",
        "Laadplanning herberekenen",
        "mdi:calendar-clock",
        "script",
        "turn_on",
        "script.omni_laadplanning_herberekenen",
    ),
    Action("import_history", "Historie importeren", "mdi:database-import"),
    Action("recalculate", "Kosten herberekenen", "mdi:calculator"),
    Action("backup", "Back-up maken", "mdi:database-lock"),
    Action("export_csv", "CSV exporteren", "mdi:file-delimited"),
    Action("check_files", "Bestanden controleren", "mdi:folder-check"),
    Action("archive_old_files", "Oude bestanden archiveren", "mdi:archive-arrow-down"),
    Action("refresh_solar", "Zonneprognose verversen", "mdi:weather-sunny"),
    Action("install_packages", "Packages installeren", "mdi:package-down"),
    Action("start_setup", "Installatieassistent starten", "mdi:play-circle"),
    Action("start_maintenance", "Onderhoudsassistent starten", "mdi:wrench"),
    Action("self_check", "Zelfdiagnose", "mdi:check-decagram"),
    Action("simulate_outage", "Stroomstoring veilig simuleren", "mdi:flask-outline"),
)


async def dispatch(hass, action, context, lock):
    """Reject duplicate concurrent button requests and preserve caller permissions."""
    if context is not None and context.user_id is not None:
        user = await hass.auth.async_get_user(context.user_id)
        if user is None or not user.is_admin:
            raise PermissionError("Alleen beheerders mogen deze actie uitvoeren.")
    if lock.locked():
        raise RuntimeError("Er wordt al een beheeractie uitgevoerd.")
    async with lock:
        if not hass.services.has_service(action.domain, action.target_service):
            raise RuntimeError(
                "Actie niet beschikbaar: controleer het bestaande YAML-archief."
            )
        if action.entity_id and (
            hass.states.get(action.entity_id) is None
            or hass.states.get(action.entity_id).state in ("unknown", "unavailable")
        ):
            raise RuntimeError("Laadplanningsscript niet beschikbaar.")
        data = {"entity_id": action.entity_id} if action.entity_id else {}
        await hass.services.async_call(
            action.domain, action.target_service, data, blocking=True, context=context
        )
