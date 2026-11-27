"""Periods named in the customer's words are resolved in code, not by the model:
«in October», «im Oktober», «a ottobre», «en octobre», «last month», «letzten Monat», «this year», «2025» …"""

from __future__ import annotations

import datetime as dt
import re

MONTHS = {
    1: "january|januar|jänner|gennaio|janvier", 2: "february|februar|febbraio|février|fevrier", 3: "march|märz|marz|marzo|mars",
    4: "april|aprile|avril", 5: "may|mai|maggio", 6: "june|juni|giugno|juin", 7: "july|juli|luglio|juillet",
    8: "august|agosto|août|aout", 9: "september|settembre|septembre", 10: "october|oktober|ottobre|octobre",
    11: "november|novembre", 12: "december|dezember|dicembre|décembre|decembre",
}
LAST_MONTH = r"last month|previous month|letzten monat|vormonat|vergangenen monat|mese scorso|scorso mese|mois dernier|mois passé"
THIS_MONTH = r"this month|diesen monat|in diesem monat|questo mese|ce mois"
THIS_YEAR = r"this year|dieses jahr|in diesem jahr|quest'?anno|cette année|cet année"
LAST_YEAR = r"last year|letztes jahr|vergangenen jahr|anno scorso|l'anno scorso|année dernière|l'an dernier"


def _month_end(y: int, m: int) -> dt.date:
    return (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))


def resolve(text: str, today: dt.date) -> tuple[str, str] | None:
    t = (text or "").lower()
    if re.search(LAST_MONTH, t):
        first = (today.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
        return first.isoformat(), _month_end(first.year, first.month).isoformat()
    if re.search(THIS_MONTH, t):
        return today.replace(day=1).isoformat(), today.isoformat()
    if re.search(LAST_YEAR, t):
        return f"{today.year - 1}-01-01", f"{today.year - 1}-12-31"
    if re.search(THIS_YEAR, t):
        return f"{today.year}-01-01", today.isoformat()
    year = re.search(r"\b(20[12]\d)\b", t)
    for m, names in MONTHS.items():
        if re.search(rf"\b(?:{names})\b", t) and not (m == 5 and re.search(r"\bmai\b", t) and "may" not in t and re.search(r"\b(e-?mail|mail)\b", t)):
            y = int(year.group(1)) if year else (today.year if m <= today.month else today.year - 1)
            return f"{y}-{m:02d}-01", min(_month_end(y, m), today).isoformat()
    if year:
        y = int(year.group(1))
        return f"{y}-01-01", min(dt.date(y, 12, 31), today).isoformat()
    return None


LAST_YEAR = re.compile(r"(compared?|vs\.?|versus|than) (to |with )?(the )?(last|previous) year|year before|a year ago|"
                       r"vorjahr|im vergleich zum letzten jahr|rispetto all'anno scorso|anno precedente|par rapport à l'an(née)? dernier|l'année précédente", re.I)


def fill(tool_params: dict, args: dict, text: str, today: dt.date) -> dict:
    """Overwrite date_from/date_to when the question names a period and the tool takes dates."""
    props = (tool_params or {}).get("properties", {})
    n = re.search(r"(?:next|nächsten|prossimi|prochains)\s+(\d{1,3})\s*(?:days|tage|tagen|giorni|jours)", (text or "").lower())
    if n and "days" in props:
        args = {**args, "days": int(n.group(1))}
    if "months" in props:   # «in 7 months and 27 days», «within 8 months», «in einem Jahr», «entro 6 mesi»: deadline counted in code
        m = re.search(r"(?:in|within|innerhalb von|in|entro|tra|fra|dans|d'ici)\s+(\d{1,3})\s*(?:months?|monate?n?|mesi|mois)"
                      r"(?:\s*(?:and|und|e|et)\s*(\d{1,2})\s*(?:days?|tage?n?|giorni|jours))?", (text or "").lower())
        y = re.search(r"(?:in|within|innerhalb von|entro|tra|fra|dans)\s+(\d{1,2}|one|a|einem|un)\s*(?:years?|jahre?n?|anni|anno|ans?)\b", (text or "").lower())
        if m:
            args = {**args, "months": int(m.group(1)) + (1 if m.group(2) and int(m.group(2)) >= 15 else 0)}
        elif y:
            n = y.group(1)
            args = {**args, "months": 12 * (int(n) if n.isdigit() else 1)}
        elif "amount" in props and "target_chf" not in props:
            args = {k: v for k, v in args.items() if k != "months"}   # no date said: the model must not invent a deadline
    if n and "date_from" in props and "date_to" in props:   # «next 30 days» = today and the following 29 days
        return {**args, "date_from": today.isoformat(), "date_to": (today + dt.timedelta(days=int(n.group(1)) - 1)).isoformat()}
    if "compare_last_year" in props and LAST_YEAR.search(text or ""):
        args = {**args, "compare_last_year": True}
    if "date_from" not in props:
        return args
    p = resolve(text, today)
    if not p:
        return args
    return {**args, "date_from": p[0], "date_to": p[1]}


_MULT = [(r"k|tsd\.?|tausend|thousand|mila|mille|'000", 1_000), (r"m|mio\.?|mn|million|millions|millionen|milioni|mln", 1_000_000)]


def expand_amounts(text: str) -> str:
    """«10K», «10k CHF», «2.5 Mio», «5 mila», «3 mille», «20 Tausend» → plain numbers, in every language, before routing."""
    def repl(m):
        num = float(m.group(1).replace("'", "").replace("’", "").replace(",", "."))
        unit = m.group(2).lower()
        mult = next(v for rx, v in _MULT if re.fullmatch(rx, unit))
        val = num * mult
        return f"{val:,.0f}".replace(",", "'") if val == int(val) else f"{val:,.2f}".replace(",", "'")
    return re.sub(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s?(k|K|tsd\.?|Tsd\.?|tausend|Tausend|thousand|mila|mille|m|M|mio\.?|Mio\.?|mn|million|millions|Millionen|milioni|mln)(?![\w])",
                  repl, text or "")
