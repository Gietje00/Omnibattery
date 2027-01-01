"""A local scenario selector. No config, persistence or EV services."""

from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError

from .device import management_device_info


class PreviewSelect(SelectEntity):
    _attr_name = "Auto in proefplanning"
    _attr_has_entity_name = True
    _attr_unique_id = "omni_tools_proeflading"
    _attr_should_poll = False
    _attr_icon = "mdi:car-electric-outline"

    def __init__(self):
        self._attr_options = ["Geen extra lading", "8 kWh", "10 kWh", "12 kWh"]
        self._attr_current_option = self._attr_options[0]
        self.entity_id = "select.omni_tools_proeflading"
        self._attr_device_info = management_device_info()

    async def async_select_option(self, option):
        if option not in self._attr_options:
            raise HomeAssistantError("Ongeldige proeflading")
        self._attr_current_option = option
        self.async_write_ha_state()
