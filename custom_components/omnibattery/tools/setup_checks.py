"""Read-only readiness checks shared by dashboard, assistant and diagnostics."""

from datetime import datetime
from zoneinfo import ZoneInfo

from .checks import numeric, validate_day

SOURCES = {
    "price": ("sensor.meterkast_dynamische_stroomprijs", ("€/kWh", "EUR/kWh")),
    "grid": ("sensor.p1_meter_vermogen", ("W", "kW")),
    "load": ("sensor.omnibattery_home_consumption", ("W", "kW")),
    "pv": ("sensor.kwh_meter_productievermogen", ("W", "kW")),
    "stock": ("sensor.omnibattery_system_stored_energy", ("Wh", "kWh")),
}


def source_id(hass, key):
    s = hass.states.get("input_text.omni_tools_" + key + "_source")
    return s.state if s and s.state.startswith("sensor.") else SOURCES[key][0]


def checks(hass):
    out = []

    def add(key, label, ok, detail, required=True):
        out.append(
            {
                "key": key,
                "label": label,
                "ok": bool(ok),
                "detail": detail,
                "required": required,
            }
        )

    def state(entity):
        return hass.states.get(entity)

    def present(entity):
        return state(entity) is not None

    def usable(entity):
        return present(entity) and state(entity).state not in ("unknown", "unavailable")

    add(
        "omni",
        "Originele OmniBattery",
        usable("sensor.omnibattery_system_soc"),
        "Accu-SOC beschikbaar"
        if usable("sensor.omnibattery_system_soc")
        else "Installeer/configureer OmniBattery eerst.",
    )
    helpers = [
        "input_number.omni_allin_opslag",
        "input_number.omni_archief_buy",
        "input_text.omni_tools_price_source",
        "sensor.omnibattery_kosten_logboek",
    ]
    add(
        "packages",
        "Packages en helpers",
        all(present(x) for x in helpers),
        "Ontbreekt: " + ", ".join(x for x in helpers if not present(x))
        if not all(present(x) for x in helpers)
        else "Aanwezig",
    )
    confirmed = hass.states.is_state("input_boolean.omni_tools_config_confirmed", "on")
    add(
        "confirmed",
        "Contract en bronnen bevestigd",
        confirmed,
        "Contract en bronnen zijn bevestigd."
        if confirmed
        else "Controleer je bronnen en tarieven en bevestig ze in Beheer.",
    )
    add(
        "status",
        "Live beheersensoren",
        all(
            present("sensor.omni_tools_" + k)
            for k in ("actie", "stappenplan", "geschiedenis")
        ),
        "Actie, stappenplan en geschiedenis moeten geregistreerd zijn.",
    )
    for key, (default, units) in SOURCES.items():
        entity = source_id(hass, key)
        s = state(entity)
        ok = (
            s is not None
            and numeric(s.state) is not None
            and s.attributes.get("unit_of_measurement") in units
        )
        # Some integrations omit the price unit in attributes but publish unit=kWh.
        if (
            key == "price"
            and s
            and numeric(s.state) is not None
            and s.attributes.get("price_in_cents") is False
            and s.attributes.get("unit") == "kWh"
        ):
            ok = True
        add(
            key,
            {
                "price": "Dynamische prijsbron",
                "grid": "P1-netvermogen",
                "load": "Huisverbruik",
                "pv": "Zonneproductie",
                "stock": "Accuvoorraad",
            }[key],
            ok,
            entity
            + " · "
            + ("bruikbaar" if ok else "Kies een geldige bron met " + "/".join(units)),
        )
    zone = ZoneInfo(hass.config.time_zone or "Europe/Amsterdam")
    day = datetime.now(zone).date()
    prices = []
    for entity in (
        "sensor.omnibattery_inkoopprijs",
        "sensor.omnibattery_terugleverprijs",
    ):
        s = state(entity)
        prices.append(
            usable(entity)
            and s.attributes.get("unit_of_measurement") in ("€/kWh", "EUR/kWh")
            and validate_day(s.attributes.get("raw_today"), day, zone)["complete"]
        )
    add(
        "tariffs",
        "Vandaag: tarieven",
        all(prices),
        "Voor elk kwartier zijn de inkoopprijs en terugleververgoeding bekend."
        if all(prices)
        else "Volledige inkoop- en terugleverkwartieren nodig.",
    )
    arc = state("sensor.omni_archief_status")
    add(
        "archive",
        "Kostenarchief",
        arc is not None
        and arc.state
        in ("ok", "meetgaten aanwezig", "geen oude logboekhistorie gevonden")
        and bool(arc.attributes.get("samples")),
        "Historische meetgaten blokkeren installatie niet; actuele registratie wel.",
    )
    button = state("button.omnibattery_reevaluate_dynamic_pricing")
    add(
        "planning",
        "Laadplanning",
        button is not None
        and button.state != "unavailable"
        and usable("sensor.omni_laadplanning_status"),
        "Een nog nooit ingedrukte knop mag unknown zijn.",
    )
    entries = hass.config_entries.async_entries("omnibattery")
    configured = any(
        (
            e.options.get("price_sensor", e.data.get("price_sensor"))
            == "sensor.omnibattery_inkoopprijs"
            and e.options.get("export_price_sensor", e.data.get("export_price_sensor"))
            == "sensor.omnibattery_terugleverprijs"
        )
        for e in entries
    )
    add(
        "upstream",
        "OmniBattery prijsinstellingen",
        configured,
        "Controleer in originele OmniBattery of beide all-in tariefsensoren gekoppeld zijn. Tools past deze instellingen niet aan.",
        False,
    )
    compat = state("sensor.omni_archief_compatibiliteit")
    add(
        "timeline_contract",
        "OmniBattery tijdlijncompatibiliteit",
        compat is not None and compat.state == "ok",
        (
            "Versie "
            + str(compat.attributes.get("omnibattery_version") or "onbekend")
            + " · "
            + str(compat.state)
        )
        if compat
        else "Wacht op archiefcontrole.",
        False,
    )
    add(
        "outage",
        "Stroomstoring",
        usable("binary_sensor.omni_tools_stroomstoring"),
        "Optioneel: stel een betrouwbare lokale netstatussensor in.",
        False,
    )
    return out
