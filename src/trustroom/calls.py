"""Tool-call memory of the TrustRoom: which tool (name + args) produced which result block.

Used for
  * refine: the last tool call of a conversation is given to the model as context, so «as a bar chart»,
    «only restaurants», «last 12 months instead» re-call the same tool with changed arguments;
    a refine of a pinned block updates that widget (PATCH) instead of adding a new one;
  * live widgets: GET /api/widget-data/{key} recomputes a pinned block from its stored tool call.

Lives in the same SQLite file as store.py (own table, created on first use).
"""

from __future__ import annotations

import datetime as dt
import json
import secrets

from trustroom import store

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT NOT NULL, conversation_id INTEGER,
    tool TEXT NOT NULL, args_json TEXT NOT NULL, block_id TEXT, block_index INTEGER, block_kind TEXT,
    today TEXT, widget_id TEXT, dashboard_id TEXT, live_key TEXT UNIQUE, live_token TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS tool_calls_conv ON tool_calls (customer_id, conversation_id, id);
CREATE INDEX IF NOT EXISTS tool_calls_block ON tool_calls (block_id);
"""
_ready = False


def _init() -> None:
    global _ready
    if not _ready:
        with store._lock:
            store._db().executescript(_SCHEMA)
        _ready = True


def record(cid: str, conv: int | None, tool: str, args: dict, today: str, block: dict | None = None, index: int | None = None) -> None:
    _init()
    store._ins("INSERT INTO tool_calls (customer_id, conversation_id, tool, args_json, block_id, block_index, block_kind, today, created_at) "
               "VALUES (?,?,?,?,?,?,?,?,?)",
               (cid, conv, tool, json.dumps(args, ensure_ascii=False), (block or {}).get("id"), index, (block or {}).get("kind"), today, store._now()))


def last_calls(cid: str, conv: int | None, limit: int = 3) -> list[dict]:
    """Most recent data tool calls of the conversation (newest first), the ones that produced a visible block first."""
    if not conv:
        return []
    _init()
    rows = store._q("SELECT * FROM tool_calls WHERE customer_id=? AND conversation_id=? AND tool NOT IN ('search_past_conversations') "
                    "ORDER BY (block_id IS NULL), id DESC LIMIT ?", (cid, conv, limit))
    return [{**r, "args": json.loads(r["args_json"])} for r in rows]


def by_block(cid: str, block_id: str) -> dict | None:
    _init()
    rows = store._q("SELECT * FROM tool_calls WHERE customer_id=? AND block_id=? ORDER BY id DESC LIMIT 1", (cid, block_id))
    return {**rows[0], "args": json.loads(rows[0]["args_json"])} if rows else None


def set_widget(cid: str, block_id: str, widget_id: str, dashboard_id: str | None) -> None:
    _init()
    store._x("UPDATE tool_calls SET widget_id=?, dashboard_id=? WHERE customer_id=? AND block_id=?", (widget_id, dashboard_id, cid, block_id))


def make_live(cid: str, block_id: str, token: str) -> str | None:
    """Give the block's tool call an unguessable key for the refresh URL. The e-banking calls that URL without a
    token, so the customer's token is kept server-side next to the key (prototype; in production: a service
    credential / refresh grant issued by the bank's IAM for this widget only)."""
    _init()
    row = by_block(cid, block_id)
    if not row:
        return None
    key = row.get("live_key") or secrets.token_urlsafe(18)
    store._x("UPDATE tool_calls SET live_key=?, live_token=? WHERE id=?", (key, token, row["id"]))
    return key


def by_key(key: str) -> dict | None:
    _init()
    rows = store._q("SELECT * FROM tool_calls WHERE live_key=?", (key,))
    return {**rows[0], "args": json.loads(rows[0]["args_json"])} if rows else None


def shift_dates(args: dict, pinned_today: str | None, today: dt.date) -> dict:
    """Move date_from/date_to forward by the whole months elapsed since the widget was pinned
    («last month» stays «last month» when the widget refreshes monthly)."""
    if not pinned_today:
        return dict(args)
    p = dt.date.fromisoformat(pinned_today[:10])
    months = (today.year - p.year) * 12 + today.month - p.month
    if months <= 0:
        return dict(args)
    out = dict(args)
    for k in ("date_from", "date_to"):
        v = out.get(k)
        if isinstance(v, str) and len(v) >= 10:
            try:
                d = dt.date.fromisoformat(v[:10])
            except ValueError:
                continue
            last_day = d == (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
            nd = store._month_add(d.replace(day=1), months)
            if last_day:
                nd = (nd.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
            else:
                nd = nd.replace(day=min(d.day, 28))
            out[k] = nd.isoformat()
    if isinstance(out.get("data_args"), dict):
        out["data_args"] = shift_dates(out["data_args"], pinned_today, today)
    return out


def transfer_live(old: dict, new_block_id: str | None) -> None:
    """A refined pinned widget keeps its refresh URL: move the live key to the tool call of the new block."""
    if not new_block_id or not old.get("live_key"):
        return
    _init()
    with store._lock:
        store._x("UPDATE tool_calls SET live_key=NULL, live_token=NULL WHERE id=?", (old["id"],))
        store._x("UPDATE tool_calls SET live_key=?, live_token=? WHERE block_id=?", (old["live_key"], old["live_token"], new_block_id))


def forget(cid: str) -> int:
    """Privacy: drop the customer's tool-call memory, including the server-side tokens of live widgets."""
    _init()
    return store._x("DELETE FROM tool_calls WHERE customer_id=?", (cid,))
