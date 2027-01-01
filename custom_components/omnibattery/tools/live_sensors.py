"""Live display sensors owned by the management entry, independent of archive IO."""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfPower
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event

from .device import management_device_info
from .live_power import (
    AC_IN,
    AC_OUT,
    CELL,
    CHARGE,
    DISCHARGE,
    MODE,
    PACK,
    PV_SOURCE,
    SOC,
    STATUS,
    cell_power,
    flow_status,
    pv_sources,
)

SENSORS = {
    STATUS: ("Accustatus", "mdi:battery"),
    CHARGE: ("Accu laden", "mdi:battery-plus"),
    DISCHARGE: ("Accu ontladen", "mdi:battery-minus"),
}


class LiveSensor(SensorEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, entity_id):
        self.entity_id = entity_id
        self._key = entity_id
        self._attr_unique_id = entity_id.split(".", 1)[1]
        self._attr_name, self._attr_icon = SENSORS[entity_id]
        self._attr_device_info = management_device_info()
        self._attr_available = False
        self._attr_native_value = None
        self._attr_extra_state_attributes = {}
        self._unsub_live = None
        if entity_id != STATUS:
            self._attr_device_class = SensorDeviceClass.POWER
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_native_unit_of_measurement = UnitOfPower.WATT
            self._attr_suggested_display_precision = 0

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._subscribe()
        self.async_on_remove(self._detach)
        self._refresh()

    @callback
    def _detach(self):
        if self._unsub_live is not None:
            self._unsub_live()
            self._unsub_live = None

    @callback
    def _subscribe(self):
        self._detach()
        sources = {PACK, CELL, "sensor.omni_tools_celvermogen"}
        if self._key == STATUS:
            sources.update(
                (SOC, MODE, AC_IN, AC_OUT, PV_SOURCE, *pv_sources(self.hass))
            )
        self._unsub_live = async_track_state_change_event(
            self.hass, tuple(sources), self._changed
        )

    @callback
    def _changed(self, event):
        if event.data["entity_id"] == PV_SOURCE:
            self._subscribe()
        if self._refresh():
            self.async_write_ha_state()

    @callback
    def _refresh(self):
        cell, source = cell_power(self.hass)
        attributes = {"celbron": source}
        if self._key == STATUS:
            flow = flow_status(self.hass, cell)
            value = flow.status
            attributes.update(vermogen_w=flow.watts, zonnebron=flow.solar_source)
        elif cell is None:
            value = None
        else:
            value = max(0.0, cell if self._key == CHARGE else -cell)
        if (
            value == self._attr_native_value
            and attributes == self._attr_extra_state_attributes
        ):
            return False
        self._attr_native_value = value
        self._attr_extra_state_attributes = attributes
        self._attr_available = value is not None
        return True
