"""Standard sections dashboard. Keep device details and tariffs installation specific."""

from copy import deepcopy

if __package__:
    from . import dashboard_charts as graph
    from .dashboard_live import REPLACEMENT
    from .dashboard_preview import SUMMARY, _button, _conditional
    from .dashboard_site import FLEET, METERS, PHASES
    from .dashboard_v3 import (
        action,
        add_learning_guard,
        entities,
        export_floor_row,
        heading,
        link,
        markdown,
        native_dashboard,
        section,
        upgrade_contract_card,
    )
else:
    import dashboard_charts as graph
    from dashboard_live import REPLACEMENT
    from dashboard_preview import SUMMARY, _button, _conditional
    from dashboard_site import FLEET, METERS, PHASES
    from dashboard_v3 import (
        action,
        add_learning_guard,
        entities,
        export_floor_row,
        heading,
        link,
        markdown,
        native_dashboard,
        section,
        upgrade_contract_card,
    )

PREDICT = "switch.omnibattery_predictive_charging"
RESERVE = "binary_sensor.omnibattery_discharge_reserve_status"
STATUS = "sensor.omni_laadplanning_status"
PREVIEW_PATH = "/dashboard-omnibattery/proefplanning"
MISSING = "Grafieken installeren"
HEADER = (
    """{% set e='sensor.omni_tools_accus' %}
{% set rows=state_attr(e,'batteries') or [] %}
{% set total=state_attr(e,'capacity_kwh') %}
{% set brands=rows | map(attribute='brand') | unique | list %}
{% set models=rows | map(attribute='model') | unique | list %}
## {{ brands[0]|title|e if brands|length == 1 else 'OmniBattery' }} Energiecentrum

**OmniBattery{% if rows %} · {{ rows|length }} × {{ models[0]|e if models|length==1 and models[0] else 'thuisaccu' }}{% endif %}{% if total is number %} · {{ total|string|replace('.',',') }} kWh{% endif %}**

"""
    + REPLACEMENT
    + """

Accu **{{ states('sensor.omnibattery_system_soc') if is_number(states('sensor.omnibattery_system_soc')) else '–' }}%** · Alarm **{{ states('sensor.omnibattery_alarm_status') if has_value('sensor.omnibattery_alarm_status') else 'onbekend' }}**

{% set reserve='binary_sensor.omnibattery_discharge_reserve_status' %}
Ontlaadreserve **{{ 'actief' if is_state(reserve,'on') else 'niet actief' if is_state(reserve,'off') else 'onbekend' }}**{% if r %} · {{ r|e }}{% endif %}{% if state_attr(reserve,'reserve_soc_pct') is number %} · {{ state_attr(reserve,'reserve_soc_pct') }}%{% endif %}
{% set loss=states('sensor.omnibattery_non_responsive_batteries') %}
{% if loss not in ['None','none','unknown','unavailable','0',''] %}⚠️ Verbinding · {{ loss|e }}{% endif %}

{% set control='switch.omnibattery_fleet_control' %}
{% if is_state(control,'off') %}**OmniBattery leest alleen uit.** De accu’s kunnen zelf laden of ontladen.
{% elif is_state(control,'on') %}**OmniBattery regelt de accu’s.**
{% elif is_state(control,'unknown') %}Controleer de regelstatus per accu op [Accu’s en fasen](/dashboard-omnibattery/omni-accus).{% endif %}"""
)

PLAN = """{% set t='sensor.omnibattery_daily_operation_timeline' %}
{% if state_attr(t,'stale') or not state_attr(t,'operations') %}**Geen actuele kwartierprognose.** Controleer de [meetgegevens](/dashboard-omnibattery/diagnostiek).
{% elif not is_state('switch.omnibattery_predictive_charging','on') %}De grafieken tonen de basisprognose. Voorspellend laden is uit of niet beschikbaar.
{% else %}De grafieken tonen de prognose van de actieve planner.{% endif %}

[Vergelijk P1 en prijssturing in de proefplanning](/dashboard-omnibattery/proefplanning). Lege stukken betekenen dat gegevens ontbreken."""

WINDOWS = """{% set e='binary_sensor.omnibattery_predictive_charging_active' %}
{% set slots=state_attr(e,'selected_hours') or [] %}
{% set targets=state_attr(e,'slot_energy_targets_kwh') or {} %}
{% set evaluated=as_datetime(state_attr(e,'evaluation_time'),none) %}
{% if not is_state('switch.omnibattery_predictive_charging','on') %}Voorspellend laden is uit of niet beschikbaar. [Bekijk de proefplanning](/dashboard-omnibattery/proefplanning).
{% elif slots %}| Datum | Tijd | Planprijs / kWh | Energie |
| :-- | :-- | --: | --: |
{% for x in slots %}{% set t=as_datetime(x.get('start'),none) %}{% set u=as_datetime(x.get('end'),none) %}
{%- if t and u %}| {{ as_local(t).strftime('%d-%m') }} | {{ as_local(t).strftime('%H:%M') }}–{{ as_local(u).strftime('%H:%M') }} | {{ '€ %.5f'|format(x.price|float) if is_number(x.get('price')) else '–' }} | {{ targets.get(x.start ~ '/' ~ x.end,'–') }} kWh |
{% endif %}{% endfor %}
{% else %}Geen netlaadvensters gepubliceerd.{% endif %}

Laatste plan · {{ as_local(evaluated).strftime('%d-%m %H:%M') if evaluated else 'Onbekend' }}
{% if state_attr(e,'cheaper_to_import_kwh') is number %}

Goedkoper rechtstreeks inkopen · **{{ state_attr(e,'cheaper_to_import_kwh') }} kWh**{% endif %}"""

