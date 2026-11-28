"""Documents the customer attaches in the TrustRoom chat.

Verify the bank session, extract readable text with ti&m OCR, and store the
original in e-banking. Cache the Markdown under the authenticated customer's
document ID for the chat tool in analysis.py.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import zipfile
from contextvars import ContextVar
from io import BytesIO
from pathlib import PurePosixPath

import httpx
from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile

from trustroom.banking.ledger import BANKING_API_URL
from trustroom.documents import qrbill
from trustroom.persistence import store
from trustroom.web.sessions import authenticated_customer

OCR_URL = os.getenv("OCR_URL", "http://localhost:8002")
MAX_TEXT = 40_000          # characters of Markdown kept per document
MAX_BYTES = 15 * 1024 * 1024
MAX_ATTACHMENTS = 10

router = APIRouter(prefix="/api/documents", tags=["documents"])

_SCHEMA = """
CREATE TABLE IF NOT EXISTS document_texts (
    customer_id TEXT NOT NULL, doc_id TEXT NOT NULL, filename TEXT NOT NULL, doc_type TEXT NOT NULL,
    text TEXT NOT NULL, chars_total INTEGER NOT NULL, conversation_id INTEGER, created_at TEXT NOT NULL,
    PRIMARY KEY (customer_id, doc_id));
CREATE TABLE IF NOT EXISTS document_status (
    customer_id TEXT NOT NULL, doc_id TEXT NOT NULL, status TEXT NOT NULL, error TEXT, PRIMARY KEY (customer_id, doc_id));
CREATE TABLE IF NOT EXISTS document_qr (
    customer_id TEXT NOT NULL, doc_id TEXT NOT NULL, payload_json TEXT NOT NULL, PRIMARY KEY (customer_id, doc_id));
