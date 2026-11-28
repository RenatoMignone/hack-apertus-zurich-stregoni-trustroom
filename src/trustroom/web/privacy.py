"""«Your data»: what the TrustRoom stores about the logged-in customer, and «Forget my data».

GET  /api/privacy          counts and dates per category, strictly for the authenticated customer
POST /api/privacy/forget   deletes everything of THIS customer in the TrustRoom store (SQLite tables, the customer's
                           lines in the feedback / answer logs, the OCR text cache of the customer's documents and the
                           short-lived in-memory caches). With `remove_widgets` it also deletes, through the bank's API,
                           the dashboard widgets the TrustRoom created (custom.created_by == «TrustRoom (Apertus)»).

The customer is always taken from the access token (Authorization: Bearer or context.access_token), never from the
request body. The deletion is written to privacy_audit.jsonl next to the database without personal content: a salted
hash of the customer ID and the numbers of deleted items.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sqlite3
import threading
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from trustroom.banking.ledger import BANKING_API_URL
from trustroom.persistence import store

from . import feedback
from .sessions import authenticated_customer

router = APIRouter()
CREATED_BY = "TrustRoom (Apertus)"   # = web/widgets.CREATED_BY: the marker on every widget this app creates
CONFIRM_WORD = "FORGET"
_file_lock = threading.Lock()


def _token(request: Request, context: dict | None) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        return auth.removeprefix("Bearer ").strip()
    return (context or {}).get("access_token")


def _rows(sql: str, args: tuple) -> list[dict]:
    try:
        return store._q(sql, args)
    except sqlite3.OperationalError:   # table not created yet in this store (feature never used): nothing stored
        return []


def _count(sql: str, args: tuple) -> int:
    r = _rows(sql, args)
    return int(r[0]["n"] or 0) if r else 0


def _span(sql: str, args: tuple) -> dict:
    r = _rows(sql, args)
    return {"first": r[0]["a"], "last": r[0]["b"]} if r and r[0]["a"] else {"first": None, "last": None}


# ------------------------------------------------------------------------------------------- log files
def _log_lines(name: str, cid: str) -> list[dict]:
    """The customer's records in one of the JSON-lines logs (feedback.jsonl, answers.jsonl)."""
    return feedback._read(name, cid)


def _drop_log_lines(name: str, cid: str) -> int:
    """Rewrite a JSON-lines log without this customer's records (atomic replace). Returns lines removed."""
    path = feedback.data_dir() / name
    removed = 0
    with _file_lock, feedback._lock:
        try:
            lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        except OSError:
            return 0
        keep = []
        for line in lines:
            try:
                mine = str(json.loads(line).get("customer_id")) == cid
            except (ValueError, AttributeError):
                mine = False
            if mine:
                removed += 1
            else:
                keep.append(line)
        if removed:
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text("".join(keep), encoding="utf-8")
            os.replace(tmp, path)
    return removed


# ------------------------------------------------------------------------------------------- OCR cache
def _ocr_files_of(cid: str) -> list[Path]:
    """OCR cache files (keyed by the SHA-256 of the file bytes, which are not kept) whose text is one of this
    customer's documents. A file whose text also belongs to another customer's document is left alone."""
    from trustroom.documents import uploads
    mine = {r["text"] for r in _rows("SELECT text FROM document_texts WHERE customer_id=?", (cid,))}
    if not mine:
        return []
    others = {r["text"] for r in _rows("SELECT text FROM document_texts WHERE customer_id<>?", (cid,))}
    out = []
    try:
        names = sorted(os.listdir(uploads.OCR_CACHE_DIR))
    except OSError:
        return []
    for name in names:
        if not name.endswith(".md"):
            continue
        p = Path(uploads.OCR_CACHE_DIR) / name
        try:
            t = uploads.clean(p.read_text(encoding="utf-8"))[:uploads.MAX_TEXT]
        except OSError:
            continue
        if t in mine and t not in others:
            out.append(p)
    return out


# ------------------------------------------------------------------------------------------- memory caches
def _drop_memory(cid: str, token: str | None) -> int:
    """Short-lived in-process caches (≤ 60 s for bank data): the loaded Ledger, raw bookings, payee resolutions."""
    from trustroom.assistant import resolver
    from trustroom.banking import ledger as L
    from trustroom.tools import daily_balance
    n = 0
    toks = {t for t, (_, led) in list(L._cache.items()) if str((led.customer or {}).get("customer_id")) == cid}
    if token:
        toks.add(token)
    for t in toks:
        n += L._cache.pop(t, None) is not None
        for k in [k for k in list(daily_balance._raw_cache) if k.startswith(t + "|")]:
            n += daily_balance._raw_cache.pop(k, None) is not None
    for k in [k for k in list(resolver._CACHE) if k[0] == cid]:
        n += resolver._CACHE.pop(k, None) is not None
    return n