FORECAST = """{% set e='sensor.omnibattery_daily_operation_timeline' %}
{% set f=state_attr(e,'forecast_info') or {} %}
{% set src=state_attr(e,'sources') or {} %}
{% set n=state_attr('sensor.omnibattery_expected_home_consumption_profile','total_profile_days') %}
{% if not has_value(e) or state_attr(e,'stale') %}**Wacht op een actuele prognose.**
{% else %}{{ f.get('message') or 'Wacht op de nieuwe tijdlijn.' }}{% if f.get('until') %} Laatste tijdstip · **{{ as_local(as_datetime(f.until)).strftime('%d-%m %H:%M') }}**.{% endif %}

{% if f.get('solar_tomorrow_kwh') is number %}Zon morgen in de prognose · **{{ f.solar_tomorrow_kwh | round(2) }} kWh**
{% elif src.get('solar_forecast') in [none,'zero_fallback','unavailable','none'] %}Geen bruikbare zonneprognose. De berekening gaat voorlopig uit van 0 kWh.
{% else %}Nog geen volledig dagtotaal voor zon.{% endif %}
{% if f.get('solar_sensor') %}

Zonnesensor · `{{ f.solar_sensor | e }}`{% endif %}

Verbruik · {{ 'eigen profiel' if src.get('consumption_forecast') in ['profile','learned'] else 'voorlopige schatting' }}{% if n is number %} · {{ n }} profieldagen{% endif %}.
{% endif %}"""

PRICES = """{% set s=states('input_text.omni_tools_price_source') %}
{% if not is_state('input_boolean.omni_tools_config_confirmed','on') %}**Contract nog niet bevestigd.** Alleen een voorlopige inkoopprijs is mogelijk bij een geschikte prijsbron. De terugleververgoeding blijft leeg.
{% elif not is_number(states('sensor.omnibattery_inkoopprijs')) or not is_number(states('sensor.omnibattery_terugleverprijs')) %}**Tariefsensor ontbreekt.** De grafiek gebruikt waar mogelijk een schatting uit de ingestelde bron en opslag.
{% else %}De lijnen gebruiken de contracttarieven. Ontbrekende blokken worden waar mogelijk berekend met de ingestelde bron en opslag.{% endif %}

{% if s.startswith('sensor.') %}Prijsbron · {{ s|e }} · {{ (state_attr(s,'raw_today') or [])|count }} blokken vandaag en {{ (state_attr(s,'raw_tomorrow') or [])|count }} morgen.{% else %}Stel eerst de prijsbron in via Beheer.{% endif %}"""

LIMITS = """{% set rows=state_attr('sensor.omni_tools_accus','batteries') or [] %}
{% if rows %}| Accu | Min. | Max. | Laden | Ontladen |
| :-- | --: | --: | --: | --: |
{% for b in rows %}| {{ b.name|e }} | {{ b.floor if b.floor is number else '–' }}% | {{ b.ceiling if b.ceiling is number else '–' }}% | {{ b.charge_w if b.charge_w is number else '–' }} W | {{ b.discharge_w if b.discharge_w is number else '–' }} W |
{% endfor %}
Wijzig de grenzen per accu via [OmniBattery](/omnibattery).{% else %}Wacht op de accu’s.{% endif %}"""

DETAILS = """{% for b in state_attr('sensor.omni_tools_accus','diagnostics') or [] %}
### {{ b.name | e }}

| Meting | Waarde |
| :-- | --: |
{% for r in b.rows %}| {{ r.name | e }} | {{ states(r.entity, with_unit=true) | e if has_value(r.entity) else '–' }} |
{% endfor %}
{% else %}Nog geen afzonderlijke accugegevens.{% endfor %}"""

DIAG = """{% set t='sensor.omnibattery_daily_operation_timeline' %}
{% set f=state_attr(t,'freshness') or {} %}
{% set src=state_attr(t,'sources') or {} %}
**Tijdlijn** · {{ f.get('state','Onbekend') }} · {{ state_attr(t,'snapshot_age_s')|default('–',true) }} s oud

Laatste fout · {{ state_attr(t,'last_error') or 'Geen' }}

Prognose na vandaag · {{ (state_attr(t,'extended_projection') or [])|count }} kwartieren · {{ (state_attr(t,'counts') or {}).get('unknown_cells','–') }} onbekend vandaag

Zon · {{ src.get('solar_actual') or 'Geen meting' }} · {{ src.get('solar_forecast') or 'Geen prognose' }}

{% if state_attr('sensor.omni_tools_zonnevermogen','night_corrected') %}De PV-meter meldt nog vermogen bij twee stille ingangen in het donker. Het overzicht toont de gecorrigeerde waarde.{% endif %}"""

