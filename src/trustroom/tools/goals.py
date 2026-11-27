"""Savings goals the customer has set on their accounts (the e-banking's `savings_goal` field, e.g.
«Notgroschen CHF 3'000», «Japanreise 2027: CHF 12'000»): balance vs target and the pace of the last 6 months.
Everything computed in code (integer centimes), every figure with the bookings behind it."""

from __future__ import annotations

import re

from trustroom.banking import analytics as A
from trustroom.banking.ledger import Ledger

AMOUNT_RX = re.compile(r"(\d{1,3}(?:['’ ]\d{3})+|\d+)(?:[.,](\d{1,2}))?")


def _target(text: str) -> float | None:
    """The CHF target in a goal text («Rücklage mind. CHF 20'000 (ca. 1.5 % …)» → 20000)."""
    best = None
    for m in AMOUNT_RX.finditer(text or ""):
        v = float(re.sub(r"['’ ]", "", m.group(1)) + ("." + m.group(2) if m.group(2) else ""))
        if v >= 100 and (best is None or v > best) and not re.match(r"20\d\d$", m.group(1)):
            best = v
    return best


def _fmt(x: float) -> str:
    return f"{x:,.2f}".replace(",", "'")


def savings_goals_status(led: Ledger, a: dict):
    months = A.last_full_months(led.today, 6)
    rows, lines, ids_all = [], [], []
    for acc in led.accounts:
        goal = acc.get("savings_goal")
        target = _target(goal or "")
        if not goal or not target:
            continue
        aid, bal = acc["account_id"], float(acc.get("current_balance_chf") or acc.get("current_balance") or 0)
        es = [e for e in led.entries if e.account == aid and e.date[:7] in months]
        net_c = sum(A._c(e.amount) for e in es)
        per_month = A._chf(net_c // len(months))
        missing = max(target - bal, 0)
        if bal >= 2 * target:
            status = (f"the account holds more than the goal, but it is a general {acc.get('type') or 'savings'} account: "
                      f"how much of it is meant for «{goal}» is not recorded, so the whole balance should not be counted as the goal fund")
        elif bal >= target:
            status = f"reached ({_fmt(bal / target * 100)} % of the target)"
        elif per_month > 0:
            n = -(-A._c(missing) // max(A._c(per_month), 1))
            status = f"{_fmt(missing)} missing; at the pace of the last 6 months (+{_fmt(per_month)}/month) reached in about {n} months"
        else:
            status = f"{_fmt(missing)} missing; in the last 6 months the account went {'down' if per_month < 0 else 'nowhere'} ({_fmt(per_month)}/month)"
        ids = A._ids(es)
        ids_all += ids
        rows.append({"account": acc["name"], "goal": goal, "target": target, "balance": round(bal, 2),
                     "per_month_6m": per_month, "status": status, "_booking_ids": ids[:100]})
        lines.append(f"{acc['name']}: goal «{goal}», balance CHF {_fmt(bal)} → {status}")
    if not rows:
        return {"verdict": "No savings goal is set on your accounts yet. You can tell me one, e.g. «Greece in 12 months, CHF 2'000», and I will plan it."}, []
    verdict = "Your savings goals: " + "; ".join(lines) + "."
    block = {"kind": "table", "title": "Your savings goals", "pinnable": True, "booking_ids": ids_all[:400],
             "spec": {"type": "table", "title": "Your savings goals", "currency": "CHF",
                      "columns": [{"key": "account", "label": "Account"}, {"key": "goal", "label": "Goal"},
                                  {"key": "target", "label": "Target", "format": "currency"}, {"key": "balance", "label": "Now", "format": "currency"},
                                  {"key": "per_month_6m", "label": "Per month (6 m)", "format": "currency"}, {"key": "status", "label": ""}],
                      "rows": rows, "footnote": "Goals as set on your accounts. Pace = net change of the account per month over the last 6 full months."}}
    note = ("Be encouraging; never suggest a loan. If a goal is far away, suggest small concrete steps. "
            "Exchange rates, interest rates and prices cannot be predicted: for a scenario like «if the yen rises 10 %» say that "
            "the exchange rate cannot be forecast and only show what a 10 % higher cost of the goal amount would be.")
    return {"verdict": verdict, "goals": [{k: r[k] for k in ("account", "goal", "target", "balance", "per_month_6m", "status")} for r in rows], "note": note}, [block]


TOOL_DEFS = {
    "savings_goals_status": {
        "description": "«Do I have enough money for my targets / goals?», «am I on track with my savings goals?», «how far is my emergency fund?». "
                       "Status of every savings goal set on the customer's accounts: target, balance, pace of the last 6 months.",
        "parameters": {"type": "object", "properties": {"note": {"type": "string", "description": "optional, leave empty"}}},
    }
}


def run(led: Ledger, name: str, args: dict):
    return savings_goals_status(led, args or {})
