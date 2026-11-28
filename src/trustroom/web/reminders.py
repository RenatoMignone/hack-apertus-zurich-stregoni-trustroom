"""The authenticated in-bank reminder inbox and unread notifications."""

from __future__ import annotations

import asyncio
import re
import sqlite3
from datetime import date
from typing import Literal

import httpx
from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, Field

from trustroom.assistant.reminders import prioritize
from trustroom.banking.ledger import BANKING_API_URL, bank_today
from trustroom.banking.reminders import Candidate, PAYMENT_NOTICE_ID, candidates_for, payment_notice_exists, payment_notices_for
from trustroom.persistence import store

from .sessions import authenticated_customer


router = APIRouter(prefix="/api/reminders")


class ReminderRequest(BaseModel):
    title: str = Field(min_length=1, max_length=140)
    due_date: date


class InboxAction(BaseModel):
    action: Literal["read", "dismiss"]


async def _session(authorization: str) -> tuple[str, str]:
    scheme, _, token = authorization.partition(" ")
    token = token.strip() if scheme.lower() == "bearer" else ""
    customer = await authenticated_customer(token)
    return token, str(customer["customer_id"])


async def _today() -> date:
    try:
        return date.fromisoformat(await bank_today())
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise HTTPException(502, "Banking date unavailable.") from exc


def _suggestion(candidate: Candidate, read: bool) -> dict:
    counterparty = candidate.counterparty
    frequency = {1: "monthly", 3: "quarterly", 12: "yearly"}[candidate.cadence]
    if candidate.kind == "external_debit":
        title = f"Check a possible debit from {counterparty}"
        text = f"Past {frequency} debits suggest one around {candidate.expected_by:%d %b}. This is a historical pattern."
    elif candidate.kind == "missing_transfer":
        title = f"Check your usual payment to {counterparty}"
        text = f"We found no matching booking after the usual {frequency} payment window."
    else:
        label = "salary" if candidate.kind == "missing_salary" else "regular payment"
        title = f"Check your {label} from {counterparty}"
        text = f"We found no matching credit after the usual {frequency} payment window."
    return {"id": f"suggested-{candidate.id}", "source": "suggested", "title": title,
            "text": f"{text} Last matching booking: {candidate.last_booked:%d %b %Y}.",
            "booking_ids": candidate.booking_ids, "read": read, "due": True}


# ------------------------------------------------------------------------------------------- generated documents
# Files TrustRoom generated in a conversation (tax dossier, E-Steuerauszug) live in the customer's e-banking documents
# (bank API /documents, scoped to the session). The store keeps only the bank's document ID and the metadata.
DOCUMENT_ID = re.compile(r"document-([1-9][0-9]{0,17})")
READY = {"tax_dossier": "Your tax dossier {year} is ready",
         "ech0196_pdf": "Your e-tax statement {year} (preview) is ready",
         "ech0196_xml": "Your e-tax statement {year} (XML, preview) is ready",
         "table_export": "Your table export is ready",
         "letter_draft": "Your letter draft is ready"}


def _document(row: dict, states: dict[str, bool]) -> dict:
    meta = row.get("meta") or {}
    key = f"document-{row['id']}"
    uploaded = row["kind"] == store.UPLOADED_KIND
    kind = None
    if uploaded:
        from trustroom.documents import uploads
        kind = uploads.LABEL.get(meta.get("doc_type") or "other", "Document")
        if _has_qr(row["customer_id"], row["ref"]) and "QR" not in kind:
            kind = f"{kind} · QR bill"
    return {"id": key, "origin": "uploaded" if uploaded else "generated", "document_id": row["ref"],
            "title": row["title"], "type": meta.get("type") or meta.get("doc_type"), "recognised_as": kind,
            "year": meta.get("year"), "filename": meta.get("filename") or (row["title"] if uploaded else None),
            "size_bytes": meta.get("size_bytes"), "content_type": meta.get("content_type"), "created_at": row["created_at"],
            "conversation_id": row["conversation_id"], "conversation_title": meta.get("conversation_title"),
            "question": meta.get("question"), "read": uploaded or key in states, "dismissed": bool(states.get(key))}


