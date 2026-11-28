"""Find recurring payment signals from the signed-in customer's bank records."""

from __future__ import annotations

import asyncio
import calendar
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import sha256
from statistics import median

import httpx

from .ledger import BANKING_API_URL, _all, _get


INCOMING = {"salary", "incoming_transfer", "standing_order"}
OUTGOING = {"domestic", "international", "standing_order", "direct_debit", "ebill", "qr_bill"}
CADENCES = ((1, 4), (3, 3), (12, 2))  # months between payments, minimum consecutive observations
PAYMENT_NOTICE_ID = re.compile(r"payment-([A-Za-z0-9_-]{1,64})-([0-9a-f]{32})")


@dataclass(frozen=True)
class Candidate:
    id: str
    kind: str
    counterparty: str
    expected_by: date
    last_booked: date
    cadence: int
    booking_ids: tuple[str, ...]


async def candidates_for(token: str, today: date) -> list[Candidate]:
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"},
                                 timeout=10) as client:
        bookings, upcoming, accounts = await asyncio.gather(
            _all(client, "/bookings", **{"from": (today - timedelta(days=1096)).isoformat(), "to": today.isoformat()}),
            _get(client, "/upcoming-payments"),
            _get(client, "/accounts"),
        )
    own_ibans = {_iban(row.get("iban")) for row in accounts["items"]} - {""}
    return candidates(today, bookings, upcoming["items"], own_ibans)


def _payment_notice(payment: dict) -> dict | None:
    iban = _iban(payment.get("payee_iban"))
    status = payment.get("status")
    if (payment.get("origin") != "user" or payment.get("payment_type") not in {"domestic", "qr_bill", "international"}
            or status not in {"pending", "completed"}
            or iban.startswith("CH") or not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", iban)):
        return None
    # The fixture can reuse a payment ID after deletion. Include its creation timestamp in the notice identity.
    payment_id = payment["payment_id"]
    fingerprint = sha256(f"{payment_id}\n{payment.get('created_at', '')}".encode()).hexdigest()[:32]
    return {"id": f"payment-{payment_id}-{fingerprint}", "source": "payment", "due": True,
            "title": "Payment to an account outside Switzerland",
            "text": f"{payment.get('payee_name') or 'Recipient'} · Destination country: {iban[:2]}. "
                    f"Payment status: {status}.",
            "payment_status": status}


async def payment_notices_for(token: str) -> list[dict]:
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"},
                                 timeout=5) as client:
        payments = await _all(client, "/payments")
    payments.sort(key=lambda payment: payment.get("created_at") or "", reverse=True)
    return [notice for payment in payments if (notice := _payment_notice(payment))]


async def payment_notice_exists(token: str, payment_id: str, notice_id: str) -> bool:
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"},
                                 timeout=5) as client:
        try:
            payment = await _get(client, f"/payments/{payment_id}")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return False
            raise
    notice = _payment_notice(payment)
    return notice is not None and notice["id"] == notice_id


def _iban(value: str | None) -> str:
    return "".join((value or "").split()).upper()


def _party(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _month(day: date) -> int:
    return day.year * 12 + day.month - 1


def _day(month: int, day: int) -> date:
    year, month_index = divmod(month, 12)
    return date(year, month_index + 1, min(day, calendar.monthrange(year, month_index + 1)[1]))


def candidates(today: date, bookings: list[dict], upcoming: list[dict], own_ibans: set[str]) -> list[Candidate]:
    groups = defaultdict(list)
    for record in bookings:
        party = _party(record.get("counterparty_name"))
        amount = record["amount"]
        kind = record["transaction_type"]
        booked = date.fromisoformat(record["booking_date"])
        if not party or not amount or booked > today or _iban(record.get("counterparty_iban")) in own_ibans:
            continue
        if kind in (INCOMING if amount > 0 else OUTGOING):
            groups[(record["account_id"], party, amount > 0)].append((booked, record))

    scheduled = {(row["debit_account_id"], _party(row["payee_name"])) for row in upcoming}
    out = []
    for (account, party, incoming), rows in groups.items():
        if not incoming and (account, party) in scheduled:
            continue
        rows.sort(key=lambda item: item[0], reverse=True)
        months = [_month(day) for day, _ in rows]
        for cadence, minimum in CADENCES:
            if len(rows) < minimum or months[:minimum] != [months[0] - i * cadence for i in range(minimum)]:
                continue
            if len(months) > minimum and months[minimum] == months[minimum - 1]:
                continue  # multiple bookings in one observation period are ambiguous
            sample = rows[:minimum]
            days = [day.day for day, _ in sample]
            amounts = [abs(row["amount"]) for _, row in sample]
            expected_month = months[0] + cadence
            deadline = _day(expected_month, max(days))
            usual_kind = Counter(row["transaction_type"] for _, row in sample).most_common(1)[0][0]
            if not incoming and (max(days) - min(days) > 10 or max(amounts) > median(amounts) * 1.25
                                 or min(amounts) < median(amounts) * 0.75):
                continue
            if incoming:
                kind = "missing_salary" if usual_kind == "salary" else "missing_income"
            else:
                kind = "external_debit" if usual_kind == "direct_debit" else "missing_transfer"
            if kind == "external_debit":
                if not today - timedelta(days=7) <= deadline <= today + timedelta(days=7):
                    continue
            elif not deadline + timedelta(days=2) <= today <= deadline + timedelta(days=min(28, cadence * 27)):
                continue
            identifier = sha256(f"{account}\n{party}\n{incoming}\n{expected_month}".encode()).hexdigest()[:32]
            out.append(Candidate(identifier, kind, rows[0][1]["counterparty_name"], deadline, rows[0][0],
                                 cadence, tuple(row["booking_id"] for _, row in sample)))
            break

    return sorted(out, key=lambda item: (item.kind == "external_debit", item.kind == "missing_transfer",
                                         item.expected_by, item.id))
