import asyncio
import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from trustroom.assistant import reminders as ranking
from trustroom.banking import reminders as bank
from trustroom.banking.reminders import candidates
from trustroom.persistence import store
from trustroom.web import reminders as api


TODAY = date(2026, 11, 27)


def bookings(party, days, *, kind, amount, iban=None):
    return [{"account_id": "ACC-PRIV", "amount": amount, "booking_date": day,
             "booking_id": f"{party}-{day}", "counterparty_name": party,
             "counterparty_iban": iban, "transaction_type": kind} for day in days]


def test_only_missing_credit_is_flagged_after_its_usual_window():
    august_to_october = ["2026-07-06", "2026-08-04", "2026-09-01", "2026-10-22"]
    support = bookings("Support payer", august_to_october, kind="incoming_transfer", amount=1050)
    salary = bookings("Employer", ["2026-07-24", "2026-08-25", "2026-09-25", "2026-10-23", "2026-11-25"],
                      kind="salary", amount=3002)
    assert candidates(date(2026, 11, 22), support + salary, [], set()) == []
    match, = candidates(TODAY, support + salary, [], set())
    assert match.kind == "missing_income"
    assert match.booking_ids[0] == "Support payer-2026-10-22"
    assert candidates(TODAY, support + salary + bookings("Support payer", ["2026-11-26"], kind="incoming_transfer", amount=1050), [], set()) == []


def test_historical_debits_and_manual_transfers_respect_schedule_and_ownership():
    quarterly = bookings("Public office", ["2026-02-21", "2026-05-19", "2026-08-20"], kind="direct_debit", amount=-400)
    yearly = bookings("Annual fee", ["2024-12-02", "2025-12-02"], kind="direct_debit", amount=-100)
    manual = bookings("Usual transfer", ["2026-07-20", "2026-08-19", "2026-09-21", "2026-10-20"], kind="domestic", amount=-80)
    own = bookings("Own savings", ["2026-07-20", "2026-08-19", "2026-09-21", "2026-10-20"],
                   kind="domestic", amount=-80, iban="CH 123")
    all_rows = quarterly + yearly + manual + own
    assert {(c.kind, c.cadence) for c in candidates(TODAY, all_rows, [], {"CH123"})} == {
        ("missing_transfer", 1), ("external_debit", 3), ("external_debit", 12),
    }
    scheduled = [{"debit_account_id": "ACC-PRIV", "payee_name": " public OFFICE "}]
    assert {c.cadence for c in candidates(TODAY, all_rows, scheduled, {"CH123"})} == {1, 12}


def test_model_reads_only_candidate_features_and_invalid_ids_fall_back(monkeypatch):
    rows = bookings("Private name", ["2026-07-20", "2026-08-19", "2026-09-21", "2026-10-20"], kind="salary", amount=4567)
    verified = candidates(TODAY, rows, [], set())
    create = AsyncMock(side_effect=[
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"selected":[99]}'))]),
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"selected":[]}'))]),
    ])
    monkeypatch.setattr(ranking.llm.chat.completions, "create", create)
    monkeypatch.setattr(ranking, "_cache", ranking.OrderedDict())
    assert asyncio.run(ranking.prioritize(verified, TODAY)) == verified
    assert asyncio.run(ranking.prioritize(verified, TODAY)) == []
    assert asyncio.run(ranking.prioritize(verified, TODAY)) == []
    assert create.await_count == 2
    call = create.call_args.kwargs
    assert "tools" not in call
    assert "Private name" not in json.dumps(call)
    assert "4567" not in json.dumps(call)