COVERAGE = """{% set a='sensor.omni_archief_status' %}
{% set p=(state_attr(a,'periods') or {}).get('vandaag',{}) %}
**Gemeten** · {{ p.get('hours','–') }} uur · **Meetgat** · {{ p.get('missing_hours','–') }} uur.

{% if not is_state('input_boolean.omni_tools_config_confirmed','on') %}**De contractprijzen zijn nog niet bevestigd.** Gebruik deze bedragen alleen als indicatie.

{% endif %}De vier scenario’s vergelijken dezelfde meetperioden. Bij een meetgat begint de virtuele accu opnieuw op de minimumstand. De uitkomst is dan onzeker."""

ARCHIVE = """{% set a='sensor.omni_archief_status' %}
Eerste meting · {{ state_attr(a,'first') or 'Nog geen meting' }}

Laatste meting · {{ state_attr(a,'last') or '–' }}

Meetpunten · {{ state_attr(a,'samples') or 0 }} · {{ state_attr(a,'size_mb') or 0 }} MB

Import · {{ state_attr(a,'migration_error') or state_attr(a,'migration') or '–' }}

Laatste back-up · {{ state_attr(a,'backup') or 'Nog geen' }}

CSV · {{ state_attr(a,'export') or 'Nog geen' }}
{% for k,v in (state_attr(a,'periods') or {}).items() %}

**{{ k|capitalize }}** · {{ v.get('hours',0) }} uur gemeten · {{ v.get('missing_hours',0) }} uur meetgat · {{ v.get('resets',0) }} virtuele resets
{% endfor %}"""


def tile(entity, name, icon, color):
    return {
        "type": "tile",
        "entity": entity,
        "name": name,
        "icon": "mdi:" + icon,
        "color": color,
        "tap_action": {"action": "more-info"},
        "icon_tap_action": {"action": "more-info"},
    }


def tiles(*cards):
    return {
        "type": "grid",
        "columns": 2,
        "square": False,
        "cards": list(cards),
        "grid_options": {"columns": 12, "rows": "auto"},
    }


def options(title, rows):
    """Omit unsupported settings when a specific driver or price mode lacks an entity."""
    result = []
    for spec, label in rows:
        domain, key = spec.split(".", 1)
        eid = domain + ".omnibattery_" + key
        rule = {"condition": "state", "entity": eid}
        if domain in ("switch", "binary_sensor"):
            rule["state"] = ["on", "off"]
        elif key == "round_trip_efficiency":
            rule.update(condition="numeric_state", above=0)
        else:
            rule["state_not"] = ["unavailable", "unknown"]
        result.append(
            {
                "type": "conditional",
                "conditions": [rule],
                "row": {"entity": eid, "name": label},
            }
        )
    return entities(title, result)


def recalc():
    script = "script.omni_laadplanning_herberekenen"
    button = tile(script, "Herberekenen", "refresh", "blue")
    tap = {
        "action": "perform-action",
        "perform_action": "script.turn_on",
        "target": {"entity_id": script},
    }
    button.update(vertical=True, hide_state=True, tap_action=tap, icon_tap_action=tap)
    statuses = []
    for state, icon, color in (
        ("Berekenen…", "progress-clock", "orange"),
        ("Laatst berekend", "check-circle-outline", "green"),
        ("Niet bevestigd", "alert-circle-outline", "red"),
        ("Prijsdata ontbreekt", "alert-circle-outline", "orange"),
        ("Status onbekend", "clock-question-outline", "grey"),
    ):
        card = tile(STATUS, state, icon, color)
        card["vertical"] = True
        if state == "Berekenen…":
            card["hide_state"] = True
        else:
            card["state_content"] = "last_evaluation_local"
        statuses.append(
            _conditional(
                STATUS,
                ["Onbekend", "Niet beschikbaar", "unknown", "unavailable"]
                if state == "Status onbekend"
                else [state],
                card,
            )
        )
    return _conditional(
        PREDICT, ["on"], tiles(button, {"type": "vertical-stack", "cards": statuses})
    )


def _planning_tiles(*, legacy=False):
    """The reserve diagnostic only exists in the dynamic pricing mode."""
    reserve = tile(RESERVE, "Ontlaadreserve · status", "battery-lock", "orange")
    return tiles(
        tile(PREDICT, "Voorspellend laden", "calendar-clock", "amber"),
        reserve if legacy else _conditional(RESERVE, ["on", "off"], reserve),
    )


def _upgrade_planning_tiles(sections):
    """Only update the original two-tile group in a managed graphical overview."""
    original = _planning_tiles(legacy=True)
    for group in sections:
        cards = group.get("cards", [])
        for i, card in enumerate(cards):
            if card == original:
                cards[i] = _planning_tiles()
                return


