"""Native Home Assistant Markdown cards. All power figures are instantaneous."""

FLEET = """{% set e = 'sensor.omni_tools_accus' %}
{% set rows = state_attr(e, 'batteries') or [] %}
{% set total = state_attr(e, 'capacity_kwh') %}
{% if rows %}**{{ states(e) }}** · {{ (total|string + ' kWh') if total is not none else 'capaciteit onvolledig' }}

| Accu | Fase | SOC | AC |
| :-- | :-- | --: | --: |
{% for b in rows %}| {{ b.name | e }} · {{ b.brand | e }} {{ b.model | e }} | {{ b.phase }} | {{ b.soc|string + ' %' if b.soc is not none else ('–' if b.online else 'offline') }} | {{ b.ac_w|string + ' W' if b.ac_w is not none else '–' }} |
{% endfor %}
Positief is laden, negatief is ontladen.
{% else %}Voeg de accu’s toe in OmniBattery en controleer hun verbinding.{% endif %}

Contract · {{ state_attr(e,'contract') or 'handmatige tarieven' }}"""

PHASES = """{% set rows = state_attr('sensor.omni_tools_accus', 'phases') or [] %}
{% if rows %}| Fase | Stroom | Grens | Marge |
| :-- | --: | --: | --: |
{% for p in rows %}| {{ p.phase }} | {{ p.current_a|string + ' A' if p.current_a is not none else 'geen meting' }} | {{ p.limit_a or '–' }} | {{ p.margin_a|string + ' A' if p.margin_a is not none else '–' }} |
{% endfor %}
Marge = ingestelde grens min de absolute netstroom. Controleer ontbrekende en verouderde metingen. De lokale beveiliging blijft nodig.
{% else %}Configureer de fasen en stroommetingen in OmniBattery.{% endif %}"""

METERS = """{% set e = 'sensor.omnibattery_laadregie' %}
{% if state_attr(e,'ct_configured') %}
{% if state_attr(e,'mismatch') %}**Waarschuwing · de netmeters wijken af.** Controleer richting en meetpunt.
{% elif state_attr(e,'fallback') %}**Reservemeter actief.** Controleer de primaire meter.
{% elif state_attr(e,'qualified') %}De metingen komen overeen.
{% else %}Nog onvoldoende recente, vergelijkbare metingen.{% endif %}

{% for key,label in [('primary_w','Primair'),('ct_w','Tweede meter'),('delta_w','Verschil')] %}
{{ label }} · {{ state_attr(e,key)|string + ' W' if state_attr(e,key) is not none else '–' }}
{% endfor %}

Actief · {{ state_attr(e,'grid_source') | e }}
{% else %}De tweede netmeter is optioneel. Koppel alleen een onafhankelijk gemeten netvermogen.{% endif %}"""

EV = """{% set e = 'sensor.omnibattery_laadregie' %}
{% if state_attr(e,'mode') %}**{{ states(e) }}**

{{ 'Simulatie zonder bediening' if state_attr(e,'mode') == 'shadow' else 'Automatische bediening' }} · {{ state_attr(e,'vehicle_phases') | upper }} · {{ state_attr(e,'power_w')|string + ' W' if state_attr(e,'power_w') is not none else 'vermogen onbekend' }}

{% if state_attr(e,'departure') %}Vertrek {{ as_local(as_datetime(state_attr(e,'departure'))).strftime('%d-%m %H:%M') }} · voorrang {{ 'auto' if state_attr(e,'priority') == 'car' else 'thuisaccu' }}

**{{ state_attr(e,'energy_kwh') }} / {{ state_attr(e,'target_kwh') }} kWh** aan de laadpaal · nog {{ state_attr(e,'remaining_kwh') }} kWh
{% if state_attr(e,'shortfall_kwh') %}

Onvoldoende geplande tijd voor **{{ state_attr(e,'shortfall_kwh') }} kWh**.
{% endif %}{% if not state_attr(e,'complete_prices') %}

Nog niet alle tarieven zijn bekend.
{% endif %}{% if state_attr(e,'gap') or state_attr(e,'unpriced_kwh') %}

Onvolledige meting of prijs. Kosten zijn gedeeltelijk.
{% endif %}

Gemeten verbruik tegen inkooptarief · € {{ state_attr(e,'estimated_cost') }}
{% if state_attr(e,'cost_remaining') is not none %}

Resterende planning · € {{ state_attr(e,'cost_remaining') }}
{% endif %}{% if state_attr(e,'saving_estimate') is not none %}

Geschat voordeel t.o.v. direct laden binnen het venster · € {{ state_attr(e,'saving_estimate') }}
{% endif %}

Dit is een prijsvergelijking. Eigen zonnestroom, laadverliezen en het werkelijke aandeel netstroom kunnen de kosten veranderen.
{% endif %}{% else %}Kies in OmniBattery de optie voor de laadpaal. Start met de schaduwmodus om de planning te beoordelen.{% endif %}"""

SLOTS = """{% set rows = state_attr('sensor.omnibattery_laadregie','slots') or [] %}
{% if rows %}| Start | Einde | €/kWh |
| :-- | :-- | --: |
{% for r in rows %}| {{ as_local(as_datetime(r.start)).strftime('%d-%m %H:%M') }} | {{ as_local(as_datetime(r.end)).strftime('%H:%M') }} | {{ r.price if r.price is not none else 'onbekend' }} |
{% endfor %}
Het laatste blok kan eerder eindigen zodra het laaddoel is bereikt.
{% else %}Geen geplande laadblokken.{% endif %}"""

HISTORY = """{% set rows = state_attr('sensor.omnibattery_laadregie','last_sessions') or [] %}
{% if rows %}| Aangesloten | kWh | Kostenindicatie |
| :-- | --: | --: |
{% for r in rows | reverse %}| {{ as_local(as_datetime(r.started)).strftime('%d-%m %H:%M') }} | {{ r.energy | round(2) }} | {{ 'onvolledig' if r.gap or r.unpriced else '€ ' + r.cost|round(2)|string }} |
{% endfor %}{% else %}Geen afgeronde sessies.{% endif %}"""


def add_site_views(views):
    for path, title, icon, pairs in (
        (
            "omni-accus",
            "Accu’s en fasen",
            "mdi:battery-multiple",
            (("Accu’s", FLEET), ("Netaansluiting", PHASES), ("Netmeters", METERS)),
        ),
        (
            "omni-auto",
            "Auto",
            "mdi:ev-station",
            (("Laadsessie", EV), ("Laadblokken", SLOTS), ("Laatste sessies", HISTORY)),
        ),
    ):
        if any(v.get("path") == path for v in views):
            continue
        cards = [
            {"type": "markdown", "title": label, "content": template}
            for label, template in pairs
        ]
        index = next(
            (i for i, v in enumerate(views) if v.get("path") == "stroomstoring"),
            len(views),
        )
        views.insert(
            index,
            {
                "title": title,
                "path": path,
                "icon": icon,
                "type": "sections",
                "max_columns": 2,
                "sections": [
                    {"type": "grid", "cards": [cards[0], cards[2]]},
                    {"type": "grid", "cards": [cards[1]]},
                ],
            },
        )
