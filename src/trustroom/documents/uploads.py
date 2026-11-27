"""Documents the customer attaches in the TrustRoom chat.

Flow (everything stays inside the environment):
  1. the page POSTs the file to /api/documents (multipart: file, access_token)
  2. we store the original in the e-banking via the banking API  POST /documents  (customer's own token)
  3. we download it back (GET /documents/{id}/content) and convert it with the ti&m OCR service (OCR_URL, Docling)
  4. the Markdown (cleaned, capped) + document type are kept in our SQLite store, linked to the customer,
     plus an artifact row of kind 'file'. The chat tool `read_document` in analysis.py reads from here.

Never calls an external service: banking API and OCR both run in the Compose network.
"""

from __future__ import annotations

import os
import re

import httpx
from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile

from trustroom.persistence import store
from trustroom.banking.ledger import BANKING_API_URL

OCR_URL = os.getenv("OCR_URL", "http://localhost:8002")
MAX_TEXT = 40_000          # chars of Markdown kept per document (≈ 15 pages); the tool sends ≤ 2'500 to the model
MAX_BYTES = 15 * 1024 * 1024

router = APIRouter(prefix="/api/documents", tags=["documents"])

_SCHEMA = """
CREATE TABLE IF NOT EXISTS document_texts (
    customer_id TEXT NOT NULL, doc_id TEXT NOT NULL, filename TEXT NOT NULL, doc_type TEXT NOT NULL,
    text TEXT NOT NULL, chars_total INTEGER NOT NULL, conversation_id INTEGER, created_at TEXT NOT NULL,
    PRIMARY KEY (customer_id, doc_id));
"""
_ready_path: str | None = None


def _ensure() -> None:
    global _ready_path
    if _ready_path != store.db_path():
        with store._lock:
            store._db().executescript(_SCHEMA)
        _ready_path = store.db_path()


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


def get(cid: str, doc_id: str | None = None, *, exact: bool = False) -> dict | None:
    """Resolve a document within the current customer's uploads."""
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
        return get(cid, matches[0]["doc_id"], exact=True) if len(matches) == 1 else None
    rows = store._q("SELECT * FROM document_texts WHERE customer_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (cid,))
    return rows[0] if rows else None


def list_docs(cid: str, limit: int = 10) -> list[dict]:
    _ensure()
    return store._q("SELECT doc_id, filename, doc_type, chars_total, created_at FROM document_texts WHERE customer_id=? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ?", (cid, int(limit)))


# ------------------------------------------------------------------------------------------- OCR
async def ocr(filename: str, content: bytes, content_type: str | None = None) -> str:
    async with httpx.AsyncClient(timeout=300) as http:
        r = await http.post(f"{OCR_URL}/convert", files={"file": (filename, content, content_type or "application/octet-stream")})
    if r.status_code == 422:
        raise HTTPException(422, f"OCR could not read this file: {r.text[:200]}")
    r.raise_for_status()
    return r.json().get("markdown", "")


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
    content = await file.read()
    if not content:
        raise HTTPException(400, "empty file")
    if len(content) > MAX_BYTES:
        raise HTTPException(413, "file too large (max 15 MB)")
    filename = os.path.basename(file.filename or "document.pdf")
    if "." not in filename:  # the OCR service picks the reader from the extension
        filename += ".pdf" if content[:4] == b"%PDF" else ".png"
    headers = {"Authorization": f"Bearer {tok}"}
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers=headers, timeout=60) as http:
        cust = await http.get("/customer")
        if cust.status_code == 401:
            raise HTTPException(401, "invalid token")
        cust.raise_for_status()
        cid = str(cust.json().get("customer_id") or "")
        up = await http.post("/documents", files={"file": (filename, content, file.content_type or "application/octet-stream")},
                             data={"description": description or f"TrustRoom chat upload: {filename}"})
        if up.status_code == 413:
            raise HTTPException(413, "file too large for the e-banking")
        up.raise_for_status()
        doc = up.json()
        # read the stored original back from the e-banking (the bank is the system of record)
        dl = await http.get(f"/documents/{doc['id']}/content")
        body = dl.content if dl.status_code == 200 and dl.content else content
    try:
        md = await ocr(filename, body, file.content_type)
    except HTTPException:
        raise
    except httpx.HTTPError as e:
        raise HTTPException(503, f"OCR service not reachable ({OCR_URL}): {e}") from e
    info = save(cid, doc["id"], filename, md, conversation_id)
    return {**info, "uploaded_at": doc.get("uploaded_at"), "size_bytes": doc.get("size_bytes")}


@router.get("")
async def list_documents(access_token: str | None = None, authorization: str | None = Header(None)) -> dict:
    tok = _token(access_token, authorization)
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {tok}"}, timeout=20) as http:
        r = await http.get("/customer")
        r.raise_for_status()
    return {"items": list_docs(str(r.json().get("customer_id") or ""), 50)}

