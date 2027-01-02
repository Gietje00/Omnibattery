"""Read-only planning view and one confirmed action to change the whole fleet."""

from copy import deepcopy

PREVIEW = "sensor.omni_tools_proefplanning"
MASTER = "switch.omnibattery_fleet_control"
SESSIONS = "select.omni_tools_proeflading"
PATH = "proefplanning"

SUMMARY = """{% set e = 'sensor.omni_tools_proefplanning' %}
{% set p = state_attr(e,'blocks') or [] %}
{% if p %}
**{{ p[0].action }}** tot {{ as_local(as_datetime(p[0].end)).strftime('%H:%M') }} in de {{ 'prijsproef' if state_attr(e,'with_prices') else 'P1-proef' }}.

{% if state_attr(e,'with_prices') %}Netladen in deze proef · **{{ state_attr(e,'grid_stored_kwh') }} kWh** opgeslagen.
{% else %}Nog geen volledige inkoopprijzen voor de prijsproef.{% endif %}

Bereik · {{ as_local(as_datetime(state_attr(e,'generated'))).strftime('%d-%m %H:%M') }} – {{ as_local(as_datetime(state_attr(e,'until'))).strftime('%d-%m %H:%M') }}.
{% else %}{{ state_attr(e,'reason') or 'Wacht op de meetgegevens en de kwartierprognose.' }}{% endif %}

{% if is_state('switch.omnibattery_predictive_charging','off') %}Voorspellend laden staat uit. De accuschakelaar zet prijssturing niet aan.
{% elif is_state('switch.omnibattery_predictive_charging','on') %}Voorspellend laden staat aan. Het echte plan kan afwijken van de proef.
{% else %}De status van voorspellend laden is onbekend.{% endif %}"""

NOTES = """{% set e = 'sensor.omni_tools_proefplanning' %}
{% for w in state_attr(e,'warnings') or [] %}- {{ w | e }}
{% endfor %}
{% if state_attr(e,'profile_days') is number %}Bruikbare profieldagen · {{ state_attr(e,'profile_days') }}
{% endif %}
{% if state_attr(e,'with_prices') and not state_attr(e,'confirmed') %}Voorlopige opslag boven op de uurprijs inclusief btw · € {{ state_attr(e,'surcharge') }}/kWh.
{% endif %}

De simulatie verandert geen instellingen. Alle accu’s zijn samen gemodelleerd{% if state_attr(e,'efficiency') %} met {{ state_attr(e,'efficiency') }}% retourrendement{% endif %}. De verdeling over de fasen, lokale begrenzing en storingen kunnen de uitkomst veranderen."""

CONTROL = """{% set e='switch.omnibattery_fleet_control' %}
{% set units=state_attr(e,'batteries') or [] %}
{% if state_attr(e,'busy') %}**Bezig met schakelen…**
{% elif is_state(e,'on') %}**OmniBattery heeft de regeling.**
{% elif is_state(e,'off') %}**OmniBattery leest alleen uit.**
{% else %}**Overname of vrijgave onvolledig.** Controleer alle accu’s.{% endif %}
{% if state_attr(e,'last_error') %}

{{ state_attr(e,'last_error') | e }}{% endif %}

{% for b in units %}{{ b.name | e }} · {{ b.status | e }}

{% endfor %}De gezamenlijke knop verandert alleen de accubediening. Prijssturing en de laadpaal houden hun eigen instellingen."""

WINDOWS = """{% set e='sensor.omni_tools_proefplanning' %}
{% set rows=state_attr(e,'blocks') or [] %}
{% if rows %}**{{ state_attr(e,'start_soc') }}%** bij de start · {{ 'Prijsproef' if state_attr(e,'with_prices') else 'P1-proef' }}

| Periode | Actie | Eindstand |
| :-- | :-- | --: |
{% for r in rows %}| {{ as_local(as_datetime(r.start)).strftime('%H:%M') }}–{{ as_local(as_datetime(r.end)).strftime('%H:%M') }} | {{ r.action }} | {{ r.soc if r.soc is not none else r.p1 }}% |
{% endfor %}
{% else %}Geen actuele proef beschikbaar.{% endif %}"""

