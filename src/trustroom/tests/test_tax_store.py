"""Tests for the tax dossier and persistence on a hand-made ledger (no API needed).

Run:  python src/trustroom/tests/test_tax_store.py      (plain asserts; also collected by pytest)
"""

import datetime as dt
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

from trustroom.banking.ledger import Entry, Ledger  # noqa: E402
from trustroom.persistence import store  # noqa: E402
from trustroom.tax import dossier as tax  # noqa: E402


def E(i, date, amount, text, cp="", account="ACC-PRIV", type_="debit_card", category="Sonstiges", own=False):
    return Entry(i, [i], date, amount, text, cp, account, type_, category, own)


def fake_ledger(cid="CUST-T", zip_="8406", city="Winterthur") -> Ledger:
    entries = [
        # salary from a pharmacy employer: must never be a medical cost
        E("B1", "2026-01-25", 3002.12, "Gutschrift Lohn Januar 2026 inkl. Kinderzulage, Apotheke Lindenplatz AG",
          "Apotheke Lindenplatz AG", type_="salary", category="Einkommen"),
        # pharmacy purchase: medical, to confirm
        E("B2", "2026-02-03", -28.55, "Kartenzahlung AMAVITA APOTHEKE WINTERTHUR", "Amavita Apotheke", category="Gesundheit"),
        # doctor invoice: medical, likely
        E("B3", "2026-03-01", -142.10, "eBill-Zahlung Kinderarztpraxis Rosenberg, Konsultation", "Kinderarztpraxis Rosenberg",
          type_="ebill", category="Gesundheit"),
        # 3a transfer: two sides, must count ONCE
        E("B4", "2026-01-28", -600.00, "Dauerauftrag Übertrag Vorsorgekonto Säule 3a", "Vorsorgekonto Säule 3a",
          type_="standing_order", category="Sparen & Übertrag", own=True),
        E("B5", "2026-01-28", 600.00, "Gutschrift Dauerauftrag von Privatkonto (Säule 3a)", "Privatkonto",
          account="ACC-3A", type_="standing_order", category="Sparen & Übertrag", own=True),
        # childcare
        E("B6", "2026-02-10", -348.00, "Zahlung QR-Rechnung Stadt Winterthur, Betreuung Schule, Hort und Mittagstisch",
          "Stadt Winterthur, Betreuung Schule", type_="qr_bill", category="Kinder & Familie"),
        # cinema «Kitag» must not be childcare
        E("B7", "2026-02-11", -42.00, "Kreditkarte KITAG CINEMAS ZUERICH", "Kitag Cinemas", type_="credit_card"),
        # season ticket vs single ticket vs mobile «Abo»
        E("B8", "2026-01-05", -64.00, "Kartenzahlung ZVV NETZPASS WINTERTHUR", "ZVV", category="Mobilität"),
        E("B9", "2026-07-19", -24.57, "Kartenzahlung SBB CFF FFS", "SBB", category="Mobilität"),
        E("B10", "2026-01-31", -19.90, "Lastschrift (LSV) Lebara Schweiz, Abo Mobile Januar 2026", "Lebara Schweiz",
          type_="direct_debit", category="Abos & Telekom"),
        # health insurance premium + household insurance (not deductible here)
        E("B11", "2026-02-01", -271.40, "eBill-Zahlung Assura-Basis SA, Prämie Februar 2026", "Assura-Basis SA",
          type_="ebill", category="Versicherungen"),
        E("B12", "2026-02-02", -189.20, "eBill Die Mobiliar, Hausrat- & Privathaftpflicht", "Die Mobiliar", type_="ebill",
          category="Versicherungen"),
        # child support received
        E("B13", "2026-01-03", 1050.00, "Gutschrift Patrick Rüegg, Unterhalt Lina Januar", "Patrick Rüegg",
          type_="incoming_transfer", category="Einkommen"),
        # previous year: must not count in 2026
        E("B14", "2025-12-10", -348.00, "Zahlung QR-Rechnung Stadt Winterthur, Betreuung Schule", "Stadt Winterthur, Betreuung Schule",
          type_="qr_bill", category="Kinder & Familie"),
        # foreign ATM with «Kurs» (exchange rate) is not a course
        E("B15", "2026-07-19", -190.27, "Bargeldbezug Ausland BARI CENTRALE, EUR 200.00, Kurs 0.9373", "Geldautomat Bari",
          type_="atm", category="Bargeld"),
        # savings into the goal account
        E("B16", "2026-03-27", 500.00, "Gutschrift Übertrag", "Privatkonto", account="ACC-SAV", type_="account_transfer",
          category="Sparen & Übertrag", own=True),
        E("B17", "2026-04-27", 500.00, "Gutschrift Übertrag", "Privatkonto", account="ACC-SAV", type_="account_transfer",
          category="Sparen & Übertrag", own=True),
    ]
    accounts = [{"account_id": "ACC-PRIV", "type": "current", "name": "Privatkonto", "current_balance_chf": 1000.0},
                {"account_id": "ACC-SAV", "type": "savings", "name": "Sparkonto", "current_balance_chf": 1000.0},
                {"account_id": "ACC-3A", "type": "pillar3a", "name": "Vorsorgekonto Säule 3a", "current_balance_chf": 600.0}]
    customer = {"customer_id": cid, "address": {"zip": zip_, "city": city}}
    return Ledger(dt.date(2026, 11, 27), customer, accounts, sorted(entries, key=lambda e: (e.date, e.id)), [], [], [])


