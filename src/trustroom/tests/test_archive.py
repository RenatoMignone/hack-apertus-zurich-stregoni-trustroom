"""Messages → «Documents from TrustRoom»: files the TrustRoom generated (tax dossier, E-Steuerauszug) and files the
customer uploaded in a chat are listed for their own customer only, served with the customer's token, announced once in the inbox and removed by «Forget my data»."""

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from fastapi.testclient import TestClient

from trustroom.documents import uploads
from trustroom.persistence import calls, store
from trustroom.tax import export
from trustroom.web import privacy, reminders as api


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("TRUSTROOM_DB", str(tmp_path / "trustroom.db"))
    monkeypatch.setenv("FEEDBACK_DIR", str(tmp_path))
    monkeypatch.setattr(calls, "_ready", False)
    store.reset_connection()

    async def customer(token):
        if token not in ("tok-a", "tok-b"):
            raise HTTPException(401, "Bank session required.")
        return {"customer_id": "CUST-A" if token == "tok-a" else "CUST-B"}

    served = []

    async def stream(document_id, token):
        served.append((document_id, token))
        return Response(b"%PDF-1.4 test", media_type="application/pdf")

    monkeypatch.setattr(api, "authenticated_customer", customer)
    monkeypatch.setattr(privacy, "authenticated_customer", customer)
    monkeypatch.setattr(privacy, "_our_widgets", AsyncMock(return_value=[]))
    monkeypatch.setattr(api, "bank_today", AsyncMock(return_value="2026-11-27"))
    monkeypatch.setattr(api, "candidates_for", AsyncMock(return_value=[]))
    monkeypatch.setattr(api, "payment_notices_for", AsyncMock(return_value=[]))
    monkeypatch.setattr(api, "prioritize", AsyncMock(side_effect=lambda found, _: found))
    monkeypatch.setattr(api, "_bank_meta", AsyncMock(side_effect=lambda token, ids: {
        i: None if i == "DOC-GONE" else {"id": i, "content_type": "application/pdf"} for i in ids}))
    monkeypatch.setattr(uploads, "OCR_CACHE_DIR", str(tmp_path / "ocr-cache"))
    monkeypatch.setattr(export, "_stream", stream)
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(privacy.router)
    yield TestClient(app), served
    store.reset_connection()


def _dossier(cid, doc_id="DOC-1", question="Prepare my tax dossier 2026", conv=None):
    conv = conv or store.new_conversation(cid)
    store.add_message(conv, "user", question, cid=cid)
    return conv, store.add_generated_document(cid, doc_id, "Tax dossier 2026 (ZH)",
                                              {"type": "tax_dossier", "year": 2026, "filename": "Steuerdossier_2026_ZH_X.pdf",
                                               "size_bytes": 1234, "content_type": "application/pdf"}, conv)


A = {"Authorization": "Bearer tok-a"}
B = {"Authorization": "Bearer tok-b"}


def test_archive_lists_only_own_documents_newest_first_with_question_and_conversation(client):
    c, _ = client
    conv, first = _dossier("CUST-A", "DOC-1")
    _, second = _dossier("CUST-A", "DOC-2", "Und den E-Steuerauszug bitte", conv)
    _dossier("CUST-B", "DOC-9")
    items = c.get("/api/reminders/documents", headers=A).json()["items"]
    assert [i["document_id"] for i in items] == ["DOC-2", "DOC-1"]
    assert items[0] == {**items[0], "conversation_id": conv, "question": "Und den E-Steuerauszug bitte", "type": "tax_dossier",
                        "size_bytes": 1234, "read": False, "available": True, "conversation_title": "Prepare my tax dossier 2026"}
    assert [i["document_id"] for i in c.get("/api/reminders/documents", headers=B).json()["items"]] == ["DOC-9"]
    assert c.get("/api/reminders/documents").status_code == 401


def test_conversation_of_another_customer_is_not_linked(client):
    conv_b = store.new_conversation("CUST-B")
    store.add_message(conv_b, "user", "secret question of B", cid="CUST-B")
    aid = store.add_generated_document("CUST-A", "DOC-1", "Tax dossier 2026", {"type": "tax_dossier"}, conv_b)
    row = store.generated_document("CUST-A", aid)
    assert row["conversation_id"] is None and row["meta"]["question"] is None


