"""«Your data» panel: GET /api/privacy shows only the caller's data; POST /api/privacy/forget deletes every category of
that customer (SQLite tables, log lines, OCR cache files, memory caches) and nothing of other customers."""

import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from trustroom.banking import categorizer
from trustroom.documents import uploads
from trustroom.persistence import calls, store
from trustroom.web import feedback, privacy


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("TRUSTROOM_DB", str(tmp_path / "trustroom.db"))
    monkeypatch.delenv("FEEDBACK_DIR", raising=False)
    monkeypatch.delenv("FEEDBACK_URL", raising=False)
    monkeypatch.setattr(calls, "_ready", False)
    monkeypatch.setattr(categorizer, "_ready", False)
    monkeypatch.setattr(uploads, "OCR_CACHE_DIR", str(tmp_path / "ocr-cache"))
    store.reset_connection()

    async def customer(token):
        if token not in ("tok-a", "tok-b"):
            raise HTTPException(401, "Bank session required.")
        return {"customer_id": "CUST-A" if token == "tok-a" else "CUST-B"}

    async def no_widgets(token):
        return []

    monkeypatch.setattr(privacy, "authenticated_customer", customer)
    monkeypatch.setattr(privacy, "_our_widgets", no_widgets)
    app = FastAPI()
    app.include_router(privacy.router)
    yield TestClient(app), tmp_path
    store.reset_connection()


def _fill(cid: str, tmp, tag: str) -> None:
    """One item in every category the TrustRoom stores for a customer."""
    conv = store.new_conversation(cid, f"chat {tag}")
    store.add_message(conv, "user", f"question {tag}", cid=cid)
    store.add_message(conv, "assistant", f"answer {tag}", cid=cid)
    store.set_lang_pref(cid, conv, "it")
    uploads.save(cid, f"DOC-{tag}", f"invoice-{tag}.pdf", f"Rechnung {tag} Betrag 100", conv)
    uploads.save_qr(cid, f"DOC-{tag}", {"valid": True, "amount": 100, "currency": "CHF"})
    (tmp / "ocr-cache").mkdir(exist_ok=True)
    (tmp / "ocr-cache" / f"{tag}.md").write_text(f"Rechnung {tag} Betrag 100", encoding="utf-8")
    store.set_category(cid, f"B-{tag}", "Shopping")
    store._x("INSERT INTO goals (customer_id, name, target_chf, months, start_date, target_date, created_at) "
             "VALUES (?,?,?,?,?,?,?)", (cid, f"Goal {tag}", 1000, 10, "2026-01-01", "2026-11-01", store._now()))
    store.remember_widget(cid, "chart", f"k-{tag}", f"W-{tag}", "D1")
    calls.record(cid, conv, "spending_by_category", {}, "2026-11-28", {"id": f"blk-{tag}", "kind": "chart"}, 0)
    calls.make_live(cid, f"blk-{tag}", f"live-token-{tag}")
    categorizer._store()._x("INSERT INTO payee_categories VALUES (?,?,?,?)", (cid, f"payee {tag}", "Lebensmittel", store._now()))
    for name in ("feedback.jsonl", "answers.jsonl"):
        with (feedback.data_dir() / name).open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "x", "customer_id": cid, "ts": "2026-11-28T10:00:00", "conversation_id": conv}) + "\n")


TABLES = ("conversations", "artifacts", "goals", "category_overrides", "pinned_widgets", "document_texts", "document_qr",
          "tool_calls", "payee_categories")


def _counts(cid: str) -> dict:
    out = {t: store._q(f"SELECT COUNT(*) n FROM {t} WHERE customer_id=?", (cid,))[0]["n"] for t in TABLES}
    out["messages"] = store._q("SELECT COUNT(*) n FROM messages WHERE conversation_id IN "
                               "(SELECT id FROM conversations WHERE customer_id=?)", (cid,))[0]["n"]
    out["logs"] = sum(len(feedback._read(n, cid)) for n in ("feedback.jsonl", "answers.jsonl"))
    return out


def test_summary_is_only_the_callers_data(client):
    c, tmp = client
    _fill("CUST-A", tmp, "a")
    _fill("CUST-B", tmp, "b")
    r = c.get("/api/privacy", headers={"Authorization": "Bearer tok-a"})
    assert r.status_code == 200
    cats = r.json()["categories"]
    assert cats["conversations"]["count"] == 1 and cats["messages"]["count"] == 2
    assert cats["documents"]["files"] == ["invoice-a.pdf"] and cats["documents"]["qr_bills"] == 1
    assert cats["goals"]["count"] == 1 and cats["feedback"]["count"] == 1
    assert cats["preferences"]["reply_language"] == 1 and cats["preferences"]["payee_categories"] == 1
    assert cats["logs"]["tool_calls"] == 1 and cats["logs"]["answer_log"] == 1
    assert "invoice-b.pdf" not in json.dumps(r.json())
    assert "training" in r.json() and r.json()["bank_widgets"] == []
    assert c.get("/api/privacy").status_code == 401


