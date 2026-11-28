"""Small persistent state of the TrustRoom app (SQLite, stdlib only), keyed by `customer_id`.

What is stored here is only what the customer decided or asked for: category corrections, savings goals,
split bills, confirmations of tax items, pinned dashboard widgets and a sync marker. Raw bookings are
NEVER stored: the banking API is the source of truth and the ledger is rebuilt from it on every load.

File: env `TRUSTROOM_DB` (default `src/trustroom/data/trustroom.db`). `TRUSTROOM_DB=off` keeps everything
in memory for the running process only (an in-memory SQLite database), so the app works without a file.

Money: integer centimes inside (via analytics._c/_chf), CHF on output.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import threading
from pathlib import Path

from trustroom.banking.analytics import _c, _chf, _ids, open_from_friends
from trustroom.banking.ledger import TRANSFER_CATS, Ledger

DEFAULT_PATH = str(Path(__file__).absolute().parents[1] / "data" / "trustroom.db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS category_overrides (
    customer_id TEXT NOT NULL, entry_id TEXT NOT NULL, category TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (customer_id, entry_id));
CREATE TABLE IF NOT EXISTS goals (
    id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT NOT NULL, name TEXT NOT NULL,
    target_chf REAL NOT NULL, months INTEGER NOT NULL, start_date TEXT NOT NULL, target_date TEXT NOT NULL,
    account_id TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS goal_progress (
    goal_id INTEGER NOT NULL, date TEXT NOT NULL, saved_chf REAL NOT NULL, PRIMARY KEY (goal_id, date));
CREATE TABLE IF NOT EXISTS splits (
    id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT NOT NULL, booking_id TEXT NOT NULL,
    people_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tax_checks (
    customer_id TEXT NOT NULL, year INTEGER NOT NULL, item_key TEXT NOT NULL, entry_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('suggested', 'confirmed', 'rejected')), updated_at TEXT NOT NULL,
    PRIMARY KEY (customer_id, year, item_key, entry_id));
CREATE TABLE IF NOT EXISTS pinned_widgets (
    customer_id TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, widget_id TEXT NOT NULL,
    dashboard_id TEXT, updated_at TEXT NOT NULL, PRIMARY KEY (customer_id, kind, key));
CREATE TABLE IF NOT EXISTS sync_marker (
    customer_id TEXT PRIMARY KEY, bookings_count INTEGER NOT NULL, last_booking_id TEXT,
    last_booking_date TEXT, synced_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT NOT NULL, title TEXT, created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS conversations_cid ON conversations (customer_id, updated_at);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')), content TEXT NOT NULL, blocks_json TEXT,
    guard_json TEXT, model TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_conv ON messages (conversation_id, id);
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT NOT NULL,
    conversation_id INTEGER REFERENCES conversations(id) ON DELETE SET NULL,
    kind TEXT NOT NULL CHECK (kind IN ('widget', 'file', 'dossier', 'chart')), title TEXT, ref TEXT,
    meta_json TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS artifacts_cid ON artifacts (customer_id, id);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT NOT NULL, title TEXT NOT NULL,
    due_date TEXT NOT NULL, read_at TEXT);
CREATE INDEX IF NOT EXISTS reminders_cid ON reminders (customer_id, due_date);
CREATE TABLE IF NOT EXISTS reminder_suggestion_state (
    customer_id TEXT NOT NULL, suggestion_id TEXT NOT NULL, dismissed INTEGER NOT NULL,
    PRIMARY KEY (customer_id, suggestion_id));
"""

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_conn_path: str | None = None


def db_path() -> str:
    return os.getenv("TRUSTROOM_DB", DEFAULT_PATH)


def disabled() -> bool:
    return db_path().strip().lower() in ("off", "0", "false", "none", "")


