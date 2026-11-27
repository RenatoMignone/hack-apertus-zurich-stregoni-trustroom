"""Widget builder: «build me a widget that shows X» for any reasonable analysis of the customer's own bookings.

The model only fills a small, validated set of fields (measure, filters, period, grouping, chart type, title); it never
writes HTML, code or numbers. Everything is computed here in integer centimes over the customer's own Ledger (already
scoped to the access token), every data point carries the booking IDs behind it, and the result is an ordinary
declarative block (kpi / table / bar / line / donut), so the chat preview, «Save widget» and the monthly live refresh
(web/widgets.py, persistence/calls.shift_dates) work unchanged.

Spending = the same definition as the monthly spending chart (spending_patterns.monthly_spending): all money out,
net of refunds; transfers between own accounts, pillar 3a, securities, loan amortisation and the card settlement
(replaced by the individual card purchases) are not counted.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
from collections import defaultdict

from trustroom.banking import analytics as A
from trustroom.banking.ledger import Entry, Ledger

from .daily_balance import CAT_EN

_c, _chf = A._c, A._chf

MEASURES = ("spending", "count", "income", "balance")
GROUPS = ("month", "week", "category", "merchant", "account", "none")
CHARTS = ("bar", "line", "donut", "table", "kpi")
DIRECTIONS = ("out", "in", "any")
ALLOWED = {"measure", "merchant", "category", "account_id", "card_id", "min_amount", "max_amount", "direction",
           "date_from", "date_to", "months", "group_by", "chart", "title", "note"}
MAX_MONTHS = 36
MAX_GROUPS = 8          # category / merchant / account: top 8, the rest as «Other»
MAX_IDS_POINT = 200
MAX_IDS_BLOCK = 400

# same refund rule as the monthly spending chart (spending_patterns.REFUND_TEXT): a refund reduces spending
REFUND_TEXT = re.compile(r"rückerstattung|retoure|gutschrift retour|rückvergütung|remboursement|rimborso|refund", re.I)

# category names the model may use (English, German, Italian, French) → ledger category
CAT_ALIASES = {
    "groceries": "Lebensmittel", "grocery": "Lebensmittel", "food": "Lebensmittel", "supermarket": "Lebensmittel",
    "alimentari": "Lebensmittel", "spesa": "Lebensmittel", "courses": "Lebensmittel", "alimentation": "Lebensmittel",
    "restaurants": "Restaurant & Ausgang", "restaurant": "Restaurant & Ausgang", "eating out": "Restaurant & Ausgang",
    "ristoranti": "Restaurant & Ausgang", "ristorante": "Restaurant & Ausgang", "ausgang": "Restaurant & Ausgang", "sorties": "Restaurant & Ausgang",
    "subscriptions": "Abos & Telekom", "subscription": "Abos & Telekom", "abos": "Abos & Telekom", "abo": "Abos & Telekom",
    "abonnements": "Abos & Telekom", "abonnement": "Abos & Telekom", "abbonamenti": "Abos & Telekom", "telecom": "Abos & Telekom",
    "transport": "Mobilität", "mobility": "Mobilität", "trasporti": "Mobilität", "mobilité": "Mobilität",
    "housing": "Wohnen & Nebenkosten", "rent": "Wohnen & Nebenkosten", "wohnen": "Wohnen & Nebenkosten", "logement": "Wohnen & Nebenkosten",
    "health": "Gesundheit", "salute": "Gesundheit", "santé": "Gesundheit",
    "insurance": "Versicherungen", "assicurazioni": "Versicherungen", "assurances": "Versicherungen",
    "leisure": "Freizeit & Ferien", "holidays": "Freizeit & Ferien", "travel": "Freizeit & Ferien", "tempo libero": "Freizeit & Ferien", "loisirs": "Freizeit & Ferien",
    "children": "Kinder & Familie", "family": "Kinder & Familie", "kids": "Kinder & Familie", "famiglia": "Kinder & Familie", "famille": "Kinder & Familie",
    "taxes": "Steuern & Gebühren", "tax": "Steuern & Gebühren", "fees": "Steuern & Gebühren", "tasse": "Steuern & Gebühren", "impôts": "Steuern & Gebühren",
    "cash": "Bargeld", "contanti": "Bargeld", "espèces": "Bargeld", "donations": "Spenden", "income": "Einkommen",
    "loans": "Kredite & Leasing", "leasing": "Kredite & Leasing", "other": "Sonstiges",
}
CAT_FROM_EN = {v.lower(): k for k, v in CAT_EN.items()}
# a few topics that are not a merchant name: expanded to the words that appear in booking texts
TOPICS = {
    "coffee": ["coffee", "café", "cafe", "kaffee", "caffè", "caffe", "starbucks", "espresso", "nespresso", "vicafe", "barista"],
    "kaffee": None, "caffè": None, "caffe": None, "café": None,
}
for _k in [k for k, v in TOPICS.items() if v is None]:
    TOPICS[_k] = TOPICS["coffee"]
SPLIT_TERMS = re.compile(r"\s*(?:,|;|\||/|\bvs\.?|\bversus\b|\bgegen\b|\bcontro\b|\bcontre\b|\bund\b|\band\b|\boder\b|\bor\b|\be\b|\bet\b|\bo\b|\bou\b|&)\s*", re.I)
_P = {"type": "object"}


def _p(desc: str, props: dict) -> dict:
    return {"description": desc, "parameters": {"type": "object", "properties": props}}


TOOL_DEFS = {
    "widget_builder": _p(
        "Build a custom chart, table or KPI widget of the customer's own bookings when no specific tool fits: «make me a widget / chart / "
        "dashboard tile of X», e.g. coffee spending per month, restaurants per week, Migros vs Coop, a table of subscriptions. "
        "Only choose the fields; all figures are computed in code. Preview only, the customer saves it.",
        {"measure": {"type": "string", "enum": list(MEASURES), "description": "spending (default, net of refunds), count of transactions, income, or account balance"},
         "merchant": {"type": "string", "description": "merchant / counterparty text, several separated by commas (e.g. «Migros, Coop») or a topic like «coffee»"},
         "category": {"type": "string", "description": "spending category, e.g. groceries, restaurants, subscriptions, transport, health, insurance, leisure"},
         "account_id": {"type": "string", "description": "only this own account"},
         "card_id": {"type": "string", "description": "only this own credit card"},
         "min_amount": {"type": "number", "description": "only transactions of at least this CHF amount"},
         "max_amount": {"type": "number", "description": "only transactions of at most this CHF amount"},
         "direction": {"type": "string", "enum": list(DIRECTIONS), "description": "for count: money out (default), in, or any"},
         "date_from": {"type": "string", "description": "YYYY-MM-DD"},
         "date_to": {"type": "string", "description": "YYYY-MM-DD"},
         "months": {"type": "integer", "description": "last N full months (default 6), instead of date_from/date_to"},
         "group_by": {"type": "string", "enum": list(GROUPS), "description": "month (default), week, category, merchant, account or none"},
         "chart": {"type": "string", "enum": list(CHARTS), "description": "bar (default), line, donut, table or kpi"},
         "title": {"type": "string", "description": "short widget title in the customer's language"}}),
}


# ------------------------------------------------------------------------------------------------ arguments
def _month_end(d: dt.date) -> dt.date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _category(name: str) -> str | None:
    n = name.strip().lower()
    known = {e for e in CAT_EN}
    for k in known:
        if k.lower() == n:
            return k
    if n in CAT_FROM_EN:
        return CAT_FROM_EN[n]
    if n in CAT_ALIASES:
        return CAT_ALIASES[n]
    hit = [k for k in known if n and (n in k.lower() or n in CAT_EN[k].lower())]
    return hit[0] if len(hit) == 1 else None


def _terms(merchant: str) -> list[str]:
    parts = [p.strip() for p in SPLIT_TERMS.split(merchant or "") if p and p.strip()]
    return list(dict.fromkeys(parts))[:6]


def parse_args(led: Ledger, a: dict) -> tuple[dict | None, str | None]:
    """Validate the model's arguments. Returns (normalised arguments, None) or (None, error)."""
    if not isinstance(a, dict):
        return None, "Invalid widget arguments."
    unknown = set(a) - ALLOWED
    if unknown:
        return None, f"Unknown widget field(s): {', '.join(sorted(unknown))}. Use only {', '.join(sorted(ALLOWED - {'note'}))}."
    a = {k: v for k, v in a.items() if v not in (None, "") and k != "note"}
    out: dict = {}
    for key, allowed, default in (("measure", MEASURES, "spending"), ("group_by", GROUPS, "month"), ("chart", CHARTS, None), ("direction", DIRECTIONS, None)):
        v = a.get(key, default)
        if v is not None and (not isinstance(v, str) or v not in allowed):
            return None, f"Invalid {key}: use one of {', '.join(allowed)}."
        out[key] = v
    for key in ("merchant", "category", "account_id", "card_id", "title"):
        v = a.get(key)
        if v is not None and (not isinstance(v, str) or len(v) > 120):
            return None, f"Invalid {key}."
    for key in ("min_amount", "max_amount"):
        v = a.get(key)
        if v is not None:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v < 0 or v > 10_000_000:
                return None, f"Invalid {key}."
            out[key] = _c(float(v))
    if out.get("min_amount") is not None and out.get("max_amount") is not None and out["min_amount"] > out["max_amount"]:
        return None, "min_amount is larger than max_amount."
    # own data only: an account or card must belong to this customer (same rule as every other tool)
    own_acc = {x["account_id"]: x for x in led.accounts}
    own_cards = {e.account for e in led.entries if e.type == "credit_card"}
    if a.get("account_id") and a["account_id"] not in own_acc:
        return None, "The requested account_id is outside this customer's scope."
    if a.get("card_id") and a["card_id"] not in own_cards:
        return None, "The requested card_id is outside this customer's scope."
    out["account_id"], out["card_id"] = a.get("account_id"), a.get("card_id")
    if a.get("category"):
        cat = _category(a["category"])
        if cat:
            out["category"] = cat
        elif not a.get("merchant") and len(a["category"].split()) <= 3:
            a = {**a, "merchant": a["category"]}   # «Coffee» is not a booking category: search it as a topic / merchant text
        else:
            return None, "Unknown category. Use one of: " + ", ".join(sorted(CAT_EN[k] for k in CAT_EN if k not in ("Kreditkarte",))) + "."
    out["terms"] = _terms(a.get("merchant") or "")
    if a.get("merchant") and not out["terms"]:
        return None, "Invalid merchant."
    # period: date_from/date_to, else the last N full months (default 6, like the monthly spending chart)
    months = a.get("months")
    if months is not None and (isinstance(months, bool) or not isinstance(months, int) or not 1 <= months <= MAX_MONTHS):
        return None, f"Invalid months: 1 to {MAX_MONTHS}."
    try:
        d_from = dt.date.fromisoformat(a["date_from"]) if a.get("date_from") else None
        d_to = dt.date.fromisoformat(a["date_to"]) if a.get("date_to") else None
    except (TypeError, ValueError):
        return None, "Invalid date_from or date_to (YYYY-MM-DD)."
    first_this = led.today.replace(day=1)
    if d_from or d_to:
        d_to = min(d_to or led.today, led.today)
        d_from = d_from or A._month_add(d_to.replace(day=1), -5)
    else:
        n = months or 6
        d_to = first_this - dt.timedelta(days=1)
        d_from = A._month_add(first_this, -n)
    if d_from > d_to:
        return None, "date_from is after date_to."
    if (d_to.year - d_from.year) * 12 + d_to.month - d_from.month >= MAX_MONTHS:
        return None, f"The period may be at most {MAX_MONTHS} months."
    out["date_from"], out["date_to"] = d_from.isoformat(), d_to.isoformat()
    if out["measure"] == "balance":
        if out["terms"] or out.get("category") or out.get("card_id") or out.get("min_amount") is not None or out.get("max_amount") is not None:
            return None, "A balance widget cannot be filtered by merchant, category, card or amount."
        if out["group_by"] not in ("month", "week", "none", "account"):
            return None, "A balance widget is grouped by month, week, account or none."
    out["chart"] = out["chart"] or ("kpi" if out["group_by"] == "none" else "donut" if out["group_by"] in ("category", "merchant", "account") and out["measure"] != "balance" and len(out["terms"]) < 2
                                    else "line" if out["measure"] == "balance" else "bar")
    if out["chart"] == "donut" and out["group_by"] in ("month", "week"):
        out["chart"] = "bar"   # a donut of months says nothing: bars over time
    title = (a.get("title") or "").strip()[:80]
    years = set(range(d_from.year, d_to.year + 1))
    if any(int(y) not in years for y in re.findall(r"\b(?:19|20)\d\d\b", title)):
        title = ""   # a year in the model's title that the period does not cover would mislabel the figures
    out["title"] = title
    return out, None


