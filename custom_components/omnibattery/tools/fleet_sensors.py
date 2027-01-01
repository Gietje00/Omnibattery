"""Per-device information. No direct connection to a battery or wallbox."""

from datetime import timedelta

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfPower
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval

from .checks import numeric
from .device import management_device_info
from .installation import TARIFFS, describe


class FleetSensor(SensorEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"batteries", "phases"})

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
