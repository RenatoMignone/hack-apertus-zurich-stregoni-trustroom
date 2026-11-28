"""Fast attachments: the upload returns before OCR; the text is read in the background (status «reading» → «ready» /
«failed»), and an attached valid QR bill is answered at once from the QR code (documents/uploads.py, ask.qr_answer)."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from trustroom.documents import ask, qrbill as Q, uploads
from trustroom.tests.test_qrbill import LED, MONEY, payload


@pytest.fixture
def db(monkeypatch, tmp_path):
    monkeypatch.setenv("TRUSTROOM_DB", str(tmp_path / "trustroom.db"))
    monkeypatch.setattr(uploads, "_ocr_sem", None)


def test_background_ocr_reading_then_ready(db, monkeypatch):
    gate = asyncio.Event()

    async def fake_ocr(filename, content, content_type):
        await gate.wait()
        return "Robert Schneider AG\nZahlbar bis 30.12.2026\nTotal CHF 1949.75"

    monkeypatch.setattr(uploads, "ocr", fake_ocr)

    async def run():
        uploads.save("7", "DOC-1", "bill.pdf", "")
        uploads.start_reading("7", "DOC-1", "bill.pdf", b"%PDF", "application/pdf")
        assert uploads.status_of("7", "DOC-1")["status"] == "reading"
        assert uploads.get("7", "DOC-1", exact=True)["text"] == ""
        assert await uploads.wait_ready("7", ["DOC-1"], 0.3) == ["DOC-1"]   # still reading after the wait
        gate.set()
        assert await uploads.wait_ready("7", ["DOC-1"], 5) == []
        st = uploads.status_of("7", "DOC-1")
        assert st["status"] == "ready" and "Robert Schneider" in uploads.get("7", "DOC-1", exact=True)["text"]
        assert uploads.status_of("8", "DOC-1") is None   # customer-scoped

    asyncio.run(run())


def test_background_ocr_failed_and_bounded(db, monkeypatch):
    running, peak = 0, 0

    async def fake_ocr(filename, content, content_type):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        if filename == "bad.png":
            raise HTTPException(422, "No readable text was found.")
        return "text " * 20

    monkeypatch.setattr(uploads, "ocr", fake_ocr)

    async def run():
        ids = [f"DOC-{i}" for i in range(10)]
        for i, d in enumerate(ids):
            name = "bad.png" if i == 3 else f"f{i}.png"
            uploads.save("7", d, name, "")
            uploads.start_reading("7", d, name, b"x", "image/png")
        assert await uploads.wait_ready("7", ids, 5) == []
        assert uploads.status_of("7", "DOC-3")["status"] == "failed" and "readable" in uploads.status_of("7", "DOC-3")["error"]
        assert all(uploads.status_of("7", d)["status"] == "ready" for d in ids if d != "DOC-3")

    asyncio.run(run())
    assert peak <= uploads.OCR_CONCURRENCY


def test_legacy_document_without_status_is_ready(db):
    uploads.save("7", "DOC-9", "old.pdf", "some text")
    assert uploads.status_of("7", "DOC-9")["status"] == "ready"


@pytest.mark.parametrize("lang", ["en", "de", "it", "fr"])
def test_qr_answer_without_ocr_text(lang):
    """No printed text yet: answered from the QR code, due date from the S1 billing info, no mismatch check."""
    qr = Q.parse(payload().replace("//S1/10/10201409/11/200701", "//S1/10/10201409/11/261101/40/0:30"))
    reply, blocks, rule = ask.qr_answer(qr, {"filename": "bill.png", "text": ""}, LED, lang, MONEY)
    assert rule == "payment:qr-bill-proposal" and blocks and blocks[0]["spec"]["executed"] is False
    assert "1'949.75" in reply and "CH44 3199 9123 0008 8901 2" in reply
    assert blocks[0]["spec"]["due"] == "01.12.2026" and "01.12.2026" in reply and "QR" in reply


def test_qr_followup_with_text_checks_mismatch():
    """Once the text is read, a follow-up uses it: a different printed IBAN is reported as tampered."""
    text = "Robert Schneider AG\nCH93 0076 2011 6238 5295 7\nTotal CHF 1949.75\n" + "Text " * 100
    reply, blocks, rule = ask.qr_answer(Q.parse(payload()), {"filename": "bill.png", "text": text}, LED, "en", MONEY)
    assert rule == "payment:qr-tampered" and not blocks
