import datetime as dt
from types import SimpleNamespace

from trustroom.assistant import chat as C

IDN = SimpleNamespace(customer={"customer_id": "x", "first_name": "Marco"}, own_ibans=set())
HIST = [{"role": "user", "content": "Mi fai un bonifico di 500 CHF alla Gartenbau Grünau?"},
        {"role": "assistant", "content": "Non eseguo mai pagamenti da solo. Ho preparato il modulo di pagamento da controllare: lo conferma lei stesso nell'e-banking."}]


def test_execution_date_question_answered_from_the_proposal():
    p = C.proposal_question("quando verrebbe eseguito?", HIST)
    assert p == {"name": "Gartenbau Grünau", "amount": 500.0}
    d = C.proposal_answer(p, "it", dt.date(2026, 11, 27), IDN)
    t = d["reply_text"]
    assert "27.11.2026" in t and "Gartenbau Grünau" in t and "500.00" in t
    assert "A chi" not in t and "importo?" not in t
    assert d["rule"].startswith("payment:") and d["blocks"] and d["blocks"][0]["kind"] == "proposal"


def test_other_languages_and_non_matches():
    hist_de = [{"role": "user", "content": "Überweise 120 CHF an Malerbetrieb Keller"},
               {"role": "assistant", "content": "Ich habe das Zahlungsformular für Sie vorbereitet: Sie prüfen und bestätigen es selbst im E-Banking."}]
    assert C.proposal_question("wann wird das ausgeführt?", hist_de)
    assert C.proposal_question("When will it go out?", hist_de)
    # no proposal before: not this path
    assert C.proposal_question("quando verrebbe eseguito?", [{"role": "assistant", "content": "CHF 12.00"}]) is None
    # a spending question after a proposal is not about the proposal
    assert C.proposal_question("wann habe ich zuletzt bei Coop eingekauft?", hist_de) is None
