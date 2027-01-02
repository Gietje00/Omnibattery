"""Home Assistant adapter: all database IO runs in the executor."""

import asyncio
import logging
import time
from dataclasses import fields
from datetime import datetime, timedelta, timezone
from pathlib import Path

from homeassistant.components.sensor import (
    SensorEntity,
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
)
from homeassistant.helpers.event import (
    async_track_time_interval,
    async_track_state_change_event,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError

from .engine import Archive, Settings, LEDGER, PRICE_IDS, number
from .maintenance import prepare_base
from homeassistant.util import dt as dt_util
from homeassistant.helpers.service import async_register_admin_service
from .coordinator import get_queue, register, auto_backup_enabled
from .status_entities import StatusSensor, STATUS_KEYS
from .live_sensors import LiveSensor, SENSORS
from .fleet_sensors import FleetSensor, MeterSensor
from .compatibility import installed_version, timeline_contract, TESTED_VERSION

_LOGGER = logging.getLogger(__name__)
from . import ARCHIVE_KEY

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA


async def async_setup_entry(hass, entry, async_add_entities):
    """Load live readings even before the optional YAML archive has started."""
    from .preview_sensor import PreviewSensor
    from .virtual_sensor import VirtualSensor
    async_add_entities(
        [
            PreviewSensor(entry),
            VirtualSensor(entry),
            MeterSensor("grid", entry),
            MeterSensor("pv", entry),
            *(LiveSensor(key) for key in SENSORS),
            FleetSensor(entry),
            FleetSensor(entry, cell=True),
        ]
    )


class ArchiveSensor(SensorEntity):
    _attr_should_poll = False
    _unrecorded_attributes = frozenset(
        {
            "points",
            "periods",
            "recent_gaps",
            "projection_fields",
            "forecast_rows",
            "independent_power_today",
            "timeline_totals",
        }
    )

    def __init__(self, key, name, unit=None):
        self.key = key
        self.entity_id = "sensor.omni_archief_" + key
        self._attr_unique_id = "omni_archive_v1_" + key
        self._attr_name = "Omni archief " + name
        self._attr_native_unit_of_measurement = unit
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}

    @callback
    def publish(self, value, attrs=None):
        self._attr_native_value = value
        self._attr_extra_state_attributes = attrs or {}
        if self.hass is not None:
            self.async_write_ha_state()


