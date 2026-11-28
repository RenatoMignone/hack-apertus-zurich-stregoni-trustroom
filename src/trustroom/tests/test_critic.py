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
