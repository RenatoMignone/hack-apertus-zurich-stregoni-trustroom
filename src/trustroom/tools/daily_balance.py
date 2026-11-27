"""Daily balance of the everyday account: one point per calendar day, every drop explained by its payments.

Tool `daily_balance(days_back=90, days_ahead=0|30, account_id=None, all_accounts=False)`.

Balance per day is EXACT: it is the bank's own `balance_after` of the last booking of that day on the account
(carried forward on days without bookings). The Ledger does not keep `balance_after` and replaces card
settlements with the individual card purchases, so this plugin reads the raw bank bookings of the account
from the banking API (same token as the cached Ledger). A card settlement is shown as ONE item on the day the
bank debited it («Credit card bill»), with the biggest card purchases it paid as its explanation.

All sums in integer centimes. The model gets a short summary plus a `verdict` (3 biggest drops + lowest point),
the UI gets a `daily` block; `block["pin_spec"]` is a declarative line chart for the dashboard.
"""

from __future__ import annotations

import datetime as dt
import re
import time

import httpx

from trustroom.banking import analytics as A
from trustroom.banking.analytics import _c, _chf
from trustroom.banking.ledger import BANKING_API_URL, Ledger

MAX_BACK = 120
MAX_ITEMS = 8
TOP_DROPS = 3
_raw_cache: dict[str, tuple[float, list[dict]]] = {}

CAT_EN = {"Einkommen": "Income", "Sparen & Übertrag": "Savings & transfers", "Bargeld": "Cash",
          "Kredite & Leasing": "Loans & leasing", "Steuern & Gebühren": "Taxes & fees", "Abos & Telekom": "Subscriptions & telecom",
          "Freizeit & Ferien": "Leisure & holidays", "Gesundheit": "Health", "Kinder & Familie": "Children & family",
          "Lebensmittel": "Groceries", "Mobilität": "Transport", "Restaurant & Ausgang": "Eating out", "Spenden": "Donations",
          "Versicherungen": "Insurance", "Wohnen & Nebenkosten": "Housing", "Sonstiges": "Other", "Kreditkarte": "Credit card"}
RENT_RX = re.compile(r"miete|mietzins|loyer|affitto|\brent\b|verwaltung|immobilien|wohnbau", re.I)


# ------------------------------------------------------------------------------------------------ data
def _token_for(led: Ledger) -> str | None:
    """The access token of this Ledger (the Ledger cache is keyed by token)."""
    from trustroom.banking import ledger as L   # the Ledger cache (this module moved from banking/ to tools/)
    same = next((tok for tok, (_, l) in list(L._cache.items()) if l is led), None)
    if same:
        return same
    cust = (led.customer or {}).get("customer_id")   # a newer cached Ledger of the same customer: its token works too
    fresh = sorted(((ts, tok) for tok, (ts, l) in list(L._cache.items()) if cust and (l.customer or {}).get("customer_id") == cust), reverse=True)
    return fresh[0][1] if fresh else None


def _raw_bookings(token: str, account_ids: list[str]) -> list[dict]:
    key = token + "|" + ",".join(account_ids)
    hit = _raw_cache.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    out: list[dict] = []
    with httpx.Client(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=20) as http:
        for acc in account_ids:
            offset = 0
            while True:
                r = http.get("/bookings", params={"account": acc, "limit": 500, "offset": offset, "sort": "booking_date"})
                r.raise_for_status()
                page = r.json()
                items = [b for b in page.get("items", []) if b.get("account_id") == acc]
                out += items
                offset += len(page.get("items", []))
                if not page.get("items") or offset >= page.get("total", offset):
                    break
    _raw_cache[key] = (time.time(), out)
    return out


def _bid(b: dict) -> tuple:
    m = re.search(r"(\d+)$", b["booking_id"])
    return (b["booking_date"], int(m.group(1)) if m else 0, b["booking_id"])


def _clean(text: str) -> str:
    t = re.sub(r"^(Kartenzahlung|Kreditkarte)\s+(Debit Mastercard|Visa\w*|Mastercard)?\s*\d{2}\.\d{2}\.\d{4}\s*", "", text or "", flags=re.I)
    return re.sub(r"\s+", " ", t).strip()[:60]


