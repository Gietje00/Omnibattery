"""Native options menus; existing helpers remain the sole tariff/settings source."""

import asyncio
import logging
import math
from types import SimpleNamespace

import voluptuous as vol
from homeassistant.core import Context

from .coordinator import admin, get_queue
from .installation import sources, valid_price
from .profile_options import FLOOR_KEY, ProfileOptions
from .queue import INSTALL, MAINTENANCE, NAMES

GROUPS = {
    "tariffs": [
        "omni_allin_opslag",
        "omni_export_aftrek",
        "omni_export_btw_factor",
        FLOOR_KEY,
        "omni_archief_buy",
        "omni_archief_sell",
        "omni_archief_fee",
    ],
    "battery": [
        "omni_archief_capacity",
        "omni_archief_minimum",
        "omni_archief_maximum",
        "omni_archief_charge",
        "omni_archief_discharge",
        "omni_archief_efficiency",
        "omni_archief_stock_value",
    ],
    "solar": ["omni_tools_pv_kwp", "omni_tools_pv_factor", "omni_tools_solar_enabled"],
}


def entity(key):
    return (
        "input_boolean."
        if key in ("omni_tools_solar_enabled", FLOOR_KEY)
        else "input_number."
    ) + key


def menu_summary(q):
    p = q.plan
    current = NAMES.get(q.current[0], q.current[0]) if q.current else "Geen"
    steps = "\n".join(
        f"{i + 1}. {NAMES.get(s['action'], s['action'])}: {s['status']}"
        for i, s in enumerate(p.get("steps", []))
    )
    return {
        "current": current,
        "queued": str(len(q.pending)),
        "plan": f"{p.get('done', 0)}/{p.get('total', 0)} · {p.get('status', 'Nog niet gestart')}",
        "steps": steps or "Nog geen stappenplan.",
    }


