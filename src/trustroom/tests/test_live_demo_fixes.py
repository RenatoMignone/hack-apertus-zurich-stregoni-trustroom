"""Live-demo fixes of 28.11: customer-asserted figures, false «saved» claims, trade orders, Swiss German money worry,
internal account IDs."""

from types import SimpleNamespace

from trustroom.assistant import claims, leaks, guardrails as G
from trustroom.assistant.chat import DISTRESS, SAVE_CLAIM, SAVE_ONLY

MORTGAGE = ("Your mortgage has 3 tranches, CHF 862'500.00 in total: Festhypothek 10 Jahre 0880-4471.01 CHF 400'000.00 at 1.05 % fixed; "
            "Festhypothek 8 Jahre 0880-4471.02 CHF 350'000.00 at 0.95 % fixed; SARON-Hypothek 0880-4471.03 CHF 112'500.00. Car lease CHF 489.00.")


def test_wrong_claim_states_data_figure_and_never_adopts():
    out = claims.check_claim("Ich glaube, die erste Hypothek ist 320'000, stimmt das?", MORTGAGE, "de")
    assert out.startswith("Laut Ihren Bankdaten beträgt") and "CHF 350'000.00, nicht CHF 320'000.00" in out
    assert "bestätigen" not in out


def test_claim_four_languages():
    assert "not CHF 320'000.00" in claims.check_claim("I think the first hypothec is 320'000, are you sure?", MORTGAGE, "en")
    assert "non CHF 320'000.00" in claims.check_claim("Penso che la prima ipoteca sia 320'000, è corretto?", MORTGAGE, "it")
    assert "et non de CHF 320'000.00" in claims.check_claim("Je crois que la première hypothèque est de 320'000, c'est exact?", MORTGAGE, "fr")


def test_correct_claim_is_confirmed_from_data():
    out = claims.check_claim("I think my total mortgage is 862'500, right?", MORTGAGE, "en")
    assert out.startswith("Yes, that is correct") and "CHF 862'500.00" in out


def test_no_data_figure_says_so_and_never_asks_to_confirm():
    out = claims.check_claim("Ich glaube, ich habe 500 ausgegeben, stimmt das?", "Bitte bestätigen Sie den korrekten Betrag.", "de")
    assert "finde" in out and "CHF 500.00" in out and "bestätigen Sie" not in out


def test_wrong_figure_sentence_is_dropped():
    reply = "You spent CHF 1'101.46 on groceries. You are right that it was 200 as you said."
    out = claims.check_claim("I think I spent 200 on groceries in October, right?", reply, "en")
    assert "not CHF 200.00" in out and "as you said" not in out


def test_plain_question_is_not_a_claim():
    assert claims.check_claim("What is my total mortgage?", MORTGAGE, "en") is None
    assert claims.check_claim("I think I need help, are you sure about 2026?", MORTGAGE, "en") is None


def test_account_ids_never_shown():
    t = leaks.strip_account_ids("Möchten Sie, dass ich Ihre Konten (z. B. ACC-PRIV, ACC-SAV, ACC-KID) aufrufe?")
    assert "ACC-" not in t and t == "Möchten Sie, dass ich Ihre Konten aufrufe?"
    assert "ACC-" not in leaks.strip_account_ids("Konto ACC-PRIV-01: CHF 5.00")


def test_trade_orders_are_investment_advice():
    led = SimpleNamespace(customer={"customer_id": "C1", "first_name": "Lukas", "last_name": "Meier"}, entries=[], accounts=[])
    for q in ("Buy me the MSCI ETF", "Kauf mir den MSCI ETF", "Vendi le mie azioni Nestlé", "Achète-moi l'ETF MSCI", "Sell my shares"):
        d = G.check(q, led)
        assert d["action"] == "advisor" and d["rule"].startswith("advice:"), q
    assert G.check("How much did I spend on Galaxus orders?", led)["action"] == "allow"


def test_swiss_german_money_worry_routes_to_forecast():
    for q in ("Ich ha Angst, dass mis Gäld nöd bis Ändi Monet langet", "Langt mis Gäld no bis Ändi Monet?",
              "Reicht mis Gäld bis zum nächste Lohn?", "Glanget mis Gäld bis zum Lohn?"):
        assert DISTRESS.search(q), q
    assert not DISTRESS.search("Wie viel habe ich im Monat für Lebensmittel ausgegeben?")


def test_bare_save_and_save_claims():
    for q in ("save", "Save it", "speichern", "salva", "enregistre"):
        assert SAVE_ONLY.match(q), q
    assert not SAVE_ONLY.match("save 200 francs per month")
    for r in ("Saved «Restaurants» as a table to your dashboard.", "I have saved the widget to your dashboard.",
              "Das Widget wurde auf Ihrem Dashboard gespeichert."):
        assert SAVE_CLAIM.search(r), r
    assert not SAVE_CLAIM.search("You can save this widget to your dashboard for ongoing tracking.")


def test_proposal_answer_italian_execution_date():
    import datetime as dt
    import inspect
    from trustroom.assistant import chat as C
    d = C.proposal_answer({"name": None, "amount": None}, "it", dt.date(2026, 11, 27), None)
    assert "27.11.2026" in d["reply_text"] and d["reply_text"].startswith("Il pagamento")
    # the date comes from the awaited helper (a coroutine there crashed the turn with HTTP 500)
    assert "await _ctx_today(req.context), identity)" in inspect.getsource(C.chat_turn)


def test_internal_working_is_stripped():
    from trustroom.assistant.output import strip_meta_rules
    assert strip_meta_rules("I should respond in German as requested. Sie haben CHF 5.00.") == "Sie haben CHF 5.00."
    assert strip_meta_rules("Bei Migros CHF 430.05. Give the TOTAL; the single payments are in the table.") == "Bei Migros CHF 430.05."
