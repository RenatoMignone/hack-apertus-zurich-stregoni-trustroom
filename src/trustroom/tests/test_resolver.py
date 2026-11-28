"""Payee resolver: the customer's own words → their own payees, validated against their ledger (stubbed model)."""

import asyncio
import datetime as dt
import json

from trustroom.assistant import query as Q
from trustroom.assistant import resolver as R
from trustroom.banking.ledger import Entry, Ledger


def _e(i, date, amount, cp, text, cat, typ="qr_bill"):
    return Entry(f"B{i}", [f"B{i}"], date, amount, text, cp, "ACC-PRIV", typ, cat, False)


def _ledger():
    es = []
    for i, m in enumerate(range(1, 12)):
        d = f"2026-{m:02d}"
        es.append(_e(10 + i, f"{d}-10", -348.0, "Stadt Winterthur, Betreuung Schule",
                     "Zahlung QR-Rechnung Stadt Winterthur, Betreuung Schule, Hort", "Kinder & Familie"))
        es.append(_e(30 + i, f"{d}-28", -2800.0, "Wohnbau Sihlfeld AG", "Dauerauftrag Wohnbau Sihlfeld AG, Miete", "Wohnen & Nebenkosten",
                     "standing_order"))
        es.append(_e(50 + i, f"{d}-05", -80.0, "Migros", "Einkauf Migros", "Lebensmittel", "card"))
    es.append(_e(90, "2025-06-10", -486.0, "Kita Sunneschii GmbH", "eBill Kita Sunneschii, Kita-Beitrag (Lina)", "Kinder & Familie"))
    es.append(_e(91, "2026-10-30", -1240.0, "Schreinerei Holzwerk Binz GmbH", "Zahlung QR-Rechnung Schreinerei, Massanfertigung",
                 "Wohnen & Nebenkosten"))
    es.append(_e(92, "2026-09-30", -6500.0, "Steueramt Stadt Zürich", "Zahlung Steueramt Stadt Zürich, Staatssteuer", "Steuern"))
    es.append(_e(93, "2026-09-01", -180.0, "Schwimmschule Delfin", "Zahlung Schwimmschule Delfin, Kurs Lina", "Kinder & Familie"))
    es.append(_e(94, "2026-09-01", 1050.0, "Patrick Rüegg", "Gutschrift Patrick Rüegg, Unterhalt Lina September", "Einkommen", "incoming_transfer"))
    so = [{"standing_order_id": "SO-RENT", "payee_id": "P-RENT", "payee_name": "Wohnbau Sihlfeld AG", "amount": 2800.0}]
    return Ledger(dt.date(2026, 11, 27), {"customer_id": "CUST-T"}, [{"account_id": "ACC-PRIV", "type": "current"}], es, [], so, [])


def _stub(answer):
    async def call(question, rows, cats):
        call.seen = (question, [r["name"] for r in rows], cats)
        return json.dumps(answer)
    return call


def _resolve_with(answer):
    stub = _stub(answer)
    return lambda q, led: R.resolve(q, led, call=stub)


def setup_function(_f):
    R._CACHE.clear()


def test_candidates_are_the_customers_own_payees_and_categories():
    rows, cats = R.candidates(_ledger())
    names = [r["name"] for r in rows]
    assert "Stadt Winterthur, Betreuung Schule" in names and "Steueramt Stadt Zürich" in names
    assert "Kinder & Familie" in cats and len(rows) <= R.MAX_CANDIDATES


def test_validation_drops_invented_names_and_unknown_categories():
    led = _ledger()
    out = asyncio.run(R.resolve("was kostet der Hort?", led, call=_stub(
        {"payees": [{"name": "Stadt Winterthur, Betreuung Schule", "evidence": "Hort"}, {"name": "Hort Sonnenberg AG", "evidence": "Hort"}],
         "categories": ["Kinder & Familie", "Kinderbetreuung"], "confidence": 0.9})))
    assert out["payees"] == ["Stadt Winterthur, Betreuung Schule"]
    assert out["categories"] == ["Kinder & Familie"]


