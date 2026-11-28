"""The authenticated in-bank reminder inbox and unread notifications."""

from __future__ import annotations

import asyncio
import re
from datetime import date
from typing import Literal

import httpx
from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, Field

from trustroom.assistant.reminders import prioritize
from trustroom.banking.ledger import bank_today
from trustroom.banking.reminders import Candidate, PAYMENT_NOTICE_ID, candidates_for, payment_notice_exists, payment_notices_for
from trustroom.persistence import store

from .sessions import authenticated_customer


router = APIRouter(prefix="/api/reminders")


class ReminderRequest(BaseModel):
    title: str = Field(min_length=1, max_length=140)
    due_date: date


class InboxAction(BaseModel):
    action: Literal["read", "dismiss"]


async def _session(authorization: str) -> tuple[str, str]:
    scheme, _, token = authorization.partition(" ")
    token = token.strip() if scheme.lower() == "bearer" else ""
    customer = await authenticated_customer(token)
    return token, str(customer["customer_id"])


async def _today() -> date:
    try:
        return date.fromisoformat(await bank_today())
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise HTTPException(502, "Banking date unavailable.") from exc


def _suggestion(candidate: Candidate, read: bool) -> dict:
    counterparty = candidate.counterparty
    frequency = {1: "monthly", 3: "quarterly", 12: "yearly"}[candidate.cadence]
    if candidate.kind == "external_debit":
        title = f"Check a possible debit from {counterparty}"
        text = f"Past {frequency} debits suggest one around {candidate.expected_by:%d %b}. This is a historical pattern."
    elif candidate.kind == "missing_transfer":
        title = f"Check your usual payment to {counterparty}"
        text = f"We found no matching booking after the usual {frequency} payment window."
    else:
        label = "salary" if candidate.kind == "missing_salary" else "regular payment"
        title = f"Check your {label} from {counterparty}"
        text = f"We found no matching credit after the usual {frequency} payment window."
    return {"id": f"suggested-{candidate.id}", "source": "suggested", "title": title,
            "text": f"{text} Last matching booking: {candidate.last_booked:%d %b %Y}.",
            "booking_ids": candidate.booking_ids, "read": read, "due": True}


@router.get("")
async def inbox(response: Response, authorization: str = Header(default="")) -> dict:
    token, customer_id = await _session(authorization)
    today = await _today()
    response.headers["Cache-Control"] = "no-store"
    states = store.reminder_suggestion_states(customer_id)

    async def suggestions() -> tuple[list[Candidate], bool]:
        try:
            candidates = await candidates_for(token, today)
        except httpx.HTTPError:
            return [], False
        return await prioritize([candidate for candidate in candidates if not states.get(candidate.id)], today), True

    async def payments() -> list[dict] | None:
        try:
            return await payment_notices_for(token)
        except httpx.HTTPError:
            return None

    (selected, suggestions_available), notices = await asyncio.gather(suggestions(), payments())
    # Read fresh state in case another tab dismissed an item during the upstream calls.
    states = store.reminder_suggestion_states(customer_id)
    manual = [{"id": f"manual-{row['id']}", "source": "manual", "title": row["title"],
               "due_date": row["due_date"], "due": row["due_date"] <= today.isoformat(), "read": row["read_at"] is not None}
              for row in store.list_reminders(customer_id)]
    items = [{**notice, "read": notice["id"] in states} for notice in notices or [] if not states.get(notice["id"])]
    items += [_suggestion(c, c.id in states) for c in selected if not states.get(c.id)] + manual
    return {"today": today, "items": items, "unread": sum(item["due"] and not item["read"] for item in items),
            "suggestions_available": suggestions_available, "payment_notices_available": notices is not None}


@router.post("", status_code=201)
async def create_reminder(req: ReminderRequest, authorization: str = Header(default="")) -> dict:
    _, customer_id = await _session(authorization)
    title = req.title.strip()
    if not title:
        raise HTTPException(422, "Enter a reminder title.")
    if req.due_date < await _today():
        raise HTTPException(422, "Choose today or a later date.")
    return {"id": f"manual-{store.add_reminder(customer_id, title, req.due_date.isoformat())}"}


@router.patch("/{item_id}", status_code=204)
async def update_item(item_id: str, req: InboxAction, authorization: str = Header(default="")) -> Response:
    token, customer_id = await _session(authorization)
    if match := re.fullmatch(r"manual-([1-9][0-9]{0,17})", item_id):
        reminder_id = int(match.group(1))
        changed = (store.remove_reminder if req.action == "dismiss" else store.mark_reminder_read)(customer_id, reminder_id)
        if changed:
            return Response(status_code=204)
    if match := PAYMENT_NOTICE_ID.fullmatch(item_id):
        try:
            if await payment_notice_exists(token, match.group(1), item_id):
                store.mark_reminder_suggestion(customer_id, item_id, dismiss=req.action == "dismiss")
                return Response(status_code=204)
        except httpx.HTTPError as exc:
            raise HTTPException(502, "Banking data unavailable.") from exc
    elif match := re.fullmatch(r"suggested-([0-9a-f]{32})", item_id):
        suggestion_id = match.group(1)
        try:
            available = await candidates_for(token, await _today())
        except httpx.HTTPError as exc:
            raise HTTPException(502, "Banking data unavailable.") from exc
        if any(candidate.id == suggestion_id for candidate in available):
            store.mark_reminder_suggestion(customer_id, suggestion_id, dismiss=req.action == "dismiss")
            return Response(status_code=204)
    raise HTTPException(404, "Reminder unavailable.")