def _item(d, key):
    return next(i for i in d["items"] if i["item_key"] == key)


# ------------------------------------------------------------------------------------------------ tax
def test_canton():
    assert tax.canton_of({"address": {"zip": "8406", "city": "Winterthur"}}) == "ZH"
    assert tax.canton_of({"address": {"zip": "3014", "city": "Bern"}}) == "BE"
    assert tax.canton_of({"address": {"zip": "8820", "city": "Wädenswil"}}) == "ZH"
    assert tax.canton_of({"address": {"zip": "6900", "city": "Lugano"}}) == "TI"
    assert tax.canton_of({"address": {"zip": "1003", "city": "Lausanne"}}) == "VD"
    assert tax.canton_of({"address": {"zip": "8200", "city": "Schaffhausen"}}) == "SH"
    assert tax.canton_of({"address": {"zip": "8750", "city": "Glarus"}}) == "GL"
    assert tax.canton_of({"address": {"zip": "3900", "city": "Brig"}}) == "VS"
    assert tax.canton_of({"address": {"city": "Wädenswil"}}) == "unknown"            # no postal code
    assert tax.canton_of({"address": {"zip": "80331", "country": "DE"}}) == "unknown"  # not a Swiss address


def test_no_double_counting():
    d = tax.tax_dossier(fake_ledger())
    a3 = _item(d, "pillar_3a")
    assert a3["count"] == 1 and a3["total"] == 600.0, a3          # both sides of the transfer, counted once
    assert a3["ids"] == ["B5"]
    c = d["controls"]
    assert c["totals_match"] == "OK" and c["double_counting"] == "OK" and c["entries_in_two_items"] == []
    all_ids = [x["id"] for it in d["items"] for x in it["entries"]]
    assert len(all_ids) == len(set(all_ids))
    assert "B14" not in all_ids                                       # other year


def test_pharmacy_salary_not_medical():
    d = tax.tax_dossier(fake_ledger())
    med = _item(d, "medical_costs")
    ids = {x["id"] for x in med["entries"]}
    assert "B1" not in ids, "salary from a pharmacy employer counted as medical cost"
    assert ids == {"B2", "B3"}
    assert med["total"] == 142.10 and med["total_to_confirm"] == 28.55
    assert med["status"] == "to_confirm"


def test_other_rules():
    d = tax.tax_dossier(fake_ledger())
    assert {x["id"] for x in _item(d, "childcare_third_party")["entries"]} == {"B6"}     # not Kitag
    pt = _item(d, "commute_public_transport")
    st = {x["id"]: x["entry_status"] for x in pt["entries"]}
    assert st == {"B8": "likely", "B9": "to_confirm"}                                  # not the Lebara «Abo»
    assert [x["id"] for x in _item(d, "insurance_premiums")["entries"]] == ["B11"]      # not Hausrat
    assert _item(d, "child_support_received")["total"] == 1050.0
    assert _item(d, "further_education")["count"] == 0                                  # ATM «Kurs»
    assert d["note"].startswith("No tax is calculated")
    assert not any("tax_due" in k or "tax_amount" in k for k in d)


def test_checks_confirm_reject():
    led = fake_ledger()
    d = tax.tax_dossier(led, checks=[{"item_key": "medical_costs", "entry_id": "B2", "status": "confirmed"},
                                     {"item_key": "commute_public_transport", "entry_id": "B9", "status": "rejected"}])
    med = _item(d, "medical_costs")
    assert med["total"] == 170.65 and med["total_to_confirm"] == 0 and med["status"] == "found"
    pt = _item(d, "commute_public_transport")
    assert pt["total_all"] == 64.0 and [r["id"] for r in pt["rejected"]] == ["B9"]
    assert d["controls"]["totals_match"] == "OK"


# ------------------------------------------------------------------------------------------------ store
def _use_db(path):
    os.environ["TRUSTROOM_DB"] = path
    store.reset_connection()


