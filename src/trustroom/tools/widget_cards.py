"""Two dashboard-friendly views on data other tools already compute:

- `bills_calendar`: the bills of `bills_due_soon` drawn as a month grid, one coloured dot per due bill
  (rent, taxes, subscriptions, insurance, other).
- `subscription_tracker`: the subscriptions and memberships from `subscriptions_overview`, each flagged when its
  price went up (from `price_changes`) or a higher amount is already announced.

Both reuse the existing calculations unchanged and only re-shape them. Each block is an ordinary `table` (so the chat,
the eval and the dashboard fallback keep working) with a `view` key; the chat UI and the dashboard
(web/html_widgets.py) draw that view.
"""

from __future__ import annotations

import datetime as dt
import re

from trustroom.banking.ledger import Ledger

from . import household_budget as H
from .spending_patterns import price_changes

_c, _chf, fmt, dmy = H._c, H._chf, H.fmt, H.dmy


def _p(desc: str, props: dict) -> dict:
    return {"description": desc, "parameters": {"type": "object", "properties": props}}


# ------------------------------------------------------------------------------------------- bills calendar
KIND_RX = [
    ("saving", re.compile(r"depot|säule 3a|saeule 3a|pillar 3a|sparkonto|vorsorgekonto|notgroschen|savings", re.I)),
    ("card", re.compile(r"(visa|mastercard|kreditkarte|credit card).{0,30}(abrechnung|statement|rechnung)", re.I)),
    ("rent",re.compile(r"miete|mietzins|loyer|affitto|rent", re.I)),
    ("tax", re.compile(r"steuer|impôt|impost|tax", re.I)),
    ("insurance", re.compile(r"prämie|praemie|versicherung|krankenkasse|assurance|assicuraz|insurance|premium", re.I)),
    ("subscription", re.compile(r"\babo|abonnement|internet|mobile|streaming|netflix|spotify|fitness|subscription", re.I)),
]
CAT_KIND = {"Wohnen & Nebenkosten": "rent", "Steuern & Gebühren": "tax", "Versicherungen": "insurance",
            "Abos & Telekom": "subscription", "Freizeit & Ferien": "subscription"}
KIND_LABEL = {"rent": "Rent", "tax": "Taxes", "insurance": "Insurance", "subscription": "Subscriptions", "card": "Card bill",
              "saving": "Own savings", "other": "Other"}


def _bill_kind(led: Ledger, payee: str, what: str) -> str:
    for kind, rx in KIND_RX:
        if rx.search(f"{what} {payee}"):
            return kind
    cat = next((e.category for e in reversed(led.entries) if e.counterparty == payee), None)
    return CAT_KIND.get(cat or "", "other")


def calendar_days(led: Ledger, months_back: int = 12) -> dict:
    """Day-by-day payments for the interactive dashboard calendar: the customer's booked transactions of the last
    `months_back` months and the bills scheduled in the e-banking. Compact: {iso date: [[payee, amount, kind, scheduled]]}.
    Amounts are the bookings' own (negative = money out); nothing is computed here but grouping by day."""
    first = (led.today.replace(day=1) - dt.timedelta(days=31 * (months_back - 1))).replace(day=1)
    days: dict[str, list] = {}
    for e in led.entries:
        if e.date < first.isoformat():
            continue
        kind = ("income" if e.amount > 0 else "saving" if e.own_transfer else
                {"Wohnen & Nebenkosten": "rent", "Steuern & Gebühren": "tax", "Versicherungen": "insurance",
                 "Abos & Telekom": "subscription"}.get(e.category, "other"))
        days.setdefault(e.date[:10], []).append([(e.counterparty or e.text)[:48], round(e.amount, 2), kind, 0])
    booked_until = max((e.date[:10] for e in led.entries), default="")
    for u in led.upcoming:
        d = str(u.get("due_date") or "")[:10]
        if d and d > booked_until:
            amt = -abs(float(u.get("amount_chf") or u.get("amount") or 0))
            days.setdefault(d, []).append([(u.get("payee_name") or "")[:48], round(amt, 2),
                                           _bill_kind(led, u.get("payee_name") or "", u.get("description") or ""), 1])
    keys = sorted(days)
    return {"today": led.today.isoformat(), "first": first.isoformat()[:7], "last": (keys[-1] if keys else led.today.isoformat())[:7],
            "days": days}


