"""Question → QuerySpec: spec extraction in five languages, follow-ups that keep their slots, and the slot check."""

import datetime as dt

from trustroom.assistant import query as Q
from trustroom.banking.ledger import Entry, Ledger


def e(i, date, amount, cp, cat="Lebensmittel", typ="debit_card", text=None):
    return Entry(i, [i], date, amount, text or f"Kartenzahlung {cp}", cp, "ACC-PRIV", typ, cat, False)


def ledger():
    entries = [
        e("BK-1", "2025-03-03", -50.00, "Migros"),
        e("BK-2", "2025-04-20", -30.10, "Coop"),
        e("BK-3", "2025-07-05", -20.00, "Denner"),
        e("BK-4", "2026-08-06", -42.50, "Bar 3000", cat="Restaurant & Ausgang"),
        e("BK-5", "2026-08-07", -60.00, "Pizzeria Napoli", cat="Restaurant & Ausgang"),
        e("BK-6", "2025-08-08", -33.00, "Pizzeria Napoli", cat="Restaurant & Ausgang"),
        e("BK-7", "2026-09-01", 1050.00, "Patrick Rüegg", cat="Einkommen", typ="incoming_transfer",
          text="Gutschrift Patrick Rüegg, Unterhalt Lina September"),
        e("BK-8", "2026-10-22", 1050.00, "Patrick Rüegg", cat="Einkommen", typ="incoming_transfer",
          text="Gutschrift Patrick Rüegg, Unterhalt Lina Oktober"),
        e("BK-9", "2026-03-24", -467.40, "Mythen Krankenversicherung AG", cat="Versicherungen", typ="ebill",
          text="eBill-Zahlung Mythen Krankenversicherung AG, Prämie April"),
        e("BK-10", "2026-04-09", 142.50, "Mythen Krankenversicherung AG", cat="Einkommen", typ="incoming_transfer",
          text="Gutschrift Mythen Krankenversicherung AG, Leistungsabrechnung"),
        e("BK-11", "2026-05-03", -80.00, "Migros"),
    ]
    return Ledger(dt.date(2026, 11, 27), {"customer_id": "CUST-TEST"},
                  [{"account_id": "ACC-PRIV", "name": "Privatkonto", "type": "current"}], entries, [], [], [])


LED = ledger()


def spec(q):
    return Q.extract(q, LED)


def test_german_merchants_and_range():
    s = spec("Wie viel habe ich zwischen März und Juni 2025 bei Coop und Migros ausgegeben?")
    assert s["merchants"] == ["Coop", "Migros"] and s["period"] == ["2025-03-01", "2025-06-30"]
    assert Q.is_query_question("Wie viel habe ich zwischen März und Juni 2025 bei Coop und Migros ausgegeben?", s)
    res, blocks = Q.execute(LED, s, "de")
    assert res["total"] == 80.10 and res["count"] == 2
    assert "Coop und Migros" in res["verdict"] and "01.03.2025–30.06.2025" in res["verdict"] and "80.10" in res["verdict"]
    assert set(blocks[0]["booking_ids"]) == {"BK-1", "BK-2"}


def test_swiss_german_category_last_quarter():
    s = spec("was hani im letschte quartal für usswärts ässe usgäh?")
    assert s["slots"] == ["restaurants"] and s["period"] == ["2026-07-01", "2026-09-30"]
    res, _ = Q.execute(LED, s, "de")
    assert res["total"] == 102.50


def test_french_groceries_season():
    s = spec("combien j'ai dépensé en courses (Migros, Coop, Denner...) cet été?")
    assert "groceries" in s["slots"] and s["period"] == ["2026-06-01", "2026-08-31"]


def test_italian_health_insurance_with_reimbursements():
    s = spec("quanto ho pagato di cassa malati quest'anno?")
    assert s["slots"] == ["health_insurance"] and s["period"] == ["2026-01-01", "2026-11-27"]
    res, _ = Q.execute(LED, s, "it")
    assert res["total"] == 467.40 and res["net"] == 324.90


def test_english_child_support_income():
    s = spec("how much child support did I receive in 2026?")
    assert s["measure"] == "income" and s["direction"] == "in"
    res, _ = Q.execute(LED, s, "en")
    assert res["total"] == 2100.00 and "received" in res["verdict"]


def test_father_of_child_is_child_support_status_not_query():
    q = "hät de lina ihre vater im september und oktober pünktlich zahlt?"
    s = spec(q)
    assert "child_support" in s["slots"] and not Q.is_query_question(q, s)


