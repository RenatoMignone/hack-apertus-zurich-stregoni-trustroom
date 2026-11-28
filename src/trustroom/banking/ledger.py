"""Customer ledger, read only through the provided banking API (never from the CSV fixtures).

One `Ledger` per access token: accounts, all bookings, credit-card purchases, upcoming payments,
standing orders, loans and the customer profile. Every entry keeps the IDs needed to link a figure back
to the movements in the e-banking (`/movements?ids=...`).

Credit-card purchases replace the monthly card settlement booking, so spending categories are real
merchants; each purchase links to the settlement booking it was paid with.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import time
from dataclasses import dataclass, field

import httpx

from .core import categorize

BANKING_API_URL = os.getenv("BANKING_API_URL", "http://localhost:8000/api")
CACHE_SECONDS = 60

# Categories that move money between the customer's own pots: never counted as income or spending.
TRANSFER_CATS = {"Sparen & Übertrag"}


@dataclass
class Entry:
    id: str                 # booking ID, or card transaction ID for credit-card purchases
    link_ids: list[str]     # the IDs behind this entry: its own booking or card transaction ID (never the card bill)
    date: str
    amount: float           # CHF, negative = money out
    text: str
    counterparty: str
    account: str
    type: str
    category: str
    own_transfer: bool
    card_id: str = ""        # credit-card purchases: the card, its statement and the account booking that settled it
    statement_id: str = ""
    settlement_id: str = ""
    statement: str = ""     # card purchases: the card statement (STMT-YYYY-MM) they were settled with
    country: str = ""       # card purchases: merchant country (ISO 3166-1 alpha-2) from the card transaction
    currency: str = ""      # original currency of a card purchase / foreign booking ("" = CHF booking)
    balance: float | None = None   # account bookings: balance after this booking (API `balance_after`)

    def brief(self) -> dict:
        return {"id": self.id, "date": self.date, "amount": self.amount, "text": self.text[:70],
                "counterparty": self.counterparty, "category": self.category}


@dataclass
class Ledger:
    today: dt.date
    customer: dict
    accounts: list[dict]
    entries: list[Entry]
    upcoming: list[dict]
    standing_orders: list[dict]
    loans: list[dict]
    own_ibans: set[str] = field(default_factory=set)
    portfolio: dict = field(default_factory=dict)   # depot summary (GET /portfolio): total_value_chf, as_of

    def account(self, account_id: str) -> dict | None:
        return next((a for a in self.accounts if a["account_id"] == account_id), None)

    def main_account(self) -> dict:
        """The everyday account: where the salary arrives, else the first current account."""
        salary = [e.account for e in self.entries if e.type == "salary"]
        if salary:
            return self.account(max(set(salary), key=salary.count))
        return next((a for a in self.accounts if a["type"] == "current"), self.accounts[0])


async def _get(http: httpx.AsyncClient, path: str, **params) -> dict:
    r = await http.get(path, params={k: v for k, v in params.items() if v is not None})
    r.raise_for_status()
    return r.json()


_system_today: tuple[float, str] | None = None


async def bank_today(http: httpx.AsyncClient | None = None) -> str:
    """The demo «today» from GET /system/info (a public endpoint), never the computer's clock. Cached for CACHE_SECONDS."""
    global _system_today
    if _system_today and time.time() - _system_today[0] < CACHE_SECONDS:
        return _system_today[1]
    if http is None:
        async with httpx.AsyncClient(base_url=BANKING_API_URL, timeout=15) as client:
            info = await _get(client, "/system/info")
    else:
        info = await _get(http, "/system/info")
    _system_today = (time.time(), str(info["today"])[:10])
    return _system_today[1]


async def customer_for(token: str) -> dict:
    """Check the current session without loading the customer's financial history."""
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=15) as http:
        return await _get(http, "/customer")


async def _all(http: httpx.AsyncClient, path: str, **params) -> list[dict]:
    items, offset = [], 0
    while True:
        page = await _get(http, path, limit=500, offset=offset, **params)
        batch = page.get("items", [])
        items += batch
        offset += len(batch)
        if not batch or offset >= page.get("total", offset):
            return items


