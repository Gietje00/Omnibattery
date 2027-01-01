"""Upgrade only the recognised OmniBattery live cards. No custom card dependency."""

import re

STATUS = "sensor.omni_tools_accustatus"
POWER_ROWS = {
    "sensor.omnibattery_system_charge_power": (
        "sensor.omni_tools_accu_laden",
        "Accu laden",
    ),
    "sensor.omnibattery_system_discharge_power": (
        "sensor.omni_tools_accu_ontladen",
        "Accu ontladen",
    ),
}
LIVE = "Live energiestromen"

# Match the previous status block, including YAML folded line breaks. An edited
# calculation is user-owned; keep it instead of replacing all markdown by title.
LEGACY = """{% set c=states('sensor.omnibattery_system_charge_power')|float(0) %}
{% set d=states('sensor.omnibattery_system_discharge_power')|float(0) %}
{% set mode=states('sensor.omnibattery_integration_status') %}
{% set r=state_attr('binary_sensor.omnibattery_discharge_reserve_status','state') %}
{% if mode in ['unknown','unavailable'] %}**⚪ Status onbekend**
{% elif c>30 %}**🟢 Laden · {{ c|round(0) }} W**
{% elif d>30 %}**🔵 Ontladen · {{ d|round(0) }} W**
{% elif mode=='price_reserve_hold' %}**🟠 Vasthouden voor duurdere uren**
{% else %}**⚪ Stand-by / geen significant accuvermogen**{% endif %}"""
OLD_STATUS = re.compile(r"\s+".join(map(re.escape, LEGACY.split())))

FLOW = """{% set e = 'sensor.omni_tools_accustatus' -%}
{% set status = states(e) -%}
{% set w = state_attr(e, 'vermogen_w') -%}
{% if status in ['Laden','Ontladen','Accu omzeild'] and is_number(w) -%}
**{{ '☀️' if status == 'Accu omzeild' else '🟢' if status == 'Laden' else '🔵' }} {{ status }} · {{ '{:,.0f}'.format(w|float)|replace(',', '.') }} W{{ ' zon' if status == 'Accu omzeild' else '' }}**
{% elif status == 'Vasthouden' -%}
**🟠 Vasthouden voor duurdere uren**
{% elif status == 'In rust' -%}
**⚪ In rust**
{% else -%}
**⚪ Accustatus onbekend**
{% endif %}"""

# Leave the model, alarm, reserve and connection diagnostics around the old block intact.
REPLACEMENT = (
    """{% set mode=states('sensor.omnibattery_integration_status') -%}
{% set r=state_attr('binary_sensor.omnibattery_discharge_reserve_status','state') -%}
"""
    + FLOW
    + """
{% if mode in ['unknown','unavailable'] %}⚠️ Integratiestatus onbekend{% endif %}"""
)


def _upgrade_rows(card):
    rows = card.get("entities", [])
    for i, row in enumerate(rows):
        if isinstance(row, str) and row in POWER_ROWS:
            entity, name = POWER_ROWS[row]
            rows[i] = {"entity": entity, "name": name}
        elif isinstance(row, dict) and row.get("entity") in POWER_ROWS:
            entity, name = POWER_ROWS[row["entity"]]
            if row.get("name", name) == name:
                row.update(entity=entity, name=name)


def _upgrade_tiles(cards):
    for card in cards:
        if not isinstance(card, dict):
            continue
        if card.get("type") == "tile" and card.get("entity") in POWER_ROWS:
            entity, name = POWER_ROWS[card["entity"]]
            if card.get("name") == name:
                card["entity"] = entity
        elif card.get("type") in ("grid", "horizontal-stack", "vertical-stack"):
            _upgrade_tiles(card.get("cards", []))


def refine_live(cfg):
    """Same idempotent migration for native generation, managed files and storage."""
    for view in cfg.get("views", []):
        path = view.get("path")
        if path not in ("overzicht", "vandaag", "stroomstoring"):
            continue
        sections = (
            view.get("sections", []) if view.get("type") == "sections" else [view]
        )
        for section in sections:
            cards = section.get("cards", [])
            live_group = False
            for card in list(cards):
                if not isinstance(card, dict):
                    continue
                kind, title = card.get("type"), card.get("title")
                if path == "overzicht" and kind == "heading":
                    live_group = card.get("heading") == LIVE
                elif live_group and kind in (
                    "grid",
                    "horizontal-stack",
                    "vertical-stack",
                    "tile",
                ):
                    _upgrade_tiles([card])
                elif path == "overzicht" and kind == "markdown":
                    content = card.get("content")
                    if isinstance(content, str) and "Energiecentrum" in content:
                        card["content"] = OLD_STATUS.sub(REPLACEMENT, content, count=1)
                elif path == "overzicht" and kind == "entities" and title == LIVE:
                    if "sensor.omnibattery_system_soc" in card.get("entities", []):
                        _upgrade_rows(card)
                        if not any(
                            STATUS in str(c.get("content", ""))
                            for c in cards
                            if isinstance(c, dict)
                        ):
                            cards.insert(
                                cards.index(card), {"type": "markdown", "content": FLOW}
                            )
                elif (
                    path == "vandaag"
                    and kind == "history-graph"
                    and title == "Accu en vermogen · 24 uur"
                ):
                    _upgrade_rows(card)
                elif (
                    path == "stroomstoring"
                    and kind == "entities"
                    and title == "Netstatus en accu"
                ):
                    _upgrade_rows(card)
    return cfg
