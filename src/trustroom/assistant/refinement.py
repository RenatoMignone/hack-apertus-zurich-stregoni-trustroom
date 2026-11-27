"""Interpret requests to refine or reuse a previous result."""

from __future__ import annotations

import datetime as dt
import json
import re
import time

from trustroom.persistence import calls, store
from trustroom.tools.charts import BINS_RX, TOP_N_RX, requested_chart, requested_count
from trustroom.tools.registry import TOOL_DEFS

from . import periods
from .output import PINNABLE_KINDS


REFINE_RX = re.compile(r"^\s*refine\b|\b(instead|as an? (bar|line|pie|donut)|bar chart|line chart|pie chart|donut|as a table|only (the )?\w+|compare|vergleich\w*|"
                       r"stattdessen|als (balken|linien|torten|tabelle)\w*|nur (die |den )?\w+|invece|solo (i |le )?\w+|come (grafico|tabella)|confronta\w*|"
                       r"plutôt|seulement|uniquement|compar\w*|en (barres|tableau)|last \d+ months|letzten \d+ monate|ultimi \d+ mesi|derniers \d+ mois)\b", re.I)
CHART_REFINE_RX = re.compile(
    r"^\s*(as|invece|come|als|en)\b|\b(it|that chart|this chart|instead|stattdessen|invece|ce graphique|plutôt)\b|"
    r"\b(?:mach\w* (?:das|daraus)|fammelo|fallo|trasformalo|fais-en)\b", re.I)
TOP_GROUPS_RX = re.compile(rf"{TOP_N_RX.pattern}.*\b(?:other|rest|remaining|übrige\w*|resto|autres?)\b", re.I)
DASHBOARD_RX = re.compile(r"\b(on|to|onto) (my |the )?dashboard|\bpin (it|this|that)|aufs? (mein )?dashboard|sulla (mia )?dashboard|sul (mio )?dashboard|nella (mia )?dashboard|sur (mon |le )?tableau de bord|add to dashboard", re.I)
MONTHLY_RX = re.compile(r"\b(update[sd]? (it |itself )?(every month|monthly)|(refresh|recompute)\w* (it )?(every month|monthly)|keep (it )?(up to date|updated)|"
                        r"aktualisier\w* (sie |es |ihn |das )?(jeden monat|monatlich)|à jour (chaque mois|tous les mois|mensuellement)|"
                        r"monatlich (aktualis|erneuer)\w*|jeden monat (aktualis|erneuer)\w*|aktuell (halten|bleiben)|aggiorn\w* (ogni mese|mensilmente)|"
                        r"(mis|mettre|met) à jour (chaque mois|mensuellement)|update monthly|live widget)\b", re.I)


PIN_VERB_RX = re.compile(r"\s*((please|bitte|per favore|s'il (te|vous) pla[iî]t|can you|could you|kannst du|können sie|puoi|pouvez-vous|peux-tu)[,\s]+)?"
                         r"(put|pin|add|save|place|move|setz\w*|stell\w*|füg\w*|leg\w*|pinn\w*|speicher\w*|metti\w*|aggiung\w*|salva\w*|fissa\w*|mets|mettez|ajout\w*|épingl\w*|place\w*)\b", re.I)
NEW_DATA_RX = re.compile(r"\b(create|show|list|listing|build|make|erstell\w*|zeig\w*|crea\w*|mostra\w*|montr\w*|crée\w*)\b", re.I)
PIN_REF_RX = re.compile(r"\b(that|this|it|the (same )?(chart|graph|table|widget|result)|das|dies\w*|sie|es|ihn|den|quell\w*|quest\w*|lo|la|ça|cela|ce|le graphique)\b", re.I)
PIN_PREVIEW = {
    "en": "Here’s the dashboard preview. Choose Save to apply it.",
    "de": "Hier ist die Dashboard-Vorschau. Wählen Sie Speichern, um sie zu übernehmen.",
    "it": "Ecco l’anteprima della dashboard. Selezioni Salva per applicarla.",
    "fr": "Voici l’aperçu du tableau de bord. Sélectionnez Enregistrer pour l’appliquer.",
}