HOURS = """{% set e='sensor.omni_tools_proefplanning' %}
{% set rows=state_attr(e,'hourly') or [] %}
{% if rows %}Accustand aan het einde van elk uur. De prijs is in cent per kWh.

| Tot | Alleen P1 | Prijsproef | ct/kWh |
| :-- | --: | --: | --: |
{% for r in rows %}| {{ as_local(as_datetime(r.end)).strftime('%H:%M') }} | {{ r.p1 }}% | {{ (r.soc|string ~ '%') if r.soc is not none else '–' }} | {{ (r.price*100)|round(2) if r.price is not none else '–' }} |
{% endfor %}
{% else %}Wacht op voldoende gegevens.{% endif %}"""

CAR = """{% set e='sensor.omni_tools_proefplanning' %}
{% set w=state_attr(e,'ev_window') %}
{% if w %}Voorbeeld · **{{ state_attr(e,'ev_target') }} kWh** extra van {{ as_local(as_datetime(w[0])).strftime('%H:%M') }} tot {{ as_local(as_datetime(w[1])).strftime('%H:%M') }}.

{% if state_attr(e,'ev_grid_only') %}**Auto uit het net** · De thuisaccu’s leveren tijdens dit blok geen stroom in de prijsproef.
{% else %}Bekijk de acties tijdens het laadblok. Hoeveel de auto precies uit het net krijgt, is in deze proef niet apart vast te stellen.
{% endif %}
Bij alleen P1-regeling kunnen de thuisaccu’s ook de auto voeden. Voor een afzonderlijke uitsluiting is de vermogensmeting van de laadpaal nodig.

{% else %}Kies een extra laadsessie om de invloed op de thuisaccu’s te zien.
{% endif %}De gekozen hoeveelheid telt boven op het verwachte verbruik en wordt na een herstart gewist."""

RAW = """Deze tabel is de oorspronkelijke prognose van OmniBattery. Bij uitgeschakelde prijssturing is dit een schatting zonder prijsopdrachten. [Vergelijk beide scenario’s in de proefplanning](/dashboard-omnibattery/proefplanning)."""


def _md(title, content):
    return {"type": "markdown", "title": title, "content": content}


def _conditional(entity, states, card):
    return {
        "type": "conditional",
        "conditions": [{"condition": "state", "entity": entity, "state": states}],
        "card": card,
    }


def _button(enable):
    verb = "aan" if enable else "uit"
    return _conditional(
        MASTER,
        ["off"] if enable else ["on", "unknown"],
        {
            "type": "button",
            "name": f"OmniBattery {verb} voor alle accu’s",
            "show_state": False,
            "icon": "mdi:power",
            "tap_action": {
                "action": "perform-action",
                "perform_action": "switch.turn_on" if enable else "switch.turn_off",
                "target": {"entity_id": MASTER},
                "confirmation": {
                    "text": "Alle accu’s door OmniBattery laten regelen? Dit kan direct laden of ontladen."
                    if enable
                    else "Alle accu’s teruggeven aan hun eigen regeling? Controleer daarna de terugmelding."
                },
            },
            "hold_action": {"action": "none"},
            "double_tap_action": {"action": "none"},
        },
    )