class ToolsOptions(ProfileOptions):
    async def async_step_tools(self, user_input=None):
        from . import LEGACY_DOMAIN, OWNER_KEY

        entry = self.config_entry
        if entry.options.get("tools_enabled"):
            if self.hass.data.get(OWNER_KEY + "_error"):
                return self.async_abort(reason="tools_setup_error")
            if self.hass.data.get(OWNER_KEY) != entry.entry_id:
                return self.async_abort(reason="tools_restart")
            return await self.async_step_tools_menu()
        errors = {}
        if user_input is not None:
            if not user_input["confirm"]:
                return self.async_abort(reason="tools_cancel")
            await admin(self.hass, self.context_for_action())
            try:
                from .bridge import prepare

                options = await prepare(self.hass, entry)
            except Exception:
                logging.getLogger(__name__).exception(
                    "Voorbereiding van het energiecentrum mislukt"
                )
                errors["base"] = "tools_install_failed"
            else:
                return self.async_create_entry(title="", data=options)
        legacy = self.hass.config_entries.async_entries(LEGACY_DOMAIN)
        return self.async_show_form(
            step_id="tools",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
            errors=errors,
            description_placeholders={
                "previous": "Losse Tools gevonden"
                if legacy or LEGACY_DOMAIN in self.hass.data
                else "Nieuwe installatie"
            },
        )

    async def async_step_tools_menu(self, user_input=None):
        q = await get_queue(self.hass)
        return self.async_show_menu(
            step_id="tools_menu",
            menu_options=[
                "installation",
                "contract",
                "install",
                "maintenance",
                "status",
                "history",
                "dashboard",
                "tariffs",
                "battery",
                "solar",
                "automatic",
                "sources",
                "outage",
            ],
            description_placeholders=menu_summary(q),
        )

    def context_for_action(self):
        return Context(user_id=self.context.get("user_id"))

    async def plan(self, step, keys, user_input):
        q = await get_queue(self.hass)
        errors = {}
        if user_input is not None:
            try:
                context = self.context_for_action()
                await admin(self.hass, context)
                q.start_plan(
                    "Installatie" if step == "install" else "Onderhoud",
                    keys,
                    SimpleNamespace(context=context),
                )
                return await self.async_step_status()
            except Exception:
                errors["base"] = "busy_or_missing"
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders=menu_summary(q),
        )

    async def async_step_install(self, user_input=None):
        return await self.plan("install", INSTALL, user_input)

    async def async_step_maintenance(self, user_input=None):
        return await self.plan("maintenance", MAINTENANCE, user_input)

    async def async_step_status(self, user_input=None):
        q = await get_queue(self.hass)
        info = menu_summary(q)
        current = q.results.get(q.current[0], {}) if q.current else {}
        info["started"] = str(current.get("started", "–"))
        info["queue"] = ", ".join(NAMES.get(x[0], x[0]) for x in q.pending) or "Leeg"
        info["last"] = (
            str(q.history[-1].get("detail", "–")) if q.history else "Nog geen resultaat"
        )
        info["storage_error"] = q.persistence_error or "Geen"
        if user_input is not None and not user_input.get("refresh", True):
            return await self.async_step_tools_menu()
        return self.async_show_form(
            step_id="status",
            data_schema=vol.Schema({vol.Required("refresh", default=True): bool}),
            description_placeholders=info,
        )

    async def async_step_history(self, user_input=None):
        if user_input is not None:
            return await self.async_step_tools_menu()
        q = await get_queue(self.hass)
        rows = "\n".join(
            f"{x.get('ended', '')[:19]} UTC · {NAMES.get(x['action'], x['action'])}: {x['status']} — {x.get('detail', '')[:180]}"
            for x in reversed(q.history[-12:])
        )
        return self.async_show_form(
            step_id="history",
            data_schema=vol.Schema({}),
            description_placeholders={"history": rows or "Geen acties uitgevoerd."},
        )

    async def async_step_dashboard(self, user_input=None):
        q = await get_queue(self.hass)
        errors = {}
        if user_input is not None:
            try:
                context = self.context_for_action()
                await admin(self.hass, context)
                if user_input["action"] == "hide_preview":
                    from .dashboard_manage import manage

                    if q.busy:
                        raise RuntimeError("Er loopt onderhoud.")

                    async def compact(call):
                        return await manage(self.hass, "hide_preview")

                    q.handlers["settings"] = compact
                    q.submit("settings", SimpleNamespace(context=context))
                else:
                    q.submit(user_input["action"], SimpleNamespace(context=context))
                return await self.async_step_status()
            except Exception:
                errors["base"] = "busy_or_missing"
        return self.async_show_form(
            step_id="dashboard",
            data_schema=vol.Schema(
                {
                    vol.Required("action", default="prepare_dashboard"): vol.In(
                        {
                            "prepare_dashboard": "Voorstel genereren",
                            "apply_dashboard": "Bijwerken met back-up",
                            "restore_dashboard": "Vorige versie herstellen",
                            "hide_preview": "Proefplanning verwijderen met back-up",
                            "check_files": "Bestanden controleren",
                            "archive_old_files": "Oude bestanden archiveren",
                            "backup": "Database back-up",
                            "export_csv": "CSV exporteren",
                        }
                    )
                }
            ),
            errors=errors,
        )

    async def helpers(self, group, user_input):
        q = await get_queue(self.hass)
        schema = {}
        old = {}
        errors = {}
        for key in GROUPS[group]:
            state = self.hass.states.get(entity(key))
            if key == FLOOR_KEY and state is None:
                continue
            if not state or state.state in ("unknown", "unavailable"):
                return self.async_abort(reason="helpers_missing")
            if entity(key).startswith("input_boolean."):
                old[key] = state.state == "on"
                validator = bool
            else:
                old[key] = float(state.state)
                validator = vol.All(
                    vol.Coerce(float),
                    vol.Range(
                        min=float(state.attributes["min"]),
                        max=float(state.attributes["max"]),
                    ),
                    lambda v: v if math.isfinite(v) else vol.Invalid("non-finite"),
                )
            schema[vol.Required(key, default=old[key])] = validator
        if user_input is not None:
            if q.busy:
                errors["base"] = "busy_or_missing"
            elif (
                group == "battery"
                and user_input["omni_archief_minimum"]
                >= user_input["omni_archief_maximum"]
            ):
                errors["base"] = "invalid_limits"
            elif (
                group == "solar"
                and user_input["omni_tools_solar_enabled"]
                and user_input["omni_tools_pv_kwp"] <= 0
            ):
                errors["base"] = "invalid_limits"
            else:
                context = self.context_for_action()
                changed = []

                async def write(key, value):
                    domain = entity(key).split(".")[0]
                    service = (
                        ("turn_on" if value else "turn_off")
                        if domain == "input_boolean"
                        else "set_value"
                    )
                    data = {"entity_id": entity(key)}
                    if domain == "input_number":
                        data["value"] = value
                    await self.hass.services.async_call(
                        domain, service, data, blocking=True, context=context
                    )

                try:
                    await admin(self.hass, context)
                    if q.busy:
                        raise RuntimeError("Er loopt al onderhoud.")

                    # Serialize all settings writes through the same coordinator.
                    async def apply(call):
                        try:
                            for key, value in user_input.items():
                                if value != old[key]:
                                    changed.append(key)
                                    await write(key, value)
                        except Exception:
                            for key in reversed(changed):
                                await write(key, old[key])
                            raise
                        return "Bestaande helpers bijgewerkt; geen hardware-instellingen gewijzigd."

                    q.handlers["settings"] = apply
                    result = await asyncio.shield(
                        q.submit("settings", SimpleNamespace(context=context))
                    )
                    if result["status"] != "Geslaagd":
                        raise RuntimeError(result["detail"])
                    return await self.async_step_tools_menu()
                except Exception:
                    errors["base"] = "settings_failed"
        return self.async_show_form(
            step_id=group, data_schema=vol.Schema(schema), errors=errors
        )

    async def async_step_tariffs(self, user_input=None):
        return await self.helpers("tariffs", user_input)

    async def async_step_battery(self, user_input=None):
        return await self.helpers("battery", user_input)

    async def async_step_solar(self, user_input=None):
        return await self.helpers("solar", user_input)

    async def async_step_automatic(self, user_input=None):
        if user_input is not None:
            await admin(self.hass, self.context_for_action())
            return self.async_create_entry(
                title="", data={**self.config_entry.options, **user_input}
            )
        opt = self.config_entry.options
        return self.async_show_form(
            step_id="automatic",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "auto_backup", default=opt.get("auto_backup", True)
                    ): bool,
                    vol.Required(
                        "auto_import", default=opt.get("auto_import", False)
                    ): bool,
                    vol.Required(
                        "auto_dashboard", default=opt.get("auto_dashboard", False)
                    ): bool,
                }
            ),
        )

    async def async_step_sources(self, user_input=None):
        from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig

        from .setup_checks import SOURCES

        suggested = sources(self.hass)
        q = await get_queue(self.hass)
        errors = {}
        schema = vol.Schema(
            {
                vol.Required(key, default=suggested[key]): EntitySelector(
                    EntitySelectorConfig(domain="sensor")
                )
                for key in SOURCES
            }
        )
        if user_input is not None:
            try:
                context = self.context_for_action()
                await admin(self.hass, context)
                if q.busy:
                    raise RuntimeError("Er loopt onderhoud.")
                if not valid_price(self.hass, user_input["price"]):
                    return self.async_show_form(
                        step_id="sources",
                        data_schema=schema,
                        errors={"price": "invalid_price"},
                    )
                for key in SOURCES:
                    if not self.hass.states.get(
                        "input_text.omni_tools_" + key + "_source"
                    ):
                        raise RuntimeError("Packages installeren en herstarten.")
                old = {
                    key: self.hass.states.get(
                        "input_text.omni_tools_" + key + "_source"
                    ).state
                    for key in SOURCES
                }
                changed = []
                try:
                    for key, value in user_input.items():
                        await self.hass.services.async_call(
                            "input_text",
                            "set_value",
                            {
                                "entity_id": "input_text.omni_tools_" + key + "_source",
                                "value": value,
                            },
                            blocking=True,
                            context=context,
                        )
                        changed.append(key)
                except Exception:
                    for key in reversed(changed):
                        await self.hass.services.async_call(
                            "input_text",
                            "set_value",
                            {
                                "entity_id": "input_text.omni_tools_" + key + "_source",
                                "value": old[key],
                            },
                            blocking=True,
                            context=context,
                        )
                    raise
                q.notify()
                return await self.async_step_tools_menu()
            except Exception:
                errors["base"] = "settings_failed"
        return self.async_show_form(
            step_id="sources", data_schema=schema, errors=errors
        )

    async def async_step_outage(self, user_input=None):
        from .outage_options import schema, valid

        opt = self.config_entry.options
        errors = {}
        if user_input is not None:
            await admin(self.hass, self.context_for_action())
            if not valid(user_input):
                errors["base"] = "invalid_limits"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        **{k: v for k, v in opt.items() if not k.startswith("outage_")},
                        **user_input,
                    },
                )
        return self.async_show_form(
            step_id="outage", data_schema=schema(opt), errors=errors
        )