# ------------------------------------------------------------------------------------------------ computation
def _is_refund(e: Entry) -> bool:
    return e.amount > 0 and e.type not in ("salary", "account_transfer", "securities_sell") and (
        e.id.startswith("CTX") or bool(REFUND_TEXT.search(f"{e.text} {e.counterparty}")))


CARD_TOPIC = re.compile(r"^(cards?|card payments?|karte\w*|kartenzahlung\w*|carta|carte|carte bancaire|credit card|debit card)$", re.I)


def _term_of(e: Entry, terms: list[str]) -> str | None:
    hay = f"{e.counterparty} {e.text}".lower()
    for t in terms:
        if CARD_TOPIC.match(t):   # «card payments»: every debit and credit card purchase
            if e.type in ("debit_card", "credit_card"):
                return t
            continue
        words = TOPICS.get(t.lower()) or [t]
        if any(re.search(r"(?<![\w])" + re.escape(w.lower()), hay) for w in words):
            return t
    return None


def _week_key(d: str) -> str:
    day = dt.date.fromisoformat(d)
    return (day - dt.timedelta(days=day.weekday())).isoformat()


def _merchant_label(e: Entry) -> str:
    if e.counterparty:
        return e.counterparty[:40]
    t = re.sub(r"^(Kartenzahlung|Kreditkarte|TWINT|Lastschrift|eBill)\s+(Debit Mastercard|Visa\w*|Mastercard)?\s*(\d{2}\.\d{2}\.\d{4})?\s*", "", e.text, flags=re.I)
    return (t.strip() or e.text)[:40]