def test_content_only_with_own_token_and_marks_read(client):
    c, served = client
    _, aid = _dossier("CUST-A")
    assert c.get(f"/api/reminders/documents/document-{aid}/content", headers=B).status_code == 404
    assert c.get("/api/reminders/documents/DOC-1/content", headers=A).status_code == 404
    r = c.get(f"/api/reminders/documents/document-{aid}/content", headers=A)
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert served == [("DOC-1", "tok-a")]   # the bank is asked with the customer's own token
    assert c.get("/api/reminders/documents", headers=A).json()["items"][0]["read"] is True


def test_inbox_announces_each_new_document_once(client):
    c, _ = client
    _, aid = _dossier("CUST-A")
    inbox = c.get("/api/reminders", headers=A).json()
    notice, = [i for i in inbox["items"] if i["source"] == "document"]
    assert notice["title"] == "Your tax dossier 2026 is ready" and inbox["unread"] == 1
    assert c.patch(f"/api/reminders/document-{aid}", json={"action": "dismiss"}, headers=B).status_code == 404
    assert c.patch(f"/api/reminders/document-{aid}", json={"action": "dismiss"}, headers=A).status_code == 204
    assert not [i for i in c.get("/api/reminders", headers=A).json()["items"] if i["source"] == "document"]
    assert len(c.get("/api/reminders/documents", headers=A).json()["items"]) == 1   # still in the archive


def test_document_deleted_in_the_bank_is_not_listed(client):
    c, _ = client
    _dossier("CUST-A", "DOC-GONE")
    assert c.get("/api/reminders/documents", headers=A).json()["items"] == []


def test_privacy_counts_and_forget_remove_archive_entries_of_this_customer_only(client):
    c, _ = client
    _dossier("CUST-A")
    _dossier("CUST-B", "DOC-9")
    cats = c.get("/api/privacy", headers=A).json()["categories"]
    assert cats["generated_documents"]["count"] == 1 and cats["generated_documents"]["titles"] == ["Tax dossier 2026 (ZH)"]
    r = c.post("/api/privacy/forget", json={"confirm": "FORGET"}, headers=A).json()
    assert r["deleted"]["generated_documents"] == 1
    assert c.get("/api/reminders/documents", headers=A).json()["items"] == []
    assert len(c.get("/api/reminders/documents", headers=B).json()["items"]) == 1


def test_export_records_only_files_stored_in_the_bank(client):
    class Led:
        customer = {"customer_id": "CUST-A"}
    export._archive(Led(), {"stored_in_ebanking": False, "document_id": "tmp-1"}, "tax_dossier", "T", 2026, 1, None, "application/pdf")
    export._archive(Led(), {"stored_in_ebanking": True, "document_id": "DOC-5", "filename": "f.pdf"}, "tax_dossier", "T", 2026, 10,
                    None, "application/pdf")
    assert [d["ref"] for d in store.generated_documents("CUST-A")] == ["DOC-5"]


def test_uploads_are_listed_once_as_uploaded_with_recognised_type_and_no_inbox_notice(client):
    c, served = client
    conv = store.new_conversation("CUST-A")
    uploads.save("CUST-A", "DOC-UP", "Mietvertrag.pdf", "Mietvertrag Mieter Vermieter Nettomiete 1800", conv)
    uploads.save("CUST-A", "DOC-UP", "Mietvertrag.pdf", "Mietvertrag Mieter Vermieter Nettomiete 1800", conv)   # same file again
    store.add_message(conv, "user", "Is my rent right?", cid="CUST-A")
    uploads.save("CUST-A", "DOC-QR", "rechnung.png", "Zahlteil Konto / Zahlbar an", conv)
    uploads.save_qr("CUST-A", "DOC-QR", {"valid": True, "amount": 100, "currency": "CHF"})
    _dossier("CUST-A", "DOC-1", conv=conv)
    uploads.save("CUST-B", "DOC-B", "lohn.pdf", "Lohnabrechnung", None)
    items = c.get("/api/reminders/documents", headers=A).json()["items"]
    assert [(i["document_id"], i["origin"]) for i in items] == [("DOC-1", "generated"), ("DOC-QR", "uploaded"), ("DOC-UP", "uploaded")]
    up = items[2]
    assert up["recognised_as"] == "Rental contract" and up["conversation_id"] == conv and up["question"] == "Is my rent right?"
    assert "QR bill" in items[1]["recognised_as"]
    inbox = c.get("/api/reminders", headers=A).json()["items"]
    assert [i["document_id"] for i in inbox if i["source"] == "document"] == ["DOC-1"]
    assert c.get(f"/api/reminders/documents/{up['id']}/content", headers=A).status_code == 200
    assert c.get(f"/api/reminders/documents/{up['id']}/content", headers=B).status_code == 404
    assert served == [("DOC-UP", "tok-a")]