"""


def _ensure() -> None:
    with store._lock:
        store._db().executescript(_SCHEMA)


# ------------------------------------------------------------------------------------------- type
TYPES = [  # (type, label, patterns on filename + first part of the text)
    ("payslip", "Payslip", r"lohnabrechnung|payslip|gehaltsabrechnung|fiche de (paie|salaire)"),
    ("reminder", "Payment reminder", r"\bmahnung|zahlungserinnerung|rappel|sollecito"),
    ("instalment_contract", "Instalment / consumer credit contract", r"konsumkredit|teilzahlung|ratenvertrag|leasingvertrag"),
    ("renewal_offer", "Mortgage renewal offer", r"verl(ä|ae)ngerungsofferte|anschlussfinanzierung"),
    ("interest_statement", "Mortgage interest statement", r"zinsausweis|zins- und saldobest|saldobest(ä|ae)tigung"),
    ("mortgage_contract", "Mortgage agreement", r"hypothekar-?rahmenvertrag|hypothekarvertrag"),
    ("rental_contract", "Rental contract", r"mietvertrag|bail à loyer"),
    ("pension_certificate", "Pension fund certificate", r"vorsorgeausweis|pensionskassenausweis"),
    ("insurance_policy", "Insurance policy", r"versicherungspolice|police\b"),
    ("travel_offer", "Travel offer", r"reiseofferte|reiseverlauf|reisebüro|reisen ag"),
    ("offer", "Offer", r"offerte|angebot"),
]
LABEL = {t: l for t, l, _ in TYPES} | {"other": "Document"}


def detect_type(filename: str, text: str) -> str:
    head = (filename + "\n" + text[:1500]).lower()
    for t, _, pat in TYPES:
        if re.search(pat, head):
            return t
    return "other"


def clean(md: str) -> str:
    md = md.replace("<!-- image -->", "").replace(" ", " ").replace(" ", " ")
    md = re.sub(r"[–—]", "-", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


# ------------------------------------------------------------------------------------------- store
def save(cid: str, doc_id: str, filename: str, text: str, conversation_id: int | None = None) -> dict:
    _ensure()
    full = clean(text)
    dtype = detect_type(filename, full)
    store._x("INSERT OR REPLACE INTO document_texts VALUES (?,?,?,?,?,?,?,?)",
             (cid, doc_id, filename, dtype, full[:MAX_TEXT], len(full), conversation_id, store._now()))
    try:
        store.add_artifact(cid, "file", filename, doc_id, conversation_id=conversation_id,
                           meta={"doc_type": dtype, "chars": len(full)})
    except Exception:  # artifact list is a convenience; never fail the upload for it
        pass
    return {"doc_id": doc_id, "filename": filename, "doc_type": dtype, "label": LABEL[dtype], "chars": len(full),
            "truncated": len(full) > MAX_TEXT}


# ------------------------------------------------------------------------------------------- background OCR
# The upload returns once the file is in the bank and its QR code (if any) is decoded; the text is read afterwards.
# status: «reading» → «ready» / «failed». A document without a status row (uploaded before this) is «ready».
OCR_CONCURRENCY = 2
_ocr_sem: asyncio.Semaphore | None = None
_tasks: set = set()
_done: dict[tuple[str, str], asyncio.Event] = {}


def set_status(cid: str, doc_id: str, status: str, error: str | None = None) -> None:
    _ensure()
    store._x("INSERT OR REPLACE INTO document_status VALUES (?,?,?,?)", (cid, doc_id, status, error))


def status_of(cid: str, doc_id: str) -> dict | None:
    """{doc_id, filename, status, error} of a document of this customer, or None if it is not theirs."""
    _ensure()
    rows = store._q("SELECT filename FROM document_texts WHERE customer_id=? AND doc_id=?", (cid, doc_id))
    if not rows:
        return None
    st = store._q("SELECT status, error FROM document_status WHERE customer_id=? AND doc_id=?", (cid, doc_id))
    return {"doc_id": doc_id, "filename": rows[0]["filename"], "status": st[0]["status"] if st else "ready",
            "error": st[0]["error"] if st else None}


def store_text(cid: str, doc_id: str, filename: str, text: str) -> None:
    """The OCR text of an already stored document (keeps its upload time and conversation)."""
    full = clean(text)
    dtype = detect_type(filename, full)
    store._x("UPDATE document_texts SET text=?, chars_total=?, doc_type=? WHERE customer_id=? AND doc_id=?",
             (full[:MAX_TEXT], len(full), dtype, cid, doc_id))


async def _read_later(cid: str, doc_id: str, filename: str, content: bytes, content_type: str) -> None:
    global _ocr_sem
    if _ocr_sem is None:
        _ocr_sem = asyncio.Semaphore(OCR_CONCURRENCY)
    ev = _done.setdefault((cid, doc_id), asyncio.Event())
    try:
        async with _ocr_sem:
            md = await ocr(filename, content, content_type)
        store_text(cid, doc_id, filename, md)
        set_status(cid, doc_id, "ready")
    except HTTPException as exc:
        set_status(cid, doc_id, "failed", str(exc.detail))
    except Exception as exc:
        print(f"background ocr error {doc_id}: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        set_status(cid, doc_id, "failed", "Document reading is temporarily unavailable. Please try again.")
    finally:
        ev.set()
        _done.pop((cid, doc_id), None)


def start_reading(cid: str, doc_id: str, filename: str, content: bytes, content_type: str) -> None:
    set_status(cid, doc_id, "reading")
    _done[(cid, doc_id)] = asyncio.Event()
    t = asyncio.create_task(_read_later(cid, doc_id, filename, content, content_type))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def wait_ready(cid: str, doc_ids: list[str], timeout: float) -> list[str]:
    """Wait up to timeout seconds for the OCR of these documents; return those still «reading»."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        pending = [d for d in doc_ids if (status_of(cid, d) or {}).get("status") == "reading"]
        left = end - loop.time()
        if not pending or left <= 0:
            return pending
        ev = _done.get((cid, pending[0]))
        try:
            if ev:
                await asyncio.wait_for(ev.wait(), min(left, 1.0))
            else:
                await asyncio.sleep(min(left, 0.25))
        except asyncio.TimeoutError:
            pass


def cached_text(content: bytes) -> str | None:
    try:
        with open(_cache_path(content), encoding="utf-8") as f:
            t = f.read()
        return t if t.strip() else None
    except OSError:
        return None


# Documents a chat turn may use: attached in THIS request, uploaded in this conversation or explicitly referenced
# in it (set by assistant/chat.py per request). None = no restriction (engine evaluation, widget refresh).
SCOPE: ContextVar[frozenset | None] = ContextVar("document_scope", default=None)


def in_scope(doc_id: str | None) -> bool:
    allowed = SCOPE.get()
    return allowed is None or doc_id in allowed