def _period_keys(group_by: str, d_from: str, d_to: str) -> list[str]:
    a, b = dt.date.fromisoformat(d_from), dt.date.fromisoformat(d_to)
    if group_by == "month":
        keys, m = [], a.replace(day=1)
        while m <= b:
            keys.append(m.strftime("%Y-%m"))
            m = A._month_add(m, 1)
        return keys
    if group_by == "week":
        keys, w = [], a - dt.timedelta(days=a.weekday())
        while w <= b:
            keys.append(w.isoformat())
            w += dt.timedelta(days=7)
        return keys
    return []


def _label(group_by: str, key: str) -> str:
    if group_by == "week":
        return f"{key[8:10]}.{key[5:7]}."
    if group_by == "category":
        return CAT_EN.get(key, key)
    return key


def _value(measure: str, e: Entry, direction: str | None) -> int | None:
    """Contribution of one entry in centimes, or None when it does not count for this measure."""
    if measure == "spending":
        if e.amount < 0:
            return -_c(e.amount)
        return -_c(e.amount) if _is_refund(e) else None
    if measure == "income":
        return _c(e.amount) if e.amount > 0 and not _is_refund(e) else None
    if measure == "count":
        d = direction or "out"
        ok = (d == "any") or (d == "out" and e.amount < 0) or (d == "in" and e.amount > 0)
        return 1 if ok else None
    return None