def preview_previous(cid: str, conv: int, question: str, live: bool, lang: str, t0: float) -> dict | None:
    """Show the saved snapshot from this conversation. Chat never writes a widget."""
    rows = [r for r in calls.last_calls(cid, conv, 8) if r.get("block_id") and r.get("block_kind") in PINNABLE_KINDS]
    wants_chart = re.search(r"chart|graph|grafik|diagramm|grafico|graphique", question, re.I)
    if wants_chart:
        rows = [r for r in rows if r["block_kind"] in ("chart", "forecast", "daily")]
    if not rows:
        return None
    row = rows[0]
    block = store.result_block(cid, row["block_id"])
    if not block:
        return None
    for key in ("pinned_widget_id", "updated_widget", "pin_error"):
        block.pop(key, None)
    block.update(pinnable=True, live_suggested=live)
    text = PIN_PREVIEW[lang]
    guard = {"ok": True, "blocked_numbers": []}
    store.add_message(conv, "assistant", text, blocks=[block], guard=guard, model="dashboard preview", cid=cid)
    return {"reply": text, "conversation_id": conv, "blocks": [block], "guard": guard,
            "guardrail": {"action": "allow", "rule": "dashboard:preview", "reason": "confirm in the preview", "lang": lang},
            "model": "dashboard preview (no LLM)", "seconds": round(time.time() - t0, 1)}


CAT_WORDS = [  # multilingual words → the fixed category labels of the ledger (trustroom_lib.CATS)
    ("Restaurant & Ausgang", r"restaurants?|dining|eating out|bars?|ausgang|ristorant\w*|uscite|sorties?"),
    ("Lebensmittel", r"groceries|grocery|supermarket|food shopping|lebensmittel|einkauf|alimentari|spesa|courses|épicerie"),
    ("Mobilität", r"transport|mobility|mobilität|travel to work|sbb|car|auto|mobilità|trasporti|transports?"),
    ("Freizeit & Ferien", r"leisure|holidays?|vacation|freizeit|ferien|tempo libero|vacanze|loisirs|vacances"),
    ("Abos & Telekom", r"subscriptions?|telecom|abos?|abonnement\w*|abbonament\w*"),
    ("Gesundheit", r"health|medical|pharmacy|gesundheit|apotheke|salute|farmacia|santé|pharmacie"),
    ("Shopping", r"shopping|clothes|kleider|vestiti|vêtements"),
    ("Wohnen & Nebenkosten", r"rent|housing|wohnen|miete|affitto|casa|loyer|logement"),
    ("Versicherungen", r"insurance|versicherung\w*|assicurazion\w*|assurances?"),
    ("Kinder & Familie", r"kids|children|childcare|family|kinder|familie|bambini|famiglia|enfants|famille"),
]


SPEND_WORDS = r"(spending|spent|costs?|expenses|ausgaben|kosten|spese|costi|dépenses|frais)"


def refine_category(text: str, strict: bool = False) -> str | None:
    """«only restaurants» → 'Restaurant & Ausgang'. Refine: needs only/nur/solo/seulement/just. New question (strict):
    the category word must stand right next to a spending word («grocery spending», «Ausgaben für Restaurants»)."""
    if not strict and not re.search(r"\b(only|just|nur|solo|soltanto|seulement|uniquement|filter)\b", text, re.I):
        return None
    for cat, rx in CAT_WORDS:
        if strict:
            if re.search(r"\b(" + rx + r")\s+" + SPEND_WORDS + r"\b|\b" + SPEND_WORDS + r"\s+(on|for|für|per|pour|in|im|at)\s+(the\s+|die\s+|den\s+)?(" + rx + r")\b", text, re.I):
                return cat
        elif re.search(r"\b(" + rx + r")\b", text, re.I):
            return cat
    return None

