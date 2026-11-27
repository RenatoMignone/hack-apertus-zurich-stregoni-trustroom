"""«Make some payments» / «pay my bills»: the TrustRoom never executes a payment. It shows which bills are already
scheduled in the e-banking (and whether the balance covers them) and offers prefilled payment forms the customer
confirms himself (deep link /payments/new). Figures computed in code."""

from __future__ import annotations

import datetime as dt

from trustroom.banking import analytics as A
from trustroom.banking.ledger import Ledger


def _fmt(x: float) -> str:
    return f"{x:,.2f}".replace(",", "'")


def payments_overview(led: Ledger, a: dict):
    days = int(a.get("days") or 30)
    until = (led.today + dt.timedelta(days=days)).isoformat()
    acc = led.main_account()
    due = sorted((u for u in led.upcoming if led.today.isoformat() <= u["due_date"] <= until and u["debit_account_id"] == acc["account_id"]),
                 key=lambda u: u["due_date"])
    total_c = sum(A._c(float(u.get("amount_chf") or u["amount"])) for u in due)
    bal = float(acc.get("current_balance_chf") or 0)
    covered = A._c(bal) >= total_c
    rows = [{"due_date": u["due_date"], "payee": u["payee_name"], "what": (u.get("description") or "")[:70],
             "amount": float(u.get("amount_chf") or u["amount"]), "status": "scheduled"} for u in due]
    verdict = (f"Payments are never executed by the TrustRoom. In the next {days} days {len(due)} bills are already scheduled in your e-banking "
               f"(CHF {_fmt(A._chf(total_c))} in total) and will be paid automatically on their due date; your {acc['name']} balance of "
               f"CHF {_fmt(bal)} {'covers them' if covered else 'does NOT cover all of them'}. "
               "For a new payment, tell me to whom and how much and I prepare the form for you to check and confirm.")
    blocks = [{"kind": "table", "title": f"Bills already scheduled (next {days} days)", "pinnable": True, "booking_ids": [],
               "spec": {"type": "table", "title": f"Bills already scheduled (next {days} days)", "currency": "CHF",
                        "columns": [{"key": "due_date", "label": "Due", "format": "date"}, {"key": "payee", "label": "To"},
                                    {"key": "what", "label": ""}, {"key": "amount", "label": "Amount", "format": "currency"}],
                        "rows": rows, "footnote": "Scheduled in your e-banking; nothing is executed by the TrustRoom."}},
              {"kind": "proposal", "title": "New payment", "pinnable": False, "booking_ids": [],
               "spec": {"text": "Open an empty payment form in your e-banking. You fill it in and confirm it yourself.",
                        "deep_link": "/payments/new"}}]
    return {"verdict": verdict, "scheduled_count": len(due), "scheduled_total": A._chf(total_c), "balance": bal, "covered": covered,
            "note": "Never say you have no access to the accounts: you can read them, you just never execute payments."}, blocks


TOOL_DEFS = {
    "payments_overview": {
        "description": "«Make some payments», «pay my bills», «what do I have to pay?»: bills already scheduled in the e-banking for the next days, "
                       "whether the balance covers them, and a payment form to open (never executed).",
        "parameters": {"type": "object", "properties": {"days": {"type": "integer", "description": "look-ahead in days, default 30"}}},
    }
}


def run(led: Ledger, name: str, args: dict):
    return payments_overview(led, args or {})
