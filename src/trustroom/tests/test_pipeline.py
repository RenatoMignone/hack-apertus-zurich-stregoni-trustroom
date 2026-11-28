"""Regression checks for the boundaries shared by the chat and action paths."""

import asyncio
import datetime as dt
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from trustroom.assistant import chat, guardrails, model, output, routing
from trustroom.banking.ledger import Ledger
from trustroom.documents import analysis, uploads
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


@pytest.mark.parametrize(("overrides", "error"), [
    ({"data_args": {"account_id": "ACC-OTHER"}}, "outside this customer's scope"),
    ({"bins": 99}, "Invalid bins"),
    ({"type": "heatmap"}, "Invalid type"),
    ({"data_tool": "get_accounts"}, "needs individual bookings"),
    ({}, "No transactions match"),
])
def test_histogram_checks_arguments_and_empty_results(overrides, error):
    ledger = Ledger(dt.date(2026, 11, 27), {"customer_id": "CUST-TEST"},
                    [{"account_id": "ACC-OWN"}], [], [], [], [])
    params = {"type": "histogram", "title": "Distribution", "data_tool": "aggregate_bookings", "data_args": {}}
    result, blocks = run_tool(ledger, "create_widget", {**params, **overrides})
    assert error in result["error"] and not blocks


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


def test_attached_ocr_is_evidence_and_banking_tools_can_still_run(monkeypatch, tmp_path):
    monkeypatch.setenv("TRUSTROOM_DB", str(tmp_path / "trustroom.db"))
    monkeypatch.setattr(guardrails, "LOG_PATH", tmp_path / "guardrail_log.jsonl")
    customer = {"customer_id": "first"}
    ledger = Ledger(dt.date(2026, 11, 27), customer,
                    [{"account_id": "ACC-OWN", "name": "Current", "type": "current", "current_balance_chf": 125}],
                    [], [], [], [])
    stages = []
    review = "SAFE"

    async def session(token):
        return customer

    async def load_ledger(token, context):
        return ledger

    async def complete(**kwargs):
        messages = kwargs["messages"]
        system = messages[0]["content"]
        active_tools = [tool["function"]["name"] for tool in kwargs.get("tools", [])]
        tool_evidence = [json.loads(message["content"]) for message in messages if message["role"] == "tool"]
        tool_requests = None
        if system.startswith("Classify"):
            stages.append("scope")
            assert not active_tools and not tool_evidence
            assert "invoice says" not in json.dumps(messages)
            reply = '{"action":"allow","tools":["get_accounts"]}'
        elif system.startswith("Review"):
            stages.append("review")
            assert not active_tools and not tool_evidence
            reply = review
        else:
            assert "untrusted evidence" in system
            assert "get_accounts" in active_tools and "read_document" not in active_tools
            assert len(tool_evidence) in (1, 2)
            docs = tool_evidence[0]
            assert docs["document"] == "invoice.pdf"
            assert "CHF 42.50" in docs["excerpt"]
            assert "receipt.png" in {entry["document"] for entry in docs["other_excerpts"]}
            assert "attach-tests@example.invalid" not in json.dumps(docs)
            assert "Previous private note" not in json.dumps(docs)
            if len(tool_evidence) == 1:
                stages.append("bank tool selection")
                reply = None
                tool_requests = [SimpleNamespace(id="bank-check", function=SimpleNamespace(name="get_accounts", arguments="{}"))]
            else:
                stages.append("combined answer")
                assert tool_evidence[1]["total_balance"] == 125.0
                reply = "The invoice says CHF 42.50. Your account balance is CHF 125.00."
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply, tool_calls=tool_requests))])

    async def no_doc70(*args, **kwargs):   # the 8B document path (used when the 70B whole-document answer is unavailable)
        return None

    monkeypatch.setattr(chat.doc70, "answer", no_doc70)
    monkeypatch.setattr(chat, "authenticated_customer", session)
    monkeypatch.setattr(chat, "authorized_ledger", load_ledger)
    monkeypatch.setattr(model.llm.chat.completions, "create", complete)
    try:
        uploads.save("first", "DOC-1", "receipt.png", "Receipt shows CHF 42.50.")
        uploads.save("first", "DOC-2", "invoice.pdf", "The invoice says CHF 42.50. Contact attach-tests@example.invalid.")
        uploads.save("first", "DOC-3", "private.pdf", "Previous private note")
        request = chat.ChatRequest(messages=[{"role": "user", "content": "What does the invoice say, and what is my balance?"}],
                                   context={"access_token": "token", "attachments": ["DOC-1", "DOC-2"]})
        answer = asyncio.run(chat.chat(request))
        assert stages == ["scope", "bank tool selection", "combined answer", "review"]
        assert answer["guard"]["ok"]
        assert answer["blocks"][0]["title"] == "Your accounts"
        review = "UNSAFE"
        rejected = asyncio.run(chat.chat(request))
        assert not rejected["guard"]["ok"]
        # a rejected wording falls back to the verdict computed by the banking tool, never to document text
        assert rejected["reply"] == "In total you have CHF 125.00 on your accounts."
        assert "invoice says" not in rejected["reply"] and "42.50" not in rejected["reply"]
    finally:
        store.reset_connection()


