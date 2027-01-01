"""Options for the optional charger and an independent net meter."""

from __future__ import annotations

from datetime import datetime

import voluptuous as vol
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    TimeSelector,
)

from .const import PHASE_CONFIG
from .site_plan import PHASE_CHOICES, next_window, value

RATIO = {
    "power": ("sensor", "actual_charging_power"),
    "plug": ("binary_sensor", "vehicle_connected"),
    "switch": ("switch", "charging_switch"),
}


def ratio_candidates(hass):
    """Use registry IDs so renamed entities keep working. Never pick among two devices."""
    devices = {}
    for item in er.async_get(hass).entities.values():
        if item.platform != "ratio" or not item.device_id or item.disabled_by:
            continue
        for key, (domain, suffix) in RATIO.items():
            if item.domain == domain and item.unique_id.endswith("_" + suffix):
                devices.setdefault(item.device_id, {})[key] = item.entity_id
    return list(devices.values())


def set_exclusion(devices, prefs):
    result = [d for d in devices if not d.get("site_managed") or not valid_exclusion(d)]
    if prefs["mode"] != "auto":
        return result
    matches = [d for d in result if d.get("power_sensor") == prefs["power"]]
    if matches:
        if len(matches) != 1 or not valid_exclusion(matches[0]):
            raise ValueError("conflict")
    elif len(result) >= 4:
        raise ValueError("conflict")
    else:
        result.append(
            dict(
                power_sensor=prefs["power"],
                enabled=True,
                included_in_consumption=True,
                is_ev_charger=True,
                exclusion_pct=100,
                site_managed=True,
            )
        )
    return result


def valid_exclusion(d):
    return (
        d.get("enabled", True)
        and d.get("included_in_consumption", True)
        and not d.get("ev_charger_no_telemetry")
        and not d.get("dynamic_power_control")
        and not d.get("cover_home_when_active")
        and value(d.get("exclusion_pct", 100)) == 100
    )


def validate_site(hass, config, prefs):
    if prefs["mode"] == "off":
        return {}
    errors = {}
    for key in ("power", "plug"):
        if not prefs.get(key) or not hass.states.get(prefs[key]):
            errors[key] = "site_source"
    if "power" not in errors:
        if hass.states.get(prefs["power"]).attributes.get("unit_of_measurement") != "W":
            errors["power"] = "site_source"
    if prefs.get("price"):
        price = hass.states.get(prefs["price"])
        if not price or price.attributes.get("unit_of_measurement") not in (
            "EUR/kWh",
            "€/kWh",
        ):
            errors["price"] = "site_source"
    try:
        next_window(datetime.now().astimezone(), prefs["start"], prefs["departure"])
    except (ValueError, TypeError):
        errors["departure"] = "site_window"
    if not value(prefs["amps"]) or not value(prefs["target"]):
        errors["base"] = "site_source"
    if prefs["mode"] == "auto":
        if not prefs.get("confirm"):
            errors["confirm"] = "site_confirm"
        if not any(
            all(d.get(k) and d[k] == prefs.get(k) for k in RATIO)
            for d in ratio_candidates(hass)
        ):
            errors["switch"] = "site_ratio"
        wanted = set(prefs["phases"].split("+"))
        wanted.update(b.get("battery_phase") for b in config.get("batteries", []))
        if (
            not config.get("batteries")
            or not config.get("three_phase_enabled")
            or any(
                p not in PHASE_CONFIG or not all(config.get(k) for k in PHASE_CONFIG[p])
                for p in wanted
            )
        ):
            errors["base"] = "site_phases"
        elif len({config[PHASE_CONFIG[p][0]] for p in wanted}) != len(wanted):
            errors["base"] = "site_phases"
        if not errors:
            try:
                set_exclusion(config.get("excluded_devices", []), prefs)
            except ValueError:
                errors["power"] = "site_exclusion"
    return errors


def optional(key, opts):
    return vol.Optional(key, default=opts[key]) if opts.get(key) else vol.Optional(key)


class SiteOptions:
    async def async_step_site_vehicle(self, user_input=None):
        config = self.config_entry.data
        prefs = config.get("site_vehicle", {})
        devices = ratio_candidates(self.hass)
        defaults = {**(devices[0] if len(devices) == 1 else {}), **prefs}
        errors = {}
        if user_input is not None:
            errors = validate_site(self.hass, config, user_input)
            if not errors:
                self.config_data["site_vehicle"] = user_input
                self.config_data["excluded_devices"] = set_exclusion(
                    config.get("excluded_devices", []), user_input
                )
                return await self._save_and_finish()
            defaults = user_input
        schema = {
            vol.Required("mode", default=defaults.get("mode", "shadow")): vol.In(
                ["off", "shadow", "auto"]
            ),
            **{
                optional(key, defaults): EntitySelector(
                    EntitySelectorConfig(
                        domain=domain,
                        **({"integration": "ratio"} if key == "switch" else {}),
                    )
                )
                for key, (domain, _) in RATIO.items()
            },
            optional("price", defaults): EntitySelector(
                EntitySelectorConfig(domain="sensor")
            ),
            vol.Required("phases", default=defaults.get("phases", "l1")): vol.In(
                list(PHASE_CHOICES)
            ),
            vol.Required("amps", default=defaults.get("amps", 16)): vol.All(
                vol.Coerce(int), vol.Range(min=6, max=32)
            ),
            vol.Required("target", default=defaults.get("target", 10.0)): vol.All(
                vol.Coerce(float), vol.Range(min=0.1, max=150)
            ),
            vol.Required(
                "start", default=defaults.get("start", "22:00:00")
            ): TimeSelector(),
            vol.Required(
                "departure", default=defaults.get("departure", "07:00:00")
            ): TimeSelector(),
            vol.Required("priority", default=defaults.get("priority", "car")): vol.In(
                ["car", "battery"]
            ),
            vol.Required("solar", default=defaults.get("solar", False)): bool,
            vol.Required("late", default=defaults.get("late", False)): bool,
            vol.Required("confirm", default=False): bool,
        }
        return self.async_show_form(
            step_id="site_vehicle", data_schema=vol.Schema(schema), errors=errors
        )

    async def async_step_site_meter(self, user_input=None):
        config = self.config_entry.data
        prefs = config.get("site_meter", {})
        errors = {}
        if user_input is not None:
            prefs = user_input
            if prefs["mode"] != "off":
                meter = prefs.get("meter")
                state = self.hass.states.get(meter) if meter else None
                if (
                    not state
                    or meter
                    in (
                        config.get("consumption_sensor"),
                        config.get("offgrid_power_sensor"),
                    )
                    or state.attributes.get("unit_of_measurement") not in ("W", "kW")
                ):
                    errors["meter"] = "site_source"
                if prefs["mode"] == "fallback" and not prefs.get("confirm"):
                    errors["confirm"] = "site_confirm"
            if not errors:
                self.config_data["site_meter"] = prefs
                return await self._save_and_finish()
        return self.async_show_form(
            step_id="site_meter",
            data_schema=vol.Schema(
                {
                    vol.Required("mode", default=prefs.get("mode", "off")): vol.In(
                        ["off", "compare", "fallback"]
                    ),
                    optional("meter", prefs): EntitySelector(
                        EntitySelectorConfig(domain="sensor")
                    ),
                    vol.Required("invert", default=prefs.get("invert", False)): bool,
                    vol.Required(
                        "tolerance", default=prefs.get("tolerance", 300)
                    ): vol.All(vol.Coerce(int), vol.Range(min=50, max=1000)),
                    vol.Required("confirm", default=False): bool,
                }
            ),
            errors=errors,
        )