# ------------------------------------------------------------------------------------------------ core
def daily_balance(led: Ledger, days_back: int = 90, days_ahead: int = 0, account_id: str | None = None) -> dict:
    days_back = max(30, min(int(days_back or 90), MAX_BACK))   # a drop needs context: at least 30 days
    days_ahead = 30 if int(days_ahead or 0) > 0 else 0
    if account_id and str(account_id).lower() in ("all", "*", "total"):
        accs = [a for a in led.accounts if a["type"] not in ("pillar3a", "pillar_3a", "3a")]
        name = "All accounts (without pillar 3a)"
    else:
        acc = led.account(account_id) if account_id else None
        acc = acc or led.main_account()
        accs, name = [acc], acc["name"]
    aids = [a["account_id"] for a in accs]
    today = led.today
    start = today - dt.timedelta(days=days_back - 1)
    s_iso, t_iso = start.isoformat(), today.isoformat()

    token = _token_for(led)
    try:
        raw = _raw_bookings(token, aids) if token else []
    except httpx.HTTPError as e:   # bank API unavailable: fall back to the Ledger (balances walked back)
        print(f"daily_balance: raw bookings unavailable: {e}")
        raw = []
    exact = bool(raw)
    entry_by_id = {e.id: e for e in led.entries}
    purchases_by_settle: dict[str, list] = {}
    for e in led.entries:
        if e.type == "credit_card":
            for i in e.link_ids:
                purchases_by_settle.setdefault(i, []).append(e)

    if not exact:   # fallback (no token found): Ledger entries, balance walked back from today's balance
        raw = [{"booking_id": e.id, "account_id": e.account, "booking_date": e.date, "amount": e.amount, "balance_after": None,
                "booking_text": e.text, "counterparty_name": e.counterparty, "transaction_type": e.type}
               for e in led.entries if e.account in aids]
    raw = sorted((b for b in raw if b["booking_date"] <= t_iso), key=_bid)

    # end-of-day balance per account, in centimes
    bal_by_acc: dict[str, dict[str, int]] = {a: {} for a in aids}
    opening: dict[str, int] = {}
    for a in accs:
        aid = a["account_id"]
        rows = [b for b in raw if b["account_id"] == aid]
        if exact:
            before = [b for b in rows if b["booking_date"] < s_iso]
            opening[aid] = _c(float(before[-1]["balance_after"])) if before else _c(float(a.get("opening_balance") or 0))
            for b in rows:
                bal_by_acc[aid][b["booking_date"]] = _c(float(b["balance_after"]))
        else:
            cur = _c(float(a["current_balance_chf"]))
            for b in reversed(rows):
                bal_by_acc[aid].setdefault(b["booking_date"], cur)
                cur -= _c(float(b["amount"]))
                if b["booking_date"] < s_iso:
                    opening.setdefault(aid, cur)
            opening.setdefault(aid, cur)

    internal = set(aids) if len(aids) > 1 else set()
    own_ibans = {a.get("iban", "").replace(" ", "") for a in accs if a.get("iban")}
    by_day: dict[str, list[dict]] = {}
    for b in raw:
        if b["booking_date"] >= s_iso:
            by_day.setdefault(b["booking_date"], []).append(b)

    points, last = [], dict(opening)
    prev_total = sum(opening.values())
    for k in range(days_back):
        d = (start + dt.timedelta(days=k)).isoformat()
        for aid in aids:
            if d in bal_by_acc[aid]:
                last[aid] = bal_by_acc[aid][d]
        total = sum(last.values())
        cin = cout = 0
        items = []
        for b in by_day.get(d, []):
            amt = _c(float(b["amount"]))
            iban = (b.get("counterparty_iban") or "").replace(" ", "")
            is_internal = bool(internal) and (iban in own_ibans or b["transaction_type"] == "account_transfer")
            if not is_internal:
                if amt > 0:
                    cin += amt
                else:
                    cout -= amt
            e = entry_by_id.get(b["booking_id"])
            if b["transaction_type"] == "card_settlement":
                buys = sorted(purchases_by_settle.get(b["booking_id"], []), key=lambda x: x.amount)
                what = ", ".join(f"{(x.counterparty or _clean(x.text))[:22]} {-x.amount:.2f}" for x in buys[:4])
                item = {"text": "Credit card bill" + (f" ({len(buys)} purchases)" if buys else ""), "amount": _chf(amt),
                        "category": "Credit card", "ids": [b["booking_id"]], "type": "card_settlement",
                        **({"detail": "Biggest: " + what} if what else {})}
            else:
                cat = e.category if e else "Sonstiges"
                item = {"text": (b.get("counterparty_name") or _clean(b["booking_text"]))[:48], "amount": _chf(amt),
                        "category": CAT_EN.get(cat, cat), "ids": [b["booking_id"]], "type": b["transaction_type"]}
                note = _clean(b["booking_text"])
                if note and not note.lower().startswith(item["text"].lower()[:5]):   # skip «LIDL WINTERTHUR» under «Lidl»
                    item["detail"] = note
            if is_internal:
                item["internal"] = True
            items.append(item)
        items.sort(key=lambda x: -abs(_c(x["amount"])))
        p = {"date": d, "balance": _chf(total), "in": _chf(cin), "out": _chf(cout), "change": _chf(total - prev_total),
             "ids": [i for it in items for i in it["ids"]], "items": items[:MAX_ITEMS], "count": len(items)}
        if len(items) > MAX_ITEMS:
            p["more"] = len(items) - MAX_ITEMS
        points.append(p)
        prev_total = total

    # notable days: salary, rent, biggest drops
    for p in points:
        types = {it["type"] for it in p["items"]}
        if "salary" in types:
            p["label"], p["tag"] = "Salary", "salary"
        elif any(it["amount"] <= -400 and (it["category"] == "Housing" and RENT_RX.search(it["text"] + " " + it.get("detail", ""))) for it in p["items"]):
            p["label"], p["tag"] = "Rent", "rent"
    drops = sorted((p for p in points if _c(p["change"]) < 0), key=lambda p: _c(p["change"]))[:TOP_DROPS]
    for p in drops:
        top = next((it for it in p["items"] if it["amount"] < 0 and not it.get("internal")), None)
        if top and "label" not in p:
            p["label"], p["tag"] = (top["text"].split(" (")[0])[:18], "drop"
        p["drop_rank"] = drops.index(p) + 1
    low = min(points, key=lambda p: _c(p["balance"]))

    forecast = []
    if days_ahead and len(accs) == 1:
        f = A.liquidity_forecast(led, days_ahead, aids[0])
        daily_c = _c(f["daily_spending_average_90d"])
        base = _c(float(f["start_balance"]))
        evs = f["points"]
        for k in range(1, days_ahead + 1):
            d = (today + dt.timedelta(days=k)).isoformat()
            planned = base + sum(_c(ev["amount"]) for ev in evs if ev["date"] <= d)
            lab = [ev["label"] for ev in evs if ev["date"] == d]
            forecast.append({"date": d, "balance": _chf(planned - daily_c * k), **({"events": lab[:3]} if lab else {})})
        f_low = min(forecast, key=lambda x: _c(x["balance"])) if forecast else None
    else:
        f_low, daily_c = None, 0

    return {"account_name": name, "account_ids": aids, "exact": exact, "from": s_iso, "to": t_iso, "points": points,
            "forecast": forecast, "lowest": {"date": low["date"], "balance": low["balance"]}, "drops": drops,
            "forecast_lowest": f_low, "daily_spending": _chf(daily_c),
            "start_balance": _chf(sum(opening.values())), "end_balance": points[-1]["balance"]}