def _db() -> sqlite3.Connection:
    """One shared connection per process; re-opened if TRUSTROOM_DB changes (tests)."""
    global _conn, _conn_path
    path = ":memory:" if disabled() else db_path()
    with _lock:
        if _conn is None or _conn_path != path:
            if _conn is not None:
                _conn.close()
            if path != ":memory:":
                os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            _conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            # SQLite's lower()/LIKE are ASCII-only; this one also folds ä/ö/ü for search_history.
            _conn.create_function("pylower", 1, lambda x: x.lower() if isinstance(x, str) else x, deterministic=True)
            _conn.execute("PRAGMA foreign_keys = ON")
            if path != ":memory:":
                _conn.execute("PRAGMA journal_mode = WAL")
            _conn.executescript(_SCHEMA)
            try:   # the conversation's explicit reply language («talk to me in Italian»), added 28.11.2026
                _conn.execute("ALTER TABLE conversations ADD COLUMN lang_pref TEXT")
            except sqlite3.OperationalError:
                pass
            _conn_path = path
        return _conn


def reset_connection() -> None:
    """Close the connection (next call re-opens it with the current env). Used by tests."""
    global _conn, _conn_path
    with _lock:
        if _conn is not None:
            _conn.close()
        _conn, _conn_path = None, None


def _q(sql: str, args: tuple = ()) -> list[dict]:
    with _lock:
        return [dict(r) for r in _db().execute(sql, args).fetchall()]


def _x(sql: str, args: tuple = ()) -> int:
    """Write; returns the number of rows changed."""
    with _lock:
        return _db().execute(sql, args).rowcount


def _ins(sql: str, args: tuple = ()) -> int:
    """INSERT; returns the new row id."""
    with _lock:
        return _db().execute(sql, args).lastrowid


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _cid(led: Ledger) -> str:
    return str(led.customer.get("customer_id") or "")


def list_reminders(cid: str) -> list[dict]:
    return _q("SELECT id, title, due_date, read_at FROM reminders WHERE customer_id=? ORDER BY due_date, id", (cid,))


def add_reminder(cid: str, title: str, due_date: str) -> int:
    return _ins("INSERT INTO reminders (customer_id, title, due_date) VALUES (?, ?, ?)", (cid, title, due_date))


def mark_reminder_read(cid: str, reminder_id: int) -> bool:
    return bool(_x("UPDATE reminders SET read_at=COALESCE(read_at, ?) WHERE customer_id=? AND id=?",
                   (_now(), cid, reminder_id)))


def remove_reminder(cid: str, reminder_id: int) -> bool:
    return bool(_x("DELETE FROM reminders WHERE customer_id=? AND id=?", (cid, reminder_id)))


def reminder_suggestion_states(cid: str) -> dict[str, bool]:
    return {row["suggestion_id"]: bool(row["dismissed"]) for row in _q(
        "SELECT suggestion_id, dismissed FROM reminder_suggestion_state WHERE customer_id=?", (cid,))}


def mark_reminder_suggestion(cid: str, suggestion_id: str, *, dismiss: bool) -> None:
    _x("INSERT INTO reminder_suggestion_state VALUES (?, ?, ?) ON CONFLICT(customer_id, suggestion_id) "
       "DO UPDATE SET dismissed=MAX(dismissed, excluded.dismissed)", (cid, suggestion_id, int(dismiss)))


# ------------------------------------------------------------------------------------------------ categories
def set_category(cid: str, entry_id: str, category: str) -> None:
    _x("INSERT INTO category_overrides (customer_id, entry_id, category, created_at) VALUES (?,?,?,?) "
       "ON CONFLICT(customer_id, entry_id) DO UPDATE SET category=excluded.category, created_at=excluded.created_at",
       (cid, entry_id, category, _now()))


def overrides(cid: str) -> dict[str, str]:
    return {r["entry_id"]: r["category"] for r in _q(
        "SELECT entry_id, category FROM category_overrides WHERE customer_id=?", (cid,))}