async def load(token: str, today: str | None = None) -> Ledger:
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers=headers, timeout=30) as http:
        today = today or await bank_today(http)   # the e-banking normally passes it; else the bank's demo date
        customer, accounts, bookings, cards, upcoming, standing, loans, portfolio = await asyncio.gather(
            _get(http, "/customer"), _get(http, "/accounts"), _all(http, "/bookings"), _get(http, "/cards"),
            _get(http, "/upcoming-payments"), _get(http, "/standing-orders"), _get(http, "/loans"), _get(http, "/portfolio"))
        settlements = {}  # (card_id, statement_id) -> settlement booking ID
        for b in bookings:
            if b["transaction_type"] == "card_settlement" and b.get("reference"):
                settlements[(b["card_id"], b["reference"])] = b["booking_id"]
        settled_cards = {card for card, _ in settlements}
        card_tx = []
        for card in cards.get("items", []):
            if card["card_id"] in settled_cards:
                card_tx += [(card["card_id"], t) for t in await _all(http, f"/cards/{card['card_id']}/transactions")]

    accounts = accounts["items"]
    own_ibans = {a["iban"].replace(" ", "") for a in accounts if a.get("iban")}
    entries = []
    for b in bookings:
        if b["transaction_type"] == "card_settlement":
            continue  # replaced by the individual card purchases below
        iban = (b.get("counterparty_iban") or "").replace(" ", "")
        row = {"transaction_type": b["transaction_type"], "amount": b["amount"],
               "counterparty_name": b.get("counterparty_name") or "", "booking_text": b["booking_text"]}
        cat = categorize(row)
        # loan amortisation pays down a debt (it builds equity): not spending, like a transfer to savings
        own = (iban in own_ibans or b["transaction_type"] in ("account_transfer", "loan_amortisation")
               or cat in TRANSFER_CATS)
        entries.append(Entry(b["booking_id"], [b["booking_id"]], b["booking_date"], round(float(b["amount"]), 2),
                             b["booking_text"], b.get("counterparty_name") or "", b["account_id"],
                             b["transaction_type"], cat, own,
                             currency=b.get("original_currency") or "",
                             balance=float(b["balance_after"]) if b.get("balance_after") is not None else None))
    for card_id, t in card_tx:
        settle = settlements.get((card_id, t.get("statement_id")))
        row = {"transaction_type": "credit_card", "amount": -float(t["amount_chf"]),
               "counterparty_name": t.get("merchant_name") or "", "booking_text": "Kreditkarte " + t["merchant_text"]}
        # A card purchase counts on the day it was made (transaction_date), as on the card statement. The card
        # booking_date is 1-3 days later, so purchases at a month end would otherwise land in the next month.
        # The purchase keeps its own ID. The settlement booking (the monthly card bill) is kept apart: linking a
        # purchase to the bill would show the whole bill instead of the purchase (see banking/trace.py).
        entries.append(Entry(t["card_transaction_id"], [t["card_transaction_id"]], t.get("transaction_date") or t["booking_date"],
                             round(-float(t["amount_chf"]), 2), "Kreditkarte " + t["merchant_text"],
                             t.get("merchant_name") or "", card_id, "credit_card", categorize(row), False,
                             card_id=card_id, statement_id=t.get("statement_id") or "", settlement_id=settle or "", statement=t.get("statement_id") or "",
                             country=t.get("country") or "", currency=t.get("original_currency") or ""))
    entries.sort(key=lambda e: (e.date, e.id))
    try:   # payees the keyword rules do not know: Apertus picks the category (cached per customer, see categorizer.py)
        from .categorizer import refine
        await refine(str((customer or {}).get("customer_id") or ""), entries)
    except Exception as exc:   # never block the banking data on the model: the payments simply stay «Sonstiges»
        print(f"payee categorisation skipped: {type(exc).__name__}", flush=True)
    day = dt.date.fromisoformat(today)
    return Ledger(day, customer, accounts, entries, upcoming.get("items", []), standing.get("items", []),
                  loans.get("items", []), own_ibans, portfolio or {})


_cache: dict[str, tuple[float, Ledger]] = {}


async def ledger_for(token: str, today: str | None = None) -> Ledger:
    hit = _cache.get(token)
    if hit and time.time() - hit[0] < CACHE_SECONDS and (not today or hit[1].today.isoformat() == today):
        return hit[1]
    led = await load(token, today)
    _cache[token] = (time.time(), led)
    return led


def forget(token: str) -> None:
    """Drop the cached ledger, e.g. after a payment proposal or a demo reset."""
    _cache.pop(token, None)
