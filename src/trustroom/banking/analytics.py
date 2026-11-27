"""Pure analysis functions over a Ledger. Every figure is computed here, in code, and carries the IDs
of the movements it is based on (`ids`), so the e-banking can open them. The language model never adds,
subtracts or estimates: it only chooses which function to call and phrases the result.

Amounts are summed in integer centimes to avoid rounding drift, and converted to CHF on output.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
import statistics
from collections import defaultdict

from .ledger import Entry, Ledger


def _c(x: float) -> int:
    return round(x * 100)


def _chf(c: int) -> float:
    return round(c / 100, 2)


def _ids(entries: list[Entry]) -> list[str]:
    out, seen = [], set()
    for e in entries:
        for i in e.link_ids:
            if i not in seen:
                seen.add(i)
                out.append(i)
    return out


def _month_add(d: dt.date, months: int) -> dt.date:
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def last_full_months(today: dt.date, n: int) -> list[str]:
    first = today.replace(day=1)
    return [_month_add(first, -i).strftime("%Y-%m") for i in range(n, 0, -1)]


def external(led: Ledger) -> list[Entry]:
    """Money really coming in or going out: transfers between the customer's own accounts excluded."""
    return [e for e in led.entries if not e.own_transfer and e.date <= led.today.isoformat()]


