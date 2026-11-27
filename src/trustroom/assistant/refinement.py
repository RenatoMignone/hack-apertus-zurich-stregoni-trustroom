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
        return bool(CHART_REFINE_RX.search(text) or re.search(r"\b(only|just|nur|solo|soltanto|seulement|uniquement)\b", text, re.I))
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


# ------------------------------------------------------------------------------------------------ refine in code
# A change of view (bar / pie / line / table, top N + Other) or a category filter of the previous result is done in
# code, without the 8B: the customer always gets the converted result, never «could not answer».
TABLE_RX = re.compile(r"\b(as a table|in a table|table|tabelle|tabellarisch|tabella|tableau)\b", re.I)
COMPARE_RX = re.compile(r"\b(compare|comparison|vs\.?|versus|vergleich\w*|confront\w*|compar\w*)\b", re.I)
LAST_YEAR_RX = re.compile(r"\b(last year|previous year|year before|vorjahr\w*|letzte\w* jahr\w*|anno scorso|anno precedente|année dernière|année précédente|l'an dernier)\b", re.I)
VIEW_OF = {"bar_chart": "bar", "line_chart": "line", "pie_chart": "donut"}
VIEW_NAME = {"en": {"bar": "a bar chart", "line": "a line chart", "donut": "a pie chart", "table": "a table"},
             "de": {"bar": "Balkendiagramm", "line": "Liniendiagramm", "donut": "Kreisdiagramm", "table": "Tabelle"},
             "it": {"bar": "grafico a barre", "line": "grafico a linee", "donut": "grafico a torta", "table": "tabella"},
             "fr": {"bar": "diagramme en barres", "line": "graphique en courbes", "donut": "camembert", "table": "tableau"}}
REFINED_TEXT = {
    "en": "Here is «{title}» as {view}: total {total} over {n} entries; the largest is {label} with {top}. You can save it to your dashboard, or ask for another view.",
    "de": "Hier ist «{title}» als {view}: total {total} in {n} Positionen; am grössten ist {label} mit {top}. Sie können es aufs Dashboard speichern oder eine andere Ansicht wählen.",
    "it": "Ecco «{title}» come {view}: totale {total} su {n} voci; la più alta è {label} con {top}. Può salvarlo sulla dashboard o chiedere un’altra vista.",
    "fr": "Voici «{title}» en {view} : total {total} sur {n} postes ; le plus élevé est {label} avec {top}. Vous pouvez l’enregistrer sur le tableau de bord ou demander une autre vue.",
}


def _chf(x: float) -> str:
    return "CHF " + f"{x:,.2f}".replace(",", "'")


def requested_view(text: str) -> str | None:
    chart = requested_chart(text)
    if chart in VIEW_OF:
        return VIEW_OF[chart]
    if chart is None and TABLE_RX.search(text):
        return "table"
    return None


def _period_of(args: dict, block: dict | None, today: dt.date) -> tuple[str, str]:
    for a in (args, args.get("data_args") if isinstance(args.get("data_args"), dict) else {}, args.get("args") if isinstance(args.get("args"), dict) else {}):
        if isinstance(a, dict) and a.get("date_from") and a.get("date_to"):
            return str(a["date_from"])[:10], str(a["date_to"])[:10]
    spec = (block or {}).get("spec") or {}
    found = sorted(set(re.findall(r"\b20\d\d-\d\d-\d\d\b", json.dumps({k: spec.get(k) for k in ("subtitle", "data", "rows", "title")}, ensure_ascii=False))))
    if len(found) >= 2:
        return found[0], min(found[-1], today.isoformat())
    last = today.replace(day=1) - dt.timedelta(days=1)
    return last.replace(day=1).isoformat(), last.isoformat()