def bills_calendar(led: Ledger, a: dict):
    days = int(a.get("days") or 30)
    res, blocks = H.bills_due_soon(led, {**a, "days": days})
    base = blocks[0]
    rows = [{**r, "kind": _bill_kind(led, r["payee"], r.get("what") or "")} for r in base["spec"]["rows"]]
    by_kind: dict[str, int] = {}
    for r in rows:
        by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + _c(r["amount"])
    end = dt.date.fromisoformat(res["until"])
    title = f"Bills calendar until {dmy(end)}"
    spec = {**base["spec"], "title": title, "rows": rows,
            "columns": [{"key": "due_date", "label": "Due", "format": "date"}, {"key": "payee", "label": "To"},
                        {"key": "amount", "label": "Amount", "format": "currency"}],
            "start": led.today.isoformat(), "end": end.isoformat(),
            "legend": [{"kind": k, "label": KIND_LABEL[k], "total": _chf(v)} for k, v in sorted(by_kind.items(), key=lambda x: -x[1])]}
    block = {"kind": "table", "view": "calendar", "title": title, "pinnable": True, "booking_ids": base.get("booking_ids") or [], "spec": spec}
    out = {**res, "by_kind": {KIND_LABEL[k]: _chf(v) for k, v in by_kind.items()}}
    return out, [block]


# ------------------------------------------------------------------------------------------- subscription tracker
SUB_CATS = {"Abos & Telekom", "Freizeit & Ferien", "Mobilität"}


def _per_month_c(x: dict, amount: float) -> int:
    c = _c(amount)
    return c if x["frequency"] == "monthly" else c // 3 if x["frequency"] == "quarterly" else c // 12


def subscription_tracker(led: Ledger, a: dict):
    res, blocks = H.subscriptions_overview(led, {})
    changes = {x["name"]: x for x in price_changes(led)["items"]}
    rows, ids_all, up_rows = [], [], []
    for r in blocks[0]["spec"]["rows"]:
        pc = changes.get(r["to"])
        if r["category"] not in SUB_CATS and not (pc and pc["kind"] == "subscription"):
            continue   # rent, insurance, loans, utilities and fees are not subscriptions
        flag, change = "", ""
        if pc and pc["latest"] > pc["first"] + 0.004:
            flag = "up"
            change = f"CHF {fmt(pc['first'])} → {fmt(pc['latest'])} since {dmy(pc['last_change'])}" if pc["last_change"] else ""
            up_rows.append((r["to"], pc))
        elif pc and pc.get("announced") and pc["announced"]["to"] > pc["announced"]["from"] + 0.004:
            flag = "announced"
            change = f"CHF {fmt(pc['announced']['to'])} from {dmy(pc['announced']['date'])}"
        rows.append({"to": r["to"], "rhythm": r["rhythm"], "amount": r["amount"], "per_month": r["per_month"],
                     "change": change, "flag": flag, "_booking_ids": r.get("_booking_ids") or []})
        ids_all += r.get("_booking_ids") or []
    hint = res.get("telecom_hint")
    if hint:
        for row in rows:
            if row["to"] in hint["providers"] and not row["flag"]:
                row["flag"], row["change"] = "telecom", f"{len(hint['providers'])} phone/internet contracts"
    rows.sort(key=lambda r: ({"up": 0, "announced": 1, "telecom": 2}.get(r["flag"], 3), -r["per_month"]))
    total = sum(_c(r["per_month"]) for r in rows)
    extra = sum(_per_month_c(pc, pc["latest"]) - _per_month_c(pc, pc["first"]) for _, pc in up_rows)
    verdict = (f"You have {len(rows)} subscriptions and memberships, about CHF {fmt(_chf(total))} per month together."
               + (f" {len(up_rows)} got more expensive: " + "; ".join(f"{n} CHF {fmt(pc['first'])} → {fmt(pc['latest'])}" for n, pc in up_rows)
                  + f", together CHF {fmt(_chf(extra))} more per month than before." if up_rows else " None of them changed its price.")
               + (f" You pay {len(hint['providers'])} phone/internet providers ({', '.join(hint['providers'])}); check whether you still need all contracts." if hint else ""))
    title = "Subscription tracker"
    spec = {"type": "table", "title": title, "currency": "CHF",
            "subtitle": f"About CHF {fmt(_chf(total))} per month" + (f" · {len(up_rows)} got more expensive" if up_rows else ""),
            "columns": [{"key": "to", "label": "Subscription"}, {"key": "rhythm", "label": "Rhythm"},
                        {"key": "per_month", "label": "Per month", "format": "currency"}, {"key": "change", "label": "Price change"}],
            "rows": rows, "footer": {"to": "Total per month", "per_month": _chf(total)},
            "footnote": "Subscriptions, memberships, phone, internet and travel passes from your bookings. Yearly and quarterly ones are shown per month. "
                        "The bank cannot see whether you still use a subscription."}
    block = {"kind": "table", "view": "tracker", "title": title, "pinnable": True, "booking_ids": list(dict.fromkeys(ids_all))[:400], "spec": spec}
    out = {"verdict": verdict, "count": len(rows), "total_per_month": _chf(total), "more_per_month_since_increases": _chf(extra),
           "subscriptions": [{k: r[k] for k in ("to", "rhythm", "per_month", "change")} for r in rows],
           "note": "Never recommend a provider. Whether a subscription is still used cannot be seen from bookings: ask the customer."}
    return out, [block]


