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
    return items


LINKS = contextvars.ContextVar("trustroom_turn_links", default=None)


def record(name: str, result, led=None) -> None:
    items = TURN.get()
    if items is not None and isinstance(result, dict):
        items.append((name, result))
        if led is not None and LINKS.get() is None:
            # single bookings in a tool result carry the entry ID; the e-banking opens them by their link IDs
            LINKS.set({e.id: e.link_ids for e in getattr(led, "entries", []) or [] if e.link_ids})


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
    blocks_ev = block_evidence(blocks)
    res_ev = result_evidence(results or [])
    docs = [r for n, r in (results or []) if n == "read_document" and isinstance(r, dict) and "error" not in r]
    doc_lines = [ln for d in docs for ln in _doc_lines(d)]
    links = []
    for f in figures(reply):
        v = abs(f["value"])
        hit = next((e for e in blocks_ev + res_ev if abs(abs(e[0]) - v) <= TOL and e[1]), None)
        if hit:
            ids = list(dict.fromkeys(hit[1]))
            links.append({"text": f["text"], "value": f["value"], "start": f["start"], "end": f["end"],
                          "ids": ids, "source": "bookings", "label": hit[2][:80]})
            continue
        for doc_id, name, section, line in doc_lines:
            if any(abs(abs(n) - v) <= TOL for n in L.numbers(line)):
                links.append({"text": f["text"], "value": f["value"], "start": f["start"], "end": f["end"], "ids": [],
                              "source": "document", "doc_id": doc_id, "document": name, "section": section, "passage": line[:300]})
                break
    return links
