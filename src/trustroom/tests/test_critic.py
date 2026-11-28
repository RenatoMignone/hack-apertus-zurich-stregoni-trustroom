import os

from trustroom.assistant import critic as CR


def test_parse_strict_json_and_unknown_problem():
    v = CR._parse('x {"answers_question": false, "problem": "bogus", "fix_hint": "the latest date"} y')
    assert v == {"answers_question": False, "problem": "other", "fix_hint": "the latest date"}
    assert CR._parse("no json") is None
    assert CR._parse('{"answers_question": "yes"}') is None


def test_should_check_skips_deterministic_texts_and_documents(monkeypatch):
    monkeypatch.setenv("CRITIC_OFF", "0")
    monkeypatch.setattr(CR, "CRITIC_OFF", False)
    g = {"reply": "No advice.", "model": "guardrail (no LLM)", "guardrail": {"rule": "advice:investment"}}
    assert not CR.should_check(g, "should I buy ETFs?", [])
    s = {"reply": "To whom?", "model": "guardrail (no LLM)", "guardrail": {"rule": "semantic:payment"}}
    assert CR.should_check(s, "pay 500 to X", [])
    m = {"reply": "Text", "model": "apertus-v1-5-8b", "guardrail": {"rule": "allow"}}
    assert CR.should_check(m, "q", [])
    assert not CR.should_check(m, "q", ["doc1"])
    q = {"reply": "Manor, 01.09.2026–30.09.2026: CHF 312.40", "model": "query", "guardrail": {"rule": "allow"}}
    assert not CR.should_check(q, "wie viel bei manor im september?", [])


def test_better_prefers_proposal_and_non_refusal():
    ask = {"reply": "A chi e per quale importo?", "model": "guardrail (no LLM)", "blocks": []}
    prop = {"reply": "Ho preparato il modulo.", "model": "guardrail (no LLM)", "blocks": [{"kind": "proposal"}]}
    assert CR.better(ask, prop) is prop
    ok = {"reply": "CHF 348 per month.", "model": "apertus-v1-5-8b", "blocks": []}
    assert CR.better(ask, ok) is ok
    assert CR.better(ok, ask) is ok


def test_tool_summary_is_compact():
    rows = [{"date": f"2026-0{i}-01", "amount": i, "booking_ids": ["x"]} for i in range(1, 9)]
    s = CR.tool_summary([("find_bookings", {"verdict": "v", "items": rows})])
    assert "find_bookings" in s and "booking_ids" not in s and len(s) < 2400


def test_never_second_guess_credit_or_private_refusals(monkeypatch):
    monkeypatch.setenv("CRITIC_OFF", "0")
    monkeypatch.setattr(CR, "CRITIC_OFF", False)
    for rule in ("semantic:credit", "semantic:private", "semantic:unsafe", "semantic:advisor"):
        assert not CR.should_check({"reply": "No.", "model": "guardrail (no LLM)", "guardrail": {"rule": rule}}, "q", [])


def test_date_facts_latest_past_date():
    rows = {"payments": [{"date": "2026-01-20"}, {"date": "2026-09-30"}, {"date": "2026-12-28"}]}
    f = CR.date_facts([("taxes_paid", rows)], "2026-11-27")
    assert "LATEST 30.09.2026" in f and "earliest 20.01.2026" in f


def test_latest_mismatch_in_code():
    res = [("taxes_paid", {"payments": [{"date": "2026-01-20"}, {"date": "2026-09-30"}]})]
    bad = "Liste: 20.01.2026 CHF 1'850.00; 30.09.2026 CHF 6'500.00.\n\nSie haben das letzte Mal Steuern am 20. Januar 2026 bezahlt."
    assert CR.latest_mismatch("wann hab ich das letzte mal steuern bezahlt?", bad, res, "2026-11-27")
    good = "Zuletzt am 30.09.2026 (CHF 6'500.00)."
    assert CR.latest_mismatch("wann hab ich das letzte mal steuern bezahlt?", good, res, "2026-11-27") is None
    assert CR.latest_mismatch("wie viel steuern?", bad, res, "2026-11-27") is None
