"""Traceability: from the IDs behind a result to the exact items, their total and the e-banking pages that show them.

A result can be built on two kinds of items, and the e-banking opens them in different places:
  account bookings        → /movements?ids=<booking IDs>                    (starter trustroom-panel-context.md §5)
  credit-card purchases   → /cards?card=<card>&statement=<statement ID>     (one link per card statement)
`/movements?ids=` cannot show card purchases, so card purchase IDs are never swapped for the card bill's booking:
every result keeps `booking_ids` (account bookings) and `card_transaction_ids` (card purchases) side by side.

Which list an ID belongs to comes from the customer's own ledger (the entry's type), never from the shape of the ID.
IDs that are not in this customer's ledger are never resolved (token scoping: only the customer's own data).
"""

from __future__ import annotations

from urllib.parse import quote, urlencode

from .ledger import Entry, Ledger

MAX_LINK_IDS = 200   # the TrustRoom UI and the e-banking movements filter use the same cap


def _index(led: Ledger) -> dict[str, Entry]:
    idx = getattr(led, "_trace_index", None)
    if idx is None or len(idx) != len(led.entries):
        idx = {e.id: e for e in led.entries}
        try:
            led._trace_index = idx   # cached on this ledger object (rebuilt when its entries change)
        except AttributeError:
            pass
    return idx


def is_card(e: Entry) -> bool:
    return bool(e.card_id)


def _unique(ids) -> list[str]:
    return list(dict.fromkeys(i for i in (ids or []) if isinstance(i, str) and i))


def split(led: Ledger, ids) -> tuple[list[str], list[str]]:
    """(account booking IDs, card transaction IDs). IDs unknown to the ledger stay in the booking list unchanged."""
    idx = _index(led)
    bookings, cards = [], []
    for i in _unique(ids):
        e = idx.get(i)
        (cards if e is not None and is_card(e) else bookings).append(i)
    return bookings, cards


def links(led: Ledger, ids) -> list[dict]:
    """«Open in e-banking» links: one for the account bookings, one per card statement of the card purchases."""
    idx = _index(led)
    bookings, cards = split(led, ids)
    out = []
    known = [i for i in bookings if i in idx]
    if known:
        shown = known[:MAX_LINK_IDS]
        out.append({"source": "account", "count": len(known), "ids": shown,
                    "label": f"{len(known)} account booking{'s' if len(known) != 1 else ''} in Movements",
                    "path": "/movements?ids=" + ",".join(quote(i, safe="") for i in shown)})
    groups: dict[tuple[str, str], list[str]] = {}
    for i in cards:
        e = idx[i]
        groups.setdefault((e.card_id, e.statement_id), []).append(i)
    for (card, statement), members in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        query = {"card": card, **({"statement": statement} if statement else {})}
        out.append({"source": "card", "card_id": card, "statement_id": statement, "count": len(members), "ids": members,
                    "label": f"{len(members)} card purchase{'s' if len(members) != 1 else ''} on statement {statement or card}",
                    "path": "/cards?" + urlencode(query)})
    return out


def items(led: Ledger, ids) -> dict:
    """The exact items behind a result: date, merchant/text, amount, source; their signed total and the links."""
    idx = _index(led)
    rows, unknown = [], []
    for i in _unique(ids):
        e = idx.get(i)
        if e is None:
            unknown.append(i)
            continue
        card = is_card(e)
        rows.append({"id": e.id, "date": e.date, "text": e.counterparty or e.text, "detail": e.text, "amount": e.amount,
                     "source": "card" if card else "account", "account": e.account,
                     **({"card_id": e.card_id, "statement_id": e.statement_id} if card else {})})
    rows.sort(key=lambda r: (r["date"], r["id"]))
    total = round(sum(round(r["amount"] * 100) for r in rows) / 100, 2)   # in centimes, like every other figure
    return {"items": rows, "count": len(rows), "total": total, "unknown_ids": len(unknown), "links": links(led, ids)}


def enrich(led: Ledger, block: dict) -> dict:
    """Give a result block both ID lists, at block level and for every chart point and table row, plus the e-banking
    links. Idempotent: running it twice gives the same block."""
    if not isinstance(block, dict):
        return block
    all_ids = _unique([*(block.get("booking_ids") or []), *(block.get("card_transaction_ids") or [])])
    block["booking_ids"], block["card_transaction_ids"] = split(led, all_ids)
    block["ebanking_links"] = links(led, all_ids)
    spec = block.get("spec")
    if isinstance(spec, dict):
        for d in spec.get("data") or []:
            if isinstance(d, dict) and (d.get("booking_ids") or d.get("card_transaction_ids")):
                d["booking_ids"], d["card_transaction_ids"] = split(
                    led, [*(d.get("booking_ids") or []), *(d.get("card_transaction_ids") or [])])
        for r in spec.get("rows") or []:
            if isinstance(r, dict) and (r.get("_booking_ids") or r.get("_card_transaction_ids")):
                r["_booking_ids"], r["_card_transaction_ids"] = split(
                    led, [*(r.get("_booking_ids") or []), *(r.get("_card_transaction_ids") or [])])
    return block
