"""Per-device information. No direct connection to a battery or wallbox."""

from datetime import timedelta

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfPower
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval

from .checks import numeric
from .device import management_device_info
from .installation import TARIFFS, describe


def diagnostic_sources(hass):
    """Use registry IDs and HA-normalised values instead of raw hardware registers."""
    registry = er.async_get(hass)
    groups = []
    for entry in hass.config_entries.async_entries("omnibattery"):
        data = hass.data.get("omnibattery", {}).get(entry.entry_id, {})
        for unit in data.get("coordinators", ()):
            rows = []
            for key, label in (
                ("control_status", "Regelstatus"),
                ("battery_soc", "Accupercentage"),
                ("battery_power", "Batterijvermogen"),
                ("internal_temperature", "Omvormertemperatuur"),
                ("pack1_temperature", "Accupakkettemperatuur"),
                ("pack1_soc", "Accupakket"),
                ("battery_voltage", "Batterijspanning"),
                ("max_cell_voltage", "Celspanning maximaal"),
                ("min_cell_voltage", "Celspanning minimaal"),
                ("wifi_signal_strength", "Wifi"),
            ):
                eid = registry.async_get_entity_id(
                    "sensor", "omnibattery", f"{unit.device_key}_{key}"
                )
                if eid and not registry.async_get(eid).disabled_by:
                    rows.append({"entity": eid, "name": label})
            if rows:
                groups.append({"name": unit.name, "rows": rows})
    return groups


class FleetSensor(SensorEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"batteries", "phases", "diagnostics"})

    def __init__(self, entry, cell=False):
        self.entry = entry
        self.cell = cell
        key = "omni_tools_celvermogen" if cell else "omni_tools_accus"
        self.entity_id = "sensor." + key
        self._attr_unique_id = key
        self._attr_name = "Celvermogen" if cell else "Accu’s"
        self._attr_device_info = management_device_info()
        self._attr_icon = "mdi:battery-multiple"
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}
        if cell:
            self._attr_device_class = SensorDeviceClass.POWER
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_native_unit_of_measurement = UnitOfPower.WATT

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_time_interval(self.hass, self._refresh, timedelta(seconds=5))
        )
        self._refresh()

    @callback
    def _refresh(self, *_):
        info = describe(self.hass)
        rows = info["batteries"]
        attrs = {}
        if self.cell:
            state = (
                round(sum(b["cell_w"] for b in rows))
                if rows and all(b["cell_w"] is not None for b in rows)
                else None
            )
        else:
            state = (
                f"{info['online']} / {len(rows)} online" if rows else "Niet gekoppeld"
            )
            attrs = info
            attrs["diagnostics"] = diagnostic_sources(self.hass)
            name = self.entry.options.get("contract_name")
            profile = self.entry.options.get("contracts", {}).get(name)
            if profile:
                get = self.hass.states.get
                price = get("input_text.omni_tools_price_source")
                active = (
                    price
                    and price.state == profile["price"]
                    and all(
                        numeric(getattr(get("input_number." + k), "state", None))
                        == profile[k]
                        for k in TARIFFS
                    )
                )
                attrs["contract"] = name if active else "Handmatig gewijzigd"
        if (
            state != self._attr_native_value
            or attrs != self._attr_extra_state_attributes
        ):
            self._attr_native_value = state
            self._attr_extra_state_attributes = attrs
            self.async_write_ha_state()


class MeterSensor(SensorEntity):
    """Read the selected site meter without creating or changing any device setting."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT

    def __init__(self, source, entry=None):
        self.source = source
        self.entry = entry
        self._attr_name = "Netvermogen" if source == "grid" else "Zonnevermogen"
        self._attr_unique_id = "omni_tools_" + self._attr_name.lower()
        self.entity_id = "sensor." + self._attr_unique_id
        self._attr_device_info = management_device_info()
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            async_track_time_interval(self.hass, self._refresh, timedelta(seconds=5))
        )
        self._refresh()

    @callback
    def _refresh(self, *_):
        from ..pv_check import night_residual
        from .live_power import watts
        from .setup_checks import source_id

        eid = source_id(self.hass, self.source)
        helper = self.hass.states.get(f"input_text.omni_tools_{self.source}_source")
        if self.entry is not None and not (
            helper and helper.state.startswith("sensor.")
        ):
            key = (
                "consumption_sensor"
                if self.source == "grid"
                else "solar_production_sensor"
            )
            selected = self.entry.options.get(key) or self.entry.data.get(key)
            if isinstance(selected, str) and selected.startswith("sensor."):
                eid = selected
        reading = self.hass.states.get(eid) if eid != self.entity_id else None
        value = (
            watts(reading)
            if reading and not reading.attributes.get("restored")
            else None
        )
        attrs = {"source": eid}
        if self.source == "pv" and value is not None and night_residual(self.hass, eid):
            attrs.update(night_corrected=True, raw_w=value)
            value = 0
        if (value, attrs) != (
            self._attr_native_value,
            self._attr_extra_state_attributes,
        ):
            self._attr_native_value = value
            self._attr_extra_state_attributes = attrs
            self.async_write_ha_state()