# ------------------------------------------------------------------------------------------- bank widgets
async def _our_widgets(token: str) -> list[dict]:
    """Widgets on the customer's dashboards that the TrustRoom created (custom.created_by marker). Read live."""
    out = []
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=20) as http:
        r = await http.get("/dashboards")
        r.raise_for_status()
        for d in r.json().get("items", []):
            w = await http.get(f"/dashboards/{quote(d['id'], safe='')}/widgets")
            if w.is_error:
                continue
            for it in w.json().get("items", []):
                if it.get("type") == "custom" and (it.get("custom") or {}).get("created_by") == CREATED_BY:
                    out.append({"id": it["id"], "dashboard_id": d["id"], "title": it.get("title") or "",
                                "permanent": "permanent widget" in str((it.get("custom") or {}).get("prompt") or "")})
    return out


async def _delete_widgets(token: str) -> dict:
    deleted, failed = [], 0
    items = await _our_widgets(token)
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=20) as http:
        for w in items:
            r = await http.delete(f"/dashboards/{quote(w['dashboard_id'], safe='')}/widgets/{quote(w['id'], safe='')}")
            if r.is_success:
                deleted.append(w["title"])
            else:
                failed += 1
    return {"deleted": deleted, "failed": failed}


# ------------------------------------------------------------------------------------------- summary
def summary(cid: str) -> dict:
    """Everything the TrustRoom store holds for this customer, as counts and dates (no content)."""
    conv = "SELECT id FROM conversations WHERE customer_id=?"
    docs = _rows("SELECT filename, doc_type, created_at FROM document_texts WHERE customer_id=? ORDER BY created_at DESC", (cid,))
    goals = _rows("SELECT name, created_at FROM goals WHERE customer_id=? ORDER BY created_at", (cid,))
    langs = _count("SELECT COUNT(*) n FROM conversations WHERE customer_id=? AND lang_pref IS NOT NULL AND lang_pref<>''", (cid,))
    fb, ans = _log_lines("feedback.jsonl", cid), _log_lines("answers.jsonl", cid)
    live = _count("SELECT COUNT(*) n FROM tool_calls WHERE customer_id=? AND live_key IS NOT NULL", (cid,))
    gen = _rows("SELECT title, created_at FROM artifacts WHERE customer_id=? AND kind=? ORDER BY id DESC", (cid, store.GENERATED_KIND))
    cats = {
        "conversations": {"count": _count("SELECT COUNT(*) n FROM conversations WHERE customer_id=?", (cid,)),
                          **_span("SELECT MIN(created_at) a, MAX(updated_at) b FROM conversations WHERE customer_id=?", (cid,))},
        "messages": {"count": _count(f"SELECT COUNT(*) n FROM messages WHERE conversation_id IN ({conv})", (cid,)),
                     **_span(f"SELECT MIN(created_at) a, MAX(created_at) b FROM messages WHERE conversation_id IN ({conv})", (cid,))},
        "documents": {"count": len(docs), "files": list(dict.fromkeys(d["filename"] for d in docs))[:50],   # distinct names, newest first
                      "qr_bills": _count("SELECT COUNT(*) n FROM document_qr WHERE customer_id=?", (cid,)),
                      "first": docs[-1]["created_at"] if docs else None, "last": docs[0]["created_at"] if docs else None},
        "goals": {"count": len(goals), "names": [g["name"] for g in goals][:20],
                  "progress_points": _count("SELECT COUNT(*) n FROM goal_progress WHERE goal_id IN (SELECT id FROM goals WHERE customer_id=?)", (cid,))},
        "preferences": {"count": _count("SELECT COUNT(*) n FROM category_overrides WHERE customer_id=?", (cid,))
                        + _count("SELECT COUNT(*) n FROM payee_categories WHERE customer_id=?", (cid,))
                        + _count("SELECT COUNT(*) n FROM tax_checks WHERE customer_id=?", (cid,))
                        + _count("SELECT COUNT(*) n FROM splits WHERE customer_id=?", (cid,))
                        + _count("SELECT COUNT(*) n FROM reminders WHERE customer_id=?", (cid,))
                        + _count("SELECT COUNT(*) n FROM reminder_suggestion_state WHERE customer_id=?", (cid,))
                        + langs,
                        "category_fixes": _count("SELECT COUNT(*) n FROM category_overrides WHERE customer_id=?", (cid,)),
                        "payee_categories": _count("SELECT COUNT(*) n FROM payee_categories WHERE customer_id=?", (cid,)),
                        "tax_checks": _count("SELECT COUNT(*) n FROM tax_checks WHERE customer_id=?", (cid,)),
                        "split_bills": _count("SELECT COUNT(*) n FROM splits WHERE customer_id=?", (cid,)),
                        "reminders": _count("SELECT COUNT(*) n FROM reminders WHERE customer_id=?", (cid,))
                        + _count("SELECT COUNT(*) n FROM reminder_suggestion_state WHERE customer_id=?", (cid,)),
                        "reply_language": langs},
        "feedback": {"count": len(fb), "last": max((r.get("ts") or "" for r in fb), default=None) or None},
        "logs": {"count": len(ans) + _count("SELECT COUNT(*) n FROM tool_calls WHERE customer_id=?", (cid,))
                 + _count("SELECT COUNT(*) n FROM sync_marker WHERE customer_id=?", (cid,)),
                 "answer_log": len(ans),
                 "tool_calls": _count("SELECT COUNT(*) n FROM tool_calls WHERE customer_id=?", (cid,)),
                 "live_widget_keys": live,
                 "sync_marker": _count("SELECT COUNT(*) n FROM sync_marker WHERE customer_id=?", (cid,)),
                 "last": max((r.get("ts") or "" for r in ans), default=None) or None},
        "widget_records": {"count": _count("SELECT COUNT(*) n FROM pinned_widgets WHERE customer_id=?", (cid,))
                           + _count("SELECT COUNT(*) n FROM artifacts WHERE customer_id=? AND kind<>?", (cid, store.GENERATED_KIND))},
        # Messages → «Documents from TrustRoom»: the archive entries (bank document ID + metadata); the files stay in the bank
        "generated_documents": {"count": len(gen), "titles": list(dict.fromkeys(g["title"] for g in gen))[:20],
                                "first": gen[-1]["created_at"] if gen else None, "last": gen[0]["created_at"] if gen else None},
    }
    return {
        "categories": cats,
        "stored_where": "TrustRoom store on the bank's server (SQLite database and log files in the TrustRoom data folder).",
        "not_stored": ("Your bank data stays in the e-banking: TrustRoom reads accounts, bookings and cards live with your "
                       "session. On disk it keeps no copy of your bookings, only what is listed here (your chats and the "
                       "figures quoted in them, booking IDs of your category fixes and tax checks, one booking ID as a sync "
                       "marker). While you use it, the loaded bank data is held in memory for at most 60 seconds."),
        "originals": "The original files you attach are saved in your e-banking documents, not in TrustRoom; delete them there.",
        "guardrail_log": "The safety log records only the rule and language of each decision, nothing about you.",
        "retention": ("Kept until you delete it here (or the bank removes the TrustRoom service). Without a deletion the "
                      "chat history is kept so TrustRoom can recall earlier conversations. Feedback and answer-log records "
                      f"are deleted automatically after {feedback.LOG_RETENTION_DAYS} days."
                      if feedback.LOG_RETENTION_DAYS > 0 else
                      "Kept until you delete it here (or the bank removes the TrustRoom service). Without a deletion the "
                      "chat history is kept so TrustRoom can recall earlier conversations."),
        "training": ("Nothing is used to train or fine-tune any model. Apertus runs on Swiss infrastructure (CSCS), speech "
                     "is transcribed on our own machines: nothing is sent to an AI provider abroad. TrustRoom takes no "
                     "automated decision about you: it explains and proposes, and every payment or change needs your "
                     "confirmation in the e-banking. You can download all your TrustRoom data (machine-readable JSON)."),
        # nFADP notices (Art. 19-21, 28) for API clients; the panel shows the texts above
        "purpose": "Answering your questions about your own finances, and the features you use (goals, reminders, documents).",
        "automated_decisions": ("None (nFADP Art. 21): TrustRoom gives explanations and proposals; it never approves, "
                                "refuses or executes anything on its own. Payments and changes are confirmed by you."),
        "cross_border": "No disclosure abroad (nFADP Art. 16): the language model runs in Switzerland (CSCS), speech recognition on our own machines.",
        "export": "/api/privacy/export",
    }


