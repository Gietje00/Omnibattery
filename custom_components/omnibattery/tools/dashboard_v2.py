"""Conservative, idempotent dashboard corrections."""

TIMELINE = "sensor.omnibattery_daily_operation_timeline"
RESERVE = "binary_sensor.omnibattery_discharge_reserve_status"


def action_js(kind):
    return """const a=entity.attributes||{};if(a.stale===true)return [];
const rows=Array.isArray(a.extended_projection)?a.extended_projection:[];
const lo=start.getTime(),hi=end.getTime();
const num=v=>v==null||String(v).trim()===''||!Number.isFinite(Number(v))?null:Number(v);
const floor=num(hass.states['sensor.omni_tools_accus']?.attributes?.min_soc);
const classify=(m,s)=>m===null||!Number.isInteger(m)||m<0||m>7?null:m===1?'solar':m===2?'grid':m===4?'discharge':m!==0?'mixed':s===null||floor===null?null:s<=floor+0.25?'floor':'idle';
const pts=[];let cursor=lo;
for(const r of rows.slice().sort((x,y)=>Date.parse(x.start)-Date.parse(y.start))){
const t=Math.max(lo,Date.parse(r.start),cursor),u=Math.min(hi,Date.parse(r.end));
if(!Number.isFinite(t)||!Number.isFinite(u)||u<=t)continue;
if(t>cursor)pts.push([cursor,null],[t-1,null]);
const k=classify(num(r.action_mask),num(r.soc_end_pct));
const v=k===null?null:k===KIND?1:0;pts.push([t,v],[u-1,v]);cursor=u;
}if(cursor<hi)pts.push([cursor,null],[hi-1,null]);return pts;""".replace(
        "KIND", repr(kind)
    )


def button(name, icon, service):
    return {
        "type": "button",
        "name": name,
        "icon": icon,
        "tap_action": {
            "action": "perform-action",
            "perform_action": "omnibattery." + service,
            "confirmation": {"text": name + " uitvoeren?"},
        },
    }


