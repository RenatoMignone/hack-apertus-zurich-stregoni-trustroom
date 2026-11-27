"""Regression checks for the boundaries shared by the chat and action paths."""

import asyncio
import datetime as dt
from types import SimpleNamespace

from trustroom.assistant import guardrails, model, output, routing
from trustroom.banking.ledger import Ledger
from trustroom.documents import uploads
from trustroom.persistence import store
from trustroom.tools.execution import run_tool


def test_nested_widget_and_unregistered_tool_are_blocked(monkeypatch, tmp_path):
    monkeypatch.setattr(guardrails, "LOG_PATH", tmp_path / "guardrail_log.jsonl")
    ledger = Ledger(dt.date(2026, 11, 27), {"customer_id": "CUST-TEST"},
                    [{"account_id": "ACC-OWN"}], [], [], [], [])
    args = {"type": "table", "title": "Preview", "data_tool": "get_upcoming_payments",
            "data_args": {"account_id": "ACC-OTHER"}}
    result, blocks = run_tool(ledger, "create_widget", args)
    assert "outside this customer's scope" in result["error"] and not blocks
    result, blocks = run_tool(ledger, "split_bill", {})
    assert "Unknown tool" in result["error"] and not blocks


def test_exact_attachments_and_preview_lookup_use_the_current_customer(monkeypatch, tmp_path):
    monkeypatch.setenv("TRUSTROOM_DB", str(tmp_path / "trustroom.db"))
    store.reset_connection()
    try:
        uploads.save("first", "DOC-01", "statement.pdf", "Example.")
        assert uploads.get("first", "DOC-01", exact=True)
        assert uploads.get("first", "DOC-02", exact=True) is None
        assert uploads.get("first", "DOC-02") is None
        assert uploads.get("second", "DOC-01", exact=True) is None
        conv = store.new_conversation("first")
        block = {"id": "preview", "kind": "chart", "pinnable": True}
        store.add_message(conv, "assistant", "Preview", blocks=[block], cid="first")
        assert store.result_block("first", "preview") == block
        assert store.result_block("second", "preview") is None
    finally:
        store.reset_connection()


def test_semantic_scope_and_review_use_no_tools_or_banking_results(monkeypatch, tmp_path):
    monkeypatch.setattr(guardrails, "LOG_PATH", tmp_path / "guardrail_log.jsonl")
    calls = []

    async def completion(**kwargs):
        calls.append(kwargs)
        content = '{"action":"off_topic","tools":[]}' if len(calls) == 1 else "UNSAFE"
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    monkeypatch.setattr(model.llm.chat.completions, "create", completion)
    history = [{"role": "assistant", "content": "Verified balance CHF 800."}]
    result = asyncio.run(routing.route_tools("Which treatment should I choose?", [], False, history))
    assert result == ("off_topic", [], None)
    assert all("800" not in m["content"] for m in calls[0]["messages"])
    assert not asyncio.run(output.output_allowed("What should I do?", "Buy Example shares.", "en"))
    assert all("tools" not in call for call in calls)