def overview(install):
    live = tiles(
        tile(
            "sensor.omnibattery_system_soc", "Accupercentage", "battery-high", "green"
        ),
        tile(
            "sensor.omnibattery_system_stored_energy",
            "Energie in accu",
            "battery-check",
            "green",
        ),
        tile(
            "sensor.omnibattery_home_consumption",
            "Huisverbruik",
            "home-lightning-bolt",
            "blue",
        ),
        tile(
            "sensor.omni_tools_netvermogen",
            "Netafname / teruglevering",
            "transmission-tower",
            "orange",
        ),
        tile("sensor.omni_tools_accu_laden", "Accu laden", "battery-plus", "green"),
        tile(
            "sensor.omni_tools_accu_ontladen", "Accu ontladen", "battery-minus", "blue"
        ),
        tile(
            "sensor.omni_tools_zonnevermogen", "Zonnepanelen", "solar-power", "yellow"
        ),
        tile(graph.BUY, "Inkoopprijs all-in", "currency-eur", "purple"),
        tile(graph.SELL, "Terugleververgoeding", "cash-plus", "orange"),
    )
    energy = tiles(
        *[
            tile("sensor.omnibattery_" + key, label, icon, color)
            for key, label, icon, color in (
                ("daily_home_energy", "Huisverbruik", "home-lightning-bolt", "blue"),
                (
                    "daily_grid_import_energy",
                    "Netinkoop",
                    "transmission-tower-import",
                    "orange",
                ),
                (
                    "daily_grid_export_energy",
                    "Netexport",
                    "transmission-tower-export",
                    "yellow",
                ),
                ("system_daily_charging_energy", "Laden", "battery-plus", "green"),
                (
                    "system_daily_discharging_energy",
                    "Ontladen",
                    "battery-minus",
                    "blue",
                ),
                (
                    "expected_home_consumption_profile",
                    "Verbruiksraming",
                    "calendar-clock",
                    "purple",
                ),
            )
        ]
    )
    return [
        section(
            [
                install,
                markdown(HEADER),
                graph.actions(),
                markdown(PLAN),
                heading("Live energiestromen", "mdi:flash"),
                live,
                heading("Bediening", "mdi:gesture-tap-button"),
                _button(True),
                _button(False),
                _planning_tiles(),
                recalc(),
            ]
        ),
        section(
            [
                markdown(WINDOWS, "Geplande netlaadvensters"),
                graph.soc(),
                markdown(SUMMARY, "Proefplanning · zonder bediening"),
                link(
                    "Proefplanning openen", "mdi:chart-timeline-variant", PREVIEW_PATH
                ),
                link(
                    "Accu’s en fasen",
                    "mdi:battery-multiple",
                    "/dashboard-omnibattery/omni-accus",
                ),
                heading("Vandaag tot nu toe", "mdi:counter"),
                energy,
                markdown(PRICES),
            ]
        ),
    ]


def day(period, original):
    tomorrow = period == "tomorrow"
    left = [
        heading(
            "Morgen" if tomorrow else "Vandaag",
            "mdi:calendar-arrow-right" if tomorrow else "mdi:calendar-today",
        ),
        graph.soc(period),
        graph.prices(period),
        graph.actions(period),
        markdown(FORECAST + "\n\n" + PRICES if tomorrow else PRICES),
    ]
    right = [graph.power(period), graph.hours(period)]
    if tomorrow:
        right.extend([graph.energy(), markdown(WINDOWS, "Geplande netlaadvensters")])
        left.extend(
            [markdown(PLAN), *[c for c in original if c.get("title") == "Prognose"]]
        )
        for card in original:
            if card.get("title") == "Planning morgen · kWh per kwartier":
                right.append(
                    _conditional(
                        graph.TIMELINE,
                        ["unknown", "unavailable"],
                        markdown("Geen actuele prognose."),
                    )
                )
                right.append(
                    markdown(
                        "{% if not state_attr('sensor.omnibattery_daily_operation_timeline','stale') %}"
                        + card["content"]
                        + "{% else %}De tijdlijn is verouderd.{% endif %}",
                        card["title"],
                    )
                )
    else:
        right.extend(
            [
                markdown(PLAN),
                *[c for c in original if c.get("title") == "Energie vandaag"],
            ]
        )
    return [section(left), section(right)]


def _tariff_card(*, legacy=False):
    card = entities(
        "Stroomtarieven · contractinstellingen",
        [
            {"entity": e, "name": name}
            for e, name in (
                ("input_text.omni_tools_price_source", "Prijsbron"),
                (graph.BUY, "Actuele inkoop all-in"),
                (graph.SELL, "Actuele terugleververgoeding"),
                ("input_number.omni_allin_opslag", "Inkoopopslag"),
                ("input_number.omni_export_aftrek", "Terugleveraftrek"),
                ("input_number.omni_export_btw_factor", "Terugleverfactor"),
            )
        ],
    )
    if not legacy:
        card["entities"].append(export_floor_row())
    return card


