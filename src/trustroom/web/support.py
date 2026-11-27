"""Serve account alerts, saved conversations, the local audit view and voice transcription."""

from __future__ import annotations

import datetime as dt
import os

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from trustroom.assistant import guardrails as G
from trustroom.banking import analytics as A, trace
from trustroom.persistence import store

from .sessions import authenticated_customer, authorized_ledger


router = APIRouter()


class CtxRequest(BaseModel):
    context: dict
    conversation_id: int | None = None


def _ch(n: float) -> str:
    return f"{float(n):,.2f}".replace(",", "'")


<<<<<<< HEAD
@router.post("/api/suggestions")
async def suggestions(req: CtxRequest) -> dict:
    """Up to 4 starter questions for the welcome screen, chosen in code from what the signed-in customer actually has
    (a mortgage, savings goals, a credit card, regular income that is late, a tight month), not from who they are."""
    token = req.context.get("access_token")
    await authenticated_customer(token)
    led = await authorized_ledger(token, req.context)
    out = []
    for m in A.missing_income(led)[:1]:   # same wording as the alert, naming the payer from the customer's bookings
        out.append(f"Has the payment from {m['source']} arrived this month?")
    main = led.main_account()
    due = sum(float(u.get("amount_chf") or u.get("amount") or 0) for u in led.upcoming
              if led.today.isoformat() <= u.get("due_date", "") <= (led.today + dt.timedelta(days=30)).isoformat())
    if due and due >= 0.6 * float(main.get("current_balance_chf") or 0):
        out.append("Will my money last until the next salary?")
    if led.loans:
        out += ["When does my next mortgage tranche mature?", f"How much mortgage interest did we pay in {led.today.year - 1}?"]
    if any(a.get("savings_goal") for a in led.accounts):
        out.append("Am I on track with my savings goals?")
    if any(e.type == "credit_card" for e in led.entries):
        out.append("Which of my subscriptions got more expensive?")
    out += ["Where did my money go last month?", "Which bills are due in the next 30 days?",
            "Show my income and spending for the last 6 months"]
    return {"questions": list(dict.fromkeys(out))[:4]}
=======
class TraceRequest(BaseModel):
    context: dict
    ids: list[str] = []


@router.post("/api/trace")
async def trace_items(req: TraceRequest) -> dict:
    """«Show transactions»: the exact items behind a result (account bookings and card purchases), their total and the
    e-banking pages that show them. Only IDs in the signed-in customer's own ledger are resolved."""
    token = req.context.get("access_token")
    await authenticated_customer(token)
    led = await authorized_ledger(token, req.context)
    return trace.items(led, [i for i in req.ids[:2000] if isinstance(i, str)])
>>>>>>> 37824ad (lukas transactios debit vs credit)


@router.post("/api/alerts")
async def alerts(req: CtxRequest) -> dict:
    """Up to 3 calm, proactive hints when the TrustRoom opens, computed in code (no LLM): regular income that has not
    arrived, balance going below zero before the next salary, bills due in the next 7 days."""
    token = req.context.get("access_token")
    await authenticated_customer(token)
    led = await authorized_ledger(token, req.context)
    out = []
    for m in A.missing_income(led)[:1]:
        out.append({"id": "missing-income", "level": "info" if m.get("late_but_within_usual_range") else "warn",
                    "title": f"{m['source']} has not arrived yet",
                    "text": f"Usually CHF {_ch(m['usual_amount'])} by day {m['usually_by_day']} of the month; last received {m['last_received']}.",
                    "question": f"Has the payment from {m['source']} arrived this month?", "booking_ids": m.get("ids", [])})
    try:
        f = A.liquidity_forecast(led, 45)
        neg = f.get("first_negative")
        if neg:
            out.append({"id": "below-zero", "level": "warn", "title": f"{f['account_name']} may go below zero",
                        "text": f"With your usual spending, expected around {neg['date']}. A few small steps can help.",
                        "question": "Will my money last until the next salary?", "booking_ids": f.get("daily_spending_ids", [])[:50]})
    except Exception:
        pass
    t7 = (led.today + dt.timedelta(days=7)).isoformat()
    due = [u for u in led.upcoming if led.today.isoformat() <= u["due_date"] <= t7]
    if due:
        tot = sum(A._c(float(u.get("amount_chf") or u["amount"])) for u in due)
        out.append({"id": "bills-due", "level": "info", "title": f"{len(due)} payment{'s' if len(due) != 1 else ''} due in the next 7 days",
                    "text": f"CHF {_ch(A._chf(tot))} in total, next: {due[0]['payee_name']} on {due[0]['due_date']}.",
                    "question": "Which payments are due in the next 7 days?", "booking_ids": []})
    return {"alerts": out[:3], "today": led.today.isoformat()}


@router.get("/api/guardrail-log")
async def guardrail_log(request: Request, limit: int = 50) -> dict:
    """Recent guardrail decisions (for the technical report / demo). Contains decision codes only."""
    if (request.client.host if request.client else "") .split(".")[0] not in ("127", "172", "::1", "localhost"):   # host or docker bridge
        raise HTTPException(403, "local only")
    return {"rules": G.RULES_DOC, "decisions": list(G.LOG)[-limit:]}


@router.post("/api/conversations")
async def conversations(req: CtxRequest) -> dict:
    cid = str((await authenticated_customer(req.context.get("access_token")))["customer_id"])
    if req.conversation_id:
        return {"conversation": store.get_conversation(cid, req.conversation_id)}
    return {"conversations": store.list_conversations(cid), "artifacts": store.list_artifacts(cid, limit=50)}


@router.post("/api/transcribe")
async def transcribe(request: Request):
    """Proxy the recorded clip to the self-hosted Whisper service (src/voice/stt_server.py)."""
    auth = request.headers.get("authorization", "")
    await authenticated_customer(auth.removeprefix("Bearer ") if auth.startswith("Bearer ") else None)
    stt_url = os.environ.get("STT_URL", "http://127.0.0.1:18030/transcribe")
    form = await request.form()
    up = form.get("audio")
    if up is None or not hasattr(up, "read"):
        raise HTTPException(400, "missing multipart field 'audio'")
    data = await up.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413, "Audio clip is too large.")
    files = {"audio": (up.filename or "audio.webm", data, up.content_type or "application/octet-stream")}
    # optional faster server first (e.g. a GPU Whisper), the local CPU container as fallback
    urls = [u for u in (os.environ.get("STT_FAST_URL"), stt_url) if u]
    r = None
    for i, url in enumerate(urls):
        try:
            async with httpx.AsyncClient(timeout=8 if i < len(urls) - 1 else 60) as client:
                r = await client.post(url, files=files)
            if r.status_code == 200:
                break
        except httpx.HTTPError:
            r = None
    if r is None:
        raise HTTPException(503, f"speech-to-text service unreachable at {stt_url}")
    if r.status_code != 200:
        raise HTTPException(r.status_code if r.status_code < 500 else 502, f"speech-to-text error: {r.text[:300]}")
    return r.json()
