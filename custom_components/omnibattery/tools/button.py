"""Management buttons on one device; existing services remain authoritative."""

import asyncio
from homeassistant.components.button import ButtonEntity
from .device import management_device_info
from homeassistant.helpers.entity import EntityCategory
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from .management import ACTIONS, DOMAIN
from .coordinator import get_queue, admin
from types import SimpleNamespace
from time import monotonic


async def async_setup_entry(hass, entry, async_add_entities):
    queue = await get_queue(hass)
    async_add_entities([ToolsButton(action, queue) for action in ACTIONS])


class ToolsButton(ButtonEntity):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False
    _attr_device_info = management_device_info()

    def __init__(self, action, queue):
        self.action = action
        self.queue = queue
        self.confirm_until = 0
        self.confirm_user = None
        self._press_context = None
        self._attr_name = action.name
        self._attr_icon = action.icon
        self._attr_unique_id = "omni_tools_button_" + action.key
        self.entity_id = "button.omni_tools_" + action.key
        self._attr_extra_state_attributes = {"last_result": "nog niet uitgevoerd"}

    @callback
    def async_set_context(self, context):
        super().async_set_context(context)
        self._press_context = context

    async def async_added_to_hass(self):
        self.queue.listeners.add(self.changed)
        self.async_on_remove(lambda: self.queue.listeners.discard(self.changed))
        self.changed()

    @callback
    def changed(self):
        self._attr_extra_state_attributes = dict(
            self.queue.results.get(self.action.key, {"status": "Nog niet uitgevoerd"})
        )
        self._attr_extra_state_attributes["last_result"] = (
            self._attr_extra_state_attributes["status"]
        )
        self.async_write_ha_state()

    async def async_press(self):
        context = self._press_context
        self._press_context = None
        await admin(self.hass, context)
        if self.action.key in ("restore_dashboard", "archive_old_files"):
            uid = getattr(context, "user_id", None)
            if self.confirm_until < monotonic() or self.confirm_user != uid:
                self.confirm_until = monotonic() + 30
                self.confirm_user = uid
                self._attr_extra_state_attributes = {
                    "status": "Bevestigen",
                    "last_result": "Druk binnen 30 seconden opnieuw om te bevestigen.",
                }
                self.async_write_ha_state()
                return
            self.confirm_until = 0
        if self.action.key in ("start_setup", "start_maintenance", "simulate_outage"):
            await self.hass.services.async_call(
                DOMAIN, self.action.key, {}, blocking=True, context=context
            )
            self._attr_extra_state_attributes = {
                "status": "Aangevraagd",
                "last_result": "Zie live stappenplan of stroomstoringsgeschiedenis.",
            }
            self.async_write_ha_state()
            return
        try:
            self.queue.submit(self.action.key, SimpleNamespace(context=context))
        except RuntimeError as exc:
            raise HomeAssistantError(str(exc)) from exc
