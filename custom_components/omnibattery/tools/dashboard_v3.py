"""Native onboarding and outage views. Only managed sections are replaced."""

if __package__:
    from .dashboard_live import refine_live
    from .dashboard_site import add_site_views
else:
    from dashboard_live import refine_live
    from dashboard_site import add_site_views
DOMAIN = "omnibattery"
STATUS = "sensor.omni_tools_"
OUTAGE = "binary_sensor.omni_tools_stroomstoring"


def action(name, icon, service):
    return {
        "type": "button",
        "name": name,
        "icon": icon,
        "show_state": False,
        "tap_action": {
            "action": "perform-action",
            "perform_action": DOMAIN + "." + service,
            "confirmation": {"text": name + " uitvoeren?"},
        },
        "grid_options": {"columns": 6, "rows": 2},
    }


def link(name, icon, path):
    return {
        "type": "button",
        "name": name,
        "icon": icon,
        "show_state": False,
        "tap_action": {"action": "navigate", "navigation_path": path},
        "grid_options": {"columns": 6, "rows": 2},
    }


def heading(text, icon="mdi:format-list-checks"):
    return {"type": "heading", "heading": text, "heading_style": "title", "icon": icon}


def entities(title, ids):
    return {
        "type": "entities",
        "title": title,
        "show_header_toggle": False,
        "entities": ids,
    }


def markdown(content, title=None):
    return {
        "type": "markdown",
        "content": content,
        **({"title": title} if title else {}),
    }


def section(cards):
    return {"type": "grid", "cards": cards}


def view(title, path, icon, cards):
    return {
        "title": title,
        "path": path,
        "icon": icon,
        "type": "sections",
        "max_columns": 2,
        "sections": [section(cards)],
    }


WIZARD = """{% set p=state_attr('sensor.omni_tools_stappenplan','steps') or [] %}
{% set c=state_attr('sensor.omni_tools_installatie','checks') or [] %}
{% set done=state_attr('sensor.omni_tools_installatie','complete') %}
{% set busy=state_attr('sensor.omni_tools_actie','current') %}
{% if done %}## ✅ Installatie voltooid
{% elif not c %}## Welkom bij OmniBattery Tools
De basis is aangemaakt. Installeer de packages indien nodig, controleer de configuratie en herstart Home Assistant.
{% else %}## Installatie & configuratie
Controleer de bronentiteiten en tarieven hieronder en zet de bevestiging aan. Start daarna de installatieassistent.
{% endif %}
{% for x in c %}{{ '✅' if x.ok else '❌' if x.required else 'ℹ️' }} **{{ x.label }}** — {{ x.detail }}
{% endfor %}
{% if p %}
**{{ states('sensor.omni_tools_stappenplan') }}**
{% set count=state_attr('sensor.omni_tools_stappenplan','done')|int(0) %}
{% set total=state_attr('sensor.omni_tools_stappenplan','total')|int(0) %}
{% if total>0 %}{{ '▰' * ((count*10/total)|int) }}{{ '▱' * (10-(count*10/total)|int) }} {{ count }}/{{ total }}
{% endif %}
{% for step in p %}{{ '✅' if step.status=='Geslaagd' else '⏳' if step.status=='Bezig' else '❌' if step.status=='Mislukt' else '◻️' }} {{ step.get('label',step.action) }} — {{ step.status }}
{% endfor %}
{% endif %}
{% if busy %}**Bezig:** {{ states('sensor.omni_tools_actie') }}{% endif %}
{% set q=state_attr('sensor.omni_tools_actie','queue') or [] %}
{% if q %}**Wachtrij:** {{ q|join(', ') }}{% endif %}
{% set last=state_attr('sensor.omni_tools_geschiedenis','last') or {} %}
{% if last %}**Laatste actie:** {{ last.get('action') }} · {{ last.get('status') }} — {{ last.get('detail','') }}
{% endif %}
{% if state_attr('sensor.omni_tools_actie','persistence_error') %}⚠️ Statusopslag: {{ state_attr('sensor.omni_tools_actie','persistence_error') }}{% endif %}
"""
OUTAGE_CARD = """{% set e='binary_sensor.omni_tools_stroomstoring' %}
{% set status=state_attr(e,'status') %}
{% if is_state(e,'on') %}## ⚡ STROOMSTORING
{% elif is_state(e,'off') and state_attr(e,'source_valid') %}## Netstroom beschikbaar
{% else %}## Stroomstoringsdetectie niet actief / bron onbekend
{% endif %}
**Status:** {{ status or 'Configureer eerst OmniBattery Tools via Apparaten & diensten.' }}
**Bron:** {{ state_attr(e,'source') or 'Niet ingesteld' }} · {{ state_attr(e,'source_state') or '–' }}

**SOC:** {{ state_attr(e,'soc') if state_attr(e,'soc') is not none else '–' }}% · **Voorraad:** {{ state_attr(e,'stored_kwh') if state_attr(e,'stored_kwh') is not none else '–' }} kWh

{% set since=state_attr(e,'started') %}
{% if since %}**Sinds:** {{ as_local(as_datetime(since)).strftime('%d-%m %H:%M:%S') }} · **Duur:** {{ ((as_timestamp(now())-as_timestamp(since))/60)|round(0) }} min
{% endif %}
{% set h=state_attr(e,'estimated_hours') %}
**Resterende noodstroom (indicatief):** {{ h if h is not none else 'Onbekend' }} uur.
**Verbruik:** {{ state_attr(e,'load') or '–' }} {{ state_attr(e,'load_unit') or '' }}

{% set last=state_attr(e,'last') or {} %}
{% if last %}**Laatste actie:** {{ last.get('event') }} · {{ last.get('status') }} · {{ last.get('detail') or '' }}{% endif %}
{% if state_attr(e,'storage_error') %}⚠️ Opslagfout; controleer de logboeken.{% endif %}

Verbindingsverlies of 0 W is geen bewijs van een netstoring. De regeling schakelt geen netomvormer, omschakelaar of beveiliging.
"""