def test_evidence_not_in_the_payees_own_text_is_dropped():
    out = asyncio.run(R.resolve("was kostet die Physio?", _ledger(), call=_stub(
        {"payees": [{"name": "Migros", "evidence": "Physio"}], "categories": [], "confidence": 0.5})))
    assert out["payees"] == []


def test_related_payee_through_a_shared_word_is_narrowed_away():
    out = asyncio.run(R.resolve("hort und mittagstisch für lina", _ledger(), call=_stub(
        {"payees": [{"name": "Stadt Winterthur, Betreuung Schule", "evidence": "Hort"}, {"name": "Kita Sunneschii GmbH", "evidence": "Lina"}],
         "categories": [], "confidence": 0.7})))
    assert out["payees"] == ["Stadt Winterthur, Betreuung Schule"]


def test_model_error_returns_nothing():
    async def boom(*a):
        raise TimeoutError("slow")
    assert asyncio.run(R.resolve("was kostet der Hort?", _ledger(), call=boom))["payees"] == []


def test_resolved_payee_becomes_an_exact_merchant_filter_and_is_named():
    led = _ledger()
    q = "was kostet mich der hort und mittagstisch für lina im monat?"
    spec = asyncio.run(Q.resolve_extract(q, led, resolve=_resolve_with(
        {"payees": [{"name": "Stadt Winterthur, Betreuung Schule", "evidence": "Hort"}], "categories": [], "confidence": 0.9})))
    assert spec["merchants"] == ["Stadt Winterthur, Betreuung Schule"] and "merchants" in spec["detected"]
    assert Q.is_query_question(q, spec)
    spec["period"] = ["2026-11-01", "2026-11-30"]
    res, _bl = Q.execute(led, spec, "de")
    assert "348.00" in res["verdict"] and "Stadt Winterthur, Betreuung Schule (Hort" in res["verdict"]
    assert not Q.slot_check(spec, Q.named_slots(spec))


def test_nothing_resolved_keeps_todays_behaviour_never_a_total_of_everything():
    led = _ledger()
    q = "was kostet mich der hort und mittagstisch für lina im monat?"
    spec = asyncio.run(Q.resolve_extract(q, led, resolve=_resolve_with({"payees": [{"name": "Hort AG"}], "categories": [], "confidence": 0.2})))
    assert spec["merchants"] == [] and not Q.is_query_question(q, spec)   # no filter: never a sum of all bookings


def test_resolver_not_called_when_the_code_found_the_payee_or_the_question_is_general():
    led = _ledger()
    calls = []

    async def spy(q, l):
        calls.append(q)
        return dict(R.EMPTY)
    asyncio.run(Q.resolve_extract("wie viel hab ich bei Migros ausgegeben?", led, resolve=spy))
    asyncio.run(Q.resolve_extract("wie viel hab ich im oktober ausgegeben?", led, resolve=spy))
    assert calls == []


def test_slot_check_still_restores_a_named_slot():
    code = {**Q.empty_spec(), "merchants": ["Stadt Winterthur, Betreuung Schule"], "period": ["2026-01-01", "2026-11-27"], "detected": ["period", "merchants"]}
    executed = {**code, "merchants": []}
    assert Q.slot_check(executed, Q.named_slots(code)) == ["Stadt Winterthur, Betreuung Schule"]


def test_rent_is_the_recurring_landlord_payment_never_a_one_off_invoice():
    led = _ledger()
    rent = R.rent_bookings(led)
    assert rent and all(e.counterparty == "Wohnbau Sihlfeld AG" for e in rent)
    from trustroom.documents import analysis
    f = analysis._rent_share(led, None, None)["facts"]
    assert f["gross_rent_per_month"] == 2800.0