def _upgrade_tariffs(path, groups):
    if path == "morgen":
        for group in groups:
            for i, card in enumerate(group.get("cards", [])):
                if card == markdown(PRICES):
                    group["cards"][i] = markdown(FORECAST + "\n\n" + PRICES)
    if path == "instellingen":
        old, new = _tariff_card(legacy=True), _tariff_card()
    elif path in ("vandaag", "morgen"):
        period = "today" if path == "vandaag" else "tomorrow"
        old, new = graph.prices(period, legacy=True), graph.prices(period)
    else:
        return
    for group in groups:
        for i, card in enumerate(group.get("cards", [])):
            if card == old:
                group["cards"][i] = new
                return


def settings(fallback):
    return [
        section(
            [
                markdown(
                    "## Instellingen OmniBattery\n\nDe gezamenlijke knop op Overzicht geeft de regeling over of terug. Voorspellend laden is een aparte keuze. Gebruik één accuregeling tegelijk."
                ),
                heading("Voorspelling & planning", "mdi:calendar-clock"),
                options(
                    "Slim laden",
                    [
                        ("switch.predictive_charging", "Voorspellend laden aan/uit"),
                        (
                            "binary_sensor.predictive_charging_active",
                            "Voorspellend laden actief",
                        ),
                        (
                            "switch.negative_price_charging",
                            "Extra laden bij negatieve prijzen",
                        ),
                        (
                            "switch.max_price_threshold_enabled",
                            "Laadprijsplafond gebruiken",
                        ),
                        ("number.max_price_threshold", "Maximale laadprijs"),
                        ("switch.min_soc_floor_enabled", "Gegarandeerde minimale SOC"),
                        ("number.predictive_min_soc_floor", "Gegarandeerde SOC"),
                        (
                            "number.predictive_safety_margin_pct",
                            "Veiligheidsmarge zonneprognose",
                        ),
                        ("number.round_trip_efficiency", "Laad- en ontlaadrendement"),
                    ],
                ),
                options(
                    "Ontlaadreserve & prijzen",
                    [
                        ("binary_sensor.discharge_reserve_status", "Ontlaadreserve"),
                        (
                            "switch.discharge_price_threshold_enabled",
                            "Ontlaadgrens gebruiken",
                        ),
                        ("number.discharge_price_threshold", "Minimale ontlaadprijs"),
                        ("switch.price_discharge_control", "Prijsgebaseerd ontladen"),
                        ("number.min_arbitrage_margin", "Minimale arbitragemarge"),
                        ("select.high_price_sale", "Verkopen bij hoge prijs"),
                        ("switch.surplus_price_hold", "Prijsrem bij zonne-overschot"),
                        (
                            "number.surplus_hold_min_saving",
                            "Minimale besparing overschotrem",
                        ),
                    ],
                ),
                recalc(),
                link("Accuregeling openen", "mdi:tune-variant", "/omnibattery"),
            ]
        ),
        section(
            [
                heading("Stroomtarieven", "mdi:currency-eur"),
                _tariff_card(),
                markdown(PRICES),
                heading("Batterijgrenzen", "mdi:battery-lock"),
                markdown(LIMITS, "Grenzen per accu"),
                options(
                    "OmniBattery systeemlimieten",
                    [
                        ("switch.system_power_limits", "Systeemlimieten toepassen"),
                        ("number.system_max_charge_power", "Maximum systeemladen"),
                        (
                            "number.system_max_discharge_power",
                            "Maximum systeemontladen",
                        ),
                        ("number.max_contracted_power", "Gecontracteerd maximum"),
                        ("switch.capacity_protection", "Piekbegrenzing"),
                        (
                            "number.capacity_protection_soc_threshold",
                            "SOC-reserve piekbegrenzing",
                        ),
                    ],
                ),
                heading("Extra’s", "mdi:tune-variant"),
                options(
                    "Zon, batterijzorg & balans",
                    [
                        (
                            "switch.smart_predischarge",
                            "Slim voorontladen bij zonoverschot",
                        ),
                        ("number.predischarge_reserve_soc", "SOC-reserve voorontladen"),
                        ("switch.charge_delay", "Zonneladen uitstellen"),
                        ("switch.delay_soc_setpoint_enabled", "SOC-doel bij uitstel"),
                        ("number.delay_soc_setpoint", "SOC-doelwaarde uitstel"),
                        (
                            "switch.weekly_full_charge_enabled",
                            "Wekelijks volledig laden",
                        ),
                        ("select.weekly_full_charge_day", "Dag voor volledig laden"),
                        ("switch.hourly_balance", "Uur-netbalans"),
                        ("switch.vacation_mode", "Vakantiemodus"),
                    ],
                ),
            ]
        ),
        section(
            [
                heading("Vast contract · simulatie", "mdi:cash-cog"),
                markdown(
                    "Deze virtuele accu dient voor de kostenvergelijking. De vaste maandkosten zijn het verschil met het dynamische contract, naar gemeten tijd toegerekend."
                ),
                entities(
                    "Tarief en virtuele accu",
                    [
                        {"entity": "input_number.omni_archief_" + key, "name": name}
                        for key, name in (
                            ("buy", "Vaste inkoopprijs all-in"),
                            ("sell", "Vaste terugleververgoeding"),
                            ("fee", "Verschil vaste kosten per maand"),
                            ("capacity", "Virtuele capaciteit"),
                            ("minimum", "Minimum SOC"),
                            ("maximum", "Maximum SOC"),
                            ("charge", "Laadvermogen"),
                            ("discharge", "Ontlaadvermogen"),
                            ("efficiency", "Retourrendement"),
                            ("stock_value", "Voorraadwaarde per kWh"),
                        )
                    ],
                ),
                action("Historie herberekenen", "mdi:calculator", "recalculate"),
                fallback,
            ]
        ),
    ]


