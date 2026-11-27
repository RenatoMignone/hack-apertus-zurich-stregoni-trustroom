"""Apply confirmed dashboard previews and serve live widget refreshes."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from trustroom.assistant.guardrails import redact_block
from trustroom.assistant.output import PINNABLE_KINDS
from trustroom.banking.ledger import BANKING_API_URL, forget, ledger_for
from trustroom.persistence import calls, store
from trustroom.tools.execution import run_tool

from .sessions import authenticated_customer


router = APIRouter()
_pin_lock = asyncio.Lock()


class PinRequest(BaseModel):
    context: dict
    block_id: str
    live: bool = False   # «update monthly»: the e-banking refreshes the widget from /api/widget-data/{key}


def public_base() -> str:
    """Base URL the customer's browser can reach this service at (for the widget refresh URL)."""
    return os.getenv("TRUSTROOM_PUBLIC_URL", "http://localhost:3001").rstrip("/")


@router.post("/api/pin")
async def pin(req: PinRequest) -> dict:
    token = req.context.get("access_token")
    cid = str((await authenticated_customer(token))["customer_id"])
    async with _pin_lock:
        block = store.result_block(cid, req.block_id)
        if not block or not block.get("pinnable"):
            raise HTTPException(404, "Dashboard preview unavailable.")
        row = calls.by_block(cid, req.block_id)
        previous = calls.by_block(cid, block["update_from"]) if block.get("update_from") else None
        if row and row.get("widget_id"):
            # Retrying the same confirmation returns the existing widget. A customer may enable its monthly refresh.
            if req.live and not row.get("live_key"):
                return await update_widget(token, block, row, cid, public_base(), live=True)
            return {"widget_id": row["widget_id"], "dashboard_id": row["dashboard_id"], "live": bool(row.get("live_key"))}
        if previous:
            return await update_widget(token, block, previous, cid, public_base(), live=req.live)
        return await pin_block(token, cid, block, live=req.live, base_url=public_base())

def widget_custom(b: dict) -> dict:
    """The `custom` object of a dashboard widget for a result block (declarative spec + booking IDs)."""
    spec = dict(b.get("pin_spec") or b.get("spec") or {})   # daily chart: a declarative line spec for the dashboard
    if b.get("kind") == "forecast" and not b.get("pin_spec"):
        spec = {k: spec[k] for k in ("type", "title", "currency", "data", "footnote") if k in spec}
    if b.get("kind") not in PINNABLE_KINDS:
        raise HTTPException(400, "this block cannot be pinned")
    return {"format": "declarative", "created_by": "TrustRoom (Apertus)", "spec": spec,
            "source": {"booking_ids": (b.get("booking_ids") or [])[:400]}}


MONTH_SECONDS = 30 * 24 * 3600


async def update_widget(token: str, b: dict, row: dict, cid: str, base_url: str, *, live: bool) -> dict:
    """Apply the exact preview to the existing widget after the customer confirms."""
    if not row.get("widget_id") or not row.get("dashboard_id"):
        raise HTTPException(409, "The previous widget is unavailable.")
    custom = widget_custom(b)
    key = row.get("live_key") or (calls.make_live(cid, b["id"], token) if live else None)
    if key:
        custom["refresh"] = {"mode": "endpoint", "url": f"{base_url}/api/widget-data/{key}", "interval_seconds": MONTH_SECONDS}
    dash, widget_id = row["dashboard_id"], row["widget_id"]
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=20) as http:
        response = await http.patch(f"/dashboards/{quote(dash, safe='')}/widgets/{quote(widget_id, safe='')}",
                                    json={"title": b.get("title"), "custom": custom})
    if response.is_error:
        raise HTTPException(response.status_code, "The bank could not update this widget.")
    if row.get("live_key") and row["block_id"] != b["id"]:
        calls.transfer_live(row, b["id"])
    calls.set_widget(cid, b["id"], widget_id, dash)
    return {"widget_id": widget_id, "dashboard_id": dash, "live": bool(key)}