# ------------------------------------------------------------------------------------------- forget
def forget_all(cid: str, token: str | None = None) -> dict:
    """Delete everything of this customer in the TrustRoom store. Other customers' data is never touched."""
    ocr = _ocr_files_of(cid)   # before the document texts are deleted (they identify the cache files)
    out = store.forget_customer(cid)   # all SQLite tables, incl. documents, QR data and tool calls
    removed = 0
    for p in ocr:
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    out["ocr_cache_files"] = removed
    out["feedback_records"] = _drop_log_lines("feedback.jsonl", cid)
    out["answer_log_records"] = _drop_log_lines("answers.jsonl", cid)
    with feedback._lock:   # timings of recent turns (keyed by message ID, already deleted above)
        feedback._turns.clear()
    out["memory_cache_entries"] = _drop_memory(cid, token)
    return out


def _audit(cid: str, counts: dict, widgets: int | None) -> None:
    salt = os.getenv("PRIVACY_AUDIT_SALT", "trustroom-privacy-audit")
    row = {"ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "event": "forget",
           "customer_hash": hashlib.sha256((salt + "|" + cid).encode()).hexdigest()[:16],
           "deleted": {k: v for k, v in counts.items() if isinstance(v, int)}, "bank_widgets_deleted": widgets}
    try:
        path = feedback.data_dir() / "privacy_audit.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with _file_lock, path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass
    print(f"privacy: forget customer_hash={row['customer_hash']} total={sum(row['deleted'].values())}", flush=True)