# ------------------------------------------------------------------------------------------------
def monthly_cashflow(led: Ledger, months: int = 6) -> dict:
    """Income, spending and the difference per month, for the last `months` full months."""
    keys = last_full_months(led.today, months)
    rows = {k: {"in": 0, "out": 0, "ids": []} for k in keys}
    for e in external(led):
        k = e.date[:7]
        if k in rows:
            rows[k]["in" if e.amount > 0 else "out"] += _c(e.amount)
            rows[k]["ids"] += e.link_ids
    out = [{"month": k, "income": _chf(v["in"]), "spending": _chf(-v["out"]), "net": _chf(v["in"] + v["out"]),
            "ids": list(dict.fromkeys(v["ids"]))} for k, v in rows.items()]
    total = sum(_c(r["net"]) for r in out)
    negative = [r["month"] for r in out if r["net"] < 0]
    return {"months": out, "net_total": _chf(total), "net_average": _chf(total // max(len(out), 1)),
            "months_negative": negative, "period": f"{keys[0]} to {keys[-1]}"}


def spending_by_category(led: Ledger, date_from: str, date_to: str, top: int = 6) -> dict:
    """Spending per category in a period (own transfers and savings excluded); top N plus «Other»."""
    groups: dict[str, list[Entry]] = defaultdict(list)
    for e in external(led):
        if e.amount < 0 and date_from <= e.date <= date_to:
            groups[e.category].append(e)
    rows = sorted(({"category": k, "amount": _chf(-sum(_c(e.amount) for e in v)), "count": len(v), "ids": _ids(v)}
                   for k, v in groups.items()), key=lambda r: -r["amount"])
    if len(rows) > top + 1:
        rest = rows[top:]
        rows = rows[:top] + [{"category": "Other", "amount": _chf(sum(_c(r["amount"]) for r in rest)),
                              "count": sum(r["count"] for r in rest), "ids": [i for r in rest for i in r["ids"]],
                              "includes": [r["category"] for r in rest]}]
    total = sum(_c(r["amount"]) for r in rows)
    for r in rows:
        r["share_pct"] = round(100 * _c(r["amount"]) / total, 1) if total else 0.0
    return {"date_from": date_from, "date_to": date_to, "total_spending": _chf(total), "categories": rows}


def category_trend(led: Ledger, months: int = 6) -> dict:
    """Spending per category and month, to see which category grows."""
    keys = last_full_months(led.today, months)
    grid: dict[str, dict[str, int]] = defaultdict(lambda: {k: 0 for k in keys})
    for e in external(led):
        if e.amount < 0 and e.date[:7] in keys:
            grid[e.category][e.date[:7]] += -_c(e.amount)
    rows = []
    for cat, per in grid.items():
        first, last = per[keys[0]] + per[keys[1]], per[keys[-2]] + per[keys[-1]]
        rows.append({"category": cat, "per_month": {k: _chf(v) for k, v in per.items()},
                     "first_two_months": _chf(first), "last_two_months": _chf(last), "change": _chf(last - first)})
    rows.sort(key=lambda r: -r["change"])
    return {"months": keys, "categories": rows}


# ------------------------------------------------------------------------------------------------
SCHEDULED = {"ebill", "direct_debit", "standing_order", "qr_bill"}
TELECOM = re.compile(r"swisscom|salt|sunrise|wingo|yallo|lebara|m-budget mobile|quickline|upc|init7|coop mobile", re.I)


def recurring_payments(led: Ledger, months: int = 6) -> dict:
    """Payments to the same counterparty in at least 4 of the last `months` months (subscriptions,
    premiums, rent...). Flags several telecom providers at the same time as a possible duplicate."""
    keys = set(last_full_months(led.today, months))
    by_cp: dict[str, list[Entry]] = defaultdict(list)
    for e in external(led):
        if e.amount < 0 and e.date[:7] in keys and e.counterparty and e.type not in ("atm", "twint_p2p"):
            by_cp[e.counterparty].append(e)
    rows = []
    for cp, es in by_cp.items():
        months_hit = {e.date[:7] for e in es}
        if len(months_hit) < 4:
            continue
        amounts = [-e.amount for e in es]
        scheduled = sum(e.type in SCHEDULED for e in es) >= len(es) / 2
        if not scheduled and statistics.pstdev(amounts) > 0.1 * statistics.mean(amounts):
            continue  # regular shopping or going out with varying amounts, not a subscription
        rows.append({"counterparty": cp, "category": es[-1].category, "monthly_average": _chf(sum(_c(a) for a in amounts) // months),
                     "last_amount": -es[-1].amount, "last_date": es[-1].date, "months_seen": len(months_hit),
                     "telecom": bool(TELECOM.search(cp)), "ids": _ids(es)})
    rows.sort(key=lambda r: -r["monthly_average"])
    tele = [r for r in rows if r["telecom"]]
    hint = None
    if len(tele) >= 2:
        hint = {"kind": "several_telecom_providers", "providers": [r["counterparty"] for r in tele],
                "monthly_total": _chf(sum(_c(r["monthly_average"]) for r in tele)),
                "note": "Several telecom providers are paid every month. Ask the customer whether all contracts are still needed (could be internet + mobile). Never recommend a provider."}
    return {"period_months": months, "recurring": rows, "hint": hint}


# ------------------------------------------------------------------------------------------------
def _recurring_income(led: Ledger, account_id: str) -> list[dict]:
    """Regular incoming payments on the account (salary, child support...): typical day and amount."""
    keys = last_full_months(led.today, 6)
    by_src: dict[str, list[Entry]] = defaultdict(list)
    for e in external(led):
        if e.amount > 0 and e.account == account_id and e.date[:7] in keys and e.type in ("salary", "incoming_transfer", "standing_order"):
            by_src[e.counterparty or e.text[:30]].append(e)
    out = []
    for src, es in by_src.items():
        if len({e.date[:7] for e in es}) < 4:
            continue
        days = [int(e.date[8:10]) for e in es]
        out.append({"source": src, "type": es[-1].type, "amount": statistics.median(e.amount for e in es),
                    "typical_day": int(statistics.median(days)), "latest_day": max(days), "last_date": es[-1].date,
                    "text": es[-1].text[:60], "ids": _ids(es)})
    return out


def missing_income(led: Ledger) -> list[dict]:
    """Regular incoming payments that have not arrived yet this month although they usually have by now."""
    acc = led.main_account()["account_id"]
    month = led.today.strftime("%Y-%m")
    out = []
    for r in _recurring_income(led, acc):
        arrived = any(e.date[:7] == month and (e.counterparty or e.text[:30]) == r["source"] and e.amount > 0
                      for e in external(led))
        if not arrived and led.today.day > r["latest_day"]:
            out.append({"source": r["source"], "usual_amount": r["amount"], "usually_by_day": r["latest_day"],
                        "last_received": r["last_date"], "ids": r["ids"][-3:]})
        elif not arrived and led.today.day > r["typical_day"]:
            out.append({"source": r["source"], "usual_amount": r["amount"], "usually_by_day": r["typical_day"],
                        "last_received": r["last_date"], "late_but_within_usual_range": True, "ids": r["ids"][-3:]})
    return out


def liquidity_forecast(led: Ledger, days: int = 60, account_id: str | None = None) -> dict:
    """Balance forecast of the everyday account, in three layers:
    certain   = payments already scheduled in the e-banking (standing orders, eBills, QR bills, direct debits);
    expected  = regular income recognised from the history (salary, child support), on its typical day;
    estimated = average day-to-day spending (cards, cash, TWINT) of the last 90 days, shown as a band.
    """
    acc = led.account(account_id) if account_id else led.main_account()
    aid = acc["account_id"]
    start, end = led.today, led.today + dt.timedelta(days=days)
    events = []
    for u in led.upcoming:
        d = dt.date.fromisoformat(u["due_date"])
        if u["debit_account_id"] == aid and start <= d <= end:
            events.append({"date": u["due_date"], "amount": -float(u.get("amount_chf") or u["amount"]), "layer": "certain",
                           "label": f"{u['payee_name']}: {u.get('description', '')}"[:80], "source_id": u.get("source_id") or u.get("payment_id") or u.get("standing_order_id")})
    incomes = _recurring_income(led, aid)
    missing = {m["source"] for m in missing_income(led)}
    for r in incomes:
        m = led.today.replace(day=1)
        for i in range(0, days // 28 + 2):
            month_start = _month_add(m, i)
            day = min(r["typical_day"], calendar.monthrange(month_start.year, month_start.month)[1])
            d = month_start.replace(day=day)
            this_month_received = any(e.date[:7] == month_start.strftime("%Y-%m") and (e.counterparty or e.text[:30]) == r["source"]
                                      and e.amount > 0 for e in external(led))
            if this_month_received:
                continue
            if i == 0 and r["source"] in missing:
                continue  # overdue this month: NOT counted in the forecast, reported in missing_income instead
            if start <= d <= end:
                events.append({"date": d.isoformat(), "amount": r["amount"], "layer": "expected",
                               "label": f"{r['source']} (usually around day {r['typical_day']})", "source_ids": r["ids"][-3:]})
    # day-to-day spending: cards, cash, TWINT, small payments not scheduled
    window = [e for e in external(led) if e.account == aid and e.amount < 0 and e.type in ("debit_card", "atm", "twint_p2p", "twint_merchant", "credit_card")
              and (led.today - dt.date.fromisoformat(e.date)).days <= 90]
    daily_c = -sum(_c(e.amount) for e in window) // 90
    events.sort(key=lambda x: x["date"])
    bal = _c(acc["current_balance_chf"])
    points, certain_only = [], bal
    for ev in events:
        if ev["layer"] == "certain":
            certain_only += _c(ev["amount"])
        bal += _c(ev["amount"])
        dd = (dt.date.fromisoformat(ev["date"]) - start).days
        points.append({**ev, "balance_planned": _chf(bal), "balance_with_daily_spending": _chf(bal - daily_c * dd),
                       "balance_scheduled_only": _chf(certain_only)})
    low = min(points, key=lambda p: p["balance_with_daily_spending"]) if points else None
    first_negative = next((p for p in points if p["balance_with_daily_spending"] < 0), None)
    return {"account_id": aid, "account_name": acc["name"], "start_balance": acc["current_balance_chf"], "from": start.isoformat(),
            "to": end.isoformat(), "daily_spending_average_90d": _chf(daily_c), "daily_spending_ids": _ids(window),
            "points": points, "lowest_point": low, "first_negative": first_negative, "missing_income": [m for m in missing_income(led)]}


# ------------------------------------------------------------------------------------------------
def savings_goal_plan(led: Ledger, target_chf: float, months: int, name: str = "Goal") -> dict:
    """Monthly amount needed for a goal, compared with what was really left over in the last 6 months."""
    need_c = -(-_c(target_chf) // months)  # ceil
    cf = monthly_cashflow(led, 6)
    avg_c = _c(cf["net_average"])
    rec = recurring_payments(led)
    savings_accounts = [{"account_id": a["account_id"], "name": a["name"], "balance": a["current_balance_chf"],
                         "savings_goal": a.get("savings_goal")} for a in led.accounts if a["type"] == "savings"]
    feasible = avg_c >= need_c
    return {"goal": name, "target": _chf(_c(target_chf)), "months": months,
            "target_date": _month_add(led.today, months).isoformat(), "monthly_needed": _chf(need_c),
            "average_left_over_per_month_6m": cf["net_average"], "months_negative_6m": cf["months_negative"],
            "feasible_from_current_budget": feasible, "gap_per_month": _chf(max(need_c - avg_c, 0)),
            "saving_hint": rec["hint"], "savings_accounts": savings_accounts,
            "proposal": {"kind": "standing_order_proposal", "from_account": led.main_account()["account_id"],
                         "to_account": savings_accounts[0]["account_id"] if savings_accounts else None,
                         "amount": _chf(need_c), "frequency": "monthly", "note": "Proposal only, the customer confirms it in the e-banking."},
            "cashflow_ids": [i for m in cf["months"] for i in m["ids"]][:400]}


# ------------------------------------------------------------------------------------------------
def split_bill(led: Ledger, booking_id: str, people: list[str], include_me: bool = True) -> dict:
    """Split one payment equally; shares in centimes, the remainder goes to the payer's own share."""
    e = next((x for x in led.entries if x.id == booking_id), None)
    if not e or e.amount >= 0:
        return {"error": f"{booking_id} is not a payment of this customer"}
    n = len(people) + (1 if include_me else 0)
    total = -_c(e.amount)
    share = total // n
    rest = total - share * n
    return {"booking": e.brief(), "ids": e.link_ids, "people": n, "share_each": _chf(share),
            "own_share": _chf(share + rest) if include_me else 0,
            "requests": [{"from": p, "amount": _chf(share), "message": f"{e.counterparty or e.text[:30]} {e.date}"} for p in people],
            "note": "Payment requests are proposals; nothing is sent or executed without the customer."}


def open_from_friends(led: Ledger, booking_id: str, people: list[str]) -> dict:
    """For a split bill: who has already paid back (incoming TWINT/transfer from that person after the bill)."""
    sp = split_bill(led, booking_id, people)
    if "error" in sp:
        return sp
    after = sp["booking"]["date"]
    rows = []
    for r in sp["requests"]:
        name = r["from"].lower()
        paid = [x for x in external(led) if x.amount > 0 and x.date >= after and name in (x.counterparty + " " + x.text).lower()]
        rows.append({"from": r["from"], "owed": r["amount"], "received": _chf(sum(_c(x.amount) for x in paid)),
                     "open": _chf(max(_c(r["amount"]) - sum(_c(x.amount) for x in paid), 0)), "ids": _ids(paid)})
    return {"booking": sp["booking"], "rows": rows, "open_total": _chf(sum(_c(r["open"]) for r in rows))}
