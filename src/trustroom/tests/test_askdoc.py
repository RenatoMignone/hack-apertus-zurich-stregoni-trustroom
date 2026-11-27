"""«Ask the document», document owner check, bill → payment proposal, spending-question routing."""
import types

from trustroom.assistant.routing import ROUTE_HINTS
from trustroom.documents import ask

PAYSLIP = """## Lohnabrechnung November 2026

Name

Meier Lukas Auszahlungsdatum

| Lohnart | Betrag CHF |
|---|---|
| Nettolohn | 8'742.35 |

## Zeitsaldi per 30.11.2026

| Saldo               |   Anspruch 2026 |   Bezogen |   Saldo |
|---------------------|-----------------|-----------|---------|
| Ferien (Tage)       |            25.0 |      17.5 |     7.5 |

Herr Lukas Meier Zurlindenstrasse 87 8003 Zürich
"""
OFFER = """## Zahlungsbedingungen

Anzahlung 30 % (CHF 2'716.50) innert 10 Tagen nach Buchungsbestätigung. Restzahlung (CHF 6'338.50) bis spätestens 04.03.2027.

## Wichtige Hinweise

- Hotel- und Bahnpreise wurden in JPY kalkuliert, Kurs vom 05.11.2026: CHF 1.00 = JPY 176.00.
- Annullationskosten pro Person: bis 60 Tage vor Abreise CHF 150; 59-30 Tage 30 %.

Herr Lukas Meier, Reise mit Frau Sara Keller
"""
BILL = """## 2. Mahnung

Patientin: Lina Rüegg · Rechnung Nr. 2026-0817 vom 18.08.2026

|  | Total zahlbar bis 30.11.2026 | 440.00 |

## Konto / Zahlbar an

CH97 3088 8000 0123 4567 8 Zahnarztpraxis Neuwiesen Neuwiesenstrasse 20 8400 Winterthur

## Referenz

21 00000 00003 13947 14300 09017

## Zahlbar durch

Daniela Rüegg Zürcherstrasse 214 8406 Winterthur

Währung CHF

Betrag 440.00

Frau Daniela Rüegg
"""


def led(first, last, **profile):
    return types.SimpleNamespace(customer={"first_name": first, "last_name": last, **profile}, entries=[], accounts=[])


def test_passages_find_holiday_days_in_a_table_row():
    text = ask.render(ask.passages(PAYSLIP, "How many holiday days do I have?"))
    assert "Ferien (Tage)" in text and "Saldo 7.5" in text and "Zeitsaldi" in text


def test_passages_multilingual_offer_terms():
    assert "04.03.2027" in ask.render(ask.passages(OFFER, "What is the payment deadline?", k=2))
    assert "JPY 176.00" in ask.render(ask.passages(OFFER, "Welcher Kurs für den Yen?", k=2))
    assert "Annullationskosten" in ask.render(ask.passages(OFFER, "Quanto costa annullare il viaggio?", k=2))


def test_template_questions_stay_with_the_fixed_check():
    assert ask.is_template_question("payslip", "Does the salary on this payslip match what I received?")
    assert not ask.is_template_question("payslip", "How many holiday days do I have?")
    assert ask.is_template_question("travel_offer", "Can I afford it if Sara pays half?")
    assert not ask.is_template_question("travel_offer", "What is the payment deadline?")
    assert ask.is_template_question("rental_contract", "Can I cancel at the end of March?")
    assert not ask.is_template_question("rental_contract", "How much is my rent?")


def test_owner_check_other_person_and_own_people():
    jana = PAYSLIP.replace("Meier Lukas", "Widmer Jana").replace("Herr Lukas Meier", "Frau Jana Widmer")
    assert ask.owner(jana, led("Lukas", "Meier")) == {"own": False, "named": "Jana Widmer"}
    assert ask.owner(PAYSLIP, led("Lukas", "Meier"))["own"]
    assert ask.owner(OFFER, led("Lukas", "Meier"))["own"]                      # partner Sara on Lukas's offer
    assert ask.owner(BILL, led("Daniela", "Rüegg", children="Lina"))["own"]    # daughter Lina's dentist bill
    other = "Frau Sara Keller\nRechnung"
    assert ask.owner(other, types.SimpleNamespace(customer={"first_name": "Lukas", "last_name": "Meier"}, accounts=[],
                                                  entries=[types.SimpleNamespace(text="TWINT an Sara Keller", counterparty="Sara Keller")]))["own"]


def test_bill_payment_proposal_is_only_a_prefilled_form():
    reply, block = ask.payment_proposal([{"filename": "Mahnung.pdf", "text": BILL}], led("Daniela", "Rüegg"), "en")
    assert "440.00" in reply and "Zahnarztpraxis Neuwiesen" in reply and "CH97 3088 8000 0123 4567 8" in reply
    assert "confirm" in reply and block["kind"] == "proposal" and block["spec"]["executed"] is False
    assert block["spec"]["deep_link"].startswith("/payments/new?") and "amount=440.00" in block["spec"]["deep_link"]
    assert ask.payment_proposal([{"filename": "x.pdf", "text": BILL}], led("Lukas", "Meier"), "en") is None   # someone else's bill


def test_spending_question_routes_to_monthly_spending():
    # the last hint before the offered-only widget builder (which stays at the very end)
    assert ROUTE_HINTS[-1][1] == ["widget_builder"]
    rx = ROUTE_HINTS[-2][0]
    assert ROUTE_HINTS[-2][1] == ["monthly_spending_chart"]
    for q in ("How much did I spend last month?", "Wie viel habe ich im Oktober ausgegeben?", "Quanto ho speso il mese scorso?"):
        assert rx.search(q), q
    for q in ("How much did I spend on groceries last month?", "What did I spend at Zalando in October?"):
        assert not rx.search(q), q