def conversation_scope(cid: str, conv: int | None, attachments: list, texts: list[str]) -> frozenset:
    """Doc IDs attached now, uploaded in this conversation, or named (ID or file name) in its messages."""
    _ensure()
    rows = store._q("SELECT doc_id, filename, conversation_id FROM document_texts WHERE customer_id=?", (cid,))
    blob = " ".join(t for t in texts if isinstance(t, str)).lower()
    ok = {a for a in attachments if isinstance(a, str)}
    for r in rows:
        stem = r["filename"].rsplit(".", 1)[0].lower()
        if (conv is not None and r["conversation_id"] == conv) or r["doc_id"].lower() in blob \
                or r["filename"].lower() in blob or (len(stem) >= 6 and stem in blob):
            ok.add(r["doc_id"])
    return frozenset(ok)


def get(cid: str, doc_id: str | None = None, *, exact: bool = False) -> dict | None:
    """Resolve a document within the current customer's uploads (and the current chat's document scope)."""
    d = _get(cid, doc_id, exact=exact)
    if d and not in_scope(d["doc_id"]):
        allowed = SCOPE.get() or frozenset()
        if exact or doc_id and doc_id.lower() not in ("latest", "last", "current"):
            return None
        rows = [r for r in store._q("SELECT * FROM document_texts WHERE customer_id=? ORDER BY created_at DESC, rowid DESC", (cid,))
                if r["doc_id"] in allowed]
        return rows[0] if rows else None
    return d