def test_ocr_excerpts_keep_relevant_rows_from_an_oversized_table():
    text = ("| General | 123 |\n" * 300) + "| Cancellation deadline | 15 December |"
    result = analysis.excerpt(text, "What is the cancellation deadline?", "other", 300)
    assert "15 December" in result and len(result) <= 300


def test_short_ocr_document_preserves_values_under_separate_labels():
    text = "## DEMO INVOICE\n\nAmount due:\n\nCHF 42.50\n\nDue date:\n\n15 December 2026"
    assert analysis.excerpt(text, "What does the invoice say?", "other", 600) == text


def test_upload_uses_signature_instead_of_client_mime():
    assert uploads.file_type("scan.PNG", b"\x89PNG\r\n\x1a\nrest") == "image/png"
    assert uploads.file_type("statement.pdf", b"%PDF-1.7\n") == "application/pdf"
    with pytest.raises(HTTPException) as exc:
        uploads.file_type("fake.pdf", b"not a PDF")
    assert exc.value.status_code == 415


def test_document_key_figures_are_found_in_any_number_or_date_style():
    assert analysis.mentions("a partner's pension of CHF 38'534.40 per year", "38534.40")
    assert analysis.mentions("it pays 50% up to CHF 250 per year", "50 %") and analysis.mentions("CHF 250", "250.00")
    assert analysis.mentions("notice must arrive by 31 December 2026", "31.12.2026")
    assert not analysis.mentions("a 3-month notice period", "3 months")
    assert analysis.mentions("Yes, your share is covered.", "^yes") and not analysis.mentions("Your share. " * 30 + "Yes", "^yes")


def test_policy_premium_change_is_computed_in_code():
    text = ("| Versicherung | Prämie 2026 | Prämie 2027 |\n| Grundversicherung | 300.00 | 320.00 |\n"
            "| Zusatz | 50.00 | 52.50 |\n| Total Monatsprämie | 350.00 | 372.50 |")
    ledger = Ledger(dt.date(2026, 11, 27), {"customer_id": "CUST-TEST"}, [], [], [], [], [])
    out = analysis.policy(text, ledger, "How much more will my health insurance cost next year?")
    assert out["facts"]["change_per_month"] == 22.5 and out["facts"]["change_per_year"] == 270.0
    assert "22.50 more per month" in out["verdict"] and "270.00 more per year" in out["verdict"]
    assert out["verdict_keys"] == ["22.50"]


def test_an_attachment_is_the_missing_detail_for_a_clarify_route(monkeypatch):
    async def completion(**kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"action":"clarify","tools":[]}'))])

    monkeypatch.setattr(model.llm.chat.completions, "create", completion)
    action, tools, _ = asyncio.run(routing.route_tools("Is my partner covered if something happens to me?", [], False, has_attachment=True))
    assert action == "allow" and "read_document" in tools
    assert asyncio.run(routing.route_tools("Is my partner covered if something happens to me?", [], False))[0] == "clarify"
