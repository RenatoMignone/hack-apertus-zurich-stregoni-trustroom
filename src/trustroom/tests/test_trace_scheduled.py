"""Figures of scheduled payments (standing orders, eBills, QR bills, direct debits) link to the scheduled item, totals to
the items they add up, the balance to the account, «… remain» to the computation; table rows get the item for «Show»."""

import datetime as dt
from types import SimpleNamespace

from trustroom.assistant import trace
from trustroom.tools import household_budget as HB

UPCOMING = [
    {"due_date": "2026-11-27", "debit_account_id": "ACC-PRIV", "type": "standing_order", "payee_name": "Wohnbaugenossenschaft Talgut",
     "amount": 1640.0, "currency": "CHF", "amount_chf": 1640.0, "description": "Miete Dezember 2026", "source_id": "SO-RENT"},
    {"due_date": "2026-11-30", "debit_account_id": "ACC-PRIV", "type": "qr_bill", "payee_name": "Zahnarztpraxis Neuwiesen",
     "amount": 440.0, "currency": "CHF", "amount_chf": 440.0, "description": "Rechnung Nr. 2026-0817 Lina – 2. Mahnung", "source_id": "PAY-0244"},
    {"due_date": "2026-12-27", "debit_account_id": "ACC-PRIV", "type": "standing_order", "payee_name": "Wohnbaugenossenschaft Talgut",
     "amount": 1640.0, "currency": "CHF", "amount_chf": 1640.0, "description": "Miete Januar 2027", "source_id": "SO-RENT"},
]
ORDERS = [{"standing_order_id": "SO-RENT", "debit_account_id": "ACC-PRIV", "payee_name": "Wohnbaugenossenschaft Talgut", "amount": 1640.0,
           "frequency": "monthly", "day": 28, "start_date": "2022-09-28", "end_date": None, "next_execution_date": "2026-11-27",
           "message": "Miete 3 Zi.", "status": "active", "payee_iban": "CH09 0630 0000 0001 6941 9", "currency": "CHF"}]


def _led():
    acc = {"account_id": "ACC-PRIV", "name": "Privatkonto", "current_balance_chf": 3075.16, "type": "current"}
    led = SimpleNamespace(today=dt.date(2026, 11, 27), upcoming=UPCOMING, standing_orders=ORDERS, accounts=[acc], entries=[])
    led.main_account = lambda: acc
    return led


def test_bills_due_figures_link_to_scheduled_items():
    led = _led()
    trace.start_turn()
    res, blocks = HB.bills_due_soon(led, {"days": 7})
    trace.record("bills_due_soon", res, led)
    reply = ("In the next 7 days 2 payments are due, CHF 2'080.00 in total: 27.11.2026 Wohnbaugenossenschaft Talgut CHF 1'640.00; "
             "30.11.2026 Zahnarztpraxis Neuwiesen CHF 440.00. Your balance today (CHF 3'075.16) covers them; CHF 995.16 remain. CHF 12.00 is unknown.")
    by = {l["text"]: l for l in trace.figure_links(reply, blocks, [("bills_due_soon", res)])}
    assert by["CHF 1'640.00"] == {**by["CHF 1'640.00"], "source": "scheduled", "ids": ["SCH:SO-RENT:2026-11-27"]}
    assert by["CHF 440.00"]["ids"] == ["SCH:PAY-0244:2026-11-30"]
    assert by["CHF 2'080.00"]["source"] == "scheduled" and len(by["CHF 2'080.00"]["ids"]) == 2
    assert by["CHF 3'075.16"]["source"] == "balance" and by["CHF 3'075.16"]["account_id"] == "ACC-PRIV"
    calc = by["CHF 995.16"]
    assert calc["source"] == "computation" and calc["balance"] == 3075.16 and calc["total"] == 2080.0 and len(calc["parts"]) == 2
    assert "CHF 12.00" not in by                                   # no evidence: stays plain
    assert [r["_sched_ids"] for r in blocks[0]["spec"]["rows"]] == [["SCH:SO-RENT:2026-11-27"], ["SCH:PAY-0244:2026-11-30"]]
    assert blocks[0]["lede"] == "2 payments · CHF 2'080.00 · balance after CHF 995.16"


def test_scheduled_details_carry_the_source_record():
    items = trace.scheduled_details(_led(), ["SCH:SO-RENT:2026-11-27", "SCH:PAY-0244:2026-11-30", "SCH:nope:2026-01-01"])
    assert [x["payee"] for x in items] == ["Wohnbaugenossenschaft Talgut", "Zahnarztpraxis Neuwiesen"]
    rent, dentist = items
    assert rent["type_label"] == "Standing order" and rent["recurrence"]["frequency"] == "monthly" and rent["account"] == "Privatkonto"
    assert rent["payee_iban"].startswith("CH09") and rent["amount"] == -1640.0
    assert dentist["type_label"] == "QR bill" and dentist["recurrence"] is None and "Mahnung" in dentist["message"]


def test_lede_short():
    assert HB.sched_lede(1, 500.0, 300.0) == "1 payment · CHF 500.00 · CHF 200.00 short"
    assert HB.sched_lede(3, 120.0) == "3 payments · CHF 120.00"