def _has_qr(cid: str, doc_id: str) -> bool:
    """A Swiss QR bill was read from this upload (documents/uploads.py; the table exists once a document was read)."""
    try:
        return bool(store._q("SELECT 1 FROM document_qr WHERE customer_id=? AND doc_id=?", (cid, doc_id)))
    except sqlite3.OperationalError:
        return False


def _document_notice(doc: dict) -> dict:
    title = READY.get(doc["type"] or "", "Your document from TrustRoom is ready").format(year=doc["year"] or "")
    text = f"{doc['filename'] or doc['title']} · saved in your e-banking documents."
    return {"id": doc["id"], "source": "document", "title": title, "text": text, "document_id": doc["document_id"],
            "created_at": doc["created_at"], "due": True, "read": doc["read"]}


async def _bank_meta(token: str, ids: list[str]) -> dict[str, dict | None]:
    """The bank's metadata of these documents for this session (None = deleted in the e-banking or not this customer's)."""
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=5) as client:
        async def one(document_id: str) -> dict | None:
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", document_id or ""):
                return None
            r = await client.get(f"/documents/{document_id}")
            if r.status_code in (403, 404):
                return None
            r.raise_for_status()
            return r.json()
        found = await asyncio.gather(*(one(i) for i in ids))
    return dict(zip(ids, found))


def _stale(item: dict, meta: dict) -> bool:
    """True when the bank's file under this ID is not the one recorded (the demo bank restarts with empty documents and
    numbers new files from DOC-0001 again)."""
    recorded, current = item.get("filename"), meta.get("filename")
    return bool(recorded and current and recorded != current)


@router.get("/documents")
async def documents(response: Response, authorization: str = Header(default="")) -> dict:
    """Messages → archive: every file TrustRoom generated for this customer and every file the customer uploaded in a
    TrustRoom chat, newest first. The files live in the bank's /documents (scoped to the session); no copy here."""
    token, customer_id = await _session(authorization)
    response.headers["Cache-Control"] = "no-store"
    states = store.reminder_suggestion_states(customer_id)
    items = [_document(row, states) for row in store.archive_documents(customer_id)]
    try:
        live = await _bank_meta(token, list(dict.fromkeys(i["document_id"] for i in items)))
        checked = True
    except httpx.HTTPError:
        live, checked = {}, False
    out, seen = [], set()
    for item in items:
        meta = live.get(item["document_id"]) if checked else None
        if checked and meta is None:
            continue   # deleted in the e-banking (or a temporary copy): not listed
        if meta and _stale(item, meta):
            continue   # the bank was reset and reused this document ID for another file: the entry is outdated
        if meta and item["origin"] == "uploaded" and meta.get("sha256"):
            if meta["sha256"] in seen:
                continue   # the same file uploaded again: listed once (the newest upload)
            seen.add(meta["sha256"])
        if meta:
            item.update(filename=meta.get("filename") or item["filename"], size_bytes=meta.get("size_bytes") or item["size_bytes"],
                        content_type=meta.get("content_type") or item["content_type"])
        item["available"] = True if checked else None
        out.append(item)
    return {"items": out, "unread": sum(not i["read"] for i in out), "bank_checked": checked}


@router.get("/documents/{item_id}/content")
async def document_content(item_id: str, authorization: str = Header(default="")):
    """The file, streamed from the bank with the customer's own token; marks the archive entry as read."""
    token, customer_id = await _session(authorization)
    match = DOCUMENT_ID.fullmatch(item_id)
    row = store.archive_document(customer_id, int(match.group(1))) if match else None
    if not row:
        raise HTTPException(404, "Document unavailable.")
    try:
        live = (await _bank_meta(token, [row["ref"]])).get(row["ref"])
    except httpx.HTTPError:
        live = None
    if live and _stale(_document(row, {}), live):
        raise HTTPException(404, "Document unavailable.")
    from trustroom.tax import export
    resp = await export._stream(row["ref"], token)
    if row["kind"] == store.GENERATED_KIND:
        store.mark_reminder_suggestion(customer_id, item_id, dismiss=False)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("")
