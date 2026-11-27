"""Traceability on a hand-made ledger (no API needed): the items behind a result keep account bookings and card
purchases apart, add up to the figure and link to the right e-banking pages.

The IDs are deliberately unlike the bank's (no BK-/CTX- prefixes): which list an ID belongs to comes from the
ledger entry, never from the shape of the ID.
"""

import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from trustroom.banking import trace  # noqa: E402
from trustroom.banking.ledger import Entry, Ledger  # noqa: E402
from trustroom.web.widgets import widget_custom  # noqa: E402


def booking(i, date, amount, text):
    return Entry(i, [i], date, amount, text, text, "ACC-1", "debit_card", "Shopping", False)


def card(i, date, amount, merchant, statement, settled_by):
    return Entry(i, [i], date, amount, "Kreditkarte " + merchant, merchant, "CARD-X", "credit_card", "Shopping", False,
                 card_id="CARD-X", statement_id=statement, settlement_id=settled_by)


def ledger() -> Ledger:
    entries = [
        booking("B1", "2026-10-03", -40.00, "Shop A"),
        card("P1", "2026-10-14", -175.02, "Shop B", "S-10", "B9"),
        card("P2", "2026-10-31", -130.95, "Shop B", "S-11", "B9"),   # bought on the 31st, on the next statement
        card("P3", "2026-10-20", 20.00, "Shop B", "S-10", "B9"),      # a refund
    ]
    return Ledger(dt.date(2026, 11, 27), {"customer_id": "C-1"}, [], entries, [], [], [])


def test_split_uses_the_ledger_not_the_id_shape():
    led = ledger()
    assert trace.split(led, ["P1", "B1", "P2", "B1", "X-unknown"]) == (["B1", "X-unknown"], ["P1", "P2"])


def test_items_add_up_and_never_include_unknown_ids():
    t = trace.items(ledger(), ["B1", "P1", "P2", "P3", "X-unknown"])
    assert [i["id"] for i in t["items"]] == ["B1", "P1", "P3", "P2"]           # by date
    assert t["total"] == round(-40.00 - 175.02 - 130.95 + 20.00, 2)
    assert t["unknown_ids"] == 1
    assert {i["source"] for i in t["items"] if i["id"].startswith("P")} == {"card"}
    assert next(i for i in t["items"] if i["id"] == "B1")["source"] == "account"


def test_links_one_movements_link_and_one_per_card_statement():
    links = trace.links(ledger(), ["B1", "P1", "P2", "P3"])
    assert [l["path"] for l in links] == ["/movements?ids=B1",
                                          "/cards?card=CARD-X&statement=S-10",
                                          "/cards?card=CARD-X&statement=S-11"]
    assert [l["count"] for l in links] == [1, 2, 1]


def test_card_purchases_are_never_replaced_by_the_card_bill():
    led = ledger()
    b = trace.enrich(led, {"kind": "table", "booking_ids": ["P1", "P2", "B1"],
                           "spec": {"type": "table", "rows": [{"x": 1, "_booking_ids": ["P1", "B1"]}],
                                    "data": [{"label": "Oct", "value": 1, "booking_ids": ["P2"]}]}})
    assert b["booking_ids"] == ["B1"] and b["card_transaction_ids"] == ["P1", "P2"]
    assert "B9" not in b["booking_ids"]                                       # the settlement booking
    assert b["spec"]["rows"][0]["_booking_ids"] == ["B1"] and b["spec"]["rows"][0]["_card_transaction_ids"] == ["P1"]
    assert b["spec"]["data"][0]["booking_ids"] == [] and b["spec"]["data"][0]["card_transaction_ids"] == ["P2"]
    assert trace.enrich(led, b) == b                                          # idempotent


def test_widget_links_account_bookings_and_names_the_card_statements():
    led = ledger()
    b = trace.enrich(led, {"kind": "table", "pinnable": True, "booking_ids": ["B1", "P1", "P2"],
                           "spec": {"type": "table", "title": "T", "footnote": "Computed in code.",
                                    "rows": [{"x": 1, "_booking_ids": ["P1", "B1"]}]}})
    c = widget_custom(b)
    assert c["source"] == {"booking_ids": ["B1"], "card_transaction_ids": ["P1", "P2"]}
    assert c["spec"]["rows"][0] == {"x": 1, "_booking_ids": ["B1"]}            # the e-banking only opens account bookings
    assert "/cards?card=CARD-X&statement=S-10" in c["spec"]["footnote"]
    assert "/cards?card=CARD-X&statement=S-11" in c["spec"]["footnote"]
    assert c["spec"]["footnote"].startswith("Computed in code.")
    assert b["spec"]["rows"][0]["_card_transaction_ids"] == ["P1"]            # the stored result is not changed


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
