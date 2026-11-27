"""Everyday questions answered from the customer's own data without an uploaded document: rent as a share of the
salary, the reminder waiting in the e-banking, and how big an emergency fund is by the usual rule of thumb.
Everything is computed in code; neutral facts only, no product advice and no judgement."""

from __future__ import annotations

import re

from trustroom.banking.ledger import Ledger
from trustroom.tools import household_budget as H


def _p(desc: str, props: dict | None = None) -> dict:
    return {"description": desc, "parameters": {"type": "object", "properties": props or {"note": {"type": "string", "description": "optional, leave empty"}}}}


fmt, dmy, _chf, _c = H.fmt, H.dmy, H._chf, H._c


# ------------------------------------------------------------------------------------------------ rent vs salary
def rent_vs_salary(led: Ledger, a: dict):
    from trustroom.documents import analysis as D
    out = D._rent_share(led, D._doc_text(led, "rental_contract"), D._doc_text(led, "payslip"))
    f = out["facts"]
    if not out.get("verdict"):
        return {"verdict": "I could not find both a rent payment and a salary credit in your accounts, so I cannot compare them."}, []
    rent, net = f["gross_rent_per_month"], f["net_salary_per_month"]
    third = round(net / 3, 2)
    verdict = (out["verdict"] + f" A common rule of thumb is that rent should take no more than about one third of the income; "
               f"one third of your net salary is CHF {fmt(third)}. This is a neutral comparison, not a judgement.")
    table = out.get("_table")
    blocks = [D._block(table[0], table[1], table[2])] if table and table[1] else []
    return {"verdict": verdict, "facts": {**f, "one_third_of_net_salary": third},
            "note": "Neutral figures only: state the share and the one-third rule of thumb; do not say yes or no."}, blocks


# ------------------------------------------------------------------------------------------------ reminder in the e-banking
INVOICE_RX = re.compile(r"Rechnung(?: Nr\.?)?\s*([\w-]+)?[^()]*\(CHF\s*([\d'.]+)\)", re.I)
FEE_RX = re.compile(r"Mahngebühr\s*CHF\s*([\d'.]+)", re.I)
LEVEL_RX = re.compile(r"(\d)\.\s*Mahnung", re.I)
HELP = ("If paying is difficult, free and confidential budget and debt counselling is available from Schuldenberatung Schweiz (schulden.ch) "
        "and Budgetberatung Schweiz (budgetberatung.ch); an instalment plan agreed with the creditor is better than a new loan or an overdraft.")


def open_reminders(led: Ledger, a: dict):
    items = sorted((u for u in led.upcoming if H.REMINDER_RE.search(u.get("description") or "") and u["due_date"] >= led.today.isoformat()),
                   key=lambda u: u["due_date"])
    past = [e for e in H._past(led) if e.amount < 0 and H.REMINDER_RE.search(e.text) and e.date >= led.today.replace(day=1).isoformat()]
    if not items:
        v = "I found no reminder among the payments scheduled in your e-banking."
        if past:
            v += " Recently paid: " + "; ".join(f"{e.counterparty} CHF {fmt(-e.amount)} on {dmy(e.date)}" for e in past[-3:]) + "."
        return {"verdict": v + " If you received a reminder on paper, upload it with the paperclip and I will check it.", "must_mention": HELP,
                "must_mention_when": r".", "must_mention_key": "Schuldenberatung"}, []
    acc = H._main(led)
    bal = float(acc.get("current_balance_chf") or 0)
    parts, rows = [], []
    for u in items:
        d = u.get("description") or ""
        amt = float(u.get("amount_chf") or u["amount"])
        inv, fee, lvl = INVOICE_RX.search(d), FEE_RX.search(d), LEVEL_RX.search(d)
        nth = {"1": "first ", "2": "second ", "3": "third "}.get(lvl.group(1), "") if lvl else ""
        detail = []
        if inv:
            detail.append(f"invoice{(' ' + inv.group(1)) if inv.group(1) else ''} CHF {fmt(float(inv.group(2).replace(chr(39), '')))}")
        if fee:
            detail.append(f"reminder fee CHF {fmt(float(fee.group(1).replace(chr(39), '')))}")
        parts.append(f"a {nth}reminder from {u['payee_name']}: CHF {fmt(amt)}" + (f" ({' + '.join(detail)})" if detail else "")
                     + f", to be paid by {dmy(u['due_date'])}")
        rows.append({"due_date": u["due_date"], "payee": u["payee_name"], "what": d[:80], "amount": amt})
    verdict = ("The reminder in your e-banking is " + "; and ".join(parts) + ". "
               "Whether you may pay in instalments is up to the creditor: any instalment offer and its conditions are written on the reminder itself. "
               "Upload the reminder with the paperclip and I will check it, or call the creditor before the due date and ask for an instalment plan. "
               + (f"Your {acc['name']} holds CHF {fmt(bal)} today." if bal else ""))
    blocks = [H._table("Reminders scheduled in your e-banking", [{"key": "due_date", "label": "Due", "format": "date"}, {"key": "payee", "label": "To"},
                                                                 {"key": "what", "label": ""}, {"key": "amount", "label": "Amount", "format": "currency"}],
                       rows, pinnable=False, footnote="From the payments scheduled in your e-banking (QR bills, eBills).")]
    return {"verdict": verdict, "reminders": rows, "must_mention": HELP, "must_mention_when": r".", "must_mention_key": "Schuldenberatung",
            "note": "Never invent instalment terms: they are on the reminder. Never suggest a loan or an overdraft."}, blocks


