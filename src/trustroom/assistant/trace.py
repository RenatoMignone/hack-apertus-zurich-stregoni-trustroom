"""Figure links: every figure in an answer points to the evidence it is based on.

For each amount in the final reply we look for a value that equals it (tolerance 0.005) in, in this order:
the rendered blocks (chart point, table row, KPI, block total) with their booking IDs; the raw tool results
(any dict that carries booking IDs next to the value); the customer's document (document + section + passage line).
A figure without such evidence gets no link: a link is never invented."""

from __future__ import annotations

import contextvars
import re

from trustroom.banking import core as L

TOL = 0.005
ID_KEYS = ("booking_ids", "_booking_ids", "card_transaction_ids", "_card_transaction_ids", "ids", "link_ids", "source_ids", "daily_spending_ids", "cashflow_ids")
SKIP_KEYS = {"id", "dashboard_id", "update_from", "count", "days", "months", "year", "month", "day"}

# raw tool results of the current turn: [(tool name, result dict)]
TURN = contextvars.ContextVar("trustroom_turn_results", default=None)


def start_turn() -> list:
    items: list = []
    TURN.set(items)
    LINKS.set(None)
    SCHED.set(None)
    return items


LINKS = contextvars.ContextVar("trustroom_turn_links", default=None)


def record(name: str, result, led=None) -> None:
    items = TURN.get()
    if items is not None and isinstance(result, dict):
        items.append((name, result))
        if led is not None and LINKS.get() is None:
            # single bookings in a tool result carry the entry ID; the e-banking opens them by their link IDs
            LINKS.set({e.id: e.link_ids for e in getattr(led, "entries", []) or [] if e.link_ids})
        if led is not None and SCHED.get() is None:
            SCHED.set(scheduled_index(led))


# ---------------------------------------------------------------------------------------------- scheduled payments
# Scheduled payments (upcoming standing orders, eBills, direct debits, QR bills) are not bookings yet: their figures point
# to the scheduled item itself. ID «SCH:<source id>:<due date>» (a standing order is due every month: the date tells them
# apart); a standing order without an upcoming execution in the list: «SO:<standing order id>».
SCHED = contextvars.ContextVar("trustroom_turn_sched", default=None)


def sched_id(u: dict) -> str:
    return f"SCH:{u.get('source_id') or u.get('payee_name') or ''}:{u.get('due_date') or ''}"


def scheduled_index(led) -> dict:
    """{"items": {id: upcoming item}, "orders": {id: standing order}, "balances": {account_id: (balance, name)}, "today": iso}."""
    items = {sched_id(u): u for u in getattr(led, "upcoming", None) or [] if isinstance(u, dict) and u.get("due_date")}
    orders = {f"SO:{s['standing_order_id']}": s for s in getattr(led, "standing_orders", None) or [] if isinstance(s, dict) and s.get("standing_order_id")}
    bal = {a["account_id"]: (float(a.get("current_balance_chf") or 0), a.get("name") or a["account_id"])
           for a in getattr(led, "accounts", None) or [] if isinstance(a, dict) and a.get("account_id") and a.get("current_balance_chf") is not None}
    today = getattr(led, "today", None)
    return {"items": items, "orders": orders, "balances": bal, "today": today.isoformat() if today else None}


def _sched_match(d: dict, idx: dict) -> str | None:
    """The scheduled item a result row / table row describes (same date, amount and payee), else None."""
    amt = next((d[k] for k in ("amount", "amount_chf") if isinstance(d.get(k), (int, float)) and not isinstance(d.get(k), bool)), None)
    when = next((d[k] for k in ("due_date", "date", "next_execution", "next_execution_date", "execution_date") if isinstance(d.get(k), str)), None)
    who = str(d.get("payee") or d.get("payee_name") or d.get("to") or d.get("label") or d.get("text") or "").lower()
    if amt is None or not when or not who:
        return None
    when = when[:10]
    for sid, u in idx["items"].items():
        if u["due_date"] == when and abs(abs(float(u.get("amount_chf") or u["amount"])) - abs(float(amt))) <= TOL \
                and (u.get("payee_name") or "\0").lower() in who:
            return sid
    for oid, o in idx["orders"].items():
        if (o.get("next_execution_date") or "") == when and abs(float(o["amount"]) - abs(float(amt))) <= TOL and (o.get("payee_name") or "\0").lower() in who:
            return oid
    return None


def _sched_amount(sid: str, idx: dict) -> float:
    u = idx["items"].get(sid) or idx["orders"].get(sid) or {}
    return abs(float(u.get("amount_chf") or u.get("amount") or 0))