def diagnostics(quality, checks):
    return [
        quality,
        section(
            [
                markdown(DIAG, "Diagnose en veiligheid"),
                markdown(PRICES, "Prijscontrole"),
                options(
                    "OmniBattery controles",
                    [
                        ("sensor.integration_status", "Integratie"),
                        ("sensor.alarm_status", "Alarm"),
                        ("sensor.active_batteries", "Actieve accu’s"),
                        ("sensor.non_responsive_batteries", "Niet-reagerende accu’s"),
                        ("sensor.pd_control_quality", "Netbalansregelkwaliteit"),
                        ("sensor.discharge_window", "Ontlaadvenster"),
                        ("sensor.high_price_discharge_status", "Hogeprijsontladen"),
                        ("sensor.charge_delay_status", "Laadvertraging"),
                        ("sensor.daily_operation_timeline", "Kwartiertijdlijn"),
                        (
                            "sensor.consumption_profile_capture",
                            "Historisch verbruik leren",
                        ),
                        ("sensor.daily_cost", "Dagkosten"),
                        ("binary_sensor.curtailment_status", "Slim voorontladen"),
                        ("binary_sensor.discharge_reserve_status", "Ontlaadreserve"),
                    ],
                ),
                markdown(FLEET, "Batterijdiagnose"),
                markdown(DETAILS, "Metingen per accu"),
                markdown(PHASES, "Driefasemeting"),
                markdown(METERS, "Netmeters"),
                checks,
                entities(
                    "Planning en metingen",
                    [
                        STATUS,
                        "sensor.omni_tools_proefplanning",
                        "sensor.omni_tools_netvermogen",
                        "sensor.omni_tools_zonnevermogen",
                        "sensor.omnibattery_kosten_met_vandaag",
                    ],
                ),
            ]
        ),
        section(
            [
                heading("Regelgedrag", "mdi:tune-vertical"),
                options(
                    "PD-regeling",
                    [
                        ("select.pd_tuning_profile", "Regelprofiel"),
                        ("number.pd_target_grid_power", "Gewenst netvermogen"),
                        ("number.pd_controller_deadband", "Dode zone"),
                        (
                            "number.pd_controller_direction_hysteresis",
                            "Richtingshysterese",
                        ),
                        (
                            "number.pd_controller_max_power_change",
                            "Maximale wijziging per cyclus",
                        ),
                        ("switch.no_pd_mode", "Directe tracking zonder PD"),
                        (
                            "switch.predictive_charging_notifications",
                            "Meldingen voorspellend laden",
                        ),
                    ],
                ),
                options(
                    "Veiligheidsfuncties",
                    [
                        ("switch.temp_charge_limit", "Temperatuurbegrenzing laden"),
                        (
                            "switch.temp_charge_limit_discharge",
                            "Temperatuurbegrenzing ontladen",
                        ),
                        ("number.temp_charge_limit_c", "Laadtemperatuurlimiet"),
                        ("switch.three_phase_protection", "Driefasebeveiliging"),
                        ("sensor.three_phase_protection_status", "Driefase-status"),
                        ("switch.capacity_protection", "Piekbegrenzing"),
                        (
                            "binary_sensor.capacity_protection_active",
                            "Piekbegrenzing nu actief",
                        ),
                    ],
                ),
                markdown(
                    "Het werkelijke vermogen op Vandaag is een kwartiergemiddelde. De tegels op Overzicht tonen actuele waarden. Kijk in de proefplanning hoeveel profieldagen beschikbaar zijn."
                ),
            ]
        ),
    ]


