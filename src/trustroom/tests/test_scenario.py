"""Hypothetical income/cost scenarios («should I work in Spain for 500 a month and pay 2000 rent?»): the customer's
figures are labelled assumptions, other spending and free savings come from the customer's own data, no advice on the
decision, never a claim check. Synthetic ledger, no network, no model."""

import re

from trustroom.assistant import claims
from trustroom.tools import scenario as SC
from trustroom.tests.test_afford_horizon import ledger


def test_parse_four_languages():
    assert SC.parse("Should I go work in spain for 500 francs a month and pay 2000 francs of rent?") == \
        {"income": {"amount": 500.0, "yearly": None}, "costs": [{"amount": 2000.0, "what": "rent"}]}
    assert SC.parse("kann ich mit 4000 Lohn und 1800 Miete leben?")["costs"][0]["amount"] == 1800.0
    assert SC.parse("Se guadagnassi 6000 al mese e pagassi 2500 di affitto?")["income"]["amount"] == 6000.0
    assert SC.parse("Si je gagnais 8000 par mois avec un loyer de 2200 ?")["costs"][0]["what"] == "loyer"
    assert SC.parse("what if my salary were 12000?") == {"income": {"amount": 12000.0, "yearly": None}, "costs": []}
    assert SC.parse("should I take a job for 5000 with rent 1900?")["income"]["amount"] == 5000.0
    assert SC.parse("If I earned 90k a year and paid 2000 rent")["income"] == {"amount": 7500.0, "yearly": 90000.0}


def test_not_a_scenario():
    for q in ("I think my salary is 8000, are you sure?", "Can I afford a 3000 holiday?", "What was my salary in October?",
              "How much rent did I pay in 2025?", "Wenn ich 500 Franken für Arbeitskleidung ausgebe, reicht es?",
              "I think the mortgage is 320000, are you sure?"):
        assert not SC.is_scenario(q), q


def test_claim_vs_hypothetical():
    assert claims.is_claim("I think my salary is 8000, are you sure?")
    assert not claims.is_claim("If I earned 4000 a month, I think I could pay 1800 rent, right?")


def test_shortfall_months_of_savings_and_not_counted():
    led = ledger(salary=9000.0, rent=2000.0, resto=600.0, shop=400.0)
    out = SC.answer(led, "Should I go work in spain for 500 francs a month and pay 2000 francs of rent?", "en")
    f, r = out["figures"], out["reply"]
    assert f["other"] == 1300.0                    # 600 + 400 + 300 per month, the current rent left out
    assert f["result"] == 500 - 2000 - 1300
    assert "CHF 1'500.00 more than the stated income" in r
    assert f["savings"] == 20000.0                 # Sparkonto Familie only
    assert f["months"] == 20000 // 2800
    assert re.search(r"Not counted: .*Sparkonto Haus.*Sparkonto Steuern.*Jugendsparkonto Lina.*Säule 3a", r)
    assert "Your assumptions: income CHF 500.00 per month, rent CHF 2'000.00 per month" in r
    assert "does not tell you whether to take the job" in r and "CHF 9'000.00" in r
    assert "cannot verify" not in r and "booking" not in r


def test_positive_result_german():
    led = ledger()
    out = SC.answer(led, "kann ich mit 4000 Lohn und 1800 Miete leben?", "de")
    assert out["figures"]["result"] == 4000 - 1800 - 1300
    assert "Damit bleiben CHF 900.00 pro Monat." in out["reply"] and "Ihre Annahmen" in out["reply"]
    assert "Nicht gezählt" not in out["reply"]