# ------------------------------------------------------------------------------------------------ emergency fund size
def emergency_fund_size(led: Ledger, a: dict):
    res, rbl = H.savings_runway(led, {"months": 6})
    if "average_spending_per_month" not in res:
        return res, []
    spend, fixed, avail = res["average_spending_per_month"], res["regular_fixed_costs_per_month"], res["available_money"]
    f3, f6, s3, s6 = _chf(_c(fixed) * 3), _chf(_c(fixed) * 6), _chf(_c(spend) * 3), _chf(_c(spend) * 6)
    em = [x for x in led.accounts if H.EMERGENCY.search(f"{x.get('name') or ''} {x.get('purpose') or ''} {x.get('savings_goal') or ''}")]
    verdict = (f"A common rule of thumb is an emergency fund of 3 to 6 months of expenses. For you that is CHF {fmt(f3)} to CHF {fmt(f6)} "
               f"if you count only your regular fixed costs (CHF {fmt(fixed)} per month), or CHF {fmt(s3)} to CHF {fmt(s6)} with your average total "
               f"spending (CHF {fmt(spend)} per month, last 6 full months). Today your available money is CHF {fmt(avail)}"
               f" (about {res['months_at_usual_spending']} months of spending, {res['months_with_fixed_costs_only']} months of fixed costs).")
    if em:
        verdict += " Set aside as emergency fund: " + ", ".join(f"{x['name']} CHF {fmt(x['current_balance_chf'])}" for x in em) + "."
    # evidence: the recurring payments behind the fixed costs and the bookings behind the average spending (from savings_runway)
    rdata = next((b["spec"].get("data") or [] for b in rbl if b.get("kind") == "chart"), [])
    fixed_ids = next((d["booking_ids"] for d in rdata if d.get("label") == "Fixed costs per month"), [])
    spend_ids = next((d["booking_ids"] for d in rdata if d.get("label") == "Spending per month"), [])
    data = [{"label": "3 months fixed costs", "value": f3, "booking_ids": fixed_ids}, {"label": "6 months fixed costs", "value": f6, "booking_ids": fixed_ids},
            {"label": "3 months spending", "value": s3, "booking_ids": spend_ids}, {"label": "6 months spending", "value": s6, "booking_ids": spend_ids},
            {"label": "Available today", "value": avail, "booking_ids": []}]
    return {"verdict": verdict, "fixed_costs_per_month": fixed, "spending_per_month": spend, "available_money": avail,
            "range_fixed_costs": [f3, f6], "range_spending": [s3, s6],
            "note": "Rule of thumb only; neutral, no product or investment advice."}, [H._bar("Emergency fund: rule of thumb vs. today", data, fixed_ids + spend_ids)]


TOOL_DEFS = {
    "rent_vs_salary": _p("«Is my rent too high for my salary?», «how much of my salary goes to rent?»: rent as a share of the net salary, "
                         "with the one-third rule of thumb. Neutral, no judgement."),
    "open_reminders": _p("«I received a reminder, do I have to pay everything at once?»: the reminder (Mahnung) scheduled in the e-banking, "
                         "its amount, fee and due date, and where instalment terms are found. No document needed."),
    "emergency_fund_size": _p("«How big should my emergency fund be?»: 3–6 months of fixed costs / spending from the customer's own figures, "
                              "compared with the money available today."),
}
FUNCS = {"rent_vs_salary": rent_vs_salary, "open_reminders": open_reminders, "emergency_fund_size": emergency_fund_size}


def run(led: Ledger, name: str, args: dict):
    return FUNCS[name](led, args or {})
