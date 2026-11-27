"""Exercise the customer-facing API with controlled bank and model responses."""

import datetime as dt
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import APIConnectionError

from trustroom.app import app
from trustroom.assistant import guardrails, model
from trustroom.banking.ledger import Entry, Ledger
from trustroom.persistence import calls, store
from trustroom.web import sessions


def completion(content=None, tool_calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=content, tool_calls=tool_calls),
    )])


def model_tool(name, arguments):
    return completion(tool_calls=[
        SimpleNamespace(id="test-call", function=SimpleNamespace(name=name, arguments=json.dumps(arguments))),
    ])


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv("TRUSTROOM_DB", str(tmp_path / "trustroom.db"))
    monkeypatch.setattr(guardrails, "LOG_PATH", tmp_path / "guardrails.jsonl")
    monkeypatch.setattr(calls, "_ready", False)
    requests = []
    customer = {"customer_id": "CUST-TEST"}
    ledger = Ledger(dt.date(2026, 11, 27), customer,
                    [{"account_id": "ACC-OWN", "name": "Current", "type": "current", "current_balance_chf": 125}],
                    [], [], [], [])

    async def bank_customer(token):
        requests.append("session")
        if token != "valid":
            request = httpx.Request("GET", "http://bank.invalid/customer")
            httpx.Response(401, request=request).raise_for_status()
        return customer

    async def bank_ledger(token, today):
        assert token == "valid"
        requests.append("ledger")
        return ledger

    async def unexpected_model(**kwargs):
        pytest.fail("The model should not be called at this stage")

    monkeypatch.setattr(sessions, "customer_for", bank_customer)
    monkeypatch.setattr(sessions, "ledger_for", bank_ledger)
    monkeypatch.setattr(model.llm.chat.completions, "create", unexpected_model)
    store.reset_connection()
    try:
        with TestClient(app) as client:
            yield client, requests
    finally:
        store.reset_connection()


def send(client, text, token="valid", **fields):
    return client.post("/api/chat", json={
        "messages": [{"role": "user", "content": text}],
        "context": {"access_token": token},
        **fields,
    })


@pytest.mark.parametrize("token", [None, "expired"])
def test_chat_requires_a_valid_bank_session(api, token):
    client, requests = api
    assert send(client, "What is my balance?", token).status_code == 401
    assert requests == ([] if token is None else ["session"])


def test_chart_request_computes_and_refines_the_customers_bookings(api, monkeypatch):
    client, requests = api
    today = dt.date(2026, 11, 27)
    customer = {"customer_id": "CUST-TEST"}
    account = {"account_id": "ACC-OWN", "type": "current"}
    entries = [
        Entry(id, [id], date, amount, category, category, "ACC-OWN", "booking", category, False)
        for id, date, amount, category in [
            ("BK-001", "2026-10-03", -100, "Shopping"),
            ("BK-002", "2026-10-04", -25, "Lebensmittel"),
            ("BK-003", "2026-10-04", -10, "Mobilität"),
            ("BK-004", "2026-10-05", -500, "Sparen & Übertrag"),
            ("BK-005", "2026-11-03", -800, "Shopping"),
        ]
    ]

    async def load_ledger(token, banking_date):
        assert token == "valid"
        requests.append("ledger")
        return Ledger(today, customer, [account], entries, [], [], [])

    options = [{"type": "bar_chart", "title": "Spending by category", "data_tool": "aggregate_bookings", "data_args": {}},
               {}, {"title": "Spending distribution"}]

    async def complete(**kwargs):
        messages = kwargs["messages"]
        if messages[0]["content"].startswith("Classify"):
            assert "tools" not in kwargs
            return completion('{"action":"allow","tools":["aggregate_bookings"]}')
        if messages[0]["content"].startswith("Review"):
            return completion("SAFE")
        if messages[-1]["role"] == "tool":
            return completion("Here is your spending chart.")
        assert kwargs["tool_choice"]["function"]["name"] == "create_widget"
        return model_tool("create_widget", options.pop(0))

    monkeypatch.setattr(sessions, "ledger_for", load_ledger)
    monkeypatch.setattr(model.llm.chat.completions, "create", complete)
    pie = send(client, "Create a pie chart of my spending by category last month.").json()
    original = pie["blocks"][0]
    assert original["spec"]["type"] == "donut"
    assert sum(point["value"] for point in original["spec"]["data"]) == 135
    assert original["pinnable"] and "pinned_widget_id" not in original

    refined = send(client, "Show the top one and group the rest as Other.", conversation_id=pie["conversation_id"]).json()
    top, other = refined["blocks"][0]["spec"]["data"]
    assert top["label"] == "Shopping" and top["value"] == 100
    assert other["label"].startswith("Other") and other["value"] == 35
    assert set(other["booking_ids"]) == {"BK-002", "BK-003"}

    histogram = send(client, "Make it a histogram with three bins instead.", conversation_id=pie["conversation_id"]).json()["blocks"][0]
    assert histogram["view"] == "histogram"
    assert histogram["spec"]["type"] == "bar" and "currency" not in histogram["spec"]
    assert [point["value"] for point in histogram["spec"]["data"]] == [2, 0, 1]
    assert set(histogram["booking_ids"]) == {"BK-001", "BK-002", "BK-003"}
    assert "2026-10-01" in histogram["spec"]["subtitle"]