# ------------------------------------------------------------------------------------------- routes
@router.get("/api/privacy")
async def privacy(request: Request, access_token: str | None = None) -> dict:
    token = _token(request, {"access_token": access_token})
    cid = str((await authenticated_customer(token))["customer_id"])
    body = summary(cid)
    try:
        body["bank_widgets"] = await _our_widgets(token)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        body["bank_widgets"] = None   # e-banking not reachable: the panel says so
    return body


# ------------------------------------------------------------------------------------------- export (Art. 25/28)
_EXPORT_TABLES = ("conversations", "goals", "category_overrides", "splits", "tax_checks", "pinned_widgets", "sync_marker",
                  "reminders", "reminder_suggestion_state", "artifacts", "payee_categories", "document_texts",
                  "document_status", "document_qr", "tool_calls")
_SECRET_COLUMNS = {"live_token"}   # server-side bank tokens of live widgets: never handed out


def export_all(cid: str) -> dict:
    """Everything the TrustRoom store holds for this customer, with content, as JSON (data portability)."""
    def clean(rows):
        return [{k: v for k, v in r.items() if k not in _SECRET_COLUMNS} for r in rows]
    data = {t: clean(_rows(f"SELECT * FROM {t} WHERE customer_id=?", (cid,))) for t in _EXPORT_TABLES}
    data["messages"] = _rows("SELECT * FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE "
                             "customer_id=?) ORDER BY id", (cid,))
    data["goal_progress"] = _rows("SELECT * FROM goal_progress WHERE goal_id IN (SELECT id FROM goals WHERE customer_id=?)", (cid,))
    data["feedback_log"] = _log_lines("feedback.jsonl", cid)
    data["answer_log"] = _log_lines("answers.jsonl", cid)
    return {"customer_id": cid, "exported_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "format": "TrustRoom data export v1 (JSON, one key per stored category)", "data": data}


@router.get("/api/privacy/export")
async def export(request: Request):
    """nFADP Art. 25 (access) and Art. 28 (portability): the caller's own data as a JSON download.
    Token only in the Authorization: Bearer header (never in the URL)."""
    cid = str((await authenticated_customer(_token(request, None)))["customer_id"])
    return JSONResponse(export_all(cid), headers={"Content-Disposition": f'attachment; filename="trustroom-data-{cid}.json"'})


class ForgetRequest(BaseModel):
    confirm: str
    remove_widgets: bool = False
    context: dict | None = None


@router.post("/api/privacy/forget")
async def forget(req: ForgetRequest, request: Request) -> dict:
    if (req.confirm or "").strip().upper() != CONFIRM_WORD:
        raise HTTPException(400, f'Set "confirm": "{CONFIRM_WORD}" to delete your TrustRoom data.')
    token = _token(request, req.context)
    cid = str((await authenticated_customer(token))["customer_id"])
    widgets = None
    if req.remove_widgets:
        try:
            widgets = await _delete_widgets(token)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            widgets = {"deleted": [], "failed": -1}
    counts = forget_all(cid, token)
    _audit(cid, counts, len(widgets["deleted"]) if widgets else None)
    return {"ok": True, "deleted": counts, "total": sum(v for v in counts.values() if isinstance(v, int)),
            "bank_widgets": widgets}