def compute(led: Ledger, p: dict) -> dict:
    """Groups of the measure, each {key, label, series, value (centimes or count), ids}. Pure, deterministic."""
    measure, group_by = p["measure"], p["group_by"]
    if measure == "balance":
        return _balance(led, p)
    terms = p["terms"]
    groups: dict[tuple, dict] = {}
    for e in A.external(led):
        if not p["date_from"] <= e.date <= p["date_to"]:
            continue
        if p.get("category") and e.category != p["category"]:
            continue
        if p.get("account_id") and e.account != p["account_id"]:
            continue
        if p.get("card_id") and e.account != p["card_id"]:
            continue
        amt = abs(_c(e.amount))
        if p.get("min_amount") is not None and amt < p["min_amount"]:
            continue
        if p.get("max_amount") is not None and amt > p["max_amount"]:
            continue
        term = _term_of(e, terms) if terms else None
        if terms and term is None:
            continue
        v = _value(measure, e, p.get("direction"))
        if v is None:
            continue
        series = term if len(terms) > 1 and group_by in ("month", "week") else None
        key = {"month": e.date[:7], "week": _week_key(e.date), "category": e.category,
               "merchant": term if len(terms) > 1 else _merchant_label(e),
               "account": (led.account(e.account) or {}).get("name") or e.account, "none": "Total"}[group_by]
        g = groups.setdefault((key, series), {"key": key, "series": series, "value": 0, "n": 0, "entries": []})
        g["value"] += v
        g["n"] += 1
        g["entries"].append(e)
    rows = list(groups.values())
    # time axes are complete (a month without any purchase is a real 0), category-like axes are ranked
    if group_by in ("month", "week"):
        series_list = [t for t in terms] if len(terms) > 1 else [None]
        have = {(g["key"], g["series"]) for g in rows}
        for k in _period_keys(group_by, p["date_from"], p["date_to"]):
            for s in series_list:
                if (k, s) not in have:
                    rows.append({"key": k, "series": s, "value": 0, "n": 0, "entries": []})
        order = {s: i for i, s in enumerate(series_list)}
        rows.sort(key=lambda g: (g["key"], order.get(g["series"], 0)))
    else:
        rows.sort(key=lambda g: -g["value"])
        if measure == "spending":
            rows = [g for g in rows if g["value"] > 0]   # a merchant with only refunds is not a spending slice
        if len(rows) > MAX_GROUPS + 1:
            rest = rows[MAX_GROUPS:]
            rows = rows[:MAX_GROUPS] + [{"key": "Other", "series": None, "value": sum(g["value"] for g in rest),
                                         "n": sum(g["n"] for g in rest), "entries": [e for g in rest for e in g["entries"]]}]
    for g in rows:
        g["label"] = _label(group_by, g["key"])
        g["ids"] = A._ids(g.pop("entries"))
    matched = sum(g["n"] for g in rows)
    return {"groups": rows, "matched": matched, "total": sum(g["value"] for g in rows)}