def add_preview(cfg):
    """Add missing cards only. Preserve custom views, device controls and existing IDs."""
    views = cfg.get("views", [])
    info = {v.get("path"): v for v in views if isinstance(v, dict)}
    # When a managed overview already has the group controls but no trial
    # tab, the owner chose the compact dashboard. Keep it across upgrades.
    if PATH not in info and any(
        item.get("card", {}).get("title") == "Accuregeling"
        for section in info.get("omni-accus", {}).get("sections", [])
        for item in section.get("cards", [])
        if isinstance(item, dict)
    ):
        return cfg
    if (
        PATH in info
        or not {"overzicht", "vandaag", "morgen", "omni-accus"} <= info.keys()
    ):
        return cfg
    if not all(info[p].get("sections") for p in ("overzicht", "morgen", "omni-accus")):
        return cfg
    overview = info["overzicht"]["sections"][0].setdefault("cards", [])
    link = {
        "type": "button",
        "icon": "mdi:chart-timeline-variant",
        "name": "Proefplanning openen",
        "tap_action": {
            "action": "navigate",
            "navigation_path": "/dashboard-omnibattery/proefplanning",
        },
        "show_state": False,
    }
    for i, card in enumerate(overview):
        if card.get("title") == "Laadplanning" and card.get("entities") == [
            "sensor.omni_laadplanning_status"
        ]:
            overview[i] = _conditional(
                "switch.omnibattery_predictive_charging", ["on"], card
            )
        if (
            card.get("name") == "Laadplanning herberekenen"
            and card.get("type") == "button"
        ):
            overview[i] = _conditional(
                "switch.omnibattery_predictive_charging", ["on"], card
            )
    overview[0:0] = [_md("Proefplanning · zonder bediening", SUMMARY), link]
    tomorrow = info["morgen"]["sections"][0]["cards"]
    for c in tomorrow:
        if c.get("title") == "Prognose" and c.get("entities") == [
            "sensor.omni_archief_zonnefallback",
            "sensor.omni_laadplanning_status",
        ]:
            c["entities"][1] = {
                "type": "conditional",
                "conditions": [
                    {
                        "condition": "state",
                        "entity": "switch.omnibattery_predictive_charging",
                        "state": "on",
                    }
                ],
                "row": {"entity": "sensor.omni_laadplanning_status"},
            }
    tomorrow.insert(0, _md("Wat toont deze tabel?", RAW))
    group = [
        _conditional(MASTER, ["on", "off", "unknown"], _md("Accuregeling", CONTROL)),
        _button(True),
        _button(False),
    ]
    info["omni-accus"]["sections"][0]["cards"][0:0] = group
    selector = {
        "type": "entities",
        "show_header_toggle": False,
        "entities": [{"entity": SESSIONS, "name": "Extra autolading"}],
    }
    car = {"type": "vertical-stack", "cards": [selector, _md("Voorbeeld · auto", CAR)]}
    columns = [
        [
            _md("Proef · zonder bediening", SUMMARY),
            _conditional(
                SESSIONS, ["Geen extra lading", "8 kWh", "10 kWh", "12 kWh"], car
            ),
            _md("Wat zouden de accu’s doen?", WINDOWS),
            _md("Bronnen en aannames", NOTES),
        ],
        [
            _md("Accustand per uur", HOURS),
            _md(
                "Komende zes uur per kwartier",
                HOURS.replace("'hourly'", "'intervals'")
                .replace("for r in rows", "for r in rows[:24]")
                .replace("elk uur", "elk kwartier"),
            ),
        ],
    ]
    views.insert(
        2,
        {
            "type": "sections",
            "max_columns": 2,
            "title": "Proefplanning",
            "path": PATH,
            "icon": "mdi:chart-timeline-variant",
            "sections": [{"type": "grid", "cards": c} for c in columns],
        },
    )
    return cfg


def bind_entities(cfg, ids):
    """Resolve registry-renamed preview and fleet controls in the new cards only."""

    def bind(v):
        if isinstance(v, str):
            for source, entity in ids.items():
                v = v.replace(source, entity)
            return v
        if isinstance(v, dict):
            return {k: bind(w) for k, w in v.items()}
        if isinstance(v, list):
            return [bind(w) for w in v]
        return v

    for v in cfg["views"]:
        if v.get("path") not in (PATH, "omni-accus", "overzicht", "virtueel"):
            continue
        for sec in v.get("sections", []):
            for i, card in enumerate(sec.get("cards", [])):
                if any(key in str(card) for key in ids):
                    sec["cards"][i] = bind(deepcopy(card))
    return cfg
