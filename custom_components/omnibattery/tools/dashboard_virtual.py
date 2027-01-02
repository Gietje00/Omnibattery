"""Passive dashboard for the independent, continuous battery simulation."""

if __package__:
    from . import dashboard_charts as graph
    from .dashboard_v3 import markdown, section
else:
    import dashboard_charts as graph
    from dashboard_v3 import markdown, section

PATH = "virtueel"
SENSOR = "sensor.omni_tools_virtuele_planning"
HEADER = """{% set e = 'sensor.omni_tools_virtuele_planning' -%}
{% set d = state_attr(e,'ledger') or {} -%}
{% set c = state_attr(e,'current') or {} -%}
{% set rows = state_attr(e,'intervals') or [] -%}
{% set stamp = state_attr(e,'generated') -%}
{% set ok = c and rows and stamp and -5 <= as_timestamp(now()) - as_timestamp(stamp,0) < 180 -%}
{% macro time(t) -%}{{ as_local(as_datetime(t)).strftime('%H:%M') }}{%- endmacro -%}
{% macro date(t) -%}{{ as_local(as_datetime(t)).strftime('%d-%m %H:%M') }}{%- endmacro -%}
{% macro n(v, places=2) -%}{{ (v|round(places)|string|replace('.',',')) if v is number else '–' }}{%- endmacro -%}
"""

SUMMARY = """## Virtuele planning

{% if ok %}**{{ c.action }} · {{ n(c.soc,1) }}% · {{ n(d.kwh) }} kWh** van {{ n(d.capacity) }} kWh

{% set charging=(state_attr(e,'blocks') or []) | selectattr('action','eq','Netladen') | list -%}
{% if charging %}{% set b=charging[0] %}**{{ 'Nu netladen' if b.start == stamp else 'Eerstvolgende netlading' }}** · {{ date(b.start) }}–{{ time(b.end) }} · {{ n(b.net_kwh) }} kWh uit het net · eindstand {{ n(b.soc,1) }}%.
{% else %}{{ state_attr(e,'reason') or 'Geen netlading gepland.' }}
{% endif %}

Berekend om {{ time(stamp) }} tot **{{ date(state_attr(e,'until')) }}**.
{% if state_attr(e,'limited')=='prices' %}Daarna ontbreken aaneengesloten inkoopprijzen. De planning groeit mee zodra ze beschikbaar zijn.
{% elif state_attr(e,'limited')=='forecast' %}Daar eindigt de beschikbare prognose.
{% endif %}{% if not state_attr(e,'confirmed') %}**Voorlopige tarieven.** Controleer het contract in Beheer.
{% endif %}{% else %}**Simulatie gepauzeerd.** {{ state_attr(e,'reason') or 'Wacht op een actuele berekening.' }}
{% if d %}Laatst bewaard op {{ date(d.at) }} · {{ n(d.kwh) }} kWh · {{ n(100*d.kwh/d.capacity,1) }}%.
{% endif %}{% endif %}

Dit scherm stuurt geen accu of laadpaal aan."""

NOW = """{% if ok %}| Nu | Prijsplan | Alleen P1 |
| :-- | --: | --: |
| Accustand | **{{ n(c.soc,1) }}%** | {{ n(c.p1_soc,1) }}% |
| Opgeslagen | {{ n(d.kwh) }} kWh | {{ n(d.p1_kwh) }} kWh |
| Net | {{ n(c.grid) }} kW | {{ n(c.p1_grid) }} kW |

**Accu** · {{ n(c.kw|abs) }} kW {{ 'laden' if c.kw>0 else 'ontladen' if c.kw<0 else 'in rust' }} · **Inkoop** {{ n(c.price*100) }} ct/kWh

Huis {{ n(c.home) }} kW · Zon {{ n(c.pv) }} kW. Een negatieve netwaarde is teruglevering.

Werkelijk gemeten accustand · {{ n(state_attr(e,'real_soc'),1) }}%. De simulatie volgt sinds {{ date(d.since) }} haar eigen voorraad.
{% else %}Wacht op actuele metingen.{% endif %}"""

BLOCKS = """{% if ok %}{% set blocks=state_attr(e,'blocks') or [] %}
{% for b in blocks %}**{{ date(b.start) }}–{{ date(b.end) if as_local(as_datetime(b.start)).date() != as_local(as_datetime(b.end)).date() else time(b.end) }} · {{ b.action }}**\x20\x20
{{ b.reason }} · {{ n(b.low*100) }}{% if b.high>b.low %}–{{ n(b.high*100) }}{% endif %} ct/kWh{% if b.net_kwh>0 %} · {{ n(b.net_kwh) }} kWh netladen{% endif %}\x20\x20
Eindstand **{{ n(b.soc,1) }}%** · {{ n(b.kwh) }} kWh

{% endfor %}{% else %}Nog geen actuele prijsplanning.{% endif %}"""