def test_inbox_read_save_dismiss_and_customer_isolation(monkeypatch, tmp_path):
    monkeypatch.setenv("TRUSTROOM_DB", str(tmp_path / "reminders.db"))
    rows = bookings("Employer", ["2026-07-20", "2026-08-19", "2026-09-21", "2026-10-20"], kind="salary", amount=1000)
    verified = candidates(TODAY, rows, [], set())

    async def auth(token):
        if token not in {"first", "second"}:
            raise HTTPException(401)
        return {"customer_id": token}

    async def snapshot(token, _today):
        return verified if token == "first" else []

    monkeypatch.setattr(api, "authenticated_customer", auth)
    monkeypatch.setattr(api, "bank_today", AsyncMock(return_value=TODAY.isoformat()))
    monkeypatch.setattr(api, "candidates_for", snapshot)
    monkeypatch.setattr(api, "payment_notices_for", AsyncMock(return_value=[]))
    monkeypatch.setattr(api, "prioritize", AsyncMock(side_effect=lambda found, _: found))
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    endpoint = "/api/reminders"
    first, second = ({"Authorization": f"Bearer {token}"} for token in ("first", "second"))

    assert client.get(endpoint).status_code == 401
    current = client.get(endpoint, headers=first).json()
    suggested, = current["items"]
    assert current["unread"] == 1
    assert suggested["booking_ids"] == list(verified[0].booking_ids)
    posted = client.post(endpoint, headers=first, json={"title": "Check tax debit", "due_date": "2026-12-20"})
    assert posted.status_code == 201
    manual_id = posted.json()["id"]
    assert client.get(endpoint, headers=second).json()["items"] == []
    for other_id in (manual_id, suggested["id"]):
        assert client.patch(f"{endpoint}/{other_id}", headers=second, json={"action": "dismiss"}).status_code == 404
    assert client.patch(f"{endpoint}/{suggested['id']}", headers=first, json={"action": "read"}).status_code == 204
    assert client.get(endpoint, headers=first).json()["unread"] == 0
    assert client.patch(f"{endpoint}/{suggested['id']}", headers=first, json={"action": "dismiss"}).status_code == 204
    assert [item["id"] for item in client.get(endpoint, headers=first).json()["items"]] == [manual_id]
    store.forget_customer("first")
    assert store.list_reminders("first") == []
    assert store.reminder_suggestion_states("first") == {}


def test_only_bank_confirmed_foreign_payments_create_customer_scoped_notices(monkeypatch, tmp_path):
    monkeypatch.setenv("TRUSTROOM_DB", str(tmp_path / "payments.db"))
    foreign = {"payment_id": "PAY-1", "payment_type": "domestic", "payee_iban": " de89 3704 0044 0532 0130 00 ",
               "payee_name": "Synthetic recipient", "origin": "user", "status": "pending",
               "created_at": "2026-11-28T09:00:00Z"}
    payments = [foreign, dict(foreign, payment_id="PAY-2", payment_type="international", status="completed"),
                dict(foreign, payment_id="PAY-3", payee_iban="CH9300762011623852957", currency="EUR"),
                dict(foreign, payment_id="PAY-4", origin="seed"),
                dict(foreign, payment_id="PAY-5", payment_type="account_transfer"),
                dict(foreign, payment_id="PAY-6", payee_iban=None)]

    async def list_payments(http, path):
        assert path == "/payments"
        return payments.copy() if http.headers["Authorization"] == "Bearer owner" else []

    async def get_payment(http, path):
        if http.headers["Authorization"] == "Bearer owner":
            return next(payment for payment in payments if path == f"/payments/{payment['payment_id']}")
        raise httpx.HTTPStatusError("Not found", request=httpx.Request("GET", "http://test" + path),
                                   response=httpx.Response(404))

    monkeypatch.setattr(bank, "_all", list_payments)
    monkeypatch.setattr(bank, "_get", get_payment)
    monkeypatch.setattr(api, "authenticated_customer", AsyncMock(side_effect=lambda token: {"customer_id": token}))
    monkeypatch.setattr(api, "bank_today", AsyncMock(return_value=TODAY.isoformat()))
    monkeypatch.setattr(api, "candidates_for", AsyncMock(return_value=[]))
    monkeypatch.setattr(api, "prioritize", AsyncMock(return_value=[]))
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    endpoint = "/api/reminders"
    owner, other = ({"Authorization": f"Bearer {token}"} for token in ("owner", "other"))

    inbox = client.get(endpoint, headers=owner).json()
    assert inbox["unread"] == 2
    pending, completed = inbox["items"]
    assert pending["source"] == "payment" and pending["payment_status"] == "pending"
    assert "Destination country: DE" in pending["text"]
    assert completed["payment_status"] == "completed"
    assert client.get(endpoint, headers=other).json()["items"] == []
    notice_url = f"{endpoint}/{pending['id']}"
    assert client.patch(notice_url, headers=other, json={"action": "dismiss"}).status_code == 404
    assert client.patch(notice_url, headers=owner, json={"action": "read"}).status_code == 204
    assert client.get(endpoint, headers=owner).json()["unread"] == 1
    assert client.patch(notice_url, headers=owner, json={"action": "dismiss"}).status_code == 204
    assert len(client.get(endpoint, headers=owner).json()["items"]) == 1
    foreign["created_at"] = "2026-11-28T09:30:00Z"
    assert client.get(endpoint, headers=owner).json()["unread"] == 2
    assert client.patch(notice_url, headers=owner, json={"action": "read"}).status_code == 404
    assert all(call.args[0] == [] for call in api.prioritize.await_args_list)