def _balance(led: Ledger, p: dict) -> dict:
    """End-of-period balance from the bank's own balance_after (raw bookings of the account)."""
    from . import daily_balance as D
    accs = [led.account(p["account_id"])] if p.get("account_id") else [a for a in led.accounts if a.get("type") in ("current", "savings")]
    accs = [a for a in accs if a]
    token = D._token_for(led)
    raw = D._raw_bookings(token, [a["account_id"] for a in accs]) if token else []
    by_acc: dict[str, list[dict]] = defaultdict(list)
    for b in raw:
        if b["booking_date"] <= led.today.isoformat():
            by_acc[b["account_id"]].append(b)
    for v in by_acc.values():
        v.sort(key=D._bid)

    def bal_at(aid: str, day: str) -> int:
        last = None
        for b in by_acc.get(aid, []):
            if b["booking_date"] > day:
                break
            last = b
        if last is not None and last.get("balance_after") is not None:
            return _c(float(last["balance_after"]))
        return _c(float((led.account(aid) or {}).get("opening_balance") or 0))   # before the first booking

    def ids_between(aid: str, a: str, b: str) -> list[str]:
        return [x["booking_id"] for x in by_acc.get(aid, []) if a <= x["booking_date"] <= b]

    rows = []
    if p["group_by"] in ("month", "week"):
        keys = _period_keys(p["group_by"], p["date_from"], p["date_to"])
        for k in keys:
            start = k + "-01" if p["group_by"] == "month" else k
            end = (_month_end(dt.date.fromisoformat(start)) if p["group_by"] == "month" else dt.date.fromisoformat(start) + dt.timedelta(days=6))
            end_s = min(end.isoformat(), p["date_to"])
            rows.append({"key": k, "series": None, "label": _label(p["group_by"], k), "n": 0,
                         "value": sum(bal_at(a["account_id"], end_s) for a in accs),
                         "ids": [i for a in accs for i in ids_between(a["account_id"], start, end_s)]})
    elif p["group_by"] == "account":
        for a in accs:
            rows.append({"key": a["account_id"], "series": None, "label": a.get("name") or a["account_id"], "n": 0,
                         "value": bal_at(a["account_id"], p["date_to"]), "ids": ids_between(a["account_id"], p["date_from"], p["date_to"])[-MAX_IDS_POINT:]})
    else:
        rows.append({"key": "Total", "series": None, "label": "Balance", "n": 0,
                     "value": sum(bal_at(a["account_id"], p["date_to"]) for a in accs),
                     "ids": [i for a in accs for i in ids_between(a["account_id"], p["date_from"], p["date_to"])][-MAX_IDS_POINT:]})
    for r in rows:
        r["ids"] = r["ids"][-MAX_IDS_POINT:]
    return {"groups": rows, "matched": len(raw), "total": rows[-1]["value"] if rows else 0,
            "accounts": [a.get("name") or a["account_id"] for a in accs]}