async def inbox(response: Response, authorization: str = Header(default="")) -> dict:
    token, customer_id = await _session(authorization)
    today = await _today()
    response.headers["Cache-Control"] = "no-store"
    states = store.reminder_suggestion_states(customer_id)

    async def suggestions() -> tuple[list[Candidate], bool]:
        try:
            candidates = await candidates_for(token, today)
        except httpx.HTTPError:
            return [], False
        return await prioritize([candidate for candidate in candidates if not states.get(candidate.id)], today), True

    async def payments() -> list[dict] | None:
        try:
            return await payment_notices_for(token)
        except httpx.HTTPError:
            return None

    (selected, suggestions_available), notices = await asyncio.gather(suggestions(), payments())
    # Read fresh state in case another tab dismissed an item during the upstream calls.
    states = store.reminder_suggestion_states(customer_id)
    manual = [{"id": f"manual-{row['id']}", "source": "manual", "title": row["title"],
               "due_date": row["due_date"], "due": row["due_date"] <= today.isoformat(), "read": row["read_at"] is not None}
              for row in store.list_reminders(customer_id)]
    items = [{**notice, "read": notice["id"] in states} for notice in notices or [] if not states.get(notice["id"])]
    docs = [_document(row, states) for row in store.generated_documents(customer_id, limit=10)]   # uploads: no notice
    docs = [doc for doc in docs if not doc["dismissed"]]
    try:   # a file no longer in the bank (deleted, or the demo bank was reset) gets no notice: Download would fail
        live = await _bank_meta(token, list(dict.fromkeys(doc["document_id"] for doc in docs)))
        docs = [doc for doc in docs if live.get(doc["document_id"]) and not _stale(doc, live[doc["document_id"]])]
    except httpx.HTTPError:
        pass
    items = [_document_notice(doc) for doc in docs if not doc["dismissed"]] + items
    items += [_suggestion(c, c.id in states) for c in selected if not states.get(c.id)] + manual
    return {"today": today, "items": items, "unread": sum(item["due"] and not item["read"] for item in items),
            "suggestions_available": suggestions_available, "payment_notices_available": notices is not None}


@router.post("", status_code=201)
async def create_reminder(req: ReminderRequest, authorization: str = Header(default="")) -> dict:
    _, customer_id = await _session(authorization)
    title = req.title.strip()
    if not title:
        raise HTTPException(422, "Enter a reminder title.")
    if req.due_date < await _today():
        raise HTTPException(422, "Choose today or a later date.")
    return {"id": f"manual-{store.add_reminder(customer_id, title, req.due_date.isoformat())}"}


@router.patch("/{item_id}", status_code=204)
async def update_item(item_id: str, req: InboxAction, authorization: str = Header(default="")) -> Response:
    token, customer_id = await _session(authorization)
    if match := re.fullmatch(r"manual-([1-9][0-9]{0,17})", item_id):
        reminder_id = int(match.group(1))
        changed = (store.remove_reminder if req.action == "dismiss" else store.mark_reminder_read)(customer_id, reminder_id)
        if changed:
            return Response(status_code=204)
    if match := DOCUMENT_ID.fullmatch(item_id):
        if store.generated_document(customer_id, int(match.group(1))):
            store.mark_reminder_suggestion(customer_id, item_id, dismiss=req.action == "dismiss")
            return Response(status_code=204)
    elif match := PAYMENT_NOTICE_ID.fullmatch(item_id):
        try:
            if await payment_notice_exists(token, match.group(1), item_id):
                store.mark_reminder_suggestion(customer_id, item_id, dismiss=req.action == "dismiss")
                return Response(status_code=204)
        except httpx.HTTPError as exc:
            raise HTTPException(502, "Banking data unavailable.") from exc
    elif match := re.fullmatch(r"suggested-([0-9a-f]{32})", item_id):
        suggestion_id = match.group(1)
        try:
            available = await candidates_for(token, await _today())
        except httpx.HTTPError as exc:
            raise HTTPException(502, "Banking data unavailable.") from exc
        if any(candidate.id == suggestion_id for candidate in available):
            store.mark_reminder_suggestion(customer_id, suggestion_id, dismiss=req.action == "dismiss")
            return Response(status_code=204)
    raise HTTPException(404, "Reminder unavailable.")