BAL_KEY = re.compile(r"^(balance|balance_today|current_balance|current_balance_chf|balance_now|start_balance)$")


def tag_scheduled(blocks: list[dict]) -> None:
    """Table/calendar rows that are scheduled payments get `_sched_ids` (the «Show» link opens the scheduled item)."""
    idx = SCHED.get()
    if not idx or not idx["items"]:
        return
    for b in blocks or []:
        spec = b.get("spec") if isinstance(b.get("spec"), dict) else {}
        for key in ("rows", "data", "items"):
            for row in spec.get(key) or []:
                if isinstance(row, dict) and not row.get("_sched_ids") and (sid := _sched_match(row, idx)):
                    row["_sched_ids"] = [sid]


def sched_evidence(results: list, blocks: list[dict]) -> list[dict]:
    """Evidence for figures of scheduled payments: single items, sums of the items listed together (totals), the account
    balance a result names next to them («balance today») and balance minus the listed items («… remain»)."""
    idx = SCHED.get()
    if not idx or not (idx["items"] or idx["orders"]):
        return []
    out: list[dict] = []

    def walk(obj, depth=0):
        if depth > 6:
            return []
        if isinstance(obj, list):
            got = []
            for x in obj:
                got += walk(x, depth + 1)
            return got
        if not isinstance(obj, dict):
            return []
        sid = obj.get("_sched_ids", [None])[0] if isinstance(obj.get("_sched_ids"), list) and obj["_sched_ids"] else _sched_match(obj, idx)
        if sid:
            out.append({"value": _sched_amount(sid, idx), "kind": "scheduled", "ids": [sid],
                        "label": str(obj.get("payee") or obj.get("payee_name") or obj.get("label") or "")[:80]})
            return [sid]
        mine: list[str] = []
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                mine += walk(v, depth + 1)
        mine = list(dict.fromkeys(mine))
        if mine:
            total = round(sum(_sched_amount(s, idx) for s in mine), 2)
            if len(mine) > 1:
                out.append({"value": total, "kind": "scheduled", "ids": mine, "label": f"{len(mine)} scheduled payments"})
            acc = next(((aid, b, n) for k, v in obj.items() if BAL_KEY.match(str(k)) and isinstance(v, (int, float))
                        for aid, (b, n) in idx["balances"].items() if abs(b - float(v)) <= TOL), None)
            if acc:
                aid, b, name = acc
                out.append({"value": b, "kind": "balance", "account_id": aid, "account": name, "as_of": idx["today"], "ids": []})
                out.append({"value": round(b - total, 2), "kind": "computation", "ids": mine, "account_id": aid, "account": name,
                            "as_of": idx["today"], "balance": b, "total": total,
                            "parts": [{"id": s, "amount": _sched_amount(s, idx)} for s in mine]})
        return mine

    for _, r in results or []:
        walk(r)
    for b in blocks or []:
        if isinstance(b.get("spec"), dict):
            walk(b["spec"])
    return out


def scheduled_details(led, ids: list[str]) -> list[dict]:
    """The source records behind scheduled-payment IDs (for the popover): payee, date, amount, type, message/reference,
    account, recurrence (from the standing order when the item is one)."""
    idx = scheduled_index(led)
    so_by_id = {o["standing_order_id"]: o for o in idx["orders"].values()}
    out = []
    for sid in ids:
        u = idx["items"].get(sid)
        o = idx["orders"].get(sid) or (so_by_id.get(u.get("source_id")) if u else None)
        if not u and not o:
            continue
        src = u or {}
        acc_id = src.get("debit_account_id") or (o or {}).get("debit_account_id")
        acc = idx["balances"].get(acc_id, (None, acc_id))[1]
        typ = src.get("type") or ("standing_order" if o else "")
        rec = None
        if o:
            rec = {"frequency": o.get("frequency"), "day": o.get("day"), "start_date": o.get("start_date"), "end_date": o.get("end_date") or None,
                   "next_execution": o.get("next_execution_date")}
        out.append({"id": sid, "payee": src.get("payee_name") or (o or {}).get("payee_name"),
                    "date": src.get("due_date") or (o or {}).get("next_execution_date"),
                    "amount": -abs(float(src.get("amount_chf") or src.get("amount") or (o or {}).get("amount") or 0)),
                    "currency": src.get("currency") or (o or {}).get("currency") or "CHF",
                    "type": typ, "type_label": TYPE_LABEL.get(typ, typ.replace("_", " ")),
                    "message": src.get("description") or (o or {}).get("message") or "",
                    "reference": src.get("reference") or src.get("qr_reference") or None,
                    "payee_iban": (o or {}).get("payee_iban") or src.get("payee_iban") or src.get("creditor_iban") or None,
                    "account_id": acc_id, "account": acc, "source_id": src.get("source_id") or (o or {}).get("standing_order_id"),
                    "recurrence": rec,
                    "path": "/standing-orders" if o else "/payments"})
    out.sort(key=lambda x: x["date"] or "")
    return out


