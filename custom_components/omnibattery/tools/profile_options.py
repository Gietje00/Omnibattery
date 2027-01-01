"""Named local tariff profiles. Directly edited helpers remain authoritative."""

import asyncio
from types import SimpleNamespace

import voluptuous as vol
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig

from .checks import numeric
from .coordinator import admin, get_queue
from .installation import TARIFFS, describe, sources, valid_price

PRICE_SOURCE = "input_text.omni_tools_price_source"
FLOOR_KEY = "omni_export_floor_zero"
FLOOR_ENTITY = "input_boolean." + FLOOR_KEY


async def save_helpers(hass, context, changes):
    """Update through HA. Revert all attempted writes on a partial failure."""
    before = {}
    for key in changes:
        state = hass.states.get(key)
        if not state or state.state in ("unknown", "unavailable"):
            raise ValueError(key)
        if key.startswith("input_number."):
            v = numeric(changes[key])
            if v is None or not float(state.attributes["min"]) <= v <= float(
                state.attributes["max"]
            ):
                raise ValueError(key)
            before[key] = float(state.state)
        elif key == FLOOR_ENTITY:
            if not isinstance(changes[key], bool) or state.state not in ("on", "off"):
                raise ValueError(key)
            before[key] = state.state == "on"
        else:
            before[key] = state.state

    async def write(key, val):
        boolean = key == FLOOR_ENTITY
        await hass.services.async_call(
            key.split(".")[0],
            ("turn_on" if val else "turn_off") if boolean else "set_value",
            {"entity_id": key} if boolean else {"entity_id": key, "value": val},
            context=context,
            blocking=True,
        )

    attempted = []
    try:
        for key, val in changes.items():
            if before[key] != val:
                attempted.append(key)
                await write(key, val)
    except Exception:
        for key in reversed(attempted):
            await write(key, before[key])
        raise
    return "Instellingen toegepast. Controleer de actuele tarieven en de planning."


class ProfileOptions:
    async def _commit_helpers(self, changes):
        context = self.context_for_action()
        await admin(self.hass, context)
        q = await get_queue(self.hass)
        if q.busy:
            raise RuntimeError("Er loopt onderhoud.")

        async def apply(call):
            return await save_helpers(self.hass, context, changes)

        q.handlers["settings"] = apply
        result = await asyncio.shield(
            q.submit("settings", SimpleNamespace(context=context))
        )
        if result["status"] != "Geslaagd":
            raise RuntimeError(result["detail"])

    async def async_step_installation(self, user_input=None):
        info = describe(self.hass)
        current = self.hass.states.get("input_number.omni_archief_capacity")
        if not current or numeric(current.state) is None:
            return self.async_abort(reason="helpers_missing")
        errors = {}
        if user_input is not None:
            try:
                await self._commit_helpers(
                    {"input_number.omni_archief_capacity": user_input["capacity"]}
                )
                return await self.async_step_sources()
            except Exception:
                errors["base"] = "settings_failed"
        rows = [
            f"• {b['name']} · {b['brand']} {b['model']} · {b['phase']} · "
            + (
                f"{b['capacity_kwh']} kWh"
                if b["capacity_kwh"]
                else "capaciteit onbekend"
            )
            for b in info["batteries"]
        ]
        return self.async_show_form(
            step_id="installation",
            errors=errors,
            description_placeholders={
                "summary": "\n".join(rows) or "Geen accu gevonden.",
                "current": current.state,
            },
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "capacity", default=info["capacity_kwh"] or float(current.state)
                    ): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=100))
                }
            ),
        )

    async def async_step_contract(self, user_input=None):
        opt = self.config_entry.options
        profiles = opt.get("contracts", {})
        if user_input is not None:
            self._profile_name = (
                "" if user_input["profile"] == "__new__" else user_input["profile"]
            )
            return await self.async_step_edit_contract()
        choices = {"__new__": "Nieuw profiel", **{k: k for k in profiles}}
        return self.async_show_form(
            step_id="contract",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "profile", default=opt.get("contract_name", "__new__")
                    ): vol.In(choices)
                }
            ),
        )

    async def async_step_edit_contract(self, user_input=None):
        opt = self.config_entry.options
        profiles = opt.get("contracts", {})
        name = self._profile_name
        defaults = profiles.get(name, {})
        errors = {}
        floor_state = self.hass.states.get(FLOOR_ENTITY)
        # A local, older tariff package may not provide the optional helper.
        has_floor = floor_state is not None and floor_state.state in ("on", "off")
        if not has_floor and (
            floor_state is not None
            or defaults.get(FLOOR_KEY)
            or (user_input or {}).get(FLOOR_KEY)
        ):
            return self.async_abort(reason="helpers_missing")
        if user_input is not None:
            label = user_input["supplier"].strip()
            fields = {k: user_input[k] for k in (*TARIFFS, "price")}
            if (
                not label
                or label == "__new__"
                or (label in profiles and label != name)
                or not user_input["confirm"]
            ):
                errors["base"] = "contract_confirm"
            elif not valid_price(self.hass, fields["price"]):
                errors["price"] = "invalid_price"
            else:
                changes = {"input_number." + k: fields[k] for k in TARIFFS}
                if has_floor:
                    # Switching to an old profile must undo the previous floor.
                    fields[FLOOR_KEY] = user_input.get(FLOOR_KEY, False)
                    changes[FLOOR_ENTITY] = fields[FLOOR_KEY]
                changes[PRICE_SOURCE] = fields["price"]
                try:
                    await self._commit_helpers(changes)
                except Exception:
                    errors["base"] = "settings_failed"
                else:
                    updated = {**profiles, label: fields}
                    return self.async_create_entry(
                        title="",
                        data={**opt, "contracts": updated, "contract_name": label},
                    )
            defaults = user_input
        schema = {
            vol.Required(
                "supplier", default=defaults.get("supplier", name or "Budget Thuis")
            ): vol.All(str, vol.Length(min=1, max=60)),
            vol.Required(
                "price", default=defaults.get("price", sources(self.hass)["price"])
            ): EntitySelector(EntitySelectorConfig(domain="sensor")),
        }
        for key in TARIFFS:
            state = self.hass.states.get("input_number." + key)
            if not state or numeric(state.state) is None:
                return self.async_abort(reason="helpers_missing")
            field = (
                vol.Required(key, default=defaults[key])
                if key in defaults
                else vol.Required(key)
            )
            schema[field] = vol.All(
                vol.Coerce(float),
                vol.Range(
                    min=float(state.attributes["min"]),
                    max=float(state.attributes["max"]),
                ),
            )
        if has_floor:
            schema[vol.Required(FLOOR_KEY, default=defaults.get(FLOOR_KEY, False))] = (
                bool
            )
        schema[vol.Required("confirm", default=False)] = bool
        return self.async_show_form(
            step_id="edit_contract", data_schema=vol.Schema(schema), errors=errors
        )