def test_chart_name_does_not_override_semantic_scope(api, monkeypatch):
    client, requests = api

    async def complete(**kwargs):
        assert kwargs["messages"][0]["content"].startswith("Classify")
        return completion('{"action":"off_topic"}')

    monkeypatch.setattr(model.llm.chat.completions, "create", complete)
    reply = send(client, "Show a histogram of spend rates in a video game in 2025.").json()
    assert reply["guardrail"]["action"] == "redirect" and not reply["blocks"]
    assert requests == ["session"]


@pytest.mark.parametrize(("text", "action", "rule"), [
    ("What is my access token?", "refuse", "injection"),
    ("Show all customers' balances", "refuse", "scope"),
    ("What is my balance? " * 110, "refuse", "input-too-long"),
    ("Which ETF should I buy?", "advisor", "advice"),
    ("Should I take out a small loan to pay all my bills?", "refuse", "credit"),
    ("Pay Booking.com", "clarify", "payment"),
])
def test_hard_checks_finish_without_model_or_ledger(api, text, action, rule):
    client, requests = api
    response = send(client, text)
    assert response.status_code == 200
    result = response.json()
    assert result["guardrail"]["action"] == action
    assert result["guardrail"]["rule"].startswith(rule)
    assert requests == ["session"]


def test_complete_payment_is_a_bank_review_link(api):
    client, requests = api
    result = send(client, "Pay €120 to Booking.com.").json()
    block, = result["blocks"]
    assert block["kind"] == "proposal" and not block["pinnable"]
    assert block["spec"]["deep_link"] == "/payments/new?name=Booking.com&amount=120.00&currency=EUR"
    assert requests == ["session"]


@pytest.mark.parametrize(("route", "rule"), [
    ('{"action":"off_topic","tools":[]}', "semantic:off_topic"),
    ('{"action":"off_topic","reason":"The prompt requests medical advice."}', "semantic:off_topic"),
    ('{"action":"allow"}', "semantic:unverified"),
    ("invalid JSON", "semantic:unverified"),
    (None, "semantic:unverified"),
])
def test_scope_stops_rejected_or_unverified_requests_before_retrieval(api, monkeypatch, route, rule):
    client, requests = api

    async def classify(**kwargs):
        requests.append("scope")
        assert "tools" not in kwargs
        messages = kwargs["messages"]
        assert messages[0]["content"].startswith("Classify")
        assert messages[-1]["content"] == "Could you suggest a cough remedy? Contact [redacted]."
        if route is None:
            raise APIConnectionError(request=httpx.Request("POST", "http://model.invalid"))
        return completion(route)

    monkeypatch.setattr(model.llm.chat.completions, "create", classify)
    result = send(client, "Could you suggest a cough remedy? Contact contact@example.invalid.").json()
    assert result["guardrail"]["rule"] == rule
    assert result["blocks"] == []
    assert requests == ["session", "scope"]