TYPE_LABEL = {"standing_order": "Standing order", "ebill": "eBill", "qr_bill": "QR bill", "direct_debit": "Direct debit (LSV)",
              "lsv": "Direct debit (LSV)", "payment": "Scheduled payment", "scheduled_payment": "Scheduled payment"}


# an amount: «CHF 10'381.66», «10'381.66 CHF», «1'200», «45.50», «-300.00»
FIG_RE = re.compile(r"(?<![\w.'’])(-|−)?\d{1,3}(?:['’]\d{3})+(?:\.\d{1,2})?(?![\d'’]|\.\d)|(?<![\w.'’])(-|−)?\d+\.\d{1,2}(?![\d'’]|\.\d)|(?<![\w.'’])(-|−)?\d+(?![\d'’.]|\.\d)")
CHF_NEAR = re.compile(r"(?:CHF|Fr\.|SFr\.?)\s*$", re.I)
CHF_AFTER = re.compile(r"^\s*(?:CHF|Fr\.|francs?|Franken|franchi)\b", re.I)


def figures(text: str) -> list[dict]:
    """Amount-like figures with their position: decimals/thousand separators always, plain integers only next to CHF.
    Dates are masked first (same length, so positions stay)."""
    masked = L.DATE_RE.sub(lambda m: " " * len(m.group(0)), text or "")
    out = []
    for m in FIG_RE.finditer(masked):
        raw = m.group(0)
        plain_int = re.fullmatch(r"[-−]?\d+", raw) is not None
        chf = bool(CHF_NEAR.search(masked[max(0, m.start() - 6):m.start()]) or CHF_AFTER.search(masked[m.end():m.end() + 10]))
        if plain_int and not chf:
            continue
        try:
            v = float(raw.replace("'", "").replace("’", "").replace("−", "-"))
        except ValueError:
            continue
        if v == 0 and not chf:
            continue
        # the visible text includes the CHF prefix when it is right before the number
        start = m.start()
        pre = re.search(r"(?:CHF|Fr\.|SFr\.?)\s*$", text[max(0, start - 6):start], re.I)
        if pre:
            start -= len(pre.group(0))
        out.append({"start": start, "end": m.end(), "text": text[start:m.end()], "value": v, "chf": chf})
    return out


def _ids(d: dict) -> list[str]:
    for k in ID_KEYS:
        v = d.get(k)
        if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
            return v
    links = LINKS.get() or {}
    for k in ("id", "booking_id"):
        if isinstance(d.get(k), str) and d[k] in links:
            return links[d[k]]
    return []


def _nums(d: dict):
    for k, v in d.items():
        if k in SKIP_KEYS or k in ID_KEYS:
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            yield k, float(v)


def _walk(obj, inherited: list[str], label: str, out: list, depth=0):
    """Collect (value, ids, label) from nested dicts: a dict's numbers belong to its own ids, else to the parent's."""
    if depth > 6:
        return
    if isinstance(obj, dict):
        own = _ids(obj) or inherited
        lab = str(obj.get("label") or obj.get("key") or obj.get("name") or obj.get("category") or obj.get("month")
                  or obj.get("text") or obj.get("payee_name") or obj.get("title") or label)
        if own:
            for k, v in _nums(obj):
                out.append((v, own, lab))
        for k, v in obj.items():
            if k in ID_KEYS:
                continue
            if isinstance(v, (dict, list)):
                _walk(v, own if k in ("_result", "spec") else [], lab, out, depth + 1)
    elif isinstance(obj, list):
        for x in obj:
            _walk(x, inherited if not isinstance(x, dict) else [], label, out, depth + 1)


