"""Explicit opt-in and native entity selectors for user-owned HA scripts."""

import voluptuous as vol
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig


def schema(opt):
    def optional(key, validator):
        return (
            vol.Optional(key, default=opt[key]) if opt.get(key) else vol.Optional(key),
            validator,
        )

    entries = dict(
        [
            (
                vol.Required(
                    "outage_enabled", default=opt.get("outage_enabled", False)
                ),
                bool,
            ),
            optional(
                "outage_source",
                EntitySelector(EntitySelectorConfig(domain="binary_sensor")),
            ),
            (
                vol.Required("outage_when", default=opt.get("outage_when", "off")),
                vol.In({"off": "Uit = stroomstoring", "on": "Aan = stroomstoring"}),
            ),
            (
                vol.Required("outage_delay", default=opt.get("outage_delay", 5)),
                vol.All(vol.Coerce(int), vol.Range(min=2, max=120)),
            ),
            (
                vol.Required(
                    "outage_recovery_delay",
                    default=opt.get("outage_recovery_delay", 60),
                ),
                vol.All(vol.Coerce(int), vol.Range(min=10, max=600)),
            ),
            optional(
                "outage_load", EntitySelector(EntitySelectorConfig(domain="sensor"))
            ),
        ]
    )
    for i, default in ((1, 50), (2, 25), (3, 15)):
        entries[
            vol.Required(
                "outage_level" + str(i),
                default=opt.get("outage_level" + str(i), default),
            )
        ] = vol.All(vol.Coerce(int), vol.Range(min=1, max=99))
    for phase in ("start", "level1", "level2", "level3", "recovery"):
        key, validator = optional(
            "outage_script_" + phase,
            EntitySelector(EntitySelectorConfig(domain="script")),
        )
        entries[key] = validator
    return vol.Schema(entries)


def valid(data):
    source = data.get("outage_source")
    return (
        not data.get("outage_enabled")
        or (
            source
            and source.startswith("binary_sensor.")
            and source != "binary_sensor.omni_tools_stroomstoring"
        )
    ) and 0 < data["outage_level3"] < data["outage_level2"] < data[
        "outage_level1"
    ] < 100