def _get(cid: str, doc_id: str | None = None, *, exact: bool = False) -> dict | None:
    _ensure()
    if exact or (doc_id and doc_id.lower() not in ("latest", "last", "current")):
        rows = store._q("SELECT * FROM document_texts WHERE customer_id=? AND doc_id=?", (cid, doc_id))
        if rows or exact:
            return rows[0] if rows else None
        # the model sometimes shortens ids (DOC-12 for DOC-0012) or passes a filename / type
        key = doc_id.lower().replace("doc-", "").lstrip("0")
        matches = [r for r in list_docs(cid, 50)
                   if (key and r["doc_id"].lower().replace("doc-", "").lstrip("0") == key)
                   or doc_id.lower() in r["filename"].lower() or doc_id.lower() == r["doc_type"]]
        return _get(cid, matches[0]["doc_id"], exact=True) if len(matches) == 1 else None
    rows = store._q("SELECT * FROM document_texts WHERE customer_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (cid,))
    return rows[0] if rows else None


def save_qr(cid: str, doc_id: str, qr: dict | None) -> None:
    """The parsed Swiss QR bill of a document (documents/qrbill.py), kept apart from the OCR text: untrusted data that
    only prefills a payment proposal, and is compared with the printed text to spot a tampered invoice."""
    _ensure()
    if qr:
        store._x("INSERT OR REPLACE INTO document_qr VALUES (?,?,?)", (cid, doc_id, json.dumps(qr, ensure_ascii=False)))


def qr_of(cid: str, doc_id: str) -> dict | None:
    _ensure()
    rows = store._q("SELECT payload_json FROM document_qr WHERE customer_id=? AND doc_id=?", (cid, doc_id))
    try:
        return json.loads(rows[0]["payload_json"]) if rows else None
    except (ValueError, TypeError):
        return None


def list_docs(cid: str, limit: int = 10) -> list[dict]:
    _ensure()
    return store._q("SELECT doc_id, filename, doc_type, chars_total, created_at, conversation_id FROM document_texts WHERE customer_id=? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ?", (cid, int(limit)))


# ------------------------------------------------------------------------------------------- OCR
def file_type(filename: str, content: bytes) -> str:
    """Use the filename to select the OCR reader and check the matching file signature."""
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix == ".pdf" and content.startswith(b"%PDF-"):
        return "application/pdf"
    if suffix == ".png" and content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if suffix in (".jpg", ".jpeg") and content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if suffix in (".tif", ".tiff") and content.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if suffix == ".webp" and content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    if suffix == ".bmp" and content.startswith(b"BM"):
        return "image/bmp"
    if suffix == ".docx" and content.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(BytesIO(content)) as archive:
                if {"[Content_Types].xml", "word/document.xml"}.issubset(archive.namelist()):
                    return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        except zipfile.BadZipFile:
            pass
    raise HTTPException(415, "Choose a valid PDF, PNG, JPEG, TIFF, WebP, BMP or Word document.")


OCR_CACHE_DIR = os.getenv("OCR_CACHE_DIR", "/data/ocr-cache")


def _cache_path(content: bytes) -> str:
    return os.path.join(OCR_CACHE_DIR, hashlib.sha256(content).hexdigest() + ".md")


async def ocr(filename: str, content: bytes, content_type: str) -> str:
    """Text of a document. The same file (same bytes) is read only once: the OCR result is kept by its SHA-256,
    so a re-upload or an eval run does not queue the CPU-heavy OCR again. The cache holds only the extracted text."""
    path = _cache_path(content)
    try:
        with open(path, encoding="utf-8") as f:
            cached = f.read()
        if cached.strip():
            return cached
    except OSError:
        pass
    text = await _ocr_uncached(filename, content, content_type)
    try:
        os.makedirs(OCR_CACHE_DIR, exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(path + ".tmp", path)
    except OSError:
        pass
    return text


async def _ocr_uncached(filename: str, content: bytes, content_type: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=300) as http:
            response = await http.post(f"{OCR_URL}/convert", files={"file": (filename, content, content_type)})
        if response.status_code in (400, 415, 422):
            raise HTTPException(422, "The document could not be read. Try a clear image or an unlocked PDF.")
        response.raise_for_status()
        markdown = response.json()["markdown"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(503, "Document reading is temporarily unavailable. Please try again.") from exc
    text = clean(markdown) if isinstance(markdown, str) else ""
    if not any(char.isalnum() for char in text):
        raise HTTPException(422, "No readable text was found. Try a sharper image or a text-based PDF.")
    return text


def _token(access_token: str | None, authorization: str | None) -> str:
    tok = access_token or (authorization or "").removeprefix("Bearer ").strip()
    if not tok:
        raise HTTPException(401, "no access_token")
    return tok


# ------------------------------------------------------------------------------------------- routes
@router.post("")
async def upload(file: UploadFile = File(...), access_token: str | None = Form(None), description: str | None = Form(None),
                 conversation_id: int | None = Form(None), authorization: str | None = Header(None)) -> dict:
    tok = _token(access_token, authorization)
    customer = await authenticated_customer(tok)
    cid = str(customer["customer_id"])
    if conversation_id is not None and not store._owns(cid, conversation_id):
        raise HTTPException(404, "This conversation is unavailable.")
    content = await file.read(MAX_BYTES + 1)
    if not content:
        raise HTTPException(400, "empty file")
    if len(content) > MAX_BYTES:
        raise HTTPException(413, "file too large (max 15 MB)")
    filename = PurePosixPath((file.filename or "").replace("\\", "/")).name
    content_type = file_type(filename, content)
    md = cached_text(content)   # a file read before: its text at once; otherwise OCR runs after the upload returns
    try:   # Swiss QR bill: decode the QR code of the payment part (PDF pages or photo); never fails the upload
        qr = await asyncio.to_thread(qrbill.read, content, content_type) if "wordprocessing" not in content_type else None
    except Exception as exc:
        print(f"qrbill error: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        qr = None
    try:
        async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {tok}"}, timeout=60) as http:
            up = await http.post("/documents", files={"file": (filename, content, content_type)},
                                 data={"description": description or f"TrustRoom chat upload: {filename}"})
        if up.status_code in (401, 403):
            raise HTTPException(401, "Bank session expired. Sign in again.")
        if up.status_code == 413:
            raise HTTPException(413, "The file is too large for e-banking.")
        up.raise_for_status()
        doc = up.json()
        doc_id = doc["id"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, "E-banking could not save the document. Please try again.") from exc
    info = save(cid, doc_id, filename, md or "", conversation_id)
    save_qr(cid, doc_id, qr)
    if md is None:
        start_reading(cid, doc_id, filename, content, content_type)
        info["status"] = "reading"
    else:
        set_status(cid, doc_id, "ready")
        info["status"] = "ready"
    if qr:
        info["qr_bill"] = {"valid": qr["valid"], "amount": qr["amount"], "currency": qr["currency"]}
    return {**info, "uploaded_at": doc.get("uploaded_at"), "size_bytes": doc.get("size_bytes")}


@router.get("/{doc_id}/status")
async def document_status(doc_id: str, access_token: str | None = None, authorization: str | None = Header(None)) -> dict:
    tok = _token(access_token, authorization)
    customer = await authenticated_customer(tok)
    st = status_of(str(customer["customer_id"]), doc_id)
    if not st:
        raise HTTPException(404, "document not found")
    return st


@router.get("")
async def list_documents(access_token: str | None = None, authorization: str | None = Header(None)) -> dict:
    tok = _token(access_token, authorization)
    customer = await authenticated_customer(tok)
    return {"items": list_docs(str(customer["customer_id"]), 50)}

