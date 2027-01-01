"""Install the all-history chart without changing the existing cost calculations."""

from copy import deepcopy

TODAY = "Cumulatieve kosten vandaag · 4 scenario’s"
TOTAL = "Cumulatieve kosten sinds installatie · 4 scenario’s"
LEGACY = "Cumulatieve stroomkosten vandaag"
PERIOD = "sensor.omni_archief_grafiek_periode"
KEYS = ("dynamisch_met", "dynamisch_zonder", "vast_met", "vast_zonder")
NAMES = (
    "Dynamisch met accu",
    "Dynamisch zonder accu",
    "Vast met virtuele accu",
    "Vast zonder accu",
)
COLORS = ("#2563eb", "#f97316", "#9333ea", "#64748b")
NOTE = "Cumulatieve kosten · meetdekking"


def title(card):
    if not isinstance(card, dict):
        return None
    if card.get("type") == "custom:config-template-card":
        return title(card.get("card"))
    return card.get("header", {}).get("title") or card.get("title")


def cumulative_card(template):
    # ApexCharts fixes its x-axis to graph_span. Config Template Card resolves
    # the current span from the archive before passing the card to ApexCharts.
    card = deepcopy(template)
    card["header"]["title"] = TOTAL
    card["graph_span"] = (
        "${Math.max(1, Number(states['sensor.omni_archief_grafiek_periode']?.state) || 1) + 'h'}"
    )
    card.pop("span", None)
    card.pop("all_series_config", None)
    config = card.setdefault("apex_config", {})
    config.setdefault("chart", {}).update(
        height=300, zoom={"enabled": True}, toolbar={"show": True}
    )
    config["xaxis"] = {"type": "datetime", "labels": {"datetimeUTC": False}}
    config["tooltip"] = {"x": {"format": "dd-MM-yyyy HH:mm"}}
    card["series"] = [
        {
            "entity": "sensor.omni_archief_grafiek_cumulatief_" + key,
            "name": name,
            "color": color,
            "type": "line",
            "stroke_width": 2,
            "extend_to": False,
            "float_precision": 2,
            "show": {"legend_value": False, "in_header": False},
            "unit": "€",
            "curve": "straight",
            "data_generator": "return (entity.attributes.points || []).map(p => [p[0],p[1]]);",
        }
        for key, name, color in zip(KEYS, NAMES, COLORS)
    ]
    grid = card.pop("grid_options", None)
    wrapper = {
        "type": "custom:config-template-card",
        "entities": [PERIOD],
        "card": card,
    }
    if grid is not None:
        wrapper["grid_options"] = grid
    return wrapper


def refine_history(cfg):
    """Only modify an existing ApexCharts archive dashboard, not native installs."""
    for view in cfg.get("views", []):
        if view.get("path") != "besparing":
            continue
        groups = (
            [s.get("cards", []) for s in view.get("sections", [])]
            if view.get("type") == "sections"
            else [view.get("cards", [])]
        )
        # A customised stand-alone chart already computes its series. Keep it
        # and avoid introducing a frontend dependency on a live display update.
        if any(
            title(c) == TOTAL
            and c.get("type") == "custom:apexcharts-card"
            and (c.get("all_series_config") or {}).get("data_generator")
            for group in groups
            for c in group
        ):
            continue
        today = next(
            (
                c
                for g in groups
                for c in g
                if title(c) == TODAY and c.get("type") == "custom:apexcharts-card"
            ),
            None,
        )
        if today is None:
            continue
        target = next((g for g in groups if any(title(c) == LEGACY for c in g)), None)
        anchor = LEGACY
        if target is None:
            target = next(g for g in groups if today in g)
            anchor = TODAY
        total = cumulative_card(today)
        note = {
            "type": "markdown",
            "title": NOTE,
            "content": "Eerste archiefmeting: **{{ state_attr('sensor.omni_archief_status','first') or 'Onbekend' }}**. "
            "Gemeten kosten worden opgeteld vanaf de eerste archiefmeting; oudere dagen per dag, vandaag per vijf minuten. "
            "Meetgaten zijn geen nulverbruik. **Onvolledige meetperioden zijn geen volledige factuurtotalen.**",
        }
        for g in groups:
            g[:] = [
                c
                for c in g
                if title(c) not in (TOTAL, NOTE)
                and (title(c) != TODAY or (anchor == TODAY and c is today))
            ]
        idx = next(i for i, c in enumerate(target) if title(c) == anchor) + 1
        target[idx:idx] = ([today] if anchor == LEGACY else []) + [total, note]
    return cfg
