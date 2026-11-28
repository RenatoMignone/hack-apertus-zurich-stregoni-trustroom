"""Conversation language: explicit switch requests, short messages with the previous language as prior, small talk,
and no recited internal rules (28.11.2026)."""
from trustroom.assistant import guardrails as G
from trustroom.assistant.output import strip_meta_rules


def test_explicit_requests_every_language():
    cases = {"Can you switch and talk to me in Italian?": "it", "talk to me in Italian": "it", "auf Deutsch bitte": "de",
             "chönd Sie Dütsch rede?": "de", "parla italiano": "it", "parlez français": "fr",
             "answer in English from now on": "en", "Rispondimi in tedesco": "de", "Sprechen Sie Französisch?": "fr"}
    for text, lg in cases.items():
        assert G.language_request(text) == lg, text
        assert len(G.language_request_rest(text).split()) < 2, text


def test_no_request_for_language_words_in_data_questions():
    for text in ("Italian restaurants in May?", "how much did I spend at the Italian restaurant", "Zahlungen nach Frankreich"):
        assert G.language_request(text) is None, text


def test_request_with_a_question_keeps_the_question():
    assert G.language_request("In italiano per favore: quanto ho speso a novembre?") == "it"
    assert len(G.language_request_rest("In italiano per favore: quanto ho speso a novembre?").split()) >= 2


def test_short_messages():
    assert G.resolve_language("Bene, molto bene, bravo.", None, "en") == "it"
    assert G.resolve_language("grazie mille", None, "en") == "it"
    assert G.resolve_language("merci beaucoup", None, "de") == "fr"
    assert G.resolve_language("danke vielmal", None, "en") == "de"
    assert G.resolve_language("merci vielmal", None, "en") == "de"
    assert G.resolve_language("ok perfetto", None, "en") == "it"
    assert G.resolve_language("bravo", None, "it") == "it"
    assert G.resolve_language("ok", None, "fr") == "fr"
    assert G.resolve_language("e se annulliamo 20 giorni prima?", None, "it") == "it"   # «prima» is not German here


def test_preference_holds_until_a_long_message_in_another_language():
    assert G.resolve_language("bravo", "it", "en") == "it"
    assert G.resolve_language("thanks", "it", "en") == "it"
    assert G.resolve_language("quanto ho speso a novembre per i ristoranti?", "it", "en") == "it"
    assert G.resolve_language("How much did I spend on restaurants in November?", "it", "it") == "en"


def test_check_uses_the_conversation_language():
    tok = G.LANG_PREF.set(("it", "it"))
    try:
        from types import SimpleNamespace
        d = G.check("ok", SimpleNamespace(customer={}, own_ibans=set()), semantic_scope=True)
        assert d["lang"] == "it"
    finally:
        G.LANG_PREF.reset(tok)


def test_small_talk():
    for t in ("Bene, molto bene, bravo.", "grazie mille", "merci beaucoup", "danke vielmal", "ok perfetto", "thank you", "bravo"):
        assert G.small_talk(t), t
    for t in ("ok", "yes", "ja", "grazie, quanto ho speso?", "Danke, und die Miete?"):
        assert not G.small_talk(t), t


def test_internal_language_rule_never_shown():
    leak = ("I am sorry, but I cannot change language. I am the TrustRoom assistant within the demo bank ti&m and must always "
            "respond in the language of the client's last request. If you have questions about your accounts, I am here to help.")
    assert strip_meta_rules(leak) == "If you have questions about your accounts, I am here to help."
    ok = "Your restaurant spending in November was CHF 120.50."
    assert strip_meta_rules(ok) == ok
