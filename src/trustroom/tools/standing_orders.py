"""«Remove / change / stop a standing order»: the TrustRoom never changes anything itself. It lists the customer's
standing orders (numbered, so «the first one» can be referred to) and opens the e-banking page where the customer
changes or deletes it and confirms it himself."""

from __future__ import annotations

from trustroom.banking.ledger import Ledger


def _fmt(x: float) -> str:
    return f"{x:,.2f}".replace(",", "'")


def standing_orders_manage(led: Ledger, a: dict):
    sos = [s for s in led.standing_orders if s.get("status", "active") == "active"]
    if not sos:
        return {"verdict": "You have no active standing orders."}, []
    pick = a.get("which")
    chosen = None
    if pick:
        p = str(pick).lower()
        idx = {"first": 1, "1": 1, "second": 2, "2": 2, "third": 3, "3": 3, "last": len(sos)}.get(p)
        chosen = sos[idx - 1] if idx and idx <= len(sos) else next(
            (s for s in sos if p in f"{s.get('payee_name', '')} {s.get('description', '')}".lower()), None)
    rows = [{"n": i, "payee": s.get("payee_name") or s.get("credit_account_id"), "amount": float(s["amount"]),
             "frequency": s.get("frequency"), "next": s.get("next_execution_date") or s.get("next_date") or ""}
            for i, s in enumerate(sos, 1)]
    if chosen:
        n = sos.index(chosen) + 1
        verdict = (f"Standing order {n}: CHF {_fmt(float(chosen['amount']))} {chosen.get('frequency', '')} to "
                   f"{chosen.get('payee_name') or chosen.get('credit_account_id')}. I cannot change or delete it myself: open it in "
                   "your e-banking with the button below, delete or change it there and confirm it yourself.")
    else:
        verdict = (f"You have {len(sos)} active standing orders (numbered in the table). Tell me which one (e.g. «the first one» or the payee), "
                   "or open the standing orders in your e-banking: changes and deletions are always confirmed by you there, never done by me.")
    link = "/payments/standing-orders" + (f"?id={chosen.get('standing_order_id', '')}" if chosen else "")
    blocks = [{"kind": "table", "title": "Your standing orders", "pinnable": False, "booking_ids": [],
               "spec": {"type": "table", "title": "Your standing orders", "currency": "CHF",
                        "columns": [{"key": "n", "label": "#"}, {"key": "payee", "label": "To"}, {"key": "amount", "label": "Amount", "format": "currency"},
                                    {"key": "frequency", "label": "Every"}, {"key": "next", "label": "Next", "format": "date"}],
                        "rows": rows}},
              {"kind": "proposal", "title": "Change or delete in the e-banking", "pinnable": False, "booking_ids": [],
               "spec": {"text": "Open your standing orders in the e-banking. You change or delete it there and confirm it yourself.",
                        "deep_link": link}}]
    return {"verdict": verdict, "standing_orders": [{k: r[k] for k in ("n", "payee", "amount", "frequency")} for r in rows],
            "note": "Never say it is done: the customer deletes or changes it in the e-banking."}, blocks


TOOL_DEFS = {
    "standing_orders_manage": {
        "description": "«Remove / cancel / change / stop a standing order», «delete the first one»: numbered list of the standing orders "
                       "and the e-banking page to change or delete one (never done by the assistant).",
        "parameters": {"type": "object", "properties": {"which": {"type": "string", "description": "first/second/last/number or payee name, optional"}}},
    }
}


def run(led: Ledger, name: str, args: dict):
    return standing_orders_manage(led, args or {})