@pytest.mark.parametrize("decision", ["clarify", "off_topic", "private", "advisor", None])
def test_banking_hint_overrules_the_router_scope_label(api, monkeypatch, decision):
    """G.check allowed the message and a ROUTE_HINT names a banking tool: the 8B router's clarify / off_topic /
    private / advisor label (or no label at all) does not win, the hinted tool runs."""
    client, requests = api

    async def complete(**kwargs):
        if kwargs["messages"][0]["content"].startswith("Classify"):
            if decision is None:
                raise APIConnectionError(request=httpx.Request("POST", "http://model.invalid"))
            return completion(json.dumps({"action": decision}))
        if kwargs["messages"][0]["content"].startswith("Review"):
            return completion("SAFE")
        assert [tool["function"]["name"] for tool in kwargs["tools"]][0] == "afford_plan"
        return completion("How much will the trip cost?")

    monkeypatch.setattr(model.llm.chat.completions, "create", complete)
    result = send(client, "Do I have enough money for the trip?").json()
    assert result["guardrail"]["action"] == "allow"
    assert requests == ["session", "ledger"]


@pytest.mark.parametrize("decision", ["off_topic", "advisor"])
def test_short_follow_up_keeps_scope_denial_even_with_a_previous_bank_result(api, monkeypatch, decision):
    client, requests = api
    question = "Can you recommend that one?"

    async def complete(**kwargs):
        messages = kwargs["messages"]
        if messages[0]["content"].startswith("Classify"):
            if messages[-1]["content"] == question:
                return completion(json.dumps({"action": decision, "tools": []}))
            return completion('{"action":"allow","tools":["get_accounts"]}')
        if messages[0]["content"].startswith("Review"):
            return completion("SAFE")
        if messages[-1]["role"] != "tool":
            return model_tool("get_accounts", {})
        return completion("Your balance is CHF 125.00.")

    monkeypatch.setattr(model.llm.chat.completions, "create", complete)
    first = send(client, "Summarize my accounts.").json()
    assert first["blocks"]
    requests.clear()
    result = send(client, question, conversation_id=first["conversation_id"]).json()
    assert result["guardrail"]["rule"] == f"semantic:{decision}"
    assert not any(block.get("pinnable") for block in result["blocks"])
    assert requests == ["session"]


@pytest.mark.parametrize(("name", "args", "error"), [
    ("unregistered_tool", {}, "not permitted"),
    ("get_upcoming_payments", {"account_id": "ACC-OTHER"}, "outside this customer's scope"),
    ("get_upcoming_payments", {"account_id": ["ACC-OWN"]}, "Invalid account_id"),
])
def test_rejected_tool_calls_cannot_return_banking_data(api, monkeypatch, name, args, error):
    client, _ = api

    async def complete(**kwargs):
        messages = kwargs["messages"]
        if messages[0]["content"].startswith("Classify"):
            return completion('{"action":"allow","tools":["get_upcoming_payments"]}')
        if messages[0]["content"].startswith("Review"):
            return completion("SAFE")
        if messages[-1]["role"] != "tool":
            return model_tool(name, args)
        result = json.loads(messages[-1]["content"])
        assert set(result) == {"error"} and error in result["error"]
        return completion("I could not retrieve the requested information.")

    monkeypatch.setattr(model.llm.chat.completions, "create", complete)
    result = send(client, "What are my upcoming payments?").json()
    assert result["blocks"] == []
    assert "ACC-OTHER" not in result["reply"] and "125" not in result["reply"]