# ------------------------------------------------------------------------------------------------ tool
def _money(v: float) -> str:
    return f"{v:.2f}"


def run(led: Ledger, name: str, args: dict) -> tuple[dict, list[dict]]:
    a = args or {}
    acc = "all" if a.get("all_accounts") or str(a.get("account_id") or "").lower() == "all" else a.get("account_id")
    r = daily_balance(led, a.get("days_back") or 90, a.get("days_ahead") or 0, acc)
    pts = r["points"]
    drops_txt = []
    for p in r["drops"]:
        outs = [it for it in p["items"] if it["amount"] < 0 and not it.get("internal")][:2]
        what = " and ".join(f"{it['text']}{' (to your own savings)' if it['category'] == 'Savings & transfers' else ''} (CHF {_money(-it['amount'])})"
                            for it in outs) or "several payments"
        drops_txt.append({"date": p["date"], "drop": _money(-p["change"]), "what": what})
    net_c = _c(r["end_balance"]) - _c(r["start_balance"])
    trend = f"rose by CHF {_money(_chf(net_c))}" if net_c > 0 else f"fell by CHF {_money(_chf(-net_c))}" if net_c < 0 else "stayed the same"
    verdict = (f"The balance of {r['account_name']} {trend}, from CHF {_money(r['start_balance'])} (start of {r['from']}) to CHF {_money(r['end_balance'])} ({r['to']}); "
               f"lowest CHF {_money(r['lowest']['balance'])} on {r['lowest']['date']}. "
               "Biggest drops: " + "; ".join(f"{d['date']} −CHF {d['drop']}: {d['what']}" for d in drops_txt) + ".")
    if r["forecast"]:
        neg = next((f for f in r["forecast"] if f["balance"] < 0), None)
        fl = r["forecast_lowest"]
        verdict += (f" WARNING: with average daily spending the balance is expected to go below zero on {neg['date']} (CHF {_money(neg['balance'])})."
                    if neg else f" Forecast: stays above zero; lowest expected CHF {_money(fl['balance'])} on {fl['date']}.")
    summary = {"account": r["account_name"], "period": f"{r['from']} to {r['to']}", "balance_start": r["start_balance"],
               "balance_end": r["end_balance"], "change": _chf(net_c), "verdict": verdict,
               "lowest": r["lowest"], "biggest_drops": drops_txt,
               "salary_days": [p["date"] for p in pts if p.get("tag") == "salary"],
               "rent_days": [p["date"] for p in pts if p.get("tag") == "rent"],
               "note": "The chart below shows every day; the customer can click a day to see its payments. Mention 2-3 drops, do not list days."}
    if r["forecast"]:
        fl = r["forecast_lowest"]
        summary["forecast_30_days"] = {"end": r["forecast"][-1]["date"], "balance_end": r["forecast"][-1]["balance"],
                                       "lowest": {"date": fl["date"], "balance": fl["balance"]},
                                       "average_daily_spending": r["daily_spending"]}
    if not r["exact"]:
        summary["note"] += " Balances reconstructed from bookings (bank balance not available)."

    title = f"Daily balance · {r['account_name']}"
    all_ids = list(dict.fromkeys(i for p in pts for i in p["ids"]))
    spec = {"type": "daily", "title": title, "currency": "CHF", "account_name": r["account_name"],
            "from": r["from"], "to": r["to"], "days_back": len(pts), "exact": r["exact"],
            "points": [{k: v for k, v in p.items() if k in ("date", "balance", "in", "out", "change", "ids", "items", "count", "more", "label", "tag", "drop_rank")} for p in pts],
            "lowest": r["lowest"],
            "footnote": ("End-of-day balance as booked by the bank" if r["exact"] else "Balance reconstructed from your bookings")
                        + (f"; dashed: forecast with scheduled payments, expected income and CHF {_money(r['daily_spending'])} average daily spending." if r["forecast"] else ".")}
    if r["forecast"]:
        spec["forecast_points"] = r["forecast"]
        spec["forecast_lowest"] = r["forecast_lowest"]
    pin_data = [{"label": p["date"], "value": p["balance"], "series": "balance", **({"booking_ids": p["ids"][:20]} if p["ids"] else {})} for p in pts]
    pin_data += [{"label": f["date"], "value": f["balance"], "series": "forecast"} for f in r["forecast"]]
    pin_spec = {"type": "line", "title": title, "currency": "CHF", "data": pin_data,
                "footnote": "End-of-day balance; click a point to see that day's transactions."}
    block = {"kind": "daily", "title": title, "pinnable": True, "booking_ids": all_ids[:400], "spec": spec, "pin_spec": pin_spec}
    return summary, [block]


TOOL_DEFS = {
    "daily_balance": {
        "description": ("Daily balance chart of the account: see every day, each drop and which payments caused it (interactive, click a day). "
                        "Use for: how did my balance develop, show me my account day by day, why did my balance drop, "
                        "where did my money go this month day by day, daily view, Kontostand Tag für Tag, warum ist mein Saldo gesunken. "
                        "Set days_ahead=30 to continue the line with the forecast."),
        "parameters": {"type": "object", "properties": {
            "days_back": {"type": "integer", "description": "days of history: 30 or 90 (min 30, max 120), default 90"},
            "days_ahead": {"type": "integer", "description": "0 = history only (default), 30 = add the 30-day forecast"},
            "account_id": {"type": "string", "description": "account ID; default the everyday account"},
            "all_accounts": {"type": "boolean", "description": "ONLY when the customer explicitly asks for all accounts together / total money; default false = the everyday account"},
        }},
    },
}