def code_refine_call(prev: dict | None, block: dict | None, text: str, today: dt.date) -> tuple[str, dict] | None:
    """(tool, args) that produce the refined result in code, or None (the model handles it: new period, compare…)."""
    if not prev or not block:
        return None
    from trustroom.tools.widget_builder import VIEW_TYPES, block_items
    view, top_n = requested_view(text), requested_count(TOP_N_RX, text)
    cat = refine_category(text)
    if requested_chart(text) == "histogram":
        return None
    if COMPARE_RX.search(text):
        m = re.search(r"\b(20\d\d)\b", text)
        if not (m or LAST_YEAR_RX.search(text)):
            return None
        inner = prev["args"] if prev["tool"] == "widget_builder" else (prev["args"].get("args") if prev["tool"] == "convert_view" and prev["args"].get("tool") == "widget_builder" else None)
        if not isinstance(inner, dict):
            d_from, d_to = _period_of(prev["args"], block, today)
            src = prev["args"].get("data_args") if isinstance(prev["args"].get("data_args"), dict) else prev["args"]
            inner = {"measure": "spending", "date_from": d_from, "date_to": d_to, "group_by": "category",
                     **({"category": src["category"]} if isinstance(src.get("category"), str) else {})}
        return "compare_periods", {"args": {k: v for k, v in inner.items() if k != "chart"}, **({"year": int(m.group(1))} if m else {})}
    if periods.resolve(text, today):
        return None
    if prev["tool"] == "convert_view":
        base_tool, base_args, index = prev["args"].get("tool"), prev["args"].get("args") or {}, prev["args"].get("index") or 0
        prev_view, prev_top = prev["args"].get("view"), prev["args"].get("top_n")
    else:
        base_tool, base_args, index = prev["tool"], prev["args"], prev.get("block_index") or 0
        prev_view, prev_top = None, None
    if cat:
        d_from, d_to = _period_of(base_args, block, today)
        days = (dt.date.fromisoformat(d_to) - dt.date.fromisoformat(d_from)).days
        chart = view or ("bar" if (prev_view or (block.get("spec") or {}).get("type")) not in VIEW_TYPES else (prev_view or block["spec"]["type"]))
        return "widget_builder", {"measure": "spending", "category": cat, "date_from": d_from, "date_to": d_to,
                                  "group_by": "merchant" if days <= 40 else "month", "chart": chart}
    if not (view or top_n) or not block_items(block):
        return None
    cur = (block.get("spec") or {}).get("type")
    view = view or prev_view or (cur if cur in VIEW_TYPES else "donut")
    return "convert_view", {"tool": base_tool, "args": base_args, "index": index, "view": view,
                            **({"top_n": top_n or prev_top} if (top_n or prev_top) else {}), "title": block.get("title")}


def refined_text(block: dict, lang: str) -> str:
    from trustroom.tools.widget_builder import view_summary
    s = view_summary(block)
    view = s["type"] if s["type"] in VIEW_NAME["en"] else "table"
    lg = lang if lang in REFINED_TEXT else "en"
    top = s["largest"] or {"label": "—", "value": 0}
    return REFINED_TEXT[lg].format(title=s["title"], view=VIEW_NAME[lg][view], total=_chf(s["total"]), n=s["items"],
                                   label=top["label"], top=_chf(top["value"]))


def unwrap_prev(prev: dict) -> dict:
    """A convert_view / compare_periods row seen by the model-driven refine: the underlying data call."""
    a = prev.get("args") or {}
    if prev.get("tool") == "convert_view" and isinstance(a.get("tool"), str) and isinstance(a.get("args"), dict):
        inner = dict(a["args"])
        if a["tool"] == "create_widget":
            inner = {**inner, "type": {"donut": "pie_chart", "bar": "bar_chart", "line": "line_chart"}.get(a.get("view"), inner.get("type")),
                     **({"top_n": a["top_n"]} if a.get("top_n") else {})}
        return {**prev, "tool": a["tool"], "args": inner}
    if prev.get("tool") == "compare_periods" and isinstance(a.get("args"), dict):
        return {**prev, "tool": "widget_builder", "args": a["args"]}
    return prev