def block_evidence(blocks: list[dict]) -> list[tuple[float, list[str], str]]:
    """Most specific first: chart points / table rows, then KPI values, then block totals."""
    fine, coarse = [], []
    for b in blocks or []:
        spec = b.get("spec") if isinstance(b.get("spec"), dict) else {}
        for key in ("data", "rows", "points", "items", "evidence"):
            for row in spec.get(key) or []:
                if isinstance(row, dict) and _ids(row):
                    for _, v in _nums(row):
                        fine.append((v, _ids(row), str(row.get("label") or row.get("key") or row.get("text") or b.get("title") or "")))
        bids = (b.get("booking_ids") or []) + (b.get("card_transaction_ids") or [])
        if bids:
            for sub in ("footer", "total", "summary"):
                if isinstance(spec.get(sub), dict):
                    for _, v in _nums(spec[sub]):
                        coarse.append((v, bids, str(b.get("title") or "")))
            for _, v in _nums(spec):
                coarse.append((v, bids, str(b.get("title") or "")))
            res = b.get("_result") if isinstance(b.get("_result"), dict) else {}
            for _, v in _nums(res):
                coarse.append((v, bids, str(b.get("title") or "")))
    return fine + coarse


def result_evidence(results: list) -> list[tuple[float, list[str], str]]:
    out: list = []
    for name, r in results or []:
        if name == "read_document":
            continue
        _walk(r, [], name, out)
    return out


def _doc_lines(doc: dict) -> list[tuple[str, str, str, str]]:
    """(doc_id, document, section, line) for every passage line of the read document(s)."""
    out = []
    srcs = [doc] + [x for x in doc.get("other_excerpts") or [] if isinstance(x, dict)]
    for s in srcs:
        text = "\n".join(str(s.get(k) or "") for k in ("best_passage", "excerpt", "passages"))
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            m = re.match(r"\[section «([^»]*)»\]\s*(?:table row:\s*)?", line)
            out.append((str(s.get("doc_id") or doc.get("doc_id") or ""), str(s.get("document") or doc.get("document") or "document"),
                        m.group(1) if m else (doc.get("source_section") or ""), line[m.end():] if m else line))
    return out


def figure_links(reply: str, blocks: list[dict], results: list | None = None) -> list[dict]:
    try:
        tag_scheduled(blocks)
        sched_ev = sched_evidence(results or [], blocks)
    except Exception:   # never fail the links because of the scheduled payments
        sched_ev = []
    blocks_ev = block_evidence(blocks)
    res_ev = result_evidence(results or [])
    docs = [r for n, r in (results or []) if n == "read_document" and isinstance(r, dict) and "error" not in r]
    doc_lines = [ln for d in docs for ln in _doc_lines(d)]
    links = []
    idx = SCHED.get() or {"items": {}, "orders": {}}

    def near(e, f) -> bool:   # the figure is written next to the scheduled item's payee or date
        win = (reply or "")[max(0, f["start"] - 120):f["start"]].lower()
        for sid in e["ids"][:1]:
            u = idx["items"].get(sid) or idx["orders"].get(sid) or {}
            d = str(u.get("due_date") or u.get("next_execution_date") or "")
            if (u.get("payee_name") or "\0").lower() in win or (d and f"{d[8:10]}.{d[5:7]}.{d[:4]}" in win):
                return True
        return False

    for f in figures(reply):
        v = abs(f["value"])
        first = next((e for e in sched_ev if abs(abs(e["value"]) - v) <= TOL and (e["kind"] != "scheduled" or len(e["ids"]) > 1 or near(e, f))), None)
        if first:
            links.append({"text": f["text"], "value": f["value"], "start": f["start"], "end": f["end"],
                          **{k: x for k, x in first.items() if k not in ("value", "kind")}, "source": first["kind"]})
            continue
        hit = next((e for e in blocks_ev + res_ev if abs(abs(e[0]) - v) <= TOL and e[1]), None)
        if hit:
            ids = list(dict.fromkeys(hit[1]))
            links.append({"text": f["text"], "value": f["value"], "start": f["start"], "end": f["end"],
                          "ids": ids, "source": "bookings", "label": hit[2][:80]})
            continue
        sh = next((e for e in sched_ev if abs(abs(e["value"]) - v) <= TOL), None)
        if sh:
            links.append({"text": f["text"], "value": f["value"], "start": f["start"], "end": f["end"],
                          **{k: x for k, x in sh.items() if k not in ("value", "kind")}, "source": sh["kind"]})
            continue
        for doc_id, name, section, line in doc_lines:
            if any(abs(abs(n) - v) <= TOL for n in L.numbers(line)):
                links.append({"text": f["text"], "value": f["value"], "start": f["start"], "end": f["end"], "ids": [],
                              "source": "document", "doc_id": doc_id, "document": name, "section": section, "passage": line[:300]})
                break
    return links