# ------------------------------------------------------------------------------------------------ block
MEASURE_LABEL = {"spending": "Spending", "income": "Income", "count": "Transactions", "balance": "Balance"}


def _fmt(measure: str, v: int) -> float | int:
    return v if measure == "count" else _chf(v)


def _describe(p: dict) -> str:
    what = MEASURE_LABEL[p["measure"]]
    bits = []
    if p["terms"]:
        bits.append(" vs ".join(p["terms"]) if len(p["terms"]) > 1 else p["terms"][0])
    if p.get("category"):
        bits.append(CAT_EN.get(p["category"], p["category"]))
    if bits:
        what += " " + ("on " if p["measure"] in ("spending", "count") else "from ") + ", ".join(bits)
    if p["group_by"] not in ("none",):
        what += f" by {p['group_by']}"
    return what


def build(led: Ledger, p: dict) -> tuple[dict, list[dict]]:
    r = compute(led, p)
    relaxed = []
    if p["measure"] != "balance" and r["matched"] == 0 and p["terms"] and (p.get("category") or p.get("account_id")):
        # the model often adds a guessed category or account to a merchant («Bäckerei» + «Restaurant»): the merchant
        # alone decides; the dropped filter is named in the result, never silently
        loose = {**p, "category": None, "account_id": None}
        r2 = compute(led, loose)
        if r2["matched"]:
            relaxed = [k for k in ("category", "account_id") if p.get(k)]
            p, r = loose, r2
    measure, chart = p["measure"], p["chart"]
    period = f"{p['date_from']} to {p['date_to']}"
    title = p["title"] or _describe(p)
    groups = r["groups"]
    all_ids = list(dict.fromkeys(i for g in groups for i in g["ids"]))
    if measure != "balance" and r["matched"] == 0:
        return ({"verdict": f"There are no matching transactions in your accounts from {period}, so there is nothing to show. "
                            "No widget was created.", "matched": 0, "period": period, "filters": _filters(p)}, [])
    unit = {} if measure == "count" else {"currency": "CHF"}
    total_val = _fmt(measure, r["total"])
    foot = ("Computed from your own bookings. " + ("Spending is all money out net of refunds; transfers to your own accounts, "
            "pillar 3a, investments and loan amortisation are not counted." if measure == "spending" else
            "Balance at the end of each period, from the bank's booking balances." if measure == "balance" else ""))
    if chart == "kpi":
        spec = {"type": "kpi", "title": title, "value": total_val, **unit,
                "subtitle": (f"{r['matched']} transactions · {period}" if measure != "balance" else f"{', '.join(r['accounts'])} · {p['date_to']}")}
        kind = "kpi"
    elif chart == "table":
        cols = [{"key": "label", "label": p["group_by"].capitalize() if p["group_by"] != "none" else ""}]
        if any(g["series"] for g in groups):
            cols.append({"key": "series", "label": "Merchant"})
        cols.append({"key": "value", "label": MEASURE_LABEL[measure], **({"format": "currency"} if measure != "count" else {})})
        if measure in ("spending", "income"):
            cols.append({"key": "n", "label": "Count"})
        rows = [{"label": g["label"], **({"series": g["series"]} if g["series"] else {}), "value": _fmt(measure, g["value"]),
                 **({"n": g["n"]} if measure in ("spending", "income") else {}), "_booking_ids": g["ids"][:MAX_IDS_POINT]} for g in groups]
        spec = {"type": "table", "title": title, **unit, "columns": cols, "rows": rows,
                **({"footer": {"label": "Total", "value": total_val}} if measure != "balance" else {})}
        kind = "table"
    else:
        data = [{"label": g["label"], "value": _fmt(measure, g["value"]), **({"series": g["series"]} if g["series"] and chart != "donut" else {}),
                 **({"booking_ids": g["ids"][:MAX_IDS_POINT]} if g["ids"] else {})} for g in groups]
        if chart == "donut":
            data = [d for d in data if d["value"] > 0]
        spec = {"type": chart, "title": title, **unit, "data": data,
                "x_label": {"month": "Month", "week": "Week", "category": "Category", "merchant": "Merchant", "account": "Account"}.get(p["group_by"], ""),
                "subtitle": period}
        kind = "chart"
    if relaxed:
        foot += f" No {p['terms'][0]} transaction matched the {' and '.join(relaxed)} filter, so it is not applied."
    spec["footnote"] = foot.strip()
    block = {"kind": kind, "title": title, "pinnable": True, "booking_ids": all_ids[:MAX_IDS_BLOCK], "spec": spec}
    values = [{"label": g["label"], **({"series": g["series"]} if g["series"] else {}), "value": _fmt(measure, g["value"])} for g in groups][:40]
    if measure == "balance":
        verdict = f"Widget preview «{title}»: balance of {', '.join(r['accounts'])}, {period}; latest {chf(total_val)}."
    else:
        top = max(groups, key=lambda g: g["value"]) if groups else None
        amount = (lambda v: f"{v} transactions") if measure == "count" else (lambda v: chf(v))
        verdict = (f"Widget preview «{title}» ({period}): {r['matched']} matching transactions, total {amount(total_val)}"
                   + (f"; highest {top['label']}{' ' + top['series'] if top['series'] else ''} with {amount(_fmt(measure, top['value']))}" if top and len(groups) > 1 else "")
                   + ". You can save it to your dashboard.")
    return {"verdict": verdict, "status": "preview", "title": title, "type": spec["type"], "period": period,
            "total": total_val, "values": values, "filters": _filters(p), **({"filters_not_applied": relaxed} if relaxed else {}),
            "note": "Numbers only from this result; no advice."}, [block]


