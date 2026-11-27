"""Overall picture of the customer's finances — the safety net for broad or unforeseen questions
(«am I saving over time?», «how am I doing?», «give me an analysis of my finances»). Everything computed in code:
balances, monthly income/spending/net, what moved into savings, fixed recurring costs, the next 30 days, goals."""

from __future__ import annotations

import datetime as dt

from trustroom.banking import analytics as A
from trustroom.banking.ledger import Ledger


def _fmt(x: float) -> str:
    return f"{x:,.2f}".replace(",", "'")


def financial_overview(led: Ledger, a: dict):
    months = int(a.get("months") or 6)
    cf = A.monthly_cashflow(led, months)
    keys = [m["month"] for m in cf["months"]]
    # what moved into the customer's own savings/3a accounts (own transfers, positive side on non-current accounts)
    sav_accts = {x["account_id"] for x in led.accounts if x.get("type") != "current"}
    moved = {k: 0 for k in keys}
    moved_ids = []
    for e in led.entries:
        if e.account in sav_accts and e.own_transfer and e.date[:7] in moved:
            moved[e.date[:7]] += A._c(e.amount)
            moved_ids += e.link_ids
    total_saved_c = sum(moved.values())
    bal_total = A._chf(sum(A._c(float(x.get("current_balance_chf") or 0)) for x in led.accounts))
    rec = A.recurring_payments(led, months)
    fixed_c = sum(A._c(r["monthly_average"]) for r in rec["recurring"])
    until = (led.today + dt.timedelta(days=30)).isoformat()
    due = [u for u in led.upcoming if led.today.isoformat() <= u["due_date"] <= until]
    due_c = sum(A._c(float(u.get("amount_chf") or u["amount"])) for u in due)
    missing = A.missing_income(led)
    net_avg = cf["net_average"]
    trend = "more came in than went out" if net_avg > 0 else "more went out than came in"
    span = f"In the last full month ({keys[0]})" if len(keys) == 1 else f"Over the last {months} full months ({keys[0]} to {keys[-1]}) on average"
    verdict = (f"{span} CHF {_fmt(net_avg)} {'per month ' if len(keys) != 1 else ''}was left over "
               f"({trend}); in total CHF {_fmt(cf['net_total'])}. Into your own savings accounts you moved CHF {_fmt(A._chf(total_saved_c))} "
               f"(net) in that period. Months with a minus: {', '.join(cf['months_negative']) or 'none'}. All accounts today: CHF {_fmt(bal_total)}. "
               f"Regular monthly payments: about CHF {_fmt(A._chf(fixed_c))}. Due in the next 30 days: CHF {_fmt(A._chf(due_c))}."
               + (f" Not arrived this month: {', '.join(m['source'] for m in missing)}." if missing else ""))
    data = []
    for m in cf["months"]:
        data.append({"label": m["month"], "value": m["income"], "series": "Income", "booking_ids": m["ids"][:200]})
        data.append({"label": m["month"], "value": m["spending"], "series": "Spending", "booking_ids": m["ids"][:200]})
        data.append({"label": m["month"], "value": m["net"], "series": "Left over", "booking_ids": m["ids"][:200]})
    blocks = [{"kind": "chart", "title": "Income, spending and what was left over", "pinnable": True,
               "booking_ids": [i for m in cf["months"] for i in m["ids"]][:400],
               "spec": {"type": "bar", "title": "Income, spending and what was left over", "currency": "CHF", "data": data,
                        "subtitle": f"Average left over per month: CHF {_fmt(net_avg)}",
                        "footnote": "Transfers between your own accounts are not counted as spending."}},
              {"kind": "chart", "title": "Moved into your savings accounts per month", "pinnable": True, "booking_ids": moved_ids[:400],
               "spec": {"type": "bar", "title": "Moved into your savings accounts per month (net)", "currency": "CHF",
                        "data": [{"label": k, "value": A._chf(v)} for k, v in moved.items()]}}]
    res = {"verdict": verdict, "left_over_average_per_month": net_avg, "left_over_total": cf["net_total"],
           "moved_to_savings_net": A._chf(total_saved_c), "months_negative": cf["months_negative"], "all_accounts_today": bal_total,
           "regular_payments_per_month": A._chf(fixed_c), "due_next_30_days": A._chf(due_c),
           "not_arrived_this_month": [m["source"] for m in missing],
           "note": "Answer the customer's actual question from these facts; empathetic if money is tight; no investment advice, no loans."}
    return res, blocks


TOOL_DEFS = {
    "financial_overview": {
        "description": "Overall picture and safety net for broad questions: «am I saving something over time?», «how am I doing financially?», "
                       "«give me an analysis of my finances», «overview», «Überblick», «panoramica». Monthly income/spending/left over, "
                       "money moved into savings, balances, regular payments, next 30 days.",
        "parameters": {"type": "object", "properties": {"months": {"type": "integer", "description": "full months to look back, default 6"}}},
    }
}


def run(led: Ledger, name: str, args: dict):
    return financial_overview(led, args or {})