def savings():
    cost = "sensor.omnibattery_kosten_"
    archive = "sensor.omni_archief_"
    ledger = (
        ("met", "Met accu"),
        ("zonder", "Zonder accu"),
        ("besparing", "Netto besparing"),
        ("correctie", "Verandering voorraadwaarde"),
        ("gecorrigeerd", "Gecorrigeerde besparing"),
    )
    keys = [(k, name) for k, name, _ in graph.SCENARIOS] + [
        ("besparing_accu", "Accuvoordeel dynamisch"),
        ("besparing_contract", "Contractvoordeel met accu (incl. strategie)"),
        ("besparing_contract_zonder", "Contractvoordeel zonder accu"),
        ("besparing_totaal", "Gecombineerde besparing"),
        ("gecorrigeerd", "Dynamisch accuvoordeel incl. voorraad"),
        ("virtueel_gecorrigeerd", "Vast accuvoordeel incl. voorraad"),
    ]
    periods = (
        ("vandaag", "Vandaag"),
        ("week", "Deze week"),
        ("maand", "Deze maand"),
        ("jaar", "Dit jaar"),
        ("totaal", "Sinds installatie"),
    )

    def group(title, prefix, period, items):
        return entities(
            title,
            [
                {"entity": prefix + k + "_" + period, "name": label}
                for k, label in items
            ],
        )

    def stats(title, period, days, benefit=True):
        return {
            "type": "statistics-graph",
            "title": title,
            "chart_type": "bar",
            "period": period,
            "days_to_show": days,
            "stat_types": ["change"],
            "entities": [
                {"entity": cost + k + "_totaal", "name": name}
                for k, name in (ledger[2::2] if benefit else ledger[:2])
            ],
        }

    return [
        section(
            [
                markdown(COVERAGE, "Archief · meetdekking en onzekerheid"),
                heading("Vandaag · financiële balans", "mdi:cash-multiple"),
                tiles(
                    *[
                        tile(cost + k + "_vandaag", label, icon, color)
                        for (k, label), (icon, color) in zip(
                            (*ledger[:3], ledger[4]),
                            (
                                ("battery", "blue"),
                                ("home-lightning-bolt", "orange"),
                                ("cash-check", "green"),
                                ("battery-check", "purple"),
                            ),
                            strict=True,
                        )
                    ]
                ),
                graph.ledger(),
                graph.financial(
                    "Cumulatieve kosten vandaag · 4 scenario’s", "vandaag", "24h"
                ),
                graph.financial(
                    "Cumulatieve kosten sinds installatie · 4 scenario’s",
                    "cumulatief",
                    "90d",
                ),
                graph.ledger(True),
                group(
                    "Inkoop en teruglevering vandaag",
                    cost,
                    "vandaag",
                    [
                        ("inkoop", "Inkoop met accu"),
                        ("teruglever", "Terugleververgoeding met accu"),
                        ("inkoop_zonder", "Inkoop zonder accu"),
                        ("teruglever_zonder", "Terugleververgoeding zonder accu"),
                        ("correctie", "Verandering voorraadwaarde"),
                    ],
                ),
                group(
                    "Effect van de accu vandaag",
                    cost,
                    "vandaag",
                    [
                        ("extra_inkoop", "Extra inkoop door accu"),
                        ("vermeden_inkoop", "Vermeden inkoop"),
                        ("gemiste_teruglever", "Gemiste terugleververgoeding"),
                        ("extra_teruglever", "Extra terugleververgoeding"),
                    ],
                ),
            ]
        ),
        section(
            [
                heading("Historische besparing", "mdi:chart-bar"),
                stats("Netto kosten per dag · 30 dagen", "day", 30, False),
                stats("Besparing per dag · 30 dagen", "day", 30),
                stats("Besparing per week · 12 weken", "week", 84),
                stats("Besparing per maand · 12 maanden", "month", 365),
                stats("Besparing per jaar", "year", 1095),
            ]
        ),
        section(
            [
                heading("Per periode", "mdi:calendar"),
                *[group(label, cost, period, ledger) for period, label in periods[1:]],
            ]
        ),
        section(
            [
                heading("Meetcontrole", "mdi:check-decagram"),
                markdown("""{% set l=state_attr('sensor.omnibattery_kosten_logboek','ledger') or {} %}
**Registratie** · {{ states('sensor.omnibattery_kosten_status') }} · vanaf {{ l.get('first') or 'onbekend' }}
{% if l.get('bad') %}Ontbrekend · {{ l.get('bad')|join(', ') }}{% endif %}

Netto kosten zijn inkoop min terugleververgoeding. Zonder accu rekenen we met huisverbruik min zonneproductie. De voorraadcorrectie schat de waardeverandering van de opgeslagen energie. Een negatieve besparing betekent hogere kosten. De eerste meetperiode kan onvolledig zijn."""),
                entities(
                    "Live bronnen en meetkwaliteit",
                    [
                        "sensor.omni_tools_netvermogen",
                        "sensor.omnibattery_home_consumption",
                        "sensor.omni_tools_zonnevermogen",
                        cost + "zonder_accu_vermogen",
                        graph.BUY,
                        graph.SELL,
                        "sensor.omnibattery_system_stored_energy",
                        cost + "voorraadwaarde",
                        cost + "ontbrekende_minuten",
                        cost + "ontbrekende_soc_minuten",
                    ],
                ),
            ]
        ),
        section(
            [
                heading("Vier contractscenario’s · archief", "mdi:chart-line"),
                markdown(
                    "Vast met accu simuleert laden uit zonne-overschot en ontladen voor eigen gebruik. Alleen het ingestelde verschil in vaste kosten telt mee. **Onvolledige meetperioden geven geen volledige factuurtotalen.**"
                ),
                graph.financial("Dagkosten · laatste 90 dagen", "dag", "90d"),
                graph.financial("Weekkosten · laatste 52 weken", "week", "364d"),
                graph.financial("Maandkosten · laatste 36 maanden", "maand", "1096d"),
                graph.financial("Jaarkosten · laatste 10 jaar", "jaar", "3660d"),
                graph.financial("Besparing per dag", "dag", "90d", True),
                graph.financial("Besparing per maand", "maand", "1096d", True),
            ]
        ),
        section(
            [
                heading("Besparingen per periode", "mdi:cash-multiple"),
                *[
                    group(
                        label + " · gemeenschappelijke archiefperiode",
                        archive,
                        period,
                        keys,
                    )
                    for period, label in periods
                ],
            ]
        ),
        section(
            [
                heading("Databeheer", "mdi:database"),
                entities(
                    "Archiefstatus", [archive + "status", archive + "virtuele_soc"]
                ),
                markdown(ARCHIVE),
                tiles(
                    action(
                        "Historie importeren", "mdi:database-import", "import_history"
                    ),
                    action("Herberekenen", "mdi:calculator", "recalculate"),
                    action("Back-up maken", "mdi:database-lock", "backup"),
                    action("CSV exporteren", "mdi:file-delimited", "export_csv"),
                ),
            ]
        ),
    ]