HOURLY = """{% if ok %}Accustand aan het einde van elk uur. De laatste regel toont het einde van de prognose.

| Tot | kWh | Prijsplan | Alleen P1 |
| :-- | --: | --: | --: |
{% for r in rows -%}
{% if loop.last or as_local(as_datetime(r.end)).minute == 0 -%}
| {{ date(r.end) }} | {{ n(r.kwh) }} | {{ n(r.soc,1) }}% | {{ n(r.p1,1) }}% |
{% endif -%}
{% endfor -%}
{% else %}Nog geen prognose beschikbaar.{% endif %}"""

TODAY = """{% if d and d.day == now().date().isoformat() %}| Vandaag | Prijsplan | Alleen P1 |
| :-- | --: | --: |
| Inkoop | {{ n(d.imported) }} kWh | {{ n(d.p1_import) }} kWh |
| Teruglevering | {{ n(d.exported) }} kWh | {{ n(d.p1_export) }} kWh |
| Stroomkosten | € {{ n(d.cost) }} | € {{ n(d.p1_cost) }} |

Virtueel geladen {{ n(d.charged) }} kWh · ontladen {{ n(d.discharged) }} kWh aan de wisselstroomzijde.

Gemeten huisverbruik {{ n(d.load) }} kWh · zon {{ n(d.solar) }} kWh.

{{ n(d.seconds/3600) }} uur doorgerekend vanaf {{ date(d.since) }} of middernacht.{% if d.missing>1 %} {{ n(d.missing/60,1) }} min overgeslagen wegens ontbrekende gegevens.{% endif %}
{% if d.cost is none or d.p1_cost is none %}Kosten onvolledig door ontbrekende terugleverprijzen.{% endif %}

Inkoop min teruglevering, zonder vaste kosten. Verschillende eindstanden beïnvloeden het kostenverschil.
{% else %}Nog geen simulatiegegevens.{% endif %}"""

INPUTS = """{% if ok %}**Tot {{ date(state_attr(e,'until')) }}** · huis {{ n(state_attr(e,'forecast_load')) }} kWh · zon {{ n(state_attr(e,'forecast_solar')) }} kWh · netladen {{ n(state_attr(e,'grid_charge')) }} kWh.

{% if state_attr(e,'load_source') in ['profile','learned'] %}Verbruik op basis van het geleerde profiel.{% else %}Het verbruik is voorlopig een schatting. Het eigen profiel wordt nog niet gebruikt.{% endif %} Profieldagen · {{ state_attr(e,'profile_days') or 0 }}. De auto telt mee via het huisverbruik. Er komt geen voorbeeldlading bij.

{% if state_attr(e,'pv_source') in [none,'zero_fallback','none','unavailable'] %}Geen bruikbare zonneprognose. De simulatie rekent met 0 kWh zon.{% else %}Zonprognose · {{ 'ingestelde leverancier' if state_attr(e,'pv_source')=='provider' else 'OmniBattery' }}.{% endif %}

Accugrenzen {{ n(state_attr(e,'floor'),1) }}–{{ n(state_attr(e,'maximum'),1) }}% · laden {{ n(state_attr(e,'charge_limit')) }} kW · ontladen {{ n(state_attr(e,'discharge_limit')) }} kW · netlimiet {{ n(state_attr(e,'grid_limit')) }} kW · rendement {{ n(100*state_attr(e,'efficiency'),1) }}%.

{% endif %}Alle accu’s vormen samen één virtuele accu. Alleen P1 gebruikt zonoverschot en dekt huisverbruik voor zover mogelijk. Het prijsplan kan daarnaast netladen of energie bewaren. Beide starten met dezelfde meting. Faseverdeling, temperatuur en apparaatbeveiligingen kunnen de werkelijke uitvoering beperken."""

PRE = graph.ROWS + graph.TRIAL.replace("900000", "180000")
MASK = (
    PRE
    + """
const blocks=trial.map(r=>({t:r.t,u:r.u,v:r.action===kind?1:0}));
"""
    + graph.STEP
)
POWER = (
    PRE
    + """
const blocks=trial.map(r=>({t:r.t,u:r.u,v:num(r[kind])}));
"""
    + graph.STEP
)
SOC = (
    PRE
    + """
if(trial.length)put(stamp,pct(kind==='p1'?a.p1_start_soc:a.start_soc));
for(const r of trial)put(r.u,pct(r[kind]));
return done();
"""
)
HISTORY = """
let gap=0;
for(const r of a.ledger?.history||[]){
 const t=Date.parse(r.end);
 if(r.gap>gap+1)put(t-1,null);
 gap=r.gap;
 put(t,pct(r[kind]));
}
return done();
"""