def test_specific_intents_excluded():
    for q in ("Kann ich mir die Japanreise leisten?", "Wie viel Hypozins haben wir 2025 total bezahlt?",
              "stimmt eigentlich die miete im vertrag mit dem überein was ich jeden monat zahle?"):
        assert not Q.is_query_question(q, spec(q))


def test_followups_change_only_their_slot():
    base = Q.storable(spec("was hani im letschte quartal für usswärts ässe usgäh?"))
    f1 = Q.followup("und im gliche quartal letscht jahr?", base, LED)
    assert f1["period"] == ["2025-07-01", "2025-09-30"] and f1["slots"] == ["restaurants"]
    f2 = Q.followup("mach mer da es diagramm drus, pro monet", Q.storable(f1), LED)
    assert f2["chart"] == "bar" and f2["group_by"] == "month" and f2["period"] == f1["period"] and f2["slots"] == ["restaurants"]
    res, blocks = Q.execute(LED, f2, "de")
    assert blocks[0]["spec"]["type"] == "bar" and [d["label"] for d in blocks[0]["spec"]["data"]] == ["Jul 2025", "Aug 2025", "Sep 2025"]
    f3 = Q.followup("and in September?", Q.storable(f1), LED)
    assert f3["period"] == ["2026-09-01", "2026-09-30"] and f3["slots"] == ["restaurants"]
    g = Q.storable(spec("how much did I spend on groceries in 2025?"))
    f4 = Q.followup("only Coop", g, LED)
    assert f4["merchants"] == ["Coop"] and f4["slots"] == [] and f4["period"] == g["period"]


def test_child_support_tool_followup_keeps_counterparty():
    base = Q.spec_from_tool({"tool": "child_support_status", "args": {}})
    f = Q.followup("und wie viel isch das über s ganze jahr 2026 gsi?", base, LED)
    assert f["measure"] == "income" and f["period"][0] == "2026-01-01"
    assert Q.execute(LED, f, "de")[0]["total"] == 2100.00


def test_slot_check_never_total_of_everything():
    q = "How much did I spend at Starbucks last month?"
    s = spec(q)
    assert s["unknown"] == ["Starbucks"] and Q.is_query_question(q, s)
    res, blocks = Q.execute(LED, s, "en")
    assert res["found"] is False and blocks == [] and "Starbucks" in res["verdict"] and "CHF" not in res["verdict"]
    # a spec that lost a named slot is reported by the check
    lost = {**s, "merchants": [], "unknown": [], "period": None}
    assert set(Q.slot_check(lost, Q.named_slots(s))) == {"Starbucks", "period"}
    s2 = spec("Wie viel habe ich 2025 bei Coop ausgegeben?")
    assert Q.slot_check({**s2, "merchants": []}, Q.named_slots(s2)) == ["Coop"]


def test_model_fill_cannot_invent_merchants_or_override_code():
    code = spec("Wie viel habe ich zwischen März und Juni 2025 bei Coop und Migros ausgegeben?")
    merged = Q.merge(code, {"merchants": ["Aldi"], "categories": ["shopping"], "group_by": "merchant", "chart": "donut",
                            "measure": "income"}, "Wie viel habe ich zwischen März und Juni 2025 bei Coop und Migros ausgegeben?", Q.vocabulary(LED))
    assert merged["merchants"] == ["Coop", "Migros"] and merged["slots"] == [] and merged["group_by"] == "merchant"   # one row per named payee


def ledger2():
    entries = [
        e("C-1", "2026-03-02", -20.00, "Pizzeria da Angelo", cat="Restaurant & Ausgang"),
        e("C-2", "2026-03-05", -35.00, "Pizzeria Napoli", cat="Restaurant & Ausgang"),
        e("C-3", "2026-04-01", -12.00, "Too Good To Go"),
        e("C-4", "2026-04-02", -15.00, "Tom Keller", typ="twint", text="TWINT über «Znacht»"),
        e("C-5", "2026-04-03", -18.00, "Uber", typ="debit_card"),
        e("C-6", "2026-05-03", -50.00, "Kaufleuten", cat="Restaurant & Ausgang"),
        e("C-7", "2026-05-04", -70.00, "Bar Rossi", cat="Restaurant & Ausgang"),
        e("C-8", "2025-05-04", -40.00, "Bar Rossi", cat="Restaurant & Ausgang"),
        e("C-9", "2026-01-25", 5000.00, "Arbeitgeber AG", cat="Einkommen", typ="salary", text="Lohn Januar 2026"),
        e("C-10", "2026-06-10", -489.00, "Leasing AG", cat="Mobilität", typ="standing_order", text="Leasingvertrag SAL-1 Skoda"),
    ]
    return Ledger(dt.date(2026, 11, 27), {"customer_id": "CUST-TEST"},
                  [{"account_id": "ACC-PRIV", "name": "Privatkonto", "type": "current"}], entries, [], [], [])