def _design(base):
    """Reuse the existing wizard, outage, car and battery panels without edits."""
    views = {v["path"]: v["sections"] for v in base["views"]}

    def cards(path):
        return views[path][0]["cards"]

    install = next(
        c
        for c in cards("overzicht")
        if c.get("card", {}).get("title") == "Installatie OmniBattery Tools"
    )
    preview = deepcopy(views["proefplanning"])
    preview[0]["cards"].insert(2, graph.actions(trial=True))
    preview[1]["cards"][0:0] = [graph.soc(trial=True), graph.trial_car()]
    return {
        "overzicht": overview(install),
        "vandaag": day("today", cards("vandaag")),
        "morgen": day("tomorrow", cards("morgen")),
        "instellingen": settings(cards("instellingen")[-1]),
        "diagnostiek": diagnostics(
            views["diagnostiek"][0], views["diagnostiek"][1]["cards"][0]
        ),
        "besparing": savings(),
        "proefplanning": preview,
    }


def graphical(cfg, ids=None):
    """Upgrade only known generated cards. Never drop edited cards or extra views."""
    if __package__:
        from .dashboard_preview import bind_entities
        from .dashboard_virtual import add_virtual
    else:
        from dashboard_preview import bind_entities
        from dashboard_virtual import add_virtual
    upgrade_contract_card(cfg)
    add_learning_guard(cfg)
    source = native_dashboard()
    designs = _design(source)
    rendered = {
        "views": [{"path": p, "sections": deepcopy(s)} for p, s in designs.items()]
    }
    if ids:
        bind_entities(source, ids)
        bind_entities(rendered, ids)
    standard = {v["path"]: v["sections"] for v in source["views"]}
    by_path = {v["path"]: v["sections"] for v in rendered["views"]}
    for v in cfg["views"]:
        path = v.get("path")
        sections = v.get("sections", [])
        if path not in designs or v.get("type") != "sections" or not sections:
            continue
        new = by_path[path]

        # Match our own chart titles, so a custom addition or layout change
        # to an already-upgraded view never installs a second set of charts.
        def markers(groups):
            return {
                title
                for group in groups
                for card in group.get("cards", [])
                if isinstance(card, dict)
                and (
                    title := (
                        card.get("header", {}).get("title")
                        if card.get("type") == "custom:apexcharts-card"
                        else card.get("heading")
                        if card.get("heading")
                        in ("Regelgedrag", "Vast contract · simulatie")
                        else None
                    )
                )
            }

        if markers(new) & markers(sections):
            _upgrade_tariffs(path, sections)
            if path == "overzicht":
                _upgrade_planning_tiles(sections)
            continue
        old = [c for sec in standard[path] for c in sec["cards"]]
        extras = []
        found = False
        for sec in sections:
            rest = []
            for card in sec.get("cards", []):
                if card in old:
                    old.remove(card)
                    found = True
                elif card != install_hint():
                    rest.append(card)
            if rest or not sec.get("cards"):
                extras.append({**sec, "cards": rest})
        if found:
            v["sections"] = new + extras
    if __package__ and not any(v.get("path") == "proefplanning" for v in cfg["views"]):
        from .dashboard_compact import clean_cards

        clean_cards(cfg)
    return add_virtual(cfg, charts=True, ids=ids)


def install_hint():
    return markdown(
        "Installeer **ApexCharts Card van RomRider** via Marketplace of HACS. Vernieuw de browser en kies in Beheer **Dashboard bijwerken** voor de grafieken. De metingen en proefplanning blijven beschikbaar.",
        MISSING,
    )


def fallback_dashboard():
    cfg = native_dashboard()
    cfg["views"][0]["sections"][0]["cards"].append(install_hint())
    return cfg
