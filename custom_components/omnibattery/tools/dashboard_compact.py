"""Remove the supplied trial view only on request, leaving personal cards alone."""

from copy import deepcopy

from . import dashboard_graphical as graph
from .dashboard_preview import PATH, PREVIEW, RAW, SUMMARY
from .dashboard_v3 import default_dashboard, link, markdown, native_dashboard


def without_trial(cfg):
    """Match complete stock views. Never discard edits in a user's trial tab."""
    info = {v["path"]: v for v in cfg["views"]}
    trial = info.get(PATH)
    if not trial:
        return cfg
    if not all(name in info for name in ("overzicht", "morgen", "omni-accus")):
        raise ValueError("Geen standaardindeling.")
    native = native_dashboard()
    standard = default_dashboard()
    if not any(trial in layout["views"] for layout in (native, standard)):
        raise ValueError("Eigen kaarten in de proefplanning blijven behouden.")
    cfg["views"].remove(trial)
    return clean_cards(cfg)


def clean_cards(cfg):
    """Keep the live fleet controls and all measured consumption sources."""
    button = link(
        "Proefplanning openen", "mdi:chart-timeline-variant", graph.PREVIEW_PATH
    )
    simple = {k: v for k, v in button.items() if k != "grid_options"}
    remove = [markdown(SUMMARY, "Proefplanning · zonder bediening"), button, simple]
    plan = graph.PLAN.replace(
        "[Vergelijk P1 en prijssturing in de proefplanning](/dashboard-omnibattery/proefplanning). ",
        "",
    )
    windows = graph.WINDOWS.replace(
        " [Bekijk de proefplanning](/dashboard-omnibattery/proefplanning).", ""
    )
    tip = "Het werkelijke vermogen op Vandaag is een kwartiergemiddelde. De tegels op Overzicht tonen actuele waarden."
    old_tip = tip + " Kijk in de proefplanning hoeveel profieldagen beschikbaar zijn."
    replacements = {
        graph.PLAN: plan,
        graph.WINDOWS: windows,
        old_tip: tip,
        RAW: "De tabel toont de prognose van OmniBattery. Als prijssturing uit staat, bevat deze geen prijsopdrachten.",
    }
    for view in cfg["views"]:
        if view.get("path") not in ("overzicht", "vandaag", "morgen", "diagnostiek"):
            continue
        for group in view.get("sections", []):
            result = []
            for card in group.get("cards", []):
                if card in remove:
                    continue
                if (
                    card.get("type") == "markdown"
                    and card.get("content") in replacements
                ):
                    card = dict(card, content=replacements[card["content"]])
                elif card.get(
                    "title"
                ) == "Planning en metingen" and PREVIEW in card.get("entities", []):
                    card = deepcopy(card)
                    card["entities"].remove(PREVIEW)
                result.append(card)
            group["cards"] = result
    return cfg
