"""Answer feedback: «Good / Bad / Terribly bad answer» under every assistant reply, plus an automatic answer log.

Two append-only JSON-lines files next to the SQLite database (directory of env `TRUSTROOM_DB`, or env
`FEEDBACK_DIR`; with `TRUSTROOM_DB=off` the default data dir of the app):

  * feedback.jsonl  one line per click (a changed choice is a new line; the latest line per message wins)
  * answers.jsonl   one line per chat turn, written automatically, `rating: null`

Each record is built on the server from the stored conversation (persistence/store.py) and the tool-call memory
(persistence/calls.py) of the authenticated customer: the client only says which answer it means, never what was
asked or answered. Texts are passed through guardrails.redact; the access token is never written.

If env `FEEDBACK_URL` is set, every record is also POSTed there (fire-and-forget, 3 s timeout, errors ignored):
the hook for a team-wide central log.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import threading
from collections import OrderedDict
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from trustroom.assistant import guardrails as G
from trustroom.persistence import store

from .sessions import authenticated_customer


router = APIRouter()
RATINGS = ("good", "bad", "terrible")
RATING_LABELS = {"good": "Good answer", "bad": "Bad answer", "terrible": "Terribly bad answer"}
_lock = threading.Lock()
_turns: OrderedDict[int, dict] = OrderedDict()   # message_id -> {seconds, guardrail, ...} of recent chat turns
_tasks: set = set()                               # keep fire-and-forget POSTs alive until done


def data_dir() -> Path:
    if os.getenv("FEEDBACK_DIR"):
        return Path(os.environ["FEEDBACK_DIR"])
    path = store.DEFAULT_PATH if store.disabled() else store.db_path()
    return Path(path).absolute().parent


def _red(x):
    """Redact every string inside a JSON-like value."""
    if isinstance(x, str):
        return G.redact(x)
    if isinstance(x, list):
        return [_red(v) for v in x]
    if isinstance(x, dict):
        return {k: _red(v) for k, v in x.items()}
    return x


# nFADP Art. 6(4) storage limitation: log records older than this are deleted (env TRUSTROOM_LOG_RETENTION_DAYS, 0 = keep)
LOG_RETENTION_DAYS = int(os.getenv("TRUSTROOM_LOG_RETENTION_DAYS", "180") or 0)
_last_prune = 0.0


def prune_logs(days: int | None = None) -> int:
    """Drop feedback/answer log lines whose `ts` is older than the retention period (atomic rewrite). Returns lines removed."""
    days = LOG_RETENTION_DAYS if days is None else days
    if days <= 0:
        return 0
    cutoff = (dt.datetime.now().astimezone() - dt.timedelta(days=days)).isoformat(timespec="seconds")
    removed = 0
    for name in ("feedback.jsonl", "answers.jsonl"):
        path = data_dir() / name
        with _lock:
            try:
                lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
            except OSError:
                continue
            keep = []
            for line in lines:
                try:
                    old = str(json.loads(line).get("ts") or "9999")[:19] < cutoff[:19]
                except (ValueError, AttributeError):
                    old = False
                if old:
                    removed += 1
                else:
                    keep.append(line)
            if len(keep) != len(lines):
                tmp = path.with_suffix(path.suffix + ".tmp")
                tmp.write_text("".join(keep), encoding="utf-8")
                os.replace(tmp, path)
    return removed


def _maybe_prune() -> None:
    global _last_prune
    import time
    if time.monotonic() - _last_prune < 3600:   # at most once an hour, on the write path
        return
    _last_prune = time.monotonic()
    try:
        prune_logs()
    except OSError:
        pass


def _append(name: str, record: dict) -> None:
    line = json.dumps(record, ensure_ascii=False, default=str)
    _maybe_prune()
    try:
        d = data_dir()
        d.mkdir(parents=True, exist_ok=True)
        with _lock, (d / name).open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    _forward(record)


def _forward(record: dict) -> None:
    url = os.getenv("FEEDBACK_URL", "").strip()
    if not url:
        return

    async def post():
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                await client.post(url, json=record)
        except Exception:
            pass
    try:
        task = asyncio.get_running_loop().create_task(post())
    except RuntimeError:
        return   # no event loop (scripts/tests): the local file is enough
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _tool_calls(cid: str, conv: int, since: str | None, until: str | None) -> list[dict]:
    """The tool calls recorded for this answer (between its question and the answer). Never the live-widget token."""
    try:
        from trustroom.persistence import calls
        calls._init()
        rows = store._q("SELECT tool, args_json, block_id, block_kind, today, created_at FROM tool_calls "
                        "WHERE customer_id=? AND conversation_id=? AND (? IS NULL OR created_at>=?) AND (? IS NULL OR created_at<=?) "
                        "ORDER BY id", (cid, conv, since, since, until, until))
    except Exception:
        return []
    out = []
    for r in rows:
        try:
            args = json.loads(r.pop("args_json") or "{}")
        except ValueError:
            args = {}
        out.append({**r, "args": _red(args)})
    return out


def build_record(cid: str, conv_id: int, message_id: int | None = None, answer_index: int | None = None,
                 rating: str | None = None, comment: str | None = None) -> dict:
    """Everything needed to debug one assistant answer, from the server's own copy of the conversation."""
    conv = store.get_conversation(cid, conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found.")
    msgs = conv["messages"]
    answers = [i for i, m in enumerate(msgs) if m["role"] == "assistant"]
    if not answers:
        raise HTTPException(404, "This conversation has no answer yet.")
    if message_id is not None:
        pos = next((i for i in answers if msgs[i]["id"] == message_id), None)
    elif answer_index is not None:
        pos = answers[answer_index] if -len(answers) <= answer_index < len(answers) else None
    else:
        pos = answers[-1]
    if pos is None:
        raise HTTPException(404, "Answer not found in this conversation.")
    ans = msgs[pos]
    q = next((msgs[i] for i in range(pos - 1, -1, -1) if msgs[i]["role"] == "user"), None)
    turn = _turn_info(ans["id"])
    seconds = turn.get("response_seconds")
    if seconds is None and q:
        try:   # fallback: stored timestamps (1 s resolution)
            seconds = (dt.datetime.fromisoformat(ans["created_at"]) - dt.datetime.fromisoformat(q["created_at"])).total_seconds()
        except (TypeError, ValueError):
            seconds = None
    blocks = ans.get("blocks") or []
    return {
        "ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "rating": rating,
        "rating_label": RATING_LABELS.get(rating) if rating else None,
        "comment": G.redact(comment)[:1000] if comment else None,
        "customer_id": cid,
        "conversation_id": conv["id"],
        "message_id": ans["id"],
        "answer_index": answers.index(pos),
        "question": G.redact(q["content"]) if q else None,
        "answer": G.redact(ans["content"]),
        "conversation": [{"id": m["id"], "role": m["role"], "content": G.redact(m["content"]), "created_at": m["created_at"]}
                         for m in msgs[:pos + 1]],
        "tool_calls": _tool_calls(cid, conv["id"], q["created_at"] if q else None, ans["created_at"]),
        "blocks": [{"kind": b.get("kind"), "title": G.redact(str(b.get("title") or ""))} for b in blocks if isinstance(b, dict)],
        "model": ans.get("model"),
        "response_seconds": seconds,
        "engine_seconds": turn.get("engine_seconds"),
        "guard": _red(ans.get("guard")),
        "guardrail": _red(turn.get("guardrail")),
        "refine": turn.get("refine"),
        "timings": turn.get("timings"),
        "critic": turn.get("critic"),
        "answered_at": ans["created_at"],
    }


def _turn_info(message_id: int) -> dict:
    """Timing and guardrail of a chat turn: kept in memory for recent turns, else read back from answers.jsonl."""
    with _lock:
        if message_id in _turns:
            return _turns[message_id]
    try:
        with (data_dir() / "answers.jsonl").open(encoding="utf-8") as f:
            for line in f:
                if f'"message_id": {message_id},' in line:
                    r = json.loads(line)
                    if r.get("message_id") == message_id:
                        return {k: r.get(k) for k in ("response_seconds", "engine_seconds", "guardrail", "refine", "timings", "critic")}
    except (OSError, ValueError):
        pass
    return {}


def log_answer(res: dict, started: float, now: float) -> None:
    """Called by /api/chat after every turn: adds `message_id` and `response_seconds` to the response and writes
    the turn to answers.jsonl (rating null). Never raises."""
    try:
        conv = res.get("conversation_id")
        if not conv:
            return
        row = store._q("SELECT m.id, c.customer_id FROM messages m JOIN conversations c ON c.id=m.conversation_id "
                       "WHERE m.conversation_id=? AND m.role='assistant' ORDER BY m.id DESC LIMIT 1", (conv,))
        if not row:
            return
        mid, cid = row[0]["id"], row[0]["customer_id"]
        res["message_id"] = mid
        res["response_seconds"] = round(now - started, 2)
        info = {"response_seconds": res["response_seconds"], "engine_seconds": res.get("seconds"),
                "guardrail": res.get("guardrail"), "refine": res.get("refine"), "timings": res.get("timings"),
                "critic": res.get("critic")}
        with _lock:
            _turns[mid] = info
            while len(_turns) > 2000:
                _turns.popitem(last=False)
        _append("answers.jsonl", {"type": "answer", **build_record(cid, conv, message_id=mid)})
    except Exception:
        pass


class FeedbackRequest(BaseModel):
    conversation_id: int
    message_id: int | None = None
    answer_index: int | None = None
    rating: str
    comment: str | None = None
    context: dict | None = None   # {access_token} like the other endpoints; or Authorization: Bearer


def _token(request: Request, context: dict | None) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        return auth.removeprefix("Bearer ")
    return (context or {}).get("access_token")


@router.post("/api/feedback")
async def feedback(req: FeedbackRequest, request: Request) -> dict:
    if req.rating not in RATINGS:
        raise HTTPException(400, f"rating must be one of {', '.join(RATINGS)}")
    cid = str((await authenticated_customer(_token(request, req.context)))["customer_id"])
    rec = {"type": "feedback", **build_record(cid, req.conversation_id, req.message_id, req.answer_index, req.rating, req.comment)}
    _append("feedback.jsonl", rec)
    return {"ok": True, "rating": req.rating, "conversation_id": rec["conversation_id"], "message_id": rec["message_id"]}


def _read(name: str, cid: str) -> list[dict]:
    out = []
    try:
        with (data_dir() / name).open(encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if str(r.get("customer_id")) == cid:
                    out.append(r)
    except OSError:
        pass
    return out


@router.get("/api/feedback/export")
async def export(request: Request, answers: bool = False):
    """The logged-in customer's feedback records (and with ?answers=1 the automatic answer log) as a JSON download.
    Token only in the Authorization: Bearer header (never in the URL, which ends up in access logs)."""
    auth = request.headers.get("authorization", "")
    cid = str((await authenticated_customer(auth.removeprefix("Bearer ") if auth.startswith("Bearer ") else None))["customer_id"])
    body = {"customer_id": cid, "exported_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "feedback": _read("feedback.jsonl", cid)}
    if answers:
        body["answers"] = _read("answers.jsonl", cid)
    return JSONResponse(body, headers={"Content-Disposition": f'attachment; filename="trustroom-feedback-{cid}.json"'})