def chf(x: float) -> str:
    return "CHF " + f"{x:,.2f}".replace(",", "'")


def _filters(p: dict) -> dict:
    return {k: v for k, v in (("merchant", ", ".join(p["terms"]) or None), ("category", p.get("category")), ("account_id", p.get("account_id")),
                              ("card_id", p.get("card_id"))) if v}


def run(led: Ledger, name: str, args: dict) -> tuple[dict, list[dict]]:
    p, err = parse_args(led, args or {})
    if err:
        return {"error": err}, []
    return build(led, p)


# ------------------------------------------------------------------------------------------------ view conversion
# Any block with CHF amounts can be shown again as bar / line / donut / table, optionally as the top N plus «Other»,
# entirely in code (no model): «as a bar chart», «als Balkendiagramm», «come grafico a torta», «en camembert».
VIEW_TYPES = ("bar", "line", "donut", "table")


def block_items(block: dict) -> list[dict]:
    """(label, value, booking_ids) of every amount in a block: chart data, table rows or a KPI."""
    spec = (block or {}).get("spec") or {}
    items: list[dict] = []
    if isinstance(spec.get("data"), list):
        for d in spec["data"]:
            if isinstance(d, dict) and isinstance(d.get("value"), (int, float)) and not isinstance(d.get("value"), bool):
                label = str(d.get("label", ""))
                if d.get("series"):
                    label = f"{label} · {d['series']}"
                items.append({"label": label, "value": float(d["value"]), "booking_ids": list(d.get("booking_ids") or [])})
    elif isinstance(spec.get("rows"), list) and isinstance(spec.get("columns"), list):
        cols = [c for c in spec["columns"] if isinstance(c, dict) and c.get("key")]
        money = [c["key"] for c in cols if c.get("format") == "currency"]
        if not money:
            return []
        vkey = next((k for k in money if k in ("amount", "total", "value")), money[0])
        texts = [c["key"] for c in cols if c.get("format") not in ("currency", "date") and c["key"] not in ("n", "count")]
        dates = [c["key"] for c in cols if c.get("format") == "date"]
        for r in spec["rows"]:
            if not isinstance(r, dict) or not isinstance(r.get(vkey), (int, float)) or isinstance(r.get(vkey), bool):
                continue
            label = " · ".join(str(r[k]) for k in texts if r.get(k) not in (None, "")) or "—"
            if dates and r.get(dates[0]):
                label = f"{label} ({r[dates[0]]})"
            items.append({"label": label, "value": float(r[vkey]), "booking_ids": list(r.get("_booking_ids") or r.get("booking_ids") or [])})
    elif spec.get("type") == "kpi" and isinstance(spec.get("value"), (int, float)):
        items.append({"label": spec.get("title") or block.get("title") or "Total", "value": float(spec["value"]),
                      "booking_ids": list(block.get("booking_ids") or [])})
    return items


