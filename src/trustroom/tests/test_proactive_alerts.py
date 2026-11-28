"""Proactive hints (POST /api/alerts) on a fake ledger: missing regular payment, card payment in an unusual country,
money left before the salary, ordering (warn first), max. 3, stable ids, four languages (28.11.2026)."""
import datetime as dt

from trustroom.banking import analytics as A
from trustroom.banking.ledger import Entry, Ledger
from trustroom.web import support as S

TODAY = dt.date(2026, 11, 27)
MONTHS = ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]


def E(i, date, amount, cp, typ, account="ACC-PRIV", **kw):
    return Entry(i, [i], date, amount, cp, cp, account, typ, "Sonstiges", False, **kw)


def ledger(entries, upcoming=(), standing=(), balance=5000.0):
    acc = [{"account_id": "ACC-PRIV", "name": "Privatkonto", "type": "current", "current_balance_chf": balance}]
    es = sorted(entries, key=lambda e: (e.date, e.id))
    return Ledger(TODAY, {"customer_id": "CUST-T", "first_name": "Test", "country": "CH"}, acc, es, list(upcoming), list(standing), [])


def salary_months(bal_before=1500.0, months=MONTHS + ["2026-11"]):
    out = []
    for n, m in enumerate(months):
        out.append(E(f"BKP{n}", f"{m}-24", -10.0, "Migros", "debit_card", balance=bal_before))
        out.append(E(f"BKS{n}", f"{m}-25", 6000.0, "Arbeitgeber AG", "salary", balance=bal_before + 6000))
    return out


def test_missing_regular_payment_found_with_ids():
    es = [E(f"BK{n}", f"{m}-12", -94.0, "Swisscom (Schweiz) AG", "ebill") for n, m in enumerate(MONTHS)]
    rows = A.missing_regular_payments(ledger(es))
    assert len(rows) == 1
    r = rows[0]
    assert r["payee"] == "Swisscom (Schweiz) AG" and r["usual_amount"] == 94.0 and r["usually_by_day"] == 12
    assert r["ids"] == [f"BK{n}" for n in range(6)]


def test_no_missing_payment_when_paid_scheduled_or_not_yet_due():
    base = [E(f"BK{n}", f"{m}-12", -94.0, "Swisscom (Schweiz) AG", "ebill") for n, m in enumerate(MONTHS)]
    assert not A.missing_regular_payments(ledger(base + [E("BKX", "2026-11-13", -94.0, "Swisscom (Schweiz) AG", "ebill")]))
    assert not A.missing_regular_payments(ledger(base, upcoming=[{"due_date": "2026-11-30", "payee_name": "Swisscom (Schweiz) AG", "amount": 94.0, "debit_account_id": "ACC-PRIV"}]))
    late = [E(f"BK{n}", f"{m}-26", -2800.0, "Wohnbau AG", "standing_order") for n, m in enumerate(MONTHS)]
    assert not A.missing_regular_payments(ledger(late))   # usually by day 26, today 27: within the 2-day grace


def test_no_missing_payment_for_shopping_or_varying_amounts_or_stopped():
    shop = [E(f"BK{n}{k}", f"{m}-{d:02d}", -40.0 - k, "Migros", "debit_card") for n, m in enumerate(MONTHS) for k, d in enumerate((3, 9))]
    vary = [E(f"BV{n}", f"{m}-05", -(50.0 + 40 * n), "Zalando", "credit_card") for n, m in enumerate(MONTHS)]
    stopped = [E(f"BT{n}", f"{m}-05", -20.0, "Old Abo", "credit_card") for n, m in enumerate(MONTHS[:4])]
    assert not A.missing_regular_payments(ledger(shop + vary + stopped))


def test_unusual_card_country_and_currency():
    hist = [E(f"CTX-H{n}", f"2026-0{1 + n}-10", -30.0, "Rewe", "credit_card", country="DE", currency="EUR") for n in range(5)]
    recent = [E("CTX-9", "2026-11-20", -312.4, "Hotel Kyoto", "credit_card", country="JP", currency="JPY"),
              E("CTX-8", "2026-11-21", -25.0, "Rewe", "credit_card", country="DE", currency="EUR"),
              E("CTX-7", "2026-11-22", -9.0, "Migros", "credit_card", country="CH", currency="CHF"),
              E("BK-1", "2026-11-23", -45.5, "Taverna", "debit_card", currency="EUR")]
    rows = A.unusual_card_countries(ledger(hist + recent))
    assert [r["key"] for r in rows] == ["country:JP", "currency:EUR"]
    assert rows[0]["booking_id"] == "CTX-9" and rows[0]["amount"] == 312.4 and rows[0]["times_in_previous_12_months"] == 0
    once = [E("CTX-O", "2026-03-01", -50.0, "Hotel Kyoto", "credit_card", country="JP", currency="JPY")]
    assert A.unusual_card_countries(ledger(once + recent))[0]["key"] == "country:JP"   # ≤ 1 time before: still unusual
    twice = once + [E("CTX-P", "2026-04-01", -50.0, "Hotel Kyoto", "credit_card", country="JP", currency="JPY")]
    assert "country:JP" not in [r["key"] for r in A.unusual_card_countries(ledger(twice + recent))]


def test_balance_before_salary_average_with_ids():
    b = A.balance_before_salary(ledger(salary_months(1500.0)))
    assert b["average"] == 1500.0 and b["months"] == 6
    assert b["rows"][-1]["salary_date"] == "2026-11-25" and b["rows"][-1]["balance_booking_id"] == "BKP6"
    assert "BKS6" in b["ids"] and "BKP6" in b["ids"]