LED2 = ledger2()


def test_named_payees_exact_no_category_no_prefix():
    s = Q.extract("Compare what I spent at Pizzeria da Angelo and Kaufleuten in 2026", LED2)
    assert s["merchants"] == ["Pizzeria da Angelo", "Kaufleuten"] and s["slots"] == [] and s["group_by"] == "merchant"
    res, _ = Q.execute(LED2, s, "en")
    assert res["total"] == 70.00 and {g["label"]: g["value"] for g in res["groups"]} == {"Kaufleuten": 50.0, "Pizzeria da Angelo": 20.0}
    assert "30.00" in res["verdict"] and "%" in res["verdict"]
    s2 = Q.extract("Too Good To Go: wie oft im Q2 2026?", LED2)
    assert s2["merchants"] == ["Too Good To Go"]
    s3 = Q.extract("wie viel han ich für Ausgang (Kaufleuten, Bar Rossi) 2026 usgeh?", LED2)
    assert s3["merchants"] == ["Kaufleuten", "Bar Rossi"] and s3["slots"] == []


def test_umlaut_word_is_not_a_payee():
    s = Q.extract("Wie viel habe ich über das Jahr bei Uber ausgegeben?", LED2)
    assert s["merchants"] == ["Uber"]
    assert Q.execute(LED2, s, "de")[0]["total"] == 18.00   # the TWINT «über» booking is not Uber


def test_since_job_start_and_average():
    s = Q.extract("How much did I spend at Bar Rossi since I started my job, on average per month?", LED2)
    assert s["period"] == ["2026-01-25", "2026-11-27"] and s["avg"] and s["group_by"] == "none"
    res, _ = Q.execute(LED2, s, "en")
    assert res["avg_per_month"] == 7.00   # 25.01.–27.11.: 10 months of 30.44 days


def test_followup_patch_add_compare_and_language():
    base = Q.storable(Q.extract("Wie viel bei Bar Rossi 2026 ausgegeben?", LED2))
    add = Q.followup("und das Leasing dazugerechnet?", base, LED2)
    assert add["merchants"][0] == "Bar Rossi" and "leasing" in [m.lower() for m in add["merchants"]] + add["slots"] and Q.execute(LED2, add, "de")[0]["total"] == 559.00
    cmp_ = Q.followup("mach ein Säulendiagramm draus und vergleich mit 2025", {**base, "group_by": "month", "chart": "line"}, LED2)
    assert cmp_["chart"] == "bar" and cmp_["period"] == base["period"] and cmp_["compare_period"] == ["2025-01-01", "2025-12-31"]
    res, bl = Q.execute(LED2, cmp_, "de")
    assert {d["series"] for d in bl[0]["spec"]["data"]} == {"2025", "2026"}
    both = Q.followup("mach ein Balkendiagramm pro Monat für beide Zeiträume", {**base, "period": ["2026-03-01", "2026-05-31"]}, LED2,
                      older=[{"period": ["2026-09-01", "2026-11-27"]}])
    assert both["compare_period"] == ["2026-09-01", "2026-11-27"]
    avg = Q.followup("wie viel ist das pro Monat im Schnitt, mehr oder weniger als 2025?", base, LED2)
    assert avg["avg"] and avg["compare_period"] == ["2025-01-01", "2025-12-31"]
    assert Q.message_lang("e rispetto alle stesse 8 settimane dell'anno scorso?") == "it"


def test_followup_both_together_and_which_more_keep_the_first_payee():
    base = Q.storable(spec("how much at Migros this year?"))
    both = Q.followup("and Coop? both together?", base, LED)
    assert both["merchants"] == ["Migros", "Coop"]
    more = Q.followup("e da Coop? dove ho speso di più?", base, LED)
    assert more["merchants"] == ["Migros", "Coop"] and more.get("compare_merchants")
    swap = Q.followup("and at Coop?", base, LED)
    assert swap["merchants"] == ["Coop"]


def test_brand_word_inside_a_payee_name_is_a_merchant():
    led = Ledger(dt.date(2026, 11, 27), {"customer_id": "CUST-TEST"}, [{"account_id": "ACC-PRIV", "name": "Privatkonto", "type": "current"}],
                 [e("BK-1", "2026-03-17", -3.00, "Apple iCloud+", cat="Abos"), e("BK-2", "2026-03-02", -17.90, "Netflix", cat="Abos")], [], [], [])
    s = Q.extract("Netflix und iCloud dieses Jahr", led)
    assert set(s["merchants"]) == {"Netflix", "Apple iCloud"}