def _chart(title, keys, code, unit="", axis=None, area=False):
    lines = [
        graph.series(
            name,
            color,
            key,
            code,
            unit,
            0 if area else 2,
            entity=SENSOR,
            style="area" if area else "line",
            dashed=key == "p1",
            step=area or code == POWER,
        )
        for key, name, color in keys
    ]
    card = graph.chart(
        title,
        lines,
        "today" if code == HISTORY else "rolling",
        height=155 if area else 220,
        axis=axis,
        frequency="1min",
        empty="Nog geen virtuele meetpunten",
    )
    if area:
        card["apex_config"]["tooltip"]["y"] = {
            "formatter": 'EVAL:function(v){return v===1?"Verwacht":"–";}'
        }
    return card


def virtual_view(charts=False):
    def md(text, title=None):
        return markdown(HEADER + text, title)

    left = [md(SUMMARY), md(NOW, "Virtuele energiestromen")]
    right = [md(BLOCKS, "Plan per tijdblok"), md(TODAY, "Virtuele dagbalans")]
    if charts:
        states = [("soc", "Prijsplan", graph.GREEN), ("p1", "Alleen P1", graph.BLUE)]
        axis = {"min": 0, "max": 100, "decimals": 0}
        actions = [
            (name, name, color)
            for name, color in [
                ("Netladen", "#1aaa72"),
                ("Zonneladen", graph.GOLD),
                ("Ontladen", graph.BLUE),
                ("Vasthouden", "#f59e0b"),
                ("Minimum", "#64748b"),
                ("Rust", "#9ca3af"),
            ]
        ]
        left.extend(
            [
                _chart(
                    "Virtuele acties · 24 uur",
                    actions,
                    MASK,
                    area=True,
                    axis={"min": 0, "max": 1, "show": False},
                ),
                _chart("Verwachte accustand · 24 uur", states, SOC, "%", axis),
                _chart(
                    "Inkoopprijs · 24 uur",
                    [("price", "All-in", "#8b5cf6")],
                    POWER,
                    "€/kWh",
                    {"decimals": 3},
                ),
                _chart(
                    "Virtueel vermogen · 24 uur",
                    [
                        ("battery_kw", "Accu (+ laden)", graph.GREEN),
                        ("grid_kw", "Net (+ afname)", "#e58b4a"),
                        ("load_kw", "Huis", graph.BLUE),
                        ("solar_kw", "Zon", graph.GOLD),
                    ],
                    POWER,
                    "kW",
                    {"decimals": 1},
                ),
            ]
        )
        right.append(_chart("Virtueel verloop vandaag", states, HISTORY, "%", axis))
    right.append(md(INPUTS, "Uitgangspunten"))
    right.append(md(HOURLY, "Virtuele accustand per uur"))
    return {
        "type": "sections",
        "max_columns": 2,
        "title": "Virtuele planning",
        "path": PATH,
        "icon": "mdi:battery-clock-outline",
        "sections": [section(left), section(right)],
    }


def add_virtual(cfg, charts=False, ids=None):
    """Add once to managed installations, including those without the EV trial."""
    views = cfg.get("views", [])
    info = {v.get("path"): v for v in views if isinstance(v, dict)}
    if not {"overzicht", "vandaag", "morgen", "omni-accus"} <= info.keys():
        return cfg
    known = info.get(PATH)
    if known is not None and (not charts or known != virtual_view()):
        return cfg
    new = virtual_view(charts)
    if known is not None:
        views[views.index(known)] = new
    else:
        views.insert(1, new)
    sections = info["overzicht"].get("sections") or []
    if sections:
        cards = sections[0].setdefault("cards", [])
        index = next(
            (
                i + 1
                for i, c in enumerate(cards)
                if c.get("header", {}).get("title") == "Accuplanning · komende 24 uur"
            ),
            len(cards),
        )
        if not any("/dashboard-omnibattery/virtueel" in str(c) for c in cards):
            cards.insert(
                index,
                markdown(
                    "[Virtuele planning openen](/dashboard-omnibattery/virtueel) · Bekijk hoe de accu’s met prijssturing zouden laden en ontladen."
                ),
            )
    if ids and SENSOR in ids:
        from .dashboard_preview import bind_entities

        bind_entities({"views": [new]}, {SENSOR: ids[SENSOR]})
    return cfg
