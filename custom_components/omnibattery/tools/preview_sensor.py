"""HA reader for the isolated what-if planner. No controller writes or service calls."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from time import monotonic

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)

from ..pv_check import night_residual
from .checks import numeric
from .device import management_device_info
from .preview import Fleet, simulate
from .setup_checks import source_id

_LOGGER = logging.getLogger(__name__)
CHOICE = "select.omni_tools_proeflading"
TIMELINE = "sensor.omnibattery_daily_operation_timeline"
PREVIEW = "sensor.omni_tools_proefplanning"
CONFIRMED = "input_boolean.omni_tools_config_confirmed"


def _input(hass, entry):
    get = hass.states.get

    def val(key, default=None):
        state = get(key)
        return (
            state.state if state and not state.attributes.get("restored") else default
        )

    def attrs(key):
        s = get(key)
        return (
            s.attributes
            if s
            and s.state not in ("unknown", "unavailable")
            and not s.attributes.get("restored")
            else {}
        )

    fleet_info = attrs("sensor.omni_tools_accus")
    rows = fleet_info.get("batteries") or []
    if (
        not rows
        or len(rows) != len(entry.data.get("batteries", ()))
        or not all(b.get("online") for b in rows)
    ):
        raise ValueError("Wacht tot alle accu’s online zijn.")
    caps = [numeric(b.get("capacity_kwh")) for b in rows]
    socs = [numeric(b.get("soc")) for b in rows]
    if not all(c and c > 0 for c in caps) or any(
        x is None or not 0 <= x <= 100 for x in socs
    ):
        raise ValueError("Accustand of capaciteit ontbreekt.")
    cap = sum(caps)
    soc = sum(c * s for c, s in zip(caps, socs)) / cap

    def setting(key):
        v = numeric(val("input_number.omni_archief_" + key))
        if v is None:
            raise ValueError("Controleer de virtuele accu in Instellingen.")
        return v

    if abs(setting("capacity") - cap) > max(0.1, 0.02 * cap):
        raise ValueError("De capaciteit van de virtuele accu wijkt af van de meting.")
    ceiling = numeric(entry.data.get("max_contracted_power"))
    if not ceiling or ceiling <= 0:
        raise ValueError("Stel eerst het toegestane netvermogen in.")
    fleet = Fleet(
        cap,
        soc,
        setting("minimum"),
        setting("maximum"),
        setting("charge"),
        setting("discharge"),
        ceiling / 1000,
        setting("efficiency"),
    )
    warnings = []
    confirmed = val(CONFIRMED) == "on"
    entity = "sensor.omnibattery_inkoopprijs" if confirmed else source_id(hass, "price")
    data = attrs(entity)
    extra = 0 if confirmed else numeric(val("input_number.omni_allin_opslag"))
    if (
        data.get("unit_of_measurement") not in ("EUR/kWh", "€/kWh")
        or data.get("price_in_cents") is True
        or (
            not confirmed
            and (
                entity != "sensor.omnibattery_nl_uurprijs_incl_btw"
                or extra is None
                or not 0 < extra <= 1
            )
        )
    ):
        data = {}
    raw = tuple(
        dict(r)
        for key in ("raw_today", "raw_tomorrow")
        for r in data.get(key) or ()
        if isinstance(r, dict)
    )
    if not confirmed:
        warnings.append(
            "Contract onbevestigd. Alleen de prijsproef gebruikt de voorlopige opslag."
            if raw
            else "Controleer je contract en de prijsbron in Beheer."
        )
    tl = dict(attrs(TIMELINE))
    src = tl.get("sources") or {}
    if src.get("consumption_forecast") not in ("profile", "learned"):
        warnings.append("Geschat huisverbruik. Het eigen profiel is nog niet gebruikt.")
    if src.get("solar_forecast") in (None, "zero_fallback", "none"):
        warnings.append("Geen bruikbare zonprognose. De proef gaat uit van 0 kWh zon.")
    pv = entry.data.get("solar_production_sensor") or source_id(hass, "pv")
    if night_residual(hass, pv):
        warnings.append(
            "Growatt meldt ’s nachts vermogen bij twee ingangen van 0 W. Voor de profielmeting telt 0 W."
        )
    vehicle = entry.data.get("site_vehicle") or {}
    test_choice = val(CHOICE, "Geen extra lading")
    target = {f"{i} kWh": i for i in (8, 10, 12)}.get(test_choice, 0) if vehicle else 0
    if vehicle:
        if not vehicle.get("plug") or not vehicle.get("power"):
            warnings.append("Laadpaal niet gekoppeld. De proef stuurt geen auto aan.")
        if target:
            warnings.append(
                "Extra verbruik in het goedkoopste aaneengesloten blok. Lokale vermogensverdeling niet gemodelleerd."
            )
    prefs = {key: vehicle.get(key) for key in ("phases", "amps", "start", "departure")}
    args = (
        datetime.now(UTC),
        hass.config.time_zone,
        tl,
        fleet,
        raw,
        extra,
        prefs,
        target,
    )
    return args, {
        "warnings": warnings,
        "confirmed": confirmed,
        "surcharge": extra,
        "predictive": val("switch.omnibattery_predictive_charging") == "on",
        "profile_days": attrs(
            "sensor.omnibattery_expected_home_consumption_profile"
        ).get("total_profile_days"),
    }


class PreviewSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_name = "Proefplanning"
    _attr_unique_id = "omni_tools_proefplanning"
    _attr_icon = "mdi:chart-timeline-variant"
    _attr_should_poll = False
    _unrecorded_attributes = frozenset(
        {"intervals", "blocks", "hourly", "warnings", "generated"}
    )

    def __init__(self, entry):
        self.entry = entry
        self.entity_id = PREVIEW
        self._attr_device_info = management_device_info()
        self._attr_native_value = "Wacht op metingen"
        self._attr_extra_state_attributes = {}
        self._serial = 0
        self._refresh_at = 0
        self._task = None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_time_interval(self.hass, self._tick, timedelta(seconds=15))
        )
        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [
                    CHOICE,
                    CONFIRMED,
                    "input_number.omni_allin_opslag",
                    "input_text.omni_tools_price_source",
                    "switch.omnibattery_predictive_charging",
                    "sensor.omni_tools_accus",
                ],
                self._changed,
            )
        )
        self._tick()

    async def async_will_remove_from_hass(self):
        self._serial += 1
        if self._task:
            self._task.cancel()
        await super().async_will_remove_from_hass()

    @callback
    def _changed(self, event):
        if event.data.get("entity_id") == "sensor.omni_tools_accus":
            old, new = event.data.get("old_state"), event.data.get("new_state")
            if old and new and old.state == new.state:
                return
        self._serial += 1
        self._refresh_at = 0
        self._set("Proef bijwerken", {})
        self._tick()

    @callback
    def _tick(self, *_):
        if (self._task and not self._task.done()) or monotonic() < self._refresh_at:
            return
        self._task = self.hass.async_create_task(self._update())

    @callback
    def _set(self, status, attrs):
        self._attr_native_value = status
        self._attr_extra_state_attributes = attrs
        self.async_write_ha_state()

    async def _update(self):
        revision = self._serial
        attr = {}
        try:
            args, attr = _input(self.hass, self.entry)
            result = await self.hass.async_add_executor_job(simulate, *args)
            if revision != self._serial:
                return
            data = {**attr, **result}
            data["hourly"] = [
                r
                for r in result["intervals"]
                if r["end"][14:16] == "00" or r is result["intervals"][-1]
            ]
            if not result["with_prices"]:
                data["warnings"].append(
                    "Prijzen ontbreken of sluiten niet aan. Alleen de P1-proef is beschikbaar."
                )
            self._set(
                "P1 en prijsproef" if result["with_prices"] else "Alleen P1-proef", data
            )
            self._refresh_at = monotonic() + 60
        except ValueError as exc:
            if revision == self._serial:
                self._set("Geen actuele proef", {**attr, "reason": str(exc)[:155]})
        except Exception:
            if revision == self._serial:
                self._set(
                    "Geen actuele proef",
                    {"reason": "Controleer de prognose en de invoer in Beheer."},
                )
                _LOGGER.exception("Proefplanning kon niet worden berekend")
                self._refresh_at = monotonic() + 60
