"""Answer feedback: the record is built from the server's copy of the conversation of the authenticated customer."""

import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from trustroom.persistence import calls, store
from trustroom.web import feedback


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("TRUSTROOM_DB", str(tmp_path / "trustroom.db"))
    monkeypatch.delenv("FEEDBACK_DIR", raising=False)
    monkeypatch.delenv("FEEDBACK_URL", raising=False)
    monkeypatch.setattr(calls, "_ready", False)
    store.reset_connection()

    async def customer(token):
        if token not in ("tok-a", "tok-b"):
            raise HTTPException(401, "Bank session required.")
        return {"customer_id": "CUST-A" if token == "tok-a" else "CUST-B"}

    monkeypatch.setattr(feedback, "authenticated_customer", customer)
    app = FastAPI()
    app.include_router(feedback.router)
    yield TestClient(app), tmp_path
    store.reset_connection()


def test_feedback_logs_the_stored_conversation(client):
    c, tmp = client
    conv = store.new_conversation("CUST-A")
    store.add_message(conv, "user", "How much did I spend on groceries?", cid="CUST-A")
    calls.record("CUST-A", conv, "spending_by_category", {"category": "groceries"}, "2026-11-27",
                 {"id": "b1", "kind": "chart"}, 0)
    calls.make_live("CUST-A", "b1", "SECRET-LIVE-TOKEN")
    blocks = [{"id": "b1", "kind": "chart", "title": "Groceries"}]
    store.add_message(conv, "assistant", "CHF 412.50 in October.", blocks=blocks, guard={"ok": True, "blocked_numbers": []},
                      model="apertus-8b", cid="CUST-A")
    res = {"conversation_id": conv, "seconds": 1.2, "guardrail": {"action": "allow", "rule": None, "reason": None, "lang": "en"}}
    feedback.log_answer(res, 100.0, 103.4)
    assert res["message_id"] and res["response_seconds"] == 3.4

    r = c.post("/api/feedback", json={"conversation_id": conv, "message_id": res["message_id"], "rating": "terrible",
                                      "context": {"access_token": "tok-a"}})
    assert r.status_code == 200, r.text
    rec = json.loads((tmp / "feedback.jsonl").read_text().splitlines()[-1])
    assert rec["rating"] == "terrible" and rec["customer_id"] == "CUST-A"
    assert rec["question"] == "How much did I spend on groceries?" and rec["answer"] == "CHF 412.50 in October."
    assert [m["role"] for m in rec["conversation"]] == ["user", "assistant"]
    assert rec["tool_calls"][0]["tool"] == "spending_by_category" and rec["tool_calls"][0]["args"] == {"category": "groceries"}
    assert rec["blocks"] == [{"kind": "chart", "title": "Groceries"}] and rec["model"] == "apertus-8b"
    assert rec["response_seconds"] == 3.4 and rec["guardrail"]["action"] == "allow"
    answers = (tmp / "answers.jsonl").read_text()
    assert json.loads(answers.splitlines()[-1])["rating"] is None
    for text in (answers, (tmp / "feedback.jsonl").read_text()):
        assert "tok-a" not in text and "SECRET-LIVE-TOKEN" not in text

    # another customer can neither rate nor export this conversation
    assert c.post("/api/feedback", json={"conversation_id": conv, "rating": "good", "context": {"access_token": "tok-b"}}).status_code == 404
    assert c.get("/api/feedback/export", headers={"Authorization": "Bearer tok-b"}).json()["feedback"] == []
    exp = c.get("/api/feedback/export", headers={"Authorization": "Bearer tok-a"}).json()
    assert len(exp["feedback"]) == 1
    assert c.post("/api/feedback", json={"conversation_id": conv, "rating": "meh", "context": {"access_token": "tok-a"}}).status_code == 400
    assert c.post("/api/feedback", json={"conversation_id": conv, "rating": "good"}).status_code == 401
