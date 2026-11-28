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
            # a general savings account far above its goal: the goal is covered IF the money is meant for it; the bank
            # cannot see how much is set aside, so the customer decides (never «far from reached»)
            state = "covered_if_earmarked"
            status = (f"covered if this money is meant for it: the account holds more than {int(bal // target)} times the goal. "
                      f"It is a general {acc.get('type') or 'savings'} account, so the bank cannot see how much of it is set aside "
                      f"for «{goal}»; that is your decision")
        elif bal >= target:
            state = "reached"
            status = f"reached ({_fmt(bal / target * 100)} % of the target)"
        elif per_month > 0:
            state = "on_the_way"
            n = -(-A._c(missing) // max(A._c(per_month), 1))
            status = f"{_fmt(missing)} missing; at the pace of the last 6 months (+{_fmt(per_month)}/month) reached in about {n} months"
        else:
            state = "not_growing"
            status = f"{_fmt(missing)} missing; in the last 6 months the account went {'down' if per_month < 0 else 'nowhere'} ({_fmt(per_month)}/month)"
        ids = A._ids(es)
        ids_all += ids
        rows.append({"account": acc["name"], "goal": goal, "target": target, "balance": round(bal, 2),
                     "per_month_6m": per_month, "state": state, "status": status, "_booking_ids": ids[:100]})
        lines.append(f"{acc['name']}: goal «{goal}», balance CHF {_fmt(bal)} → {status}")
    if not rows:
        return {"verdict": "No savings goal is set on your accounts yet. You can tell me one, e.g. «Greece in 12 months, CHF 2'000», and I will plan it."}, []
    verdict = "Your savings goals: " + "; ".join(lines) + "."
    # «… if the yen / prices rise 10 %»: the higher goal cost is computed here, never by the model, and never as a forecast
    pct = _scenario_pct(a)
    scenario = None
    if pct:
        scenario = []
        for r in rows:
            new_c = A._c(r["target"]) * (100 + pct) // 100
            covered = A._c(r["balance"]) >= new_c
            scenario.append({"goal": r["goal"], "cost_increase_pct": pct, "goal_cost_after_increase": A._chf(new_c),
                             "balance_still_covers_it": covered})
        verdict += (" Exchange rates and prices cannot be predicted, so this is a what-if, not a forecast: "
                    + "; ".join(f"if «{s['goal']}» cost {_fmt(pct)} % more, it would be CHF {_fmt(s['goal_cost_after_increase'])}, "
                                f"which your balance {'would still cover' if s['balance_still_covers_it'] else 'would not cover'}"
                                for s in scenario) + ".")
    block = {"kind": "table", "title": "Your savings goals", "pinnable": True, "booking_ids": ids_all[:400],
             "spec": {"type": "table", "title": "Your savings goals", "currency": "CHF",
                      "columns": [{"key": "account", "label": "Account"}, {"key": "goal", "label": "Goal"},
                                  {"key": "target", "label": "Target", "format": "currency"}, {"key": "balance", "label": "Now", "format": "currency"},
                                  {"key": "per_month_6m", "label": "Per month (6 m)", "format": "currency"}, {"key": "status", "label": ""}],
                      "rows": rows, "footnote": "Goals as set on your accounts. Pace = net change of the account per month over the last 6 full months."}}
    note = ("Be encouraging; never suggest a loan. Only for a goal with state «on_the_way» or «not_growing», suggest small "
            "concrete steps. Never say a goal is far away or not reached when its state is «reached» or «covered_if_earmarked»; "
            "for «covered_if_earmarked» say the balance covers the goal if that money is meant for it, and that the customer decides. "
            "Exchange rates, interest rates and prices cannot be predicted: say so. A higher-cost what-if is only shown when "
            "it is in the verdict (computed in code); never calculate one yourself.")
    out = {"verdict": verdict, "goals": [{k: r[k] for k in ("account", "goal", "target", "balance", "per_month_6m", "state", "status")} for r in rows], "note": note}
    if scenario:
        out["cost_scenario"] = scenario
    return out, [block]


def _scenario_pct(a: dict) -> float | None:
    """The cost increase of a what-if («if the yen rises 10 %»): the tool argument, else a percentage the model put in
    its free-text note. Only 1–100 % is used."""
    v = a.get("cost_increase_pct")
    if v is None:
        m = re.search(r"(\d{1,3}(?:[.,]\d+)?)\s*(?:%|percent|prozent|pour ?cent|per ?cento)", str(a.get("note") or ""), re.I)
        v = m.group(1).replace(",", ".") if m else None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if 0 < v <= 100 else None


TOOL_DEFS = {
    "savings_goals_status": {
        "description": "«Do I have enough money for my targets / goals?», «am I on track with my savings goals?», «how far is my emergency fund?». "
                       "Status of every savings goal set on the customer's accounts: target, balance, pace of the last 6 months.",
        "parameters": {"type": "object", "properties": {
            "cost_increase_pct": {"type": "number", "description": "only for a what-if such as «if the yen rises 10 %» or «if prices go up 5 %»: the percentage, e.g. 10"},
            "note": {"type": "string", "description": "optional, leave empty"}}},
    }
}


def run(led: Ledger, name: str, args: dict):
    return savings_goals_status(led, args or {})