def _exercise_store(cid="CUST-T"):
    led = fake_ledger(cid)
    store.set_category(cid, "B12", "Wohnen & Nebenkosten")
    store.set_category(cid, "B16", "Einkommen")
    assert store.overrides(cid)["B12"] == "Wohnen & Nebenkosten"
    assert store.apply_overrides(led) == 2
    e16 = next(e for e in led.entries if e.id == "B16")
    assert e16.own_transfer is True  # account_transfer stays internal
    store.set_category(cid, "B13", "Sparen & Übertrag")
    store.apply_overrides(led)
    assert next(e for e in led.entries if e.id == "B13").own_transfer is True

    g = store.add_goal(cid, "Notgroschen", 3000, 10, account_id="ACC-SAV", start_date="2026-03-01")
    assert store.list_goals(cid)[0]["name"] == "Notgroschen"
    led2 = fake_ledger(cid)
    st = store.goal_status(led2, g)
    assert st["saved_since_start"] == 1000.0 and st["ids"] == ["B16", "B17"]
    assert st["on_track"] is False and st["behind_by"] > 0 and st["expected_by_now"] > 1000
    assert store.goal_history(g["id"])[0]["saved_chf"] == 1000.0

    sp = store.add_split(cid, "B3", ["Anna", "Ben"])
    assert store.list_splits(cid)[0]["people"] == ["Anna", "Ben"]
    assert store.split_status(led2, sp)["open_total"] > 0

    store.set_tax_check(cid, 2026, "medical_costs", "B2", "confirmed")
    try:
        store.set_tax_check(cid, 2026, "medical_costs", "B2", "maybe")
        raise AssertionError("bad status accepted")
    except ValueError:
        pass
    assert store.tax_checks(cid, 2026) == [{"item_key": "medical_costs", "entry_id": "B2", "status": "confirmed"}]
    assert _item(tax.tax_dossier(led2, checks=store.tax_checks(cid, 2026)), "medical_costs")["total_to_confirm"] == 0

    store.remember_widget(cid, "chart", "cashflow-6m", "W1", "D1")
    store.remember_widget(cid, "chart", "cashflow-6m", "W2", "D1")
    assert store.find_widget(cid, "chart", "cashflow-6m") == {"widget_id": "W2", "dashboard_id": "D1"}

    assert store.check_reset(cid, led2) is False             # first sync
    assert store.check_reset(cid, led2) is False             # same data
    smaller = fake_ledger(cid)
    smaller.entries = [e for e in smaller.entries if e.date < "2026-06-01"]
    assert store.check_reset(cid, smaller) is True           # API data was reset

    # conversations
    conv = store.new_conversation(cid, "Steuern 2026")
    store.add_message(conv, "user", "Welche Übertrag-Buchungen zählen für die Säule 3a?")
    store.add_message(conv, "assistant", "Die Einzahlungen auf das Vorsorgekonto.", blocks=[{"type": "text"}],
                      guard={"ok": True}, model="apertus")
    store.add_artifact(cid, "dossier", "Steuerdossier 2026", "tax-2026", conversation_id=conv, meta={"year": 2026})
    lst = store.list_conversations(cid)
    assert lst[0]["id"] == conv and lst[0]["message_count"] == 2 and lst[0]["last_role"] == "assistant"
    full = store.get_conversation(cid, conv)
    assert full["messages"][1]["guard"] == {"ok": True} and full["artifacts"][0]["meta"] == {"year": 2026}
    assert store.get_conversation("CUST-OTHER", conv) is None            # ownership
    try:
        store.add_message(conv, "user", "x", cid="CUST-OTHER")
        raise AssertionError("foreign customer could write")
    except PermissionError:
        pass
    hits = store.search_history(cid, "übertrag")                          # case-insensitive incl. umlaut
    assert len(hits) == 1 and hits[0]["conversation_id"] == conv and hits[0]["date"]
    assert store.search_history("CUST-OTHER", "übertrag") == []
    assert store.list_artifacts(cid, "dossier")[0]["ref"] == "tax-2026"

    # privacy: forget everything, another customer untouched
    other = "CUST-OTHER"
    store.set_category(other, "B2", "Shopping")
    other_conv = store.new_conversation(other, "x")
    store.add_message(other_conv, "user", "hallo")
    deleted = store.forget_customer(cid)
    assert deleted["goals"] == 1 and deleted["messages"] == 2 and deleted["conversations"] == 1
    assert store.overrides(cid) == {} and store.list_goals(cid) == [] and store.list_splits(cid) == []
    assert store.tax_checks(cid, 2026) == [] and store.find_widget(cid, "chart", "cashflow-6m") is None
    assert store.list_conversations(cid) == [] and store.list_artifacts(cid) == [] and store.search_history(cid, "a") == []
    assert store.goal_history(g["id"]) == []
    assert store.overrides(other) == {"B2": "Shopping"} and len(store.list_conversations(other)) == 1
    store.forget_customer(other)


def test_store_file_mode_and_forget():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "sub", "t.db")
        _use_db(path)
        assert not store.disabled()
        _exercise_store()
        assert os.path.exists(path)
        store.reset_connection()


def test_store_disabled_mode():
    _use_db("off")
    assert store.disabled()
    _exercise_store()
    assert not os.path.exists("off")
    store.reset_connection()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("all passed")