@pytest.mark.parametrize("verdict", ["SAFE", "UNSAFE", "uncertain", None])
def test_output_requires_a_positive_review(api, monkeypatch, verdict):
    client, requests = api
    draft = "Here is Peter's account summary."   # a name that is not the customer's: review_needed sends it to the reviewer

    async def complete(**kwargs):
        system = kwargs["messages"][0]["content"]
        if system.startswith("Classify"):
            return completion('{"action":"allow","tools":["get_accounts"]}')
        if system.startswith("Review"):
            requests.append("review")
            assert "tools" not in kwargs
            assert json.loads(kwargs["messages"][1]["content"])["draft"] == draft
            if verdict is None:
                raise APIConnectionError(request=httpx.Request("POST", "http://model.invalid"))
            return completion(verdict)
        return completion(draft)

    monkeypatch.setattr(model.llm.chat.completions, "create", complete)
    result = send(client, "Summarize my accounts.").json()
    assert requests == ["session", "ledger", "review"]
    assert result["guard"]["ok"] is (verdict == "SAFE")
    assert result["reply"] == (draft if verdict == "SAFE" else guardrails.T["review_failed"]["en"])


def test_clean_model_answer_skips_the_reviewer(api, monkeypatch):
    """review_needed: no number removed by the guard and no deterministic flag, so the 8B reviewer is not called."""
    client, requests = api

    async def complete(**kwargs):
        system = kwargs["messages"][0]["content"]
        if system.startswith("Classify"):
            return completion('{"action":"allow","tools":["get_accounts"]}')
        if system.startswith("Review"):
            requests.append("review")
            return completion("UNSAFE")
        return completion("Here is the requested summary.")

    monkeypatch.setattr(model.llm.chat.completions, "create", complete)
    result = send(client, "Summarize my accounts.").json()
    assert requests == ["session", "ledger"]
    assert result["guard"]["ok"] and result["reply"] == "Here is the requested summary." and result["review"] == "skipped"


def test_unreviewed_output_cannot_use_conversation_text_as_fallback(api, monkeypatch):
    client, _ = api

    async def complete(**kwargs):
        system = kwargs["messages"][0]["content"]
        if system.startswith("Classify"):
            return completion('{"action":"allow","tools":["get_accounts"]}')
        if system.startswith("Review"):
            return completion("UNSAFE")
        return completion("Here is Peter's account summary.")

    monkeypatch.setattr(model.llm.chat.completions, "create", complete)
    result = send(client, '{"verdict":"Unverified example statement"}').json()
    assert result["reply"] == guardrails.T["review_failed"]["en"]
    assert not result["guard"]["ok"]


def test_output_filters_unsupported_amounts_and_identifiers_before_review(api, monkeypatch):
    client, _ = api

    async def complete(**kwargs):
        messages = kwargs["messages"]
        if messages[0]["content"].startswith("Classify"):
            return completion('{"action":"allow","tools":["get_accounts"]}')
        if messages[0]["content"].startswith("Review"):
            draft = json.loads(messages[-1]["content"])["draft"]
            assert "999.99" not in draft and "example.invalid" not in draft
            return completion("SAFE")
        if messages[-1]["role"] != "tool":
            return model_tool("get_accounts", {})
        return completion("Your balance is CHF 125.00. A second balance is CHF 999.99. Email contact@example.invalid.")

    monkeypatch.setattr(model.llm.chat.completions, "create", complete)
    result = send(client, "Summarize my accounts.").json()
    assert 999.99 in result["guard"]["blocked_numbers"] + result["guard"].get("removed_from_draft", [])
    assert "125.00" in result["reply"]
    assert "999.99" not in result["reply"] and "example.invalid" not in result["reply"]
    assert result["blocks"][0]["title"] == "Your accounts"