def build_archive_sensors():
    """Construct the original YAML archive sensors (same IDs and unique IDs)."""
    sensors = {}

    def add(key, name, unit=None):
        sensors[key] = ArchiveSensor(key, name, unit)

    add("status", "status")
    add("virtuele_soc", "virtuele SOC", "%")
    add("compatibiliteit", "compatibiliteit")
    for key in ("meetcontrole", "tariefcontrole", "zonnefallback", "dashboardbeheer"):
        add(key, key)
    periods = ("vandaag", "week", "maand", "jaar", "totaal")
    keys = (
        "dynamisch_met",
        "dynamisch_zonder",
        "vast_met",
        "vast_zonder",
        "besparing_accu",
        "besparing_contract",
        "besparing_totaal",
        "besparing_contract_zonder",
        "gecorrigeerd",
        "virtueel_gecorrigeerd",
    )
    for period in periods:
        for key in keys:
            add(key + "_" + period, key.replace("_", " ") + " " + period, "EUR")
    add("grafiek_periode", "grafiek periode", "h")
    for group in ("vandaag", "dag", "week", "maand", "jaar", "cumulatief"):
        for i, key in enumerate(keys[:4]):
            add("grafiek_" + group + "_" + key, "grafiek " + group + " " + key, "EUR")
    for group in ("dag", "maand"):
        for key in ("besparing_accu", "besparing_contract_zonder", "besparing_totaal"):
            add("grafiek_" + group + "_" + key, "grafiek " + group + " " + key, "EUR")
    return sensors


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    if ARCHIVE_KEY in hass.data:
        return
    queue = await get_queue(hass)
    base = await hass.async_add_executor_job(prepare_base, Path(hass.config.path()))
    recorder = Path(hass.config.path("home-assistant_v2.db"))
    zone = hass.config.time_zone or "Europe/Amsterdam"
    archive = await hass.async_add_executor_job(Archive, base / "energy.sqlite3", zone)
    sensors = build_archive_sensors()
    upstream_version = await hass.async_add_executor_job(
        installed_version,
        Path(hass.config.path("custom_components", "omnibattery", "manifest.json")),
    )
    periods = ("vandaag", "week", "maand", "jaar", "totaal")
    keys = (
        "dynamisch_met",
        "dynamisch_zonder",
        "vast_met",
        "vast_zonder",
        "besparing_accu",
        "besparing_contract",
        "besparing_totaal",
        "besparing_contract_zonder",
        "gecorrigeerd",
        "virtueel_gecorrigeerd",
    )
    async_add_entities(
        list(sensors.values()) + [StatusSensor(queue, key) for key in STATUS_KEYS]
    )
    lock = asyncio.Lock()
    pending = []
    migration_error = None
    backup_day = None
    last_report = 0
    stopping = False
    hass.data[ARCHIVE_KEY] = archive

    def read_settings():
        if not hass.states.is_state("input_boolean.omni_archief_ingesteld", "on"):
            return Settings()
        values = {}
        for f in fields(Settings):
            state = hass.states.get("input_number.omni_archief_" + f.name)
            n = number(state.state) if state else None
            if n is None:
                raise ValueError("Instelling ontbreekt: " + f.name)
            values[f.name] = n
        return Settings(**values).validate()

    def snapshot(state=None):
        state = state or hass.states.get(LEDGER)
        if state is None:
            return None
        ledger = state.attributes.get("ledger")
        if not isinstance(ledger, dict):
            return None
        row = dict(ledger)
        ts = number(row.get("ts"))
        if ts is not None:
            for entity, key in zip(PRICE_IDS, ("_archive_buy", "_archive_sell")):
                price = hass.states.get(entity)
                if (
                    price is not None
                    and price.last_updated.timestamp() <= ts
                    and price.attributes.get("unit_of_measurement")
                    in ("€/kWh", "EUR/kWh")
                ):
                    row[key] = number(price.state)
        return row

    @callback
    def on_ledger(event):
        if stopping:
            return
        state = event.data.get("new_state")
        if state is not None:
            row = snapshot(state)
            if row:
                pending.append(row)
                if len(pending) > 240:
                    del pending[:-240]

    unsub = async_track_state_change_event(hass, [LEDGER], on_ledger)

    def read_tariffs():
        rows = []
        now = time.time()
        for entity, side in zip(PRICE_IDS, ("buy", "sell")):
            state = hass.states.get(entity)
            if state is None or state.attributes.get("unit_of_measurement") not in (
                "€/kWh",
                "EUR/kWh",
            ):
                continue
            for key in ("raw_today", "raw_tomorrow"):
                for r in state.attributes.get(key) or []:
                    if not isinstance(r, dict):
                        continue
                    start = dt_util.parse_datetime(str(r.get("start", "")))
                    end = dt_util.parse_datetime(str(r.get("end", "")))
                    val = number(r.get("value"))
                    if (
                        start
                        and end
                        and start.tzinfo
                        and end.tzinfo
                        and val is not None
                    ):
                        # Never retrospectively replace a price observed after its interval.
                        if end.timestamp() > now:
                            rows.append(
                                (start.timestamp(), end.timestamp(), side, val, now)
                            )
        return rows

    def work(rows, settings, operation, now, report, auto_backup, tariffs):
        nonlocal migration_error, backup_day
        if operation in ("import", "startup"):
            try:
                archive.migrate(recorder, incremental=operation == "startup")
                migration_error = None
            except Exception as exc:
                migration_error = str(exc)
                _LOGGER.warning("Omni archive migration: %s", exc)
        archive.ingest_many(rows, tariffs=tariffs)
        if operation in ("import", "startup", "backup") and rows:
            archive.ingest(rows[-1], snapshot=True)
        # first upgrade creates a consistent backup before the algorithm rebuild.
        if operation == "startup":
            archive.backup(base / "backups", now)
            backup_day = datetime.fromtimestamp(now, archive.zone).date().isoformat()
        archive.recalculate(settings, force=operation == "recalculate")
        day = datetime.fromtimestamp(now, archive.zone).date().isoformat()
        if operation == "backup" or (auto_backup and backup_day != day):
            if rows:
                archive.ingest(rows[-1], snapshot=True)
            archive.backup(base / "backups", now)
            backup_day = day
        if operation == "export":
            archive.export(base / "export")
        return (
            (
                archive.report(now)
                | {"measurement_checks": archive.measurement_checks(now)}
            )
            if report
            else None
        )

    async def run(operation="tick", force_report=False, auto_backup=True):
        nonlocal last_report
        async with lock:
            try:
                settings = read_settings()
            except Exception as exc:
                rows = list(pending)
                pending.clear()
                current = snapshot()
                if current:
                    rows.append(current)
                try:
                    await hass.async_add_executor_job(
                        archive.ingest_many, rows, False, read_tariffs()
                    )
                except Exception:
                    pending[:0] = rows
                    del pending[:-240]
                    _LOGGER.exception("Omni archive ingest failed")
                sensors["status"].publish("instellingen ongeldig", {"error": str(exc)})
                if operation != "tick":
                    raise HomeAssistantError(str(exc)) from exc
                return
            rows = list(pending)
            pending.clear()
            current = snapshot()
            if current:
                rows.append(current)
            now = time.time()
            report = force_report or now - last_report >= 300
            try:
                data = await hass.async_add_executor_job(
                    work,
                    rows,
                    settings,
                    operation,
                    now,
                    report,
                    auto_backup and auto_backup_enabled(hass),
                    read_tariffs()
                    if report or operation in ("startup", "import")
                    else (),
                )
            except Exception as exc:
                pending[:0] = rows
                del pending[:-240]
                sensors["status"].publish("fout", {"error": str(exc)})
                _LOGGER.exception("Omni archive operation failed")
                raise HomeAssistantError(str(exc)) from exc
            if data is None:
                return
            last_report = now
            for period, p in data["periods"].items():
                vals = p["costs"] + [
                    p[x]
                    for x in (
                        "saving_battery",
                        "saving_contract",
                        "saving_total",
                        "saving_contract_without",
                        "corrected",
                        "virtual_corrected",
                    )
                ]
                for key, val in zip(keys, vals):
                    sensors[key + "_" + period].publish(val)
            sensors["grafiek_periode"].publish(data["history_hours"])
            for group, points in data["graphs"].items():
                for i, key in enumerate(keys[:4]):
                    series = [[row[0], row[i + 1]] for row in points]
                    value = next(
                        (x[1] for x in reversed(series) if x[1] is not None), None
                    )
                    sensors["grafiek_" + group + "_" + key].publish(
                        value, {"points": series}
                    )
            for group in ("dag", "maand"):
                for key, ix, jx in [
                    ("besparing_accu", 2, 1),
                    ("besparing_contract_zonder", 4, 2),
                    ("besparing_totaal", 4, 1),
                ]:
                    series = [
                        [
                            row[0],
                            round(row[ix] - row[jx], 3)
                            if row[ix] is not None and row[jx] is not None
                            else None,
                        ]
                        for row in data["graphs"][group]
                    ]
                    sensors["grafiek_" + group + "_" + key].publish(
                        next(
                            (x[1] for x in reversed(series) if x[1] is not None), None
                        ),
                        {"points": series},
                    )
            sensors["virtuele_soc"].publish(data["virtual_soc"])
            required = [
                *PRICE_IDS,
                LEDGER,
                "sensor.omnibattery_daily_operation_timeline",
                "binary_sensor.omnibattery_discharge_reserve_status",
                "button.omnibattery_reevaluate_dynamic_pricing",
            ]
            missing = [
                x
                for x in required
                if hass.states.get(x) is None
                or hass.states.get(x).state == "unavailable"
                or (
                    not x.startswith("button.")
                    and hass.states.get(x).state == "unknown"
                )
            ]
            pred = hass.states.get(
                "binary_sensor.omnibattery_predictive_charging_active"
            )
            tl = hass.states.get("sensor.omnibattery_daily_operation_timeline")

            def read_value(entity):
                state = hass.states.get(entity)
                return number(state.state) if state else None

            archive_cost = data["periods"]["vandaag"]["costs"][0]
            standard_cost = read_value("sensor.omnibattery_daily_cost")
            standard_solar = read_value("sensor.omnibattery_daily_solar_energy")
            projection = tl.attributes.get("extended_projection") if tl else None
            fields = (
                sorted(projection[0])
                if isinstance(projection, list)
                and projection
                and isinstance(projection[0], dict)
                else []
            )
            contract = timeline_contract(tl.attributes if tl else {})
            sensors["compatibiliteit"].publish(
                "controleren"
                if missing
                or (upstream_version is not None and upstream_version != TESTED_VERSION)
                or contract["timeline_contract_missing"]
                or contract["timeline_stale"]
                or not pred
                or not pred.attributes.get("evaluation_time")
                else "ok",
                {
                    "omnibattery_version": upstream_version,
                    "checked_contract_version": TESTED_VERSION,
                    "version_matches": upstream_version == TESTED_VERSION,
                    **contract,
                    "missing": missing,
                    "evaluation_time": pred.attributes.get("evaluation_time")
                    if pred
                    else None,
                    "timeline_schema": tl.attributes.get("schema_version")
                    if tl
                    else None,
                    "archive_tariffs": data["tariff_slots"],
                    "projection_fields": fields,
                    "standard_cost": standard_cost,
                    "archive_cost": archive_cost,
                    "cost_difference": round(archive_cost - standard_cost, 4)
                    if archive_cost is not None and standard_cost is not None
                    else None,
                    "standard_solar_kwh": standard_solar,
                    "archive_solar_kwh": data["solar_today_kwh"],
                    "archive_solar_coverage_h": data["solar_coverage_hours"],
                    "solar_difference_kwh": round(
                        standard_solar - data["solar_today_kwh"], 4
                    )
                    if standard_solar is not None
                    and data["solar_today_kwh"] is not None
                    else None,
                    "power_observations": data["power_observations"],
                },
            )
            from .checks import validate_day, timeline_totals

            today = datetime.fromtimestamp(now, archive.zone).date()
            quality = {}
            for entity, side in zip(PRICE_IDS, ("buy", "sell")):
                for key, day in [
                    ("raw_today", today),
                    ("raw_tomorrow", today + timedelta(days=1)),
                ]:
                    quality[side + "_" + key] = validate_day(
                        hass.states.get(entity).attributes.get(key)
                        if hass.states.get(entity)
                        else None,
                        day,
                        archive.zone,
                    )
            from .checks import tariff_status

            state, detail = tariff_status(quality)
            sensors["tariefcontrole"].publish(state, {**quality, "uitleg": detail})
            check = data["measurement_checks"]
            sensors["meetcontrole"].publish(
                "controleren"
                if check["gaps"]["count"]
                or (
                    standard_cost is not None
                    and archive_cost is not None
                    and abs(archive_cost - standard_cost) > 0.1
                )
                else "ok",
                {
                    "recent_gaps": check["gaps"]["recent"],
                    "gap_count": check["gaps"]["count"],
                    "gap_hours": check["gaps"]["hours"],
                    "independent_power_today": check["independent_power_today"],
                    "independent_coverage_h": check["independent_coverage_h"],
                    "timeline_totals": timeline_totals(tl.attributes if tl else {}),
                    "archive_cost": archive_cost,
                    "standard_cost": standard_cost,
                    "archive_solar_kwh": data["solar_today_kwh"],
                    "standard_solar_kwh": standard_solar,
                    "virtual_soc": data["virtual_soc"],
                    "virtual_uncertain": data["periods"]["totaal"]["virtual_corrected"]
                    is None,
                    "virtual_solar_surplus": check.get("virtual_solar_surplus"),
                    "virtual_explanation": "Vast met accu laadt alleen uit gemeten PV-overschot; bij ontbrekende gegevens blijft de simulatie onzeker.",
                    "cost_difference": round(archive_cost - standard_cost, 4)
                    if archive_cost is not None and standard_cost is not None
                    else None,
                    "solar_difference_kwh": round(
                        standard_solar - data["solar_today_kwh"], 4
                    )
                    if standard_solar is not None
                    and data["solar_today_kwh"] is not None
                    else None,
                    "comparison_note": "Verschillende bronnen, tarieven of meetdekking; verschil is diagnostiek, geen automatische correctie.",
                    "recorder_advice": "Behoud bronprijzen en kostenlogboek; grote afgeleide attributen worden niet opgenomen. Geen automatische wijziging van Recorder.",
                },
            )
            status = (
                "ok"
                if data["count"] and data["last"] and now - data["last"] <= 150
                else "geen actuele metingen"
            )
            if migration_error:
                status = "import niet compleet"
            elif status == "ok" and data["periods"]["totaal"]["missing_hours"]:
                status = "meetgaten aanwezig"
            elif status == "ok" and not data["migration"].get("read"):
                status = "geen oude logboekhistorie gevonden"
            sensors["status"].publish(
                status,
                {
                    "first": datetime.fromtimestamp(
                        data["first"], archive.zone
                    ).isoformat()
                    if data["first"]
                    else None,
                    "last": datetime.fromtimestamp(
                        data["last"], archive.zone
                    ).isoformat()
                    if data["last"]
                    else None,
                    "samples": data["count"],
                    "size_mb": round(data["size_bytes"] / 1048576, 2),
                    "migration": data["migration"],
                    "migration_error": migration_error,
                    "backup": data["backup"],
                    "export": data["export"],
                    "periods": data["periods"],
                    "tariff_slots": data["tariff_slots"],
                    "power_observations": data["power_observations"],
                },
            )

    async def tick(_now):
        if not stopping:
            try:
                await run()
            except HomeAssistantError:
                pass

    timer = async_track_time_interval(hass, tick, timedelta(seconds=30))

    async def start(_event=None):
        if stopping:
            return
        try:
            await run("startup", True)
        except HomeAssistantError:
            pass

    async def stop(_event):
        nonlocal stopping
        if stopping:
            return
        stopping = True
        unsub()
        timer()
        try:
            await run(force_report=False, auto_backup=False)
        except HomeAssistantError:
            pass

    remove_stop = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop)
    if hass.is_running:
        hass.async_create_task(start())
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, start)
    for service, operation in [
        ("import_history", "import"),
        ("recalculate", "recalculate"),
        ("backup", "backup"),
        ("export_csv", "export"),
    ]:

        def handler_factory(op):
            async def handler(call):
                await run(op, True)
                if op == "import" and migration_error:
                    raise HomeAssistantError(migration_error)
                return (
                    sensors["status"].extra_state_attributes.get(
                        "backup"
                        if op == "backup"
                        else "export"
                        if op == "export"
                        else "migration"
                    )
                    if op in ("backup", "export", "import")
                    else "Kosten herberekend"
                )

            return handler

        register(hass, queue, service, handler_factory(operation))

    async def prepare_dashboard(call):
        from .dashboard_manage import prepare_dashboard_live

        result = await prepare_dashboard_live(hass)
        sensors["dashboardbeheer"].publish("voorstel beschikbaar", {"proposal": result})
        return result

    register(hass, queue, "prepare_dashboard", prepare_dashboard)

    from .checks import solar_estimate
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    forecast_lock = asyncio.Lock()

    async def refresh_solar(call=None):
        if stopping:
            return
        async with forecast_lock:
            if not hass.states.is_state("input_boolean.omni_tools_solar_enabled", "on"):
                sensors["zonnefallback"].publish("uitgeschakeld")
                return
            primary = hass.states.get("sensor.zonnevoorspelling_totaal_resterend")
            if (
                primary
                and number(primary.state) is not None
                and primary.attributes.get("unit_of_measurement") == "kWh"
            ):
                sensors["zonnefallback"].publish(
                    "primaire bron", {"remaining_kwh": number(primary.state)}
                )
                return
            try:
                kwp = number(hass.states.get("input_number.omni_tools_pv_kwp").state)
                factor = number(
                    hass.states.get("input_number.omni_tools_pv_factor").state
                )
                if kwp is None or factor is None or kwp <= 0:
                    raise ValueError("PV-capaciteit instellen")
                session = async_get_clientsession(hass)
                async with asyncio.timeout(15):
                    async with session.get(
                        "https://api.open-meteo.com/v1/forecast",
                        params={
                            "latitude": hass.config.latitude,
                            "longitude": hass.config.longitude,
                            "hourly": "shortwave_radiation",
                            "timezone": "UTC",
                            "forecast_days": 3,
                        },
                    ) as response:
                        response.raise_for_status()
                        payload = await response.json()
                now = datetime.now(timezone.utc)
                rows = solar_estimate(payload, kwp, factor, now)
                if not rows:
                    raise ValueError("Geen bruikbare prognose")
                remaining = 0.0
                tomorrow = 0.0
                today = now.astimezone(archive.zone).date()
                for r in rows:
                    start = datetime.fromisoformat(r["start"])
                    end = datetime.fromisoformat(r["end"])
                    if start.astimezone(archive.zone).date() == today:
                        remaining += (
                            r["kwh"]
                            * max(0, (end - max(start, now)).total_seconds())
                            / 3600
                        )
                    elif start.astimezone(archive.zone).date() == today + timedelta(
                        days=1
                    ):
                        tomorrow += r["kwh"]
                sensors["zonnefallback"].publish(
                    "Open-Meteo schatting",
                    {
                        "remaining_kwh": round(remaining, 3),
                        "tomorrow_kwh": round(tomorrow, 3),
                        "forecast_rows": rows,
                        "retrieved": now.isoformat(),
                        "model": "GHI × kWp × factor; geen dakvlakmodel",
                    },
                )
            except Exception as exc:
                sensors["zonnefallback"].publish(
                    "niet beschikbaar", {"error": type(exc).__name__}
                )

    async def solar_tick(_now):
        await refresh_solar()

    solar_timer = async_track_time_interval(hass, solar_tick, timedelta(minutes=30))

    @callback
    def stop_solar(_event):
        solar_timer()

    remove_solar_stop = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop_solar)

    async def manual_solar(call):
        await refresh_solar(call)
        state = sensors["zonnefallback"].native_value
        if state == "niet beschikbaar":
            raise HomeAssistantError(
                "Zonneprognose niet beschikbaar; zie zonnefallbacksensor."
            )
        return str(state)

    register(hass, queue, "refresh_solar", manual_solar)
    if hass.is_running:
        hass.async_create_task(refresh_solar())
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, refresh_solar)
    from .dashboard_manage import manage

    dashboard_lock = asyncio.Lock()

    def dashboard_handler(operation):
        async def handler(call):
            async with dashboard_lock:
                try:
                    result = await manage(hass, operation)
                    sensors["dashboardbeheer"].publish("ok", result)
                    return result
                except Exception as exc:
                    sensors["dashboardbeheer"].publish("fout", {"error": str(exc)})
                    raise HomeAssistantError(str(exc)) from exc

        return handler

    for op in (
        "apply_dashboard",
        "restore_dashboard",
        "check_files",
        "archive_old_files",
    ):
        register(hass, queue, op, dashboard_handler(op))

    async def unload():
        if not stopping:
            remove_stop()
            remove_solar_stop()
            solar_timer()
            await stop(None)
        hass.data.pop(ARCHIVE_KEY, None)

    hass.data[ARCHIVE_KEY + "_unload"] = unload