def outage_section():
    return section(
        [
            heading("OmniBattery Tools · stroomstoring", "mdi:flash-alert"),
            markdown(OUTAGE_CARD),
            entities(
                "Netstatus en accu",
                [
                    OUTAGE,
                    "sensor.omnibattery_system_soc",
                    "sensor.omnibattery_system_stored_energy",
                    "sensor.omnibattery_system_discharge_power",
                ],
            ),
            markdown(
                "**Instellen:** maak in Home Assistant scripts voor het begin van de storing, elk gewenst SOC-niveau en netherstel. Selecteer de scripts en een betrouwbare lokale netstatussensor via OmniBattery Tools → Configureren → Stroomstoring. Standaard uit. Geen automatisch herstel van apparaten zonder gekozen herstelscript."
            ),
            action("Veilig simuleren", "mdi:flask-outline", "simulate_outage"),
            link("Configuratie openen", "mdi:cog", "/config/integrations"),
            link("Scripts bewerken", "mdi:script-text", "/config/script/dashboard"),
            markdown(
                "{% set e='binary_sensor.omni_tools_stroomstoring' %}{% set sim=state_attr(e,'simulation') or {} %}{% if sim %}**Laatste simulatie:** {{ sim.get('time') }}\\n\\n{{ sim.get('message') }}\\n\\nActies: {{ sim.get('actions') }}{% else %}Nog geen droge test uitgevoerd.{% endif %}".replace(
                    "\\n", "\n"
                ),
                "Simulatie",
            ),
            markdown(
                "{% for x in (state_attr('binary_sensor.omni_tools_stroomstoring','history') or [])|reverse %}**{{ x.event }} · {{ x.status }}** — {{ x.time }}\\n{{ x.detail or '' }}\\n\\n{% else %}Nog geen gebeurtenissen.{% endfor %}".replace(
                    "\\n", "\n"
                ),
                "Storingsgeschiedenis",
            ),
        ]
    )


def export_floor_row():
    """Older locally managed packages may not have this helper."""
    key = "input_boolean.omni_export_floor_zero"
    return {
        "type": "conditional",
        "conditions": [{"condition": "state", "entity": key, "state": ["on", "off"]}],
        "row": {"entity": key, "name": "Terugleververgoeding minimaal € 0/kWh"},
    }