def apply_overrides(led: Ledger) -> int:
    """Rewrite Entry.category with the customer's corrections; returns how many entries changed.
    Keeps own_transfer consistent: «Sparen & Übertrag» → own transfer; moving an entry OUT of it makes it
    a real income/spending again unless it is an internal account_transfer booking."""
    ov = overrides(_cid(led))
    n = 0
    for e in led.entries:
        cat = ov.get(e.id)
        if not cat or cat == e.category:
            continue
        e.category = cat
        e.own_transfer = cat in TRANSFER_CATS or e.type == "account_transfer"
        n += 1
    return n


# ------------------------------------------------------------------------------------------------ goals
def _month_add(d: dt.date, months: int) -> dt.date:
    from trustroom.banking.analytics import _month_add as ma
    return ma(d, months)


def add_goal(cid: str, name: str, target_chf: float, months: int, account_id: str | None = None,
             *, start_date: str) -> dict:
    start = dt.date.fromisoformat(start_date)   # the bank's demo date from the caller, never the computer's clock
    target_date = _month_add(start, int(months)).isoformat()
    gid = _ins("INSERT INTO goals (customer_id, name, target_chf, months, start_date, target_date, account_id, created_at) "
             "VALUES (?,?,?,?,?,?,?,?)", (cid, name, _chf(_c(target_chf)), int(months), start.isoformat(),
                                         target_date, account_id, _now()))
    return get_goal(cid, gid)


def get_goal(cid: str, goal_id: int) -> dict | None:
    rows = _q("SELECT * FROM goals WHERE customer_id=? AND id=?", (cid, goal_id))
    return rows[0] if rows else None


def list_goals(cid: str) -> list[dict]:
    return _q("SELECT * FROM goals WHERE customer_id=? ORDER BY id", (cid,))


def delete_goal(cid: str, goal_id: int) -> bool:
    with _lock:
        if not get_goal(cid, goal_id):
            return False
        _x("DELETE FROM goal_progress WHERE goal_id=?", (goal_id,))
        _x("DELETE FROM goals WHERE customer_id=? AND id=?", (cid, goal_id))
        return True