def test_forget_needs_confirmation_and_deletes_only_this_customer(client):
    c, tmp = client
    _fill("CUST-A", tmp, "a")
    _fill("CUST-B", tmp, "b")
    before_b = _counts("CUST-B")
    assert c.post("/api/privacy/forget", json={"confirm": "no"}, headers={"Authorization": "Bearer tok-a"}).status_code == 400
    assert _counts("CUST-A")["conversations"] == 1

    r = c.post("/api/privacy/forget", json={"confirm": "FORGET"}, headers={"Authorization": "Bearer tok-a"})
    assert r.status_code == 200, r.text
    d = r.json()["deleted"]
    assert d["conversations"] == 1 and d["messages"] == 2 and d["document_texts"] == 1 and d["document_qr"] == 1
    assert d["tool_calls"] == 1 and d["payee_categories"] == 1 and d["ocr_cache_files"] == 1
    assert d["feedback_records"] == 1 and d["answer_log_records"] == 1
    assert all(v == 0 for v in _counts("CUST-A").values()), _counts("CUST-A")
    assert not (tmp / "ocr-cache" / "a.md").exists() and (tmp / "ocr-cache" / "b.md").exists()
    assert calls.by_key("x") is None
    assert _counts("CUST-B") == before_b          # the other customer is untouched
    assert r.json()["bank_widgets"] is None       # widgets in the e-banking only on request

    audit = (tmp / "privacy_audit.jsonl").read_text().splitlines()
    row = json.loads(audit[-1])
    assert row["event"] == "forget" and "CUST-A" not in audit[-1] and row["deleted"]["messages"] == 2

    summ = c.get("/api/privacy", headers={"Authorization": "Bearer tok-a"}).json()["categories"]
    assert all(v["count"] == 0 for v in summ.values())


def test_forget_removes_only_trustroom_widgets_when_asked(client, monkeypatch):
    c, tmp = client
    seen = []

    async def fake_delete(token):
        seen.append(token)
        return {"deleted": ["Monthly spending"], "failed": 0}

    monkeypatch.setattr(privacy, "_delete_widgets", fake_delete)
    r = c.post("/api/privacy/forget", json={"confirm": "FORGET", "remove_widgets": True}, headers={"Authorization": "Bearer tok-b"})
    assert r.status_code == 200 and r.json()["bank_widgets"]["deleted"] == ["Monthly spending"] and seen == ["tok-b"]


@pytest.mark.anyio
async def test_our_widgets_filters_by_created_by_marker(monkeypatch):
    import httpx

    def handler(request):
        if request.url.path.endswith("/dashboards"):
            return httpx.Response(200, json={"items": [{"id": "D1", "is_default": True}]})
        return httpx.Response(200, json={"items": [
            {"id": "w1", "type": "custom", "title": "Ours", "custom": {"created_by": "TrustRoom (Apertus)"}},
            {"id": "w2", "type": "custom", "title": "Other app", "custom": {"created_by": "Someone else"}},
            {"id": "w3", "type": "account_balances", "title": "Bank widget"}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(privacy.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    items = await privacy._our_widgets("tok")
    assert [w["id"] for w in items] == ["w1"]


def test_export_is_complete_machine_readable_and_only_the_callers(client):
    """nFADP Art. 25/28: the customer downloads all their TrustRoom data as JSON; no bank tokens, nothing of others."""
    c, tmp = client
    _fill("CUST-A", tmp, "a")
    _fill("CUST-B", tmp, "b")
    r = c.get("/api/privacy/export", headers={"Authorization": "Bearer tok-a"})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    body = r.json()
    d = body["data"]
    assert body["customer_id"] == "CUST-A"
    assert len(d["messages"]) == 2 and len(d["conversations"]) == 1 and len(d["document_texts"]) == 1
    assert len(d["goals"]) == 1 and len(d["tool_calls"]) == 1 and len(d["answer_log"]) == 1
    text = json.dumps(body)
    assert "live-token-a" not in text and "invoice-b.pdf" not in text and "CUST-B" not in text
    assert c.get("/api/privacy/export").status_code == 401


def test_log_retention_drops_only_old_records(client):
    """nFADP Art. 6(4): feedback / answer-log lines older than the retention period are deleted."""
    c, tmp = client
    path = feedback.data_dir() / "answers.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"customer_id": "CUST-A", "ts": "2020-01-01T00:00:00+01:00"}) + "\n"
                    + json.dumps({"customer_id": "CUST-A", "ts": "2099-01-01T00:00:00+01:00"}) + "\n", encoding="utf-8")
    assert feedback.prune_logs(180) == 1
    assert [json.loads(x)["ts"][:4] for x in path.read_text().splitlines()] == ["2099"]
    assert feedback.prune_logs(0) == 0


def test_summary_states_no_automated_decision_and_no_disclosure_abroad(client):
    c, _ = client
    body = c.get("/api/privacy", headers={"Authorization": "Bearer tok-a"}).json()
    assert "Art. 21" in body["automated_decisions"] and "Art. 16" in body["cross_border"]
    assert body["export"] == "/api/privacy/export"