def contract_card(*, legacy=False):
    card = entities(
        "Contracttarieven",
        [
            "input_number.omni_allin_opslag",
            "input_number.omni_export_aftrek",
            "input_number.omni_export_btw_factor",
            "input_number.omni_archief_buy",
            "input_number.omni_archief_sell",
            "input_number.omni_archief_fee",
            "input_boolean.omni_tools_config_confirmed",
        ],
    )
    if not legacy:
        card["entities"].insert(3, export_floor_row())
    return card


def add_learning_guard(cfg):
    """Append once to the generated quality section, retaining user edits."""
    title = "Beveiliging verbruiksprofiel"
    for view in cfg.get("views", []):
        if view.get("path") != "diagnostiek":
            continue
        groups = view.get("sections", [])
        if any(c.get("title") == title for g in groups for c in g.get("cards", [])):
            continue
        for group in groups:
            cards = group.get("cards", [])
            if cards and cards[0].get("heading") == "OmniBattery Tools · meetkwaliteit":
                cards.append(markdown("""{% set e = 'sensor.omnibattery_consumption_profile_capture' %}
**{{ state_attr(e, 'learning_guard') or 'Wacht op metingen' }}**

{% set today = state_attr(e, 'excluded_quarters_today') -%}
{% set total = state_attr(e, 'excluded_quarters_retained') -%}
Overgeslagen kwartieren vandaag **{{ today if today is not none else '–' }}** · in het bewaarde profiel **{{ total if total is not none else '–' }}**

{% set last = state_attr(e, 'last_exclusion_at') %}
{% if last %}Laatste uitsluiting op {{ as_local(as_datetime(last)).strftime('%d-%m om %H:%M') }} · {{ state_attr(e, 'last_exclusion_reason') }}

{% endif %}Bij een ontbrekende of verouderde net- of accumeting slaat de prognose het betrokken kwartier over. De meetgeschiedenis blijft bewaard.""", title))
                break


def upgrade_contract_card(cfg):
    """Update the generated card only, keeping local edits and other cards intact."""
    for view in cfg.get("views", []):
        if view.get("path") != "beheer":
            continue
        for group in view.get("sections", []):
            for i, card in enumerate(group.get("cards", [])):
                if card == contract_card(legacy=True):
                    group["cards"][i] = contract_card()
                    return


def wizard_section():
    return section(
        [
            heading("OmniBattery Tools · installatieassistent"),
            markdown(WIZARD),
            {
                "type": "conditional",
                "conditions": [
                    {
                        "condition": "state",
                        "entity": "sensor.omni_tools_installatie",
                        "state": ["unknown", "unavailable"],
                    }
                ],
                "card": action(
                    "Packages installeren", "mdi:package-down", "install_packages"
                ),
            },
            markdown(
                "{% set b='button.omni_tools_install_packages' %}{% if state_attr(b,'detail') %}**Packages:** {{ state_attr(b,'detail') }}{% endif %}"
            ),
            {
                "type": "conditional",
                "conditions": [
                    {
                        "condition": "state",
                        "entity": "sensor.omni_tools_installatie",
                        "state_not": "Gereed",
                    }
                ],
                "card": action(
                    "Installatie starten / opnieuw", "mdi:play-circle", "start_setup"
                ),
            },
            {
                "type": "conditional",
                "conditions": [
                    {
                        "condition": "state",
                        "entity": "sensor.omni_tools_installatie",
                        "state": "Gereed",
                    }
                ],
                "card": action("Onderhoud starten", "mdi:wrench", "start_maintenance"),
            },
            action("Zelfdiagnose", "mdi:check-decagram", "self_check"),
            link("Accuregeling openen", "mdi:tune-variant", "/omnibattery"),
            link("Integratie configureren", "mdi:cog", "/config/integrations"),
            entities(
                "Bronnen · vul de juiste sensor-ID in",
                [
                    "input_text.omni_tools_" + k + "_source"
                    for k in ("price", "grid", "load", "pv", "stock")
                ],
            ),
            contract_card(),
            markdown(
                "De bron-ID’s worden in de beheerde packages gebruikt. Controleer tarieven en eenheden; koppel de berekende inkoop- en terugleverprijs zo nodig zelf aan de originele OmniBattery. Historische gegevens worden niet overschreven."
            ),
            markdown(
                "{% for x in (state_attr('sensor.omni_tools_geschiedenis','history') or [])|reverse %}**{{ x.action }} · {{ x.status }}** — {{ x.get('ended','') }}\\n{{ x.get('detail','') }}\\n\\n{% else %}Nog geen acties geregistreerd.{% endfor %}".replace(
                    "\\n", "\n"
                ),
                "Actiegeschiedenis",
            ),
        ]
    )


