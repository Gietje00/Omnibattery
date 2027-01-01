"""Live diagnostic sensors on the existing YAML archive platform."""

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.entity import EntityCategory
from homeassistant.core import callback
from datetime import timedelta
from homeassistant.helpers.event import async_track_time_interval
from .setup_checks import checks
from .queue import NAMES

STATUS_KEYS = ("actie", "stappenplan", "geschiedenis", "installatie")


class StatusSensor(SensorEntity):
    _attr_has_entity_name = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False
    _unrecorded_attributes = frozenset(
        {"results", "history", "steps", "checks", "queue", "last_install"}
    )

    def __init__(self, queue, key):
        self.queue = queue
        self.key = key
        self.entity_id = "sensor.omni_tools_" + key
        self._attr_unique_id = "omni_tools_status_" + key
        self._attr_name = (
            "OmniBattery Tools "
            + {
                "actie": "Actiestatus",
                "stappenplan": "Stappenplan",
                "geschiedenis": "Actiegeschiedenis",
                "installatie": "Installatiestatus",
            }[key]
        )
        self._attr_icon = {
            "actie": "mdi:progress-clock",
            "stappenplan": "mdi:format-list-checks",
            "geschiedenis": "mdi:history",
            "installatie": "mdi:check-decagram",
        }[key]

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.queue.listeners.add(self.changed)
        if self.key == "installatie":
            self.async_on_remove(
                async_track_time_interval(self.hass, self.tick, timedelta(seconds=15))
            )
        self.async_on_remove(lambda: self.queue.listeners.discard(self.changed))
        self.changed()

    @callback
    def tick(self, _now):
        self.changed()

    @callback
    def changed(self):
        s = self.queue.snapshot()
        current = s["current"]
        if self.key == "actie":
            self._attr_native_value = (
                NAMES.get(current, current)
                if current
                else "Wachtrij"
                if s["queue"]
                else "Gereed"
            )
            self._attr_extra_state_attributes = {
                "current": current,
                "queue": [NAMES.get(k, k) for k in s["queue"]],
                "started": s["results"].get(current, {}).get("started"),
                "results": s["results"],
                "persistence_error": s["persistence_error"],
            }
        elif self.key == "stappenplan":
            p = s["plan"]
            self._attr_native_value = f"{p.get('done', 0)}/{p.get('total', 0)} · {p.get('status', 'Nog niet gestart')}"
            self._attr_extra_state_attributes = {
                **p,
                "steps": [
                    {**x, "label": NAMES.get(x["action"], x["action"])}
                    for x in p.get("steps", [])
                ],
            }
        elif self.key == "installatie":
            rows = checks(self.hass)
            complete = bool(
                s.get("last_install", {}).get("status") == "Geslaagd"
                and all(x["ok"] for x in rows if x["required"])
            )
            self._attr_native_value = (
                "Gereed"
                if complete
                else "Configuratie nodig"
                if any(not x["ok"] for x in rows if x["required"])
                else "Installatie starten"
            )
            self._attr_extra_state_attributes = {
                "checks": rows,
                "complete": complete,
                "last_install": s.get("last_install", {}),
                "missing": [x["key"] for x in rows if x["required"] and not x["ok"]],
            }
        else:
            h = s["history"]
            self._attr_native_value = h[-1]["status"] if h else "Nog niet uitgevoerd"
            self._attr_extra_state_attributes = {
                "history": h[-20:],
                "last": h[-1] if h else None,
            }
        payload = (self._attr_native_value, self._attr_extra_state_attributes)
        if payload != getattr(self, "_published", None):
            self._published = payload
            self.async_write_ha_state()