def refine(cfg, phone_path, notes, soc_js, flow_js):
    for view in cfg.get("views", []):
        path = view.get("path")
        groups = (
            [
                s.get("cards", [])
                for s in view.get("sections", [])
                if isinstance(s, dict)
            ]
            if view.get("type") == "sections"
            else [view.get("cards", [])]
        )
        if path in ("vandaag", "morgen") and view.get("type") == "sections":
            # Real section heading: compact native button badge, not a large tile.
            def phone_badge(c):
                return (
                    isinstance(c, dict)
                    and c.get("tap_action", {}).get("action") == "navigate"
                    and (
                        c.get("name") == "Terug naar Telefoon"
                        or c.get("text") == "Telefoon"
                        or c.get("tap_action", {})
                        .get("navigation_path", "")
                        .rstrip("/")
                        in (phone_path.rstrip("/"), phone_path.rsplit("/", 1)[0])
                    )
                )

            for g in groups:
                g[:] = [
                    c
                    for c in g
                    if not (c.get("name") == "Terug naar Telefoon" and phone_badge(c))
                ]
                for c in g:
                    if isinstance(c.get("badges"), list):
                        c["badges"] = [b for b in c["badges"] if not phone_badge(b)]
            header = view.get("header", {}).get("card", {})
            if isinstance(header.get("badges"), list):
                header["badges"] = [b for b in header["badges"] if not phone_badge(b)]
            title = "Vandaag" if path == "vandaag" else "Morgen"
            if (
                header.get("type") == "heading"
                and header.get("heading") == title
                and not header.get("badges")
                and set(header) <= {"type", "heading", "heading_style", "badges"}
            ) or (
                header.get("type") == "markdown"
                and header.get("content") in ("## " + title, "## Morgen · 00:00–24:00")
                and set(header) <= {"type", "content", "text_only"}
            ):
                view.pop("header", None)
            if not groups:
                section = {"type": "grid", "cards": []}
                view.setdefault("sections", []).append(section)
                groups = [section["cards"]]
            group = groups[0]
            heading = next(
                (
                    c
                    for c in group
                    if c.get("type") == "heading" and c.get("heading") == title
                ),
                None,
            )
            if heading is None:
                heading = {
                    "type": "heading",
                    "heading": title,
                    "heading_style": "title",
                    "badges": [],
                }
                group.insert(0, heading)
            heading.setdefault("badges", []).append(
                {
                    "type": "button",
                    "icon": "mdi:arrow-left",
                    "text": "Telefoon",
                    "color": "blue",
                    "tap_action": {"action": "navigate", "navigation_path": phone_path},
                }
            )
        for g in groups:
            if path == "instellingen":
                g[:] = [
                    c
                    for c in g
                    if not (
                        c.get("heading") == "Goedkope-stroomreserve (maatwerk)"
                        or c.get("title") == "Extra inkopen bij voordelige stroom"
                        or (
                            c.get("type") == "markdown"
                            and c.get("content", "").startswith(
                                "De maatwerkhelpers vereisen de gecombineerde patch"
                            )
                        )
                    )
                ]
            for c in g:
                if c.get("name") == "Terug naar Telefoon" and path in (
                    "vandaag",
                    "morgen",
                ):
                    c["tap_action"]["navigation_path"] = phone_path
                if c.get("type") == "markdown" and path == "overzicht":
                    c["content"] = c.get("content", "").replace(
                        "{{ 'Aan' if is_state('switch.omnibattery_discharge_reserve','on') else 'Uit' }}",
                        "{{ 'Actief' if is_state('binary_sensor.omnibattery_discharge_reserve_status','on') else 'Niet actief' if is_state('binary_sensor.omnibattery_discharge_reserve_status','off') else 'Onbekend' }}",
                    )
                if c.get("title") == "Ontlaadreserve & prijzen":
                    seen = False
                    items = []
                    for e in c.get("entities", []):
                        if isinstance(e, dict) and e.get("entity") == RESERVE:
                            if seen:
                                continue
                            seen = True
                        items.append(e)
                    c["entities"] = items
                title = c.get("header", {}).get("title", "")
                if path == "morgen" and title == "Accupercentage · gepland":
                    if c.get("series") and "points.has(lo)" not in c["series"][0].get(
                        "data_generator", ""
                    ):
                        c["series"][0].update(
                            data_generator=soc_js,
                            unit="%",
                            name="Gepland SOC",
                            stroke_dash=4,
                        )
                if path == "morgen" and title == "Accuacties · geplande energie":
                    for s, k in zip(
                        c["series"],
                        (
                            "grid_to_battery_kwh",
                            "solar_to_battery_kwh",
                            "discharge_from_battery_kwh",
                        ),
                    ):
                        if "byStart" not in s.get("data_generator", ""):
                            s["data_generator"] = flow_js(k)
                if path == "morgen" and title in (
                    "Accuacties · geplande netlaadkwartieren",
                    "Accuacties · morgen",
                ):
                    c["header"]["title"] = "Accuacties · morgen"
                    c["series"] = [
                        {
                            "entity": TIMELINE,
                            "name": label,
                            "color": color,
                            "type": "area",
                            "curve": "stepline",
                            "stroke_width": 0,
                            "extend_to": False,
                            "data_generator": action_js(k),
                            "show": {"legend_value": False, "in_header": False},
                        }
                        for k, label, color in [
                            ("grid", "Netladen", "#1aaa72"),
                            ("solar", "Zonneladen", "#eab308"),
                            ("discharge", "Ontladen", "#3b82f6"),
                            ("idle", "Vasthouden / stilstand", "#f59e0b"),
                            ("floor", "Minimum SOC", "#64748b"),
                            ("mixed", "Meerdere acties", "#a855f7"),
                        ]
                    ]
                    c["yaxis"] = [{"min": 0, "max": 1, "show": False}]
                    c.get("apex_config", {}).pop("yaxis", None)
        if path == "diagnostiek" and groups:
            title = "Meetverschillen · controle"
            if not any(c.get("title") == title for g in groups for c in g):
                groups[0].append(
                    {
                        "type": "entities",
                        "title": title,
                        "entities": [
                            "sensor.omni_archief_meetcontrole",
                            "sensor.omni_archief_tariefcontrole",
                            "sensor.omni_archief_zonnefallback",
                        ],
                    }
                )
        if path == "besparing" and groups:
            title = "Archief · meetdekking en onzekerheid"
            if not any(c.get("title") == title for g in groups for c in g):
                groups[0].insert(
                    0,
                    {
                        "type": "markdown",
                        "title": title,
                        "content": "{% set p=(state_attr('sensor.omni_archief_status','periods') or {}).get('vandaag',{}) %}\n**Gemeten:** {{ p.get('hours','–') }} uur · **Meetgat:** {{ p.get('missing_hours','–') }} uur.\n\nGebruik de vier archiefscenario's voor vergelijking op gelijke meetdekking. De virtuele accu is een simulatie; bij meetgaten is de voorraadcorrectie onzeker. De oudere logboekgrafieken blijven behouden.",
                    },
                )
    managed = {
        "type": "grid",
        "cards": [
            {
                "type": "heading",
                "heading": "OmniBattery Tools · beheer",
                "heading_style": "title",
            },
            {
                "type": "entities",
                "title": "Status en controles",
                "entities": [
                    "sensor.omni_archief_status",
                    "sensor.omni_archief_compatibiliteit",
                    "sensor.omni_archief_meetcontrole",
                    "sensor.omni_archief_tariefcontrole",
                    "sensor.omni_archief_zonnefallback",
                    "sensor.omni_archief_dashboardbeheer",
                    "sensor.omni_tools_actie",
                    "sensor.omni_tools_stappenplan",
                    "sensor.omni_tools_geschiedenis",
                ],
            },
            {
                "type": "grid",
                "columns": 2,
                "square": False,
                "cards": [
                    button(
                        "Dashboardvoorstel",
                        "mdi:file-document-edit",
                        "prepare_dashboard",
                    ),
                    button("Dashboard bijwerken", "mdi:update", "apply_dashboard"),
                    button("Dashboard herstellen", "mdi:history", "restore_dashboard"),
                    button("Back-up maken", "mdi:database-lock", "backup"),
                    button("Herberekenen", "mdi:calculator", "recalculate"),
                    button("CSV exporteren", "mdi:file-delimited", "export_csv"),
                    button("Bestanden controleren", "mdi:folder-check", "check_files"),
                    button(
                        "Zonnefallback verversen", "mdi:weather-sunny", "refresh_solar"
                    ),
                ],
            },
            {
                "type": "entities",
                "title": "Zonnefallback · opt-in",
                "entities": [
                    "input_boolean.omni_tools_solar_enabled",
                    "input_number.omni_tools_pv_kwp",
                    "input_number.omni_tools_pv_factor",
                ],
            },
            {
                "type": "markdown",
                "content": "Dashboard bijwerken maakt eerst een back-up en wijzigt alleen dit dashboard. Herstel weigert een later handmatig gewijzigd dashboard. De optionele Open-Meteo fallback gebruikt de HA-locatie en ingestelde PV-capaciteit; deze prognose stuurt de accu niet aan. Recorder-advies: behoud het kostenlogboek en tarieven voor historische import.",
            },
        ],
    }
    views = cfg.setdefault("views", [])
    existing = next((v for v in views if v.get("path") == "beheer"), None)
    if existing is None:
        views.append(
            {
                "title": "Beheer",
                "path": "beheer",
                "icon": "mdi:cog",
                "type": "sections",
                "max_columns": 2,
                "sections": [managed],
            }
        )
    elif existing.get("type") == "sections":
        groups = existing.setdefault("sections", [])
        for i, s in enumerate(groups):
            if (
                s.get("cards")
                and s["cards"][0].get("heading") == "OmniBattery Tools · beheer"
            ):
                groups[i] = managed
                break
        else:
            groups.append(managed)
    notes.append(
        "Dashboard: actuele velden, reservekaarten, terugknop, meetcontrole en beheer gecontroleerd."
    )
    return cfg