def test_alerts_order_limit_ids_and_no_advice():
    es = salary_months(2400.0)
    es += [E(f"BK{n}", f"{m}-12", -94.0, "Swisscom (Schweiz) AG", "ebill") for n, m in enumerate(MONTHS)]
    es += [E("CTX-9", "2026-11-20", -312.4, "Hotel Kyoto", "credit_card", country="JP", currency="JPY")]
    up = [{"due_date": "2026-11-30", "payee_name": "Steueramt", "amount": 300.0, "debit_account_id": "ACC-PRIV", "source_id": "PAY-1"}]
    al = S.build_alerts(ledger(es, upcoming=up, balance=9000.0), "en")
    assert len(al) == 3
    assert [a["kind"] for a in al] == ["card-country", "missing-payment", "bills-due"]   # warn first, then importance
    assert al[0]["id"] == "card-country-CTX-9" and al[0]["booking_ids"] == ["CTX-9"]
    assert al[1]["id"] == "missing-payment-swisscom-schweiz-ag-2026-11"
    assert al[1]["text"] == "Usually CHF 94.00 to Swisscom (Schweiz) AG by day 12; nothing this month yet — maybe it was forgotten."
    assert al[1]["question"] == "Have I paid Swisscom (Schweiz) AG this month?"
    assert "Japan" in al[0]["text"] and "please check it's yours" in al[0]["text"]
    # the same ledger again gives the same ids (dismissed hints stay dismissed)
    assert [a["id"] for a in S.build_alerts(ledger(es, upcoming=up, balance=9000.0), "en")] == [a["id"] for a in al]


def test_left_before_salary_is_a_neutral_fact():
    al = S.build_alerts(ledger(salary_months(2400.0), balance=9000.0), "en")
    left = [a for a in al if a["kind"] == "left-before-salary"]
    assert left and left[0]["level"] == "info"
    assert left[0]["text"] == "On average CHF 2'400.00 was still on your Privatkonto the day before the salary (last 6 months)."
    assert left[0]["question"] == "How much is usually left before my salary?"
    for lg in ("en", "de", "it", "fr"):
        txt = " ".join(a["title"] + " " + a["text"] for a in S.build_alerts(ledger(salary_months(2400.0), balance=9000.0), lg)).lower()
        for bad in ("invest", "anlage", "anlegen", "investi", "placer", "fonds", "etf", "aktie", "rendite", "rendement"):
            assert bad not in txt, (lg, bad)
    assert not [a for a in S.build_alerts(ledger(salary_months(600.0), balance=9000.0), "en") if a["kind"] == "left-before-salary"]


def test_alerts_in_four_languages():
    es = [E(f"BK{n}", f"{m}-12", -94.0, "Swisscom (Schweiz) AG", "ebill") for n, m in enumerate(MONTHS)]
    es += [E("CTX-9", "2026-11-20", -312.4, "Hotel Kyoto", "credit_card", country="JP", currency="JPY")]
    seen = {}
    for lg in ("en", "de", "it", "fr"):
        al = S.build_alerts(ledger(es), lg)
        assert {a["kind"] for a in al} >= {"card-country", "missing-payment"}
        seen[lg] = {a["kind"]: a for a in al}
        assert len({a["id"] for a in al}) == len(al)
    assert seen["de"]["missing-payment"]["question"] == "Habe ich Swisscom (Schweiz) AG diesen Monat bezahlt?"
    assert seen["it"]["missing-payment"]["question"] == "Ho pagato Swisscom (Schweiz) AG questo mese?"
    assert seen["fr"]["missing-payment"]["question"] == "Ai-je payé Swisscom (Schweiz) AG ce mois-ci?"
    assert "20.11.2026" in seen["de"]["card-country"]["text"] and "au Japon" in seen["fr"]["card-country"]["text"]
    assert seen["en"]["card-country"]["id"] == seen["fr"]["card-country"]["id"]   # ids do not depend on the language


def test_alert_language_resolution():
    assert S.alert_language({"lang_pref": "it"}, "de") == "it"
    assert S.alert_language({}, "de") == "de"
    assert S.alert_language({"language": "fr-CH"}) == "fr"
    assert S.alert_language({}) == "en"
    assert S.alert_language({"lang_pref": "xx"}) == "en"


def test_left_before_salary_question_routes_to_its_tool_in_four_languages():
    from trustroom.assistant import query as Q
    from trustroom.assistant.routing import PRE_RUN, forced_hint
    qs = ["How much is usually left before my salary?", "Wie viel bleibt normalerweise vor meinem Lohn übrig?",
          "Quanto mi rimane di solito prima dello stipendio?", "Combien me reste-t-il d'habitude avant mon salaire?"]
    for q in qs:
        assert "left_before_salary" in [t for rx, t, _ in PRE_RUN if rx.search(q)], q
        assert forced_hint(q) == "left_before_salary", q
        assert not Q.is_query_question(q, {"merchants": [], "slots": ["salary"], "unknown": [], "text_terms": [], "categories": []}), q
    # the forecast question keeps its own tool
    assert forced_hint("Will my money last until the next salary?") != "left_before_salary"
    assert forced_hint("How much will be left until my next salary?") != "left_before_salary"


def test_left_before_salary_tool_is_a_fact_with_ids():
    from trustroom.tools import household_budget as HB
    res, blocks = HB.left_before_salary(ledger(salary_months(2400.0)), {})
    assert res["average_balance_day_before_salary"] == 2400.0
    assert res["verdict"].startswith("On average CHF 2'400.00 was still on your Privatkonto the day before the salary")
    assert "BKP6" in blocks[0]["booking_ids"] and "BKS6" in blocks[0]["booking_ids"]
    assert "invest" not in res["verdict"].lower()