def top_with_other(items: list[dict], top_n: int) -> list[dict]:
    if top_n < 1 or len(items) <= top_n:
        return items
    ranked = sorted(items, key=lambda x: -abs(x["value"]))
    rest = ranked[top_n:]
    other = {"label": f"Other ({len(rest)})", "value": round(sum(x["value"] for x in rest), 2),
             "booking_ids": [i for x in rest for i in x["booking_ids"]][:MAX_IDS_POINT]}
    return ranked[:top_n] + [other]


def convert_block(block: dict, view: str, top_n: int | None = None, title: str | None = None) -> dict | None:
    """The same amounts as another view. Returns None when the block carries no CHF amounts."""
    items = block_items(block)
    if not items or view not in VIEW_TYPES:
        return None
    if top_n:
        items = top_with_other(items, top_n)
    spec0 = block.get("spec") or {}
    title = title or block.get("title") or spec0.get("title") or "Widget"
    if view == "donut":
        items = [x for x in items if x["value"] > 0] or [{**x, "value": abs(x["value"])} for x in items]
    total = round(sum(x["value"] for x in items), 2)
    if view == "table":
        spec = {"type": "table", "title": title, "currency": "CHF",
                "columns": [{"key": "label", "label": ""}, {"key": "value", "label": "Amount", "format": "currency"}],
                "rows": [{"label": x["label"], "value": x["value"], "_booking_ids": x["booking_ids"][:MAX_IDS_POINT]} for x in items],
                "footer": {"label": "Total", "value": total}}
        kind = "table"
    else:
        spec = {"type": view, "title": title, "currency": "CHF", "x_label": spec0.get("x_label", ""),
                "data": [{"label": x["label"], "value": x["value"], **({"booking_ids": x["booking_ids"][:MAX_IDS_POINT]} if x["booking_ids"] else {})}
                         for x in items]}
        kind = "chart"
    for k in ("subtitle", "footnote"):
        if spec0.get(k):
            spec[k] = spec0[k]
    ids = list(dict.fromkeys(list(block.get("booking_ids") or []) + [i for x in items for i in x["booking_ids"]]))
    out = {"kind": kind, "title": title, "pinnable": True, "booking_ids": ids[:MAX_IDS_BLOCK], "spec": spec}
    for k in ("card_transaction_ids",):
        if block.get(k):
            out[k] = block[k]
    return out


def view_summary(block: dict) -> dict:
    items = block_items(block)
    top = max(items, key=lambda x: abs(x["value"])) if items else None
    return {"title": block.get("title"), "type": (block.get("spec") or {}).get("type"), "total": round(sum(x["value"] for x in items), 2),
            "items": len(items), "largest": {"label": top["label"], "value": top["value"]} if top else None}