def enforce_refine(name: str, args: dict, prev: dict | None, text: str, cat_hint: str | None) -> dict:
    """The 8B model sometimes drops part of a refine. What the customer said explicitly is enforced in code:
    a category filter, staying on «spending» when the previous result was spending, and «compare with <year>»."""
    if name not in ("create_widget", "aggregate_bookings", "spending_by_category"):
        return args
    args = dict(args)
    tgt = args.setdefault("data_args", {}) if name == "create_widget" else args
    if not isinstance(tgt, dict):
        return args
    if cat_hint and not tgt.get("category"):
        tgt["category"] = cat_hint
    if prev:
        pa = prev["args"].get("data_args", prev["args"]) if prev["tool"] == "create_widget" else prev["args"]
        was_spending = prev["tool"] == "spending_by_category" or pa.get("direction") == "debit" or (prev["tool"] == "create_widget" and pa.get("direction") != "credit")
        if was_spending and (name == "aggregate_bookings" or tgt is not args) and not tgt.get("direction"):
            tgt["direction"] = "debit"
        m = re.search(r"\b(compare|vergleich\w*|confront\w*|compar\w*)\b.{0,25}\b(20\d\d)\b", text, re.I)
        if m and (pa.get("date_from") or tgt.get("date_from")):
            year = int(m.group(2))   # base = the period of the result being refined, extended back to the same months of <year>
            f = dt.date.fromisoformat((pa.get("date_from") or tgt["date_from"])[:10])
            t = (pa.get("date_to") or tgt.get("date_to") or f.isoformat())[:10]
            if year < f.year:
                tgt["date_from"], tgt["date_to"] = f.replace(year=year).isoformat(), t
                tgt["group_by"] = "month"
    return args


def wants_refinement(text: str) -> bool:
    if requested_chart(text):
        return bool(CHART_REFINE_RX.search(text))
    return bool(REFINE_RX.search(text) or TOP_GROUPS_RX.search(text))


def prepare_widget_args(args: dict, text: str, today: dt.date, prev: dict | None = None) -> dict:
    options, previous_options = dict(args), (prev or {}).get("args", {})
    previous_tool = (prev or {}).get("tool")
    previous_filters = previous_options
    if previous_tool == "create_widget":
        previous_tool = previous_options.get("data_tool")
        for key in ("type", "title", "data_tool"):
            if key in previous_options:
                options.setdefault(key, previous_options[key])
        previous_filters = previous_options.get("data_args", {})
    chart = requested_chart(text)
    if chart:
        options["type"] = chart
    args = options.get("data_args", {})
    if not isinstance(args, dict):
        return options
    tool = options.get("data_tool")
    if options.get("type") == "histogram":
        tool = options["data_tool"] = "aggregate_bookings"
        options.setdefault("title", "Transaction amount histogram")
        args = {**args, "group_by": "none"}
        if (bins := requested_count(BINS_RX, text)) is not None:
            options["bins"] = bins
        elif "bins" in previous_options:
            options.setdefault("bins", previous_options["bins"])
    elif options.get("type") in ("bar_chart", "pie_chart"):
        if (top_n := requested_count(TOP_N_RX, text)) is not None:
            options["top_n"] = top_n
        elif "top_n" in previous_options:
            options.setdefault("top_n", previous_options["top_n"])
    if tool == previous_tool or (tool in ("aggregate_bookings", "spending_by_category")
                                 and previous_tool in ("aggregate_bookings", "spending_by_category", "search_bookings")):
        args = {**previous_filters, **args}
    params = TOOL_DEFS.get(tool, {}).get("parameters") if isinstance(tool, str) else None
    options["data_args"] = periods.fill(params, args, text, today)
    return options


def refine_context(prevs: list[dict], is_refine: bool) -> str:
    """The previous tool call(s) of this conversation, so a follow-up can re-call the tool with changed arguments."""
    if not prevs:
        return ""
    lines = [f"- tool {p['tool']} with args {json.dumps(p['args'], ensure_ascii=False)}" + (" (pinned on the dashboard)" if p.get("widget_id") else "")
             for p in prevs]
    return ("\nPrevious result(s) in this conversation, newest first:\n" + "\n".join(lines) + "\n"
            + ("The customer now wants to REFINE the first one. Call a tool again with the same arguments, changing only what the customer asks: "
               "another period → change date_from/date_to; a filter (e.g. only restaurants) → add category or q; «compare with 2025» → group_by month over both periods; "
               "another chart type → create_widget with type bar_chart/line_chart/pie_chart/histogram/table and the previous filters. "
               "Use aggregate_bookings for histograms. If the customer asks for the biggest groups plus Other, use top_n on create_widget. "
               "Do not ask a question back; make the change." if is_refine else
               "If the customer refers to «it», «that chart» or asks for a change, re-call that tool with modified arguments."))
