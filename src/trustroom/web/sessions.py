"""Check bank sessions and load the current customer's authorized ledger."""

from __future__ import annotations

import httpx
from fastapi import HTTPException

from trustroom.banking.ledger import Ledger, customer_for, ledger_for
from trustroom.assistant.timing import stage
from trustroom.persistence import store


async def authenticated_customer(token) -> dict:
    if not isinstance(token, str) or not token.strip():
        raise HTTPException(401, "Bank session required.")
    try:
        customer = await customer_for(token)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            raise HTTPException(401, "Bank session expired. Sign in again.") from exc
        raise HTTPException(502, "Banking service unavailable.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Banking service unavailable.") from exc
    if not customer.get("customer_id"):
        raise HTTPException(401, "Bank session required.")
    return customer


async def authorized_ledger(token: str, context: dict) -> Ledger:
    try:
        with stage("ledger"):
            led = await ledger_for(token, context.get("today"))
    except ValueError as exc:
        raise HTTPException(400, "Invalid banking date.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Banking data unavailable.") from exc
    store.apply_overrides(led)
    return led