def replace_section(v, new):
    first = new["cards"][0]["heading"]
    sections = v.setdefault("sections", [])
    for i, s in enumerate(sections):
        if s.get("cards") and s["cards"][0].get("heading") == first:
            sections[i] = new
            return
    sections.insert(0, new)


def refine_v3(cfg):
    views = cfg.setdefault("views", [])
    beheer = next((v for v in views if v.get("path") == "beheer"), None)
    if beheer is None:
        beheer = view("Beheer", "beheer", "mdi:cog", [])
        views.append(beheer)
    if beheer.get("type") == "sections":
        replace_section(beheer, wizard_section())
        if not any(
            s.get("cards")
            and s["cards"][0].get("heading") == "OmniBattery Tools · beheer"
            for s in beheer.get("sections", [])
        ):
            beheer["sections"].append(
                section(
                    [
                        heading("OmniBattery Tools · beheer", "mdi:cog"),
                        entities(
                            "Status en controles",
                            [
                                "sensor.omni_archief_status",
                                "sensor.omni_archief_compatibiliteit",
                                "sensor.omni_archief_meetcontrole",
                                "sensor.omni_archief_tariefcontrole",
                                "sensor.omni_archief_zonnefallback",
                                "sensor.omni_archief_dashboardbeheer",
                            ],
                        ),
                        *[
                            action(n, i, k)
                            for n, i, k in [
                                (
                                    "Dashboardvoorstel",
                                    "mdi:file-document-edit",
                                    "prepare_dashboard",
                                ),
                                (
                                    "Dashboard bijwerken",
                                    "mdi:update",
                                    "apply_dashboard",
                                ),
                                (
                                    "Dashboard herstellen",
                                    "mdi:history",
                                    "restore_dashboard",
                                ),
                                ("Back-up maken", "mdi:database-lock", "backup"),
                                (
                                    "Historie importeren",
                                    "mdi:database-import",
                                    "import_history",
                                ),
                                ("Herberekenen", "mdi:calculator", "recalculate"),
                                ("CSV exporteren", "mdi:file-delimited", "export_csv"),
                                (
                                    "Bestanden controleren",
                                    "mdi:folder-check",
                                    "check_files",
                                ),
                                (
                                    "Zonnefallback verversen",
                                    "mdi:weather-sunny",
                                    "refresh_solar",
                                ),
                            ]
                        ],
                    ]
                )
            )
    diagnose = next(
        (
            v
            for v in views
            if v.get("path") == "diagnostiek" and v.get("type") == "sections"
        ),
        None,
    )
    if diagnose:
        replace_section(
            diagnose,
            section(
                [
                    heading("OmniBattery Tools · meetkwaliteit", "mdi:check-decagram"),
                    markdown("""{% set c='sensor.omni_archief_compatibiliteit' %}**OmniBattery:** {{ state_attr(c,'omnibattery_version') or 'Onbekend' }} · gecontroleerd contract: {{ state_attr(c,'checked_contract_version') or '–' }}.
{% if state_attr(c,'timeline_contract_missing') %}**Tijdlijnvelden ontbreken:** {{ state_attr(c,'timeline_contract_missing')|join(', ') }}.{% endif %}
{% if state_attr(c,'timeline_stale') %}Tijdlijn verouderd; prognose niet gebruiken.{% endif %}
{% set t='sensor.omni_archief_tariefcontrole' %}**Tarieven:** {{ states(t) }} — {{ state_attr(t,'uitleg') or 'Wacht op controle.' }}
{% set m='sensor.omni_archief_meetcontrole' %}
**Kostenverschil:** {{ state_attr(m,'cost_difference') }} EUR · **Zonverschil:** {{ state_attr(m,'solar_difference_kwh') }} kWh
{% set v=state_attr(m,'virtual_solar_surplus') or {} %}**Gemeten PV-overschot vandaag:** {{ v.get('kwh','Onbekend') }} kWh · {{ v.get('coverage_h','–') }} uur dekking.
{% if state_attr(m,'virtual_uncertain') %}Virtuele voorraadcorrectie onzeker door meetgaten.{% endif %}
{{ state_attr(m,'comparison_note') or '' }}

De controle wijzigt geen historische waarden. Gebruik gelijke meetperioden en controleer de bronmeters."""),
                ]
            ),
        )
    outage = next((v for v in views if v.get("path") == "stroomstoring"), None)
    if outage is None:
        views.append(
            {
                "title": "Stroomstoring",
                "path": "stroomstoring",
                "icon": "mdi:flash-alert",
                "type": "sections",
                "max_columns": 2,
                "sections": [outage_section()],
            }
        )
    elif outage.get("type") == "sections":
        replace_section(outage, outage_section())
    overview = next(
        (
            v
            for v in views
            if v.get("path") == "overzicht" and v.get("type") == "sections"
        ),
        None,
    )
    if overview:
        card = {
            "type": "conditional",
            "conditions": [
                {
                    "condition": "state",
                    "entity": "sensor.omni_tools_installatie",
                    "state_not": "Gereed",
                }
            ],
            "card": {
                "type": "markdown",
                "title": "Installatie OmniBattery Tools",
                "content": "Open [Installatie & beheer](/dashboard-omnibattery/beheer) om de bronnen en tarieven te controleren en de installatieassistent te starten.",
            },
        }
        sections = overview.setdefault("sections", [])
        if not sections:
            sections.append(section([]))
        g = sections[0].setdefault("cards", [])
        if not any(
            x.get("card", {}).get("title") == "Installatie OmniBattery Tools"
            for x in g
            if isinstance(x, dict)
        ):
            g.insert(0, card)
    add_site_views(views)
    if __package__:
        from .dashboard_preview import add_preview
        from .dashboard_virtual import add_virtual
    else:
        from dashboard_preview import add_preview
        from dashboard_virtual import add_virtual
    add_learning_guard(cfg)
    return add_virtual(add_preview(refine_live(cfg)))