def goal_status(led: Ledger, goal: dict) -> dict:
    """Progress of a goal from the ledger: money moved INTO the goal's savings account (own transfers with a
    positive amount) since start_date, against a linear schedule start_date → target_date."""
    start, end = dt.date.fromisoformat(goal["start_date"]), dt.date.fromisoformat(goal["target_date"])
    today = led.today
    target_c = _c(goal["target_chf"])
    moved = [e for e in led.entries if goal.get("account_id") and e.account == goal["account_id"] and e.amount > 0
             and e.own_transfer and goal["start_date"] <= e.date <= today.isoformat()]
    saved_c = sum(_c(e.amount) for e in moved)
    # withdrawals from the goal account: shown for information, the brief defines progress as money moved IN
    out = [e for e in led.entries if goal.get("account_id") and e.account == goal["account_id"] and e.amount < 0
           and goal["start_date"] <= e.date <= today.isoformat()]
    out_c = -sum(_c(e.amount) for e in out)
    total_days = max((end - start).days, 1)
    elapsed = min(max((today - start).days, 0), total_days)
    expected_c = target_c * elapsed // total_days
    remaining_c = max(target_c - saved_c, 0)
    months_left = max((end.year - today.year) * 12 + end.month - today.month, 0)
    acc = led.account(goal["account_id"]) if goal.get("account_id") else None
    if goal.get("id") is not None:  # snapshot of the day (also in memory mode); one row per goal and day
        _x("INSERT INTO goal_progress (goal_id, date, saved_chf) VALUES (?,?,?) "
           "ON CONFLICT(goal_id, date) DO UPDATE SET saved_chf=excluded.saved_chf",
           (goal["id"], today.isoformat(), _chf(saved_c)))
    return {"goal_id": goal.get("id"), "name": goal["name"], "account_id": goal.get("account_id"),
            "account_name": acc["name"] if acc else None, "target": _chf(target_c), "start_date": goal["start_date"],
            "target_date": goal["target_date"], "saved_since_start": _chf(saved_c), "expected_by_now": _chf(expected_c),
            "on_track": saved_c >= expected_c, "behind_by": _chf(max(expected_c - saved_c, 0)),
            "remaining": _chf(remaining_c), "months_left": months_left,
            "monthly_needed_from_now": _chf(-(-remaining_c // months_left)) if months_left else _chf(remaining_c),
            "done": saved_c >= target_c, "count": len(moved), "ids": _ids(moved),
            "withdrawn_since_start": _chf(out_c), "net_since_start": _chf(saved_c - out_c), "withdrawal_ids": _ids(out),
            "note": None if goal.get("account_id") else "No savings account linked to this goal: progress cannot be read from the bookings."}


def goal_history(goal_id: int) -> list[dict]:
    return _q("SELECT date, saved_chf FROM goal_progress WHERE goal_id=? ORDER BY date", (goal_id,))


# ------------------------------------------------------------------------------------------------ splits
def add_split(cid: str, booking_id: str, people: list[str]) -> dict:
    sid = _ins("INSERT INTO splits (customer_id, booking_id, people_json, created_at) VALUES (?,?,?,?)",
             (cid, booking_id, json.dumps(list(people), ensure_ascii=False), _now()))
    return {"id": sid, "customer_id": cid, "booking_id": booking_id, "people": list(people)}


def list_splits(cid: str) -> list[dict]:
    rows = _q("SELECT * FROM splits WHERE customer_id=? ORDER BY id", (cid,))
    for r in rows:
        r["people"] = json.loads(r.pop("people_json"))
    return rows


def delete_split(cid: str, split_id: int) -> bool:
    return _x("DELETE FROM splits WHERE customer_id=? AND id=?", (cid, split_id)) > 0


def split_status(led: Ledger, split: dict) -> dict:
    """Who has paid back already (analytics.open_from_friends on the live ledger)."""
    return {"split_id": split.get("id"), **open_from_friends(led, split["booking_id"], split["people"])}


# ------------------------------------------------------------------------------------------------ tax checks
TAX_STATUSES = ("suggested", "confirmed", "rejected")


def set_tax_check(cid: str, year: int, item_key: str, entry_id: str, status: str) -> None:
    if status not in TAX_STATUSES:
        raise ValueError(f"status must be one of {TAX_STATUSES}")
    _x("INSERT INTO tax_checks (customer_id, year, item_key, entry_id, status, updated_at) VALUES (?,?,?,?,?,?) "
       "ON CONFLICT(customer_id, year, item_key, entry_id) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at",
       (cid, int(year), item_key, entry_id, status, _now()))


def tax_checks(cid: str, year: int) -> list[dict]:
    """Rows {item_key, entry_id, status}: pass them to tax.tax_dossier(checks=...)."""
    return _q("SELECT item_key, entry_id, status FROM tax_checks WHERE customer_id=? AND year=? ORDER BY item_key, entry_id",
              (cid, int(year)))


# ------------------------------------------------------------------------------------------------ widgets
def remember_widget(cid: str, kind: str, key: str, widget_id: str, dashboard_id: str | None = None) -> None:
    _x("INSERT INTO pinned_widgets (customer_id, kind, key, widget_id, dashboard_id, updated_at) VALUES (?,?,?,?,?,?) "
       "ON CONFLICT(customer_id, kind, key) DO UPDATE SET widget_id=excluded.widget_id, "
       "dashboard_id=excluded.dashboard_id, updated_at=excluded.updated_at",
       (cid, kind, key, widget_id, dashboard_id, _now()))


def find_widget(cid: str, kind: str, key: str) -> dict | None:
    rows = _q("SELECT widget_id, dashboard_id FROM pinned_widgets WHERE customer_id=? AND kind=? AND key=?", (cid, kind, key))
    return rows[0] if rows else None


def forget_widget(cid: str, kind: str, key: str) -> None:
    _x("DELETE FROM pinned_widgets WHERE customer_id=? AND kind=? AND key=?", (cid, kind, key))


# ------------------------------------------------------------------------------------------------ sync / privacy
def _bank_bookings(led: Ledger) -> list:
    """Bank bookings only (card purchases are derived from settlement bookings, their IDs are not bookings)."""
    return [e for e in led.entries if e.type != "credit_card"]


def check_reset(cid: str, led: Ledger) -> bool:
    """True when the API data looks reset since the last sync: fewer bookings than before, or the last
    booking seen last time no longer exists / the newest booking is now older. The marker is then updated.
    Only a count, one booking ID and its date are kept, never the bookings themselves."""
    bk = _bank_bookings(led)
    count = len(bk)
    last = max(bk, key=lambda e: (e.date, e.id)) if bk else None
    rows = _q("SELECT * FROM sync_marker WHERE customer_id=?", (cid,))
    reset = False
    if rows:
        m = rows[0]
        ids = {e.id for e in bk}
        if count < m["bookings_count"]:
            reset = True
        elif m["last_booking_id"] and m["last_booking_id"] not in ids:
            reset = True
        elif last and m["last_booking_date"] and last.date < m["last_booking_date"]:
            reset = True
    _x("INSERT INTO sync_marker (customer_id, bookings_count, last_booking_id, last_booking_date, synced_at) VALUES (?,?,?,?,?) "
       "ON CONFLICT(customer_id) DO UPDATE SET bookings_count=excluded.bookings_count, last_booking_id=excluded.last_booking_id, "
       "last_booking_date=excluded.last_booking_date, synced_at=excluded.synced_at",
       (cid, count, last.id if last else None, last.date if last else None, _now()))
    return reset


def drop_derived(cid: str) -> None:
    """After a data reset: drop state that points at booking IDs (category fixes, tax checks, splits, goal
    snapshots). Goals themselves and pinned widgets are the customer's intent and are kept."""
    with _lock:
        _x("DELETE FROM category_overrides WHERE customer_id=?", (cid,))
        _x("DELETE FROM tax_checks WHERE customer_id=?", (cid,))
        _x("DELETE FROM splits WHERE customer_id=?", (cid,))
        _x("DELETE FROM goal_progress WHERE goal_id IN (SELECT id FROM goals WHERE customer_id=?)", (cid,))


def forget_customer(cid: str) -> dict:
    """Privacy: delete everything stored for this customer (incl. conversations, messages, artifacts).
    Returns rows deleted per table."""
    out = {}
    with _lock:
        # archive entries of generated files (Messages → «Documents from TrustRoom»); the files stay in the bank
        out["generated_documents"] = _x("DELETE FROM artifacts WHERE kind=? AND (customer_id=? OR conversation_id IN "
                                        "(SELECT id FROM conversations WHERE customer_id=?))", (GENERATED_KIND, cid, cid))
        out["artifacts"] = _x("DELETE FROM artifacts WHERE customer_id=? OR conversation_id IN "
                              "(SELECT id FROM conversations WHERE customer_id=?)", (cid, cid))
        out["messages"] = _x("DELETE FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE customer_id=?)", (cid,))
        out["conversations"] = _x("DELETE FROM conversations WHERE customer_id=?", (cid,))
        out["goal_progress"] = _x("DELETE FROM goal_progress WHERE goal_id IN (SELECT id FROM goals WHERE customer_id=?)", (cid,))
        for t in ("category_overrides", "goals", "splits", "tax_checks", "pinned_widgets", "sync_marker",
                  "reminders", "reminder_suggestion_state"):
            out[t] = _x(f"DELETE FROM {t} WHERE customer_id=?", (cid,))
    from trustroom.banking import categorizer   # payee categories chosen by Apertus for this customer
    out["payee_categories"] = categorizer.forget(cid)
    for t in ("document_texts", "document_qr"):   # OCR text and QR-bill data of uploaded documents (documents/uploads.py)
        try:
            out[t] = _x(f"DELETE FROM {t} WHERE customer_id=?", (cid,))
        except sqlite3.OperationalError:   # table not created yet: nothing stored
            out[t] = 0
    from trustroom.persistence import calls   # tool-call memory, incl. the stored tokens of live widgets
    try:
        out["tool_calls"] = calls.forget(cid)
    except sqlite3.OperationalError:   # a new database file (tests): the table is created on the next use
        calls._ready = False
        out["tool_calls"] = calls.forget(cid)
    return out


# ------------------------------------------------------------------------------------------------ conversations
# Every chat is kept so the assistant can recall past discussions and what it generated. Ownership is always
# checked through conversations.customer_id: a customer can never read or write another customer's chat.
ROLES = ("user", "assistant")
ARTIFACT_KINDS = ("widget", "file", "dossier", "chart")


def _dumps(x) -> str | None:
    return None if x is None else json.dumps(x, ensure_ascii=False, default=str)


def _loads(x):
    return None if x is None else json.loads(x)


def new_conversation(cid: str, title: str | None = None) -> int:
    now = _now()
    return _ins("INSERT INTO conversations (customer_id, title, created_at, updated_at) VALUES (?,?,?,?)",
              (cid, (title or "")[:200], now, now))


def _owns(cid: str, conv_id: int) -> bool:
    return bool(_q("SELECT 1 FROM conversations WHERE id=? AND customer_id=?", (conv_id, cid)))


def add_message(conv_id: int, role: str, content: str, blocks=None, guard=None, model: str | None = None,
                cid: str | None = None) -> int:
    """Append a message. Pass `cid` to have ownership enforced (raises PermissionError on mismatch)."""
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    with _lock:
        conv = _q("SELECT customer_id FROM conversations WHERE id=?", (conv_id,))
        if not conv:
            raise KeyError(f"conversation {conv_id} not found")
        if cid is not None and conv[0]["customer_id"] != cid:
            raise PermissionError("conversation belongs to another customer")
        now = _now()
        mid = _ins("INSERT INTO messages (conversation_id, role, content, blocks_json, guard_json, model, created_at) "
                 "VALUES (?,?,?,?,?,?,?)", (conv_id, role, content or "", _dumps(blocks), _dumps(guard), model, now))
        _x("UPDATE conversations SET updated_at=?, title=CASE WHEN COALESCE(title,'')='' AND ?='user' THEN ? ELSE title END "
           "WHERE id=?", (now, role, (content or "")[:80], conv_id))
        return mid


def set_figure_links(conv_id: int, links: list[dict]) -> None:
    """Keep the figure links of the latest assistant message (in its guard JSON, no schema change)."""
    with _lock:
        rows = _q("SELECT id, guard_json FROM messages WHERE conversation_id=? AND role='assistant' ORDER BY id DESC LIMIT 1", (conv_id,))
        if not rows:
            return
        g = _loads(rows[0]["guard_json"]) or {}
        if isinstance(g, dict):
            g["figure_links"] = links
            _x("UPDATE messages SET guard_json=? WHERE id=?", (_dumps(g), rows[0]["id"]))


def get_lang_pref(cid: str, conv_id: int | None) -> str | None:
    """The reply language the customer asked for in this conversation, or None."""
    if not conv_id:
        return None
    rows = _q("SELECT lang_pref FROM conversations WHERE id=? AND customer_id=?", (conv_id, cid))
    return (rows[0].get("lang_pref") or None) if rows else None


def set_lang_pref(cid: str, conv_id: int, lang: str | None) -> None:
    _x("UPDATE conversations SET lang_pref=? WHERE id=? AND customer_id=?", (lang, conv_id, cid))


def list_conversations(cid: str, limit: int = 50) -> list[dict]:
    """Newest first, with message count and a preview of the last message."""
    return _q("""SELECT c.id, c.title, c.created_at, c.updated_at,
                        (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS message_count,
                        (SELECT m.role FROM messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) AS last_role,
                        (SELECT substr(m.content, 1, 140) FROM messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) AS last_preview
                 FROM conversations c WHERE c.customer_id=? ORDER BY c.updated_at DESC, c.id DESC LIMIT ?""", (cid, int(limit)))


def get_conversation(cid: str, conv_id: int) -> dict | None:
    """The conversation with all its messages and artifacts, or None if it does not exist OR is not this customer's."""
    rows = _q("SELECT * FROM conversations WHERE id=? AND customer_id=?", (conv_id, cid))
    if not rows:
        return None
    conv = rows[0]
    msgs = _q("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", (conv_id,))
    for m in msgs:
        m["blocks"], m["guard"] = _loads(m.pop("blocks_json")), _loads(m.pop("guard_json"))
        m["figure_links"] = m["guard"].pop("figure_links", []) if isinstance(m["guard"], dict) else []
    conv["messages"] = msgs
    conv["artifacts"] = [a for a in list_artifacts(cid) if a["conversation_id"] == conv_id]
    return conv


def result_block(cid: str, block_id: str) -> dict | None:
    """Find the rendered snapshot of a result in this customer's conversation history."""
    rows = _q("""SELECT b.value AS block FROM conversations c JOIN messages m ON m.conversation_id=c.id
                 JOIN json_each(m.blocks_json) b
                 WHERE c.customer_id=? AND m.role='assistant' AND json_extract(b.value,'$.id')=?
                 ORDER BY m.id DESC LIMIT 1""", (cid, block_id))
    return _loads(rows[0]["block"]) if rows else None


def delete_conversation(cid: str, conv_id: int) -> bool:
    with _lock:
        if not _owns(cid, conv_id):
            return False
        _x("DELETE FROM artifacts WHERE conversation_id=?", (conv_id,))
        _x("DELETE FROM messages WHERE conversation_id=?", (conv_id,))
        _x("DELETE FROM conversations WHERE id=?", (conv_id,))
        return True


def add_artifact(cid: str, kind: str, title: str | None, ref: str | None, conversation_id: int | None = None,
                 meta=None) -> int:
    if kind not in ARTIFACT_KINDS:
        raise ValueError(f"kind must be one of {ARTIFACT_KINDS}")
    if conversation_id is not None and not _owns(cid, conversation_id):
        raise PermissionError("conversation belongs to another customer")
    return _ins("INSERT INTO artifacts (customer_id, conversation_id, kind, title, ref, meta_json, created_at) VALUES (?,?,?,?,?,?,?)",
              (cid, conversation_id, kind, title, ref, _dumps(meta), _now()))


def list_artifacts(cid: str, kind: str | None = None, limit: int = 200) -> list[dict]:
    sql, args = "SELECT * FROM artifacts WHERE customer_id=?", [cid]
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    rows = _q(sql + " ORDER BY id DESC LIMIT ?", (*args, int(limit)))
    for r in rows:
        r["meta"] = _loads(r.pop("meta_json"))
    return rows


GENERATED_KIND = "dossier"   # documents TrustRoom generated for the customer (tax dossier, E-Steuerauszug), stored in the bank


def last_question(cid: str, conv_id: int | None) -> str | None:
    """The customer's latest question in their own conversation (None if the conversation is not theirs)."""
    if not conv_id:
        return None
    rows = _q("SELECT m.content FROM messages m JOIN conversations c ON c.id=m.conversation_id "
              "WHERE c.id=? AND c.customer_id=? AND m.role='user' ORDER BY m.id DESC LIMIT 1", (conv_id, cid))
    return rows[0]["content"][:300] if rows else None


def add_generated_document(cid: str, document_id: str, title: str, meta: dict, conversation_id: int | None = None) -> int:
    """Archive entry for a file TrustRoom generated and stored in the customer's e-banking documents (`document_id`
    = the bank's ID; the bytes stay in the bank, no copy here). A conversation of another customer is dropped."""
    conv = conversation_id if conversation_id and _owns(cid, int(conversation_id)) else None
    meta = {**meta, "question": last_question(cid, conv)}
    if conv:
        rows = _q("SELECT title FROM conversations WHERE id=?", (conv,))
        meta["conversation_title"] = rows[0]["title"] if rows else None
    return add_artifact(cid, GENERATED_KIND, title, document_id, conversation_id=conv, meta=meta)


def generated_documents(cid: str, limit: int = 100) -> list[dict]:
    """This customer's generated documents, newest first."""
    return list_artifacts(cid, GENERATED_KIND, limit)


UPLOADED_KIND = "file"       # files the customer uploaded in a chat (documents/uploads.py), also stored in the bank


def archive_documents(cid: str, limit: int = 200) -> list[dict]:
    """Messages → archive: generated and uploaded files of this customer, newest first. An upload recorded more than
    once (same bank document) is listed once. Uploads get the question asked right after them in their conversation."""
    rows = _q("SELECT * FROM artifacts WHERE customer_id=? AND kind IN (?,?) ORDER BY id DESC LIMIT ?",
              (cid, GENERATED_KIND, UPLOADED_KIND, int(limit)))
    out, seen = [], set()
    for r in rows:
        r["meta"] = _loads(r.pop("meta_json")) or {}
        if r["kind"] == UPLOADED_KIND:
            if r["ref"] in seen:
                continue
            seen.add(r["ref"])
            if r["conversation_id"] and "question" not in r["meta"]:
                q = _q("SELECT content FROM messages WHERE conversation_id=? AND role='user' AND created_at>=? "
                       "ORDER BY id LIMIT 1", (r["conversation_id"], r["created_at"]))
                r["meta"]["question"] = q[0]["content"][:300] if q else None
        if r["conversation_id"] and not r["meta"].get("conversation_title"):
            t = _q("SELECT title FROM conversations WHERE id=? AND customer_id=?", (r["conversation_id"], cid))
            r["meta"]["conversation_title"] = t[0]["title"] if t else None
        out.append(r)
    return out


def archive_document(cid: str, artifact_id: int) -> dict | None:
    """One archive entry (generated or uploaded) of this customer, or None."""
    rows = _q("SELECT * FROM artifacts WHERE id=? AND customer_id=? AND kind IN (?,?)",
              (int(artifact_id), cid, GENERATED_KIND, UPLOADED_KIND))
    for r in rows:
        r["meta"] = _loads(r.pop("meta_json"))
    return rows[0] if rows else None


def generated_document(cid: str, artifact_id: int) -> dict | None:
    rows = _q("SELECT * FROM artifacts WHERE id=? AND customer_id=? AND kind=?", (int(artifact_id), cid, GENERATED_KIND))
    for r in rows:
        r["meta"] = _loads(r.pop("meta_json"))
    return rows[0] if rows else None


def search_history(cid: str, query: str, limit: int = 10) -> list[dict]:
    """Past messages of this customer containing `query` (case-insensitive substring match, also for ä/ö/ü
    via a Python lower() registered in SQLite), newest first. Backs the chat tool «search_past_conversations»."""
    q = (query or "").strip()
    if not q:
        return []
    rows = _q("""SELECT m.id AS message_id, m.conversation_id, c.title AS conversation_title, m.role, m.content,
                        m.created_at AS date
                 FROM messages m JOIN conversations c ON c.id=m.conversation_id
                 WHERE c.customer_id=? AND instr(pylower(m.content), ?) > 0
                 ORDER BY m.id DESC LIMIT ?""", (cid, q.lower(), int(limit)))
    ql = q.lower()
    out = []
    for r in rows:
        i = r["content"].lower().find(ql)
        r["snippet"] = ("…" if i > 60 else "") + r["content"][max(i - 60, 0): i + len(q) + 80]
        out.append(r)
    return out