# ------------------------------------------------------------------------------------------- savings goal rings
MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def savings_goal_rings(led: Ledger, a: dict):
    """The savings goals of `savings_goals_status` (goals.py, unchanged) as progress rings: share of the target saved,
    and when it is reached at the pace of the last 6 months."""
    from .goals import savings_goals_status
    res, blocks = savings_goals_status(led, {})
    rows = []
    for r in (blocks[0]["spec"]["rows"] if blocks else []):
        target, bal, pace = float(r["target"]), float(r["balance"]), float(r["per_month_6m"])
        pct = 0 if target <= 0 else min(100, int(bal / target * 100))
        if bal >= target:
            when, state = "goal amount covered", "done"
        elif pace > 0:
            n = -(-_c(target - bal) // max(_c(pace), 1))
            m = led.today.month - 1 + n
            when, state = f"on track by {MONTHS_EN[m % 12]} {led.today.year + m // 12}", "on_track"
        else:
            when, state = "not growing in the last 6 months", "stalled"
        rows.append({"goal": r["goal"], "account": r["account"], "target": target, "balance": bal, "pct": pct,
                     "per_month_6m": pace, "when": when, "state": state, "_booking_ids": r.get("_booking_ids") or []})
    title = "Savings goals"
    spec = {"type": "table", "title": title, "currency": "CHF",
            "columns": [{"key": "goal", "label": "Goal"}, {"key": "pct", "label": "Saved", "format": "percent"},
                        {"key": "balance", "label": "Now", "format": "currency"}, {"key": "when", "label": ""}],
            "rows": rows, "footnote": "Goals as set on your accounts. Pace: net change of the account over the last 6 full months.",
            "today": led.today.isoformat()}   # the what-if slider on the dashboard tile counts months from here
    block = {"kind": "table", "view": "goals", "title": title, "pinnable": True,
             "booking_ids": (blocks[0].get("booking_ids") if blocks else []) or [], "spec": spec}
    verdict = ("; ".join(f"{r['goal']}: {r['pct']} % saved (CHF {fmt(r['balance'])} of {fmt(r['target'])}), {r['when']}" for r in rows) + "."
               if rows else res.get("verdict"))
    return {"verdict": verdict, "goals": [{k: r[k] for k in ("goal", "pct", "balance", "target", "when")} for r in rows]}, [block]


TOOL_DEFS = {
    "savings_goal_rings": _p("«Savings goal progress» / «goal ring»: how much of each savings goal is saved (in %) and when it is reached "
                             "at the current pace.", {}),
    "bills_calendar": _p("«Show my bills as a calendar» / «bills calendar widget»: month grid with a dot on each day a bill is due "
                         "(rent, taxes, subscriptions, insurance), with totals. Default next 30 days.",
                         {"days": {"type": "integer", "description": "default 30"}}),
    "subscription_tracker": _p("«Subscription tracker» / «track my subscriptions»: subscriptions and memberships only, total per month, "
                               "flags price increases and several phone/internet contracts.", {}),
}

_FUN = {"bills_calendar": bills_calendar, "subscription_tracker": subscription_tracker, "savings_goal_rings": savings_goal_rings}


def run(led: Ledger, name: str, args: dict):
    return _FUN[name](led, args or {})