async def pin_block(token: str, cid: str, b: dict, *, live: bool, base_url: str) -> dict:
    body = {"type": "custom", "title": b.get("title"), "custom": widget_custom(b)}
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=20) as http:
        dashboards = await http.get("/dashboards")
        dashboards.raise_for_status()
        items = dashboards.json()["items"]
        dash = b.get("dashboard_id") or next((d["id"] for d in items if d.get("is_default")), items[0]["id"] if items else None)
        if not any(d["id"] == dash for d in items):
            raise HTTPException(404, "The dashboard is unavailable.")
        key = calls.make_live(cid, b["id"], token) if live else None
        if key:
            body["custom"]["refresh"] = {"mode": "endpoint", "url": f"{base_url}/api/widget-data/{key}", "interval_seconds": MONTH_SECONDS}
        existing = (await http.get(f"/dashboards/{quote(dash, safe='')}/widgets")).json().get("items", [])
        same = next((w for w in existing if w.get("type") == "custom" and w.get("title") == b.get("title")), None)
        if same:   # the same widget again (e.g. asked twice): update it in place instead of adding a copy
            response = await http.patch(f"/dashboards/{quote(dash, safe='')}/widgets/{quote(same['id'], safe='')}",
                                        json={"title": b.get("title"), "custom": body["custom"]})
            if not response.is_error:
                calls.set_widget(cid, b["id"], same["id"], dash)
                forget(token)
                return {"widget_id": same["id"], "dashboard_id": dash, "live": bool(key)}
        # tables and charts need room: two of the three dashboard columns, on a new row below the existing widgets
        kind = b.get("kind")
        rows = [((w.get("position") or {}).get("row") or 0) + ((w.get("position") or {}).get("height") or 1) for w in existing]
        width = 1 if kind == "kpi" else 2
        n_rows = len(((b.get("spec") or {}).get("rows")) or [])
        height = 1 if kind == "kpi" else (3 if n_rows > 8 else 2)
        body["position"] = {"col": 0, "row": max(rows, default=0), "width": width, "height": height}
        response = await http.post(f"/dashboards/{quote(dash, safe='')}/widgets", json=body)
    if response.is_error:
        raise HTTPException(response.status_code, "The bank could not save this widget.")
    widget_id = response.json()["id"]
    calls.set_widget(cid, b["id"], widget_id, dash)
    store.add_artifact(cid, "widget", b.get("title"), widget_id, meta={"dashboard_id": dash, "live": bool(key)})
    forget(token)
    return {"widget_id": widget_id, "dashboard_id": dash, "live": bool(key)}


# ------------------------------------------------------------------------------------------- live widgets
@router.get("/api/widget-data/{key}")
async def widget_data(key: str) -> JSONResponse:
    """Refresh endpoint of a pinned «update monthly» widget (custom-widgets.md §6). The e-banking calls it from the
    browser without a token; the unguessable key identifies one stored tool call. The block is recomputed in code from
    the customer's current bookings, with the period moved forward by the months elapsed since pinning."""
    cors = {"Access-Control-Allow-Origin": os.getenv("TRUSTROOM_BANK_ORIGIN", "http://localhost:8090"),
            "Cache-Control": "no-store"}
    row = calls.by_key(key)
    if not row or not row.get("live_token") or not row.get("widget_id"):
        return JSONResponse({"detail": "unknown widget"}, status_code=404, headers=cors)
    elapsed = dt.datetime.now() - dt.datetime.fromisoformat(row["created_at"])
    today = (dt.date.fromisoformat(row["today"]) + dt.timedelta(days=max(0, elapsed.days))) if row.get("today") else None
    try:
        forget(row["live_token"])
        led = await ledger_for(row["live_token"], today.isoformat() if today else None)
        store.apply_overrides(led)
        args = calls.shift_dates(row["args"], row.get("today"), led.today)
        _, bl = run_tool(led, row["tool"], args)
        same = [b for b in bl if b.get("kind") == row.get("block_kind")]
        b = bl[row["block_index"]] if row.get("block_index") is not None and row["block_index"] < len(bl) else (same[0] if same else None)
        if not b:
            raise ValueError("no block")
        custom = widget_custom(redact_block(b))
    except Exception:  # the e-banking then shows the stored version with «Live data unavailable»
        return JSONResponse({"detail": "Could not refresh this widget."}, status_code=502, headers=cors)
    return JSONResponse({"format": custom["format"], "spec": custom["spec"], "source": custom["source"]}, headers=cors)