def native_dashboard():
    """Fresh, dependency-free native dashboard. Existing dashboards are patched, not replaced."""
    live = [
        "sensor.omnibattery_system_soc",
        "sensor.omnibattery_system_stored_energy",
        "sensor.omnibattery_home_consumption",
        "sensor.omnibattery_system_charge_power",
        "sensor.omnibattery_system_discharge_power",
        "sensor.omnibattery_inkoopprijs",
        "sensor.omnibattery_terugleverprijs",
    ]
    cost = [
        f"sensor.omni_archief_{k}_{p}"
        for p in ("vandaag", "week", "maand", "jaar", "totaal")
        for k in (
            "dynamisch_met",
            "dynamisch_zonder",
            "vast_met",
            "vast_zonder",
            "besparing_accu",
        )
    ]
    # These two entities are only registered for particular price modes.
    # Keep the rows reactive when a user configures prices after onboarding.
    discharge = "switch.omnibattery_price_discharge_control"
    efficiency = "number.omnibattery_round_trip_efficiency"
    controls = [
        "switch.omnibattery_predictive_charging",
        {
            "type": "conditional",
            "conditions": [
                {"condition": "state", "entity": discharge, "state": ["on", "off"]}
            ],
            "row": {"entity": discharge},
        },
        "number.omnibattery_predictive_safety_margin_pct",
        {
            "type": "conditional",
            "conditions": [
                {"condition": "numeric_state", "entity": efficiency, "above": 0}
            ],
            "row": {"entity": efficiency},
        },
    ]
    return refine_v3(
        {
            "title": "OmniBattery Energiecentrum",
            "views": [
                view(
                    "Overzicht",
                    "overzicht",
                    "mdi:home-battery",
                    [
                        heading("Energiecentrum"),
                        link("Accuregeling openen", "mdi:tune-variant", "/omnibattery"),
                        entities("Live energiestromen", live),
                        action(
                            "Laadplanning herberekenen", "mdi:refresh", "reevaluate"
                        ),
                        entities("Laadplanning", ["sensor.omni_laadplanning_status"]),
                    ],
                ),
                view(
                    "Vandaag",
                    "vandaag",
                    "mdi:calendar-today",
                    [
                        {
                            "type": "history-graph",
                            "title": "Accu en vermogen · 24 uur",
                            "hours_to_show": 24,
                            "entities": live[:5],
                        },
                        entities(
                            "Energie vandaag",
                            [
                                "sensor.omnibattery_daily_home_energy",
                                "sensor.omnibattery_daily_solar_energy",
                                "sensor.omnibattery_daily_grid_import_energy",
                                "sensor.omnibattery_daily_grid_export_energy",
                            ],
                        ),
                    ],
                ),
                view(
                    "Morgen",
                    "morgen",
                    "mdi:calendar-arrow-right",
                    [
                        markdown(
                            "{% set s=state_attr('binary_sensor.omnibattery_predictive_charging_active','selected_hours') or [] %}{% for x in s %}{{ x.start }} – {{ x.end }} · € {{ x.price }} / kWh\\n{% else %}Geen geplande netlaadvensters gepubliceerd.{% endfor %}".replace(
                                "\\n", "\n"
                            ),
                            "Geplande laadvensters",
                        ),
                        entities(
                            "Prognose",
                            [
                                "sensor.omni_archief_zonnefallback",
                                "sensor.omni_laadplanning_status",
                            ],
                        ),
                        markdown(
                            """{% set rows=state_attr('sensor.omnibattery_daily_operation_timeline','extended_projection') or [] %}
{% if rows %}| Tijd | SOC einde | Netladen | Zonneladen | Ontladen |
| :-- | --: | --: | --: | --: |
{% for r in rows if r.start is defined %}{% if as_local(as_datetime(r.start)).date()==(now()+timedelta(days=1)).date() %}| {{ as_local(as_datetime(r.start)).strftime('%H:%M') }} | {{ r.get('soc_end_pct','–') }}% | {{ r.get('grid_to_battery_kwh','–') }} | {{ r.get('solar_to_battery_kwh','–') }} | {{ r.get('discharge_from_battery_kwh','–') }} |
{% endif %}{% endfor %}
{% else %}Nog geen bevestigde plangegevens.{% endif %}""",
                            "Planning morgen · kWh per kwartier",
                        ),
                    ],
                ),
                view(
                    "Instellingen",
                    "instellingen",
                    "mdi:tune",
                    [
                        entities("OmniBattery", controls),
                        entities(
                            "Virtuele accu",
                            [
                                "input_number.omni_archief_" + x
                                for x in (
                                    "capacity",
                                    "minimum",
                                    "maximum",
                                    "charge",
                                    "discharge",
                                    "efficiency",
                                    "stock_value",
                                )
                            ],
                        ),
                        entities(
                            "Zonnefallback",
                            [
                                "input_boolean.omni_tools_solar_enabled",
                                "input_number.omni_tools_pv_kwp",
                                "input_number.omni_tools_pv_factor",
                            ],
                        ),
                    ],
                ),
                view(
                    "Diagnostiek",
                    "diagnostiek",
                    "mdi:stethoscope",
                    [
                        entities(
                            "Diagnostiek",
                            [
                                "sensor.omni_archief_" + x
                                for x in (
                                    "status",
                                    "compatibiliteit",
                                    "meetcontrole",
                                    "tariefcontrole",
                                    "zonnefallback",
                                    "dashboardbeheer",
                                )
                            ],
                        )
                    ],
                ),
                view(
                    "Besparing",
                    "besparing",
                    "mdi:cash-multiple",
                    [
                        entities("Vier contractscenario’s", cost),
                        markdown(
                            "Onvolledige meetperiodes zijn geen factuurtotalen. De virtuele accu is een simulatie."
                        ),
                    ],
                ),
            ],
        }
    )


def default_dashboard():
    """Graphical Energiecentrum for new installations with ApexCharts Card."""
    if __package__:
        from .dashboard_graphical import graphical
    else:
        from dashboard_graphical import graphical
    return graphical(native_dashboard())
