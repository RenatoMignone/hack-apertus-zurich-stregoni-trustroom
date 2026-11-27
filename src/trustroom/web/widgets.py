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

from .html_widgets import VIEWS
from .sessions import authenticated_customer, authorized_ledger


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
    if b.get("view") in VIEWS:   # bills calendar, subscription tracker: an HTML tile drawn from the same spec
        html, height = VIEWS[b["view"]](spec)
        return {"format": "html", "created_by": "TrustRoom (Apertus)", "html": html, "height": height,
                "source": {"booking_ids": (b.get("booking_ids") or [])[:400]}}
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


# ------------------------------------------------------------------------------------------- dashboard layout
COLUMNS = 3          # the e-banking's dashboard grid (starter banking-frontend dashboardLayout.ts)
CREATED_BY = "TrustRoom (Apertus)"


def widget_size(kind: str | None, view: str | None, n_rows: int, n_cols: int = 0) -> tuple[int, int]:
    """(width, height) in grid cells. Everything is one column wide so the dashboard fills up as a tidy
    3-column grid (rows grow with their content); only tables with more than three columns take two.
    HTML views (calendar, tracker) span two or three rows."""
    if view in VIEWS:
        return 1, 3 if n_rows > 8 else 2
    return (2 if n_cols > 4 else 1), (2 if n_rows > 8 else 1)


def _stored_size(w: dict) -> tuple[int, int]:
    custom = w.get("custom") or {}
    if custom.get("format") == "html":
        return 1, max(1, min(3, -(-int(custom.get("height") or 300) // 280)))   # grid rows are at least 220 px
    spec = custom.get("spec") or {}
    return widget_size(spec.get("type"), None, len(spec.get("rows") or []), len(spec.get("columns") or []) + 1)


def _span(p: dict) -> tuple[int, int, int, int]:
    return p.get("col") or 0, p.get("row") or 0, p.get("width") or 1, p.get("height") or 1


def _overlaps(a: dict, b: dict) -> bool:
    ac, ar, aw, ah = _span(a)
    bc, br, bw, bh = _span(b)
    return ac < bc + bw and bc < ac + aw and ar < br + bh and br < ar + ah


def first_free(taken: list[dict], width: int, height: int) -> dict:
    """First free spot in reading order, like the e-banking's own firstFreePosition()."""
    width = max(1, min(width, COLUMNS))
    row = 0
    while True:
        for col in range(COLUMNS - width + 1):
            cand = {"col": col, "row": row, "width": width, "height": height}
            if not any(_overlaps(cand, t) for t in taken):
                return cand
        row += 1


async def tidy_layout(http: httpx.AsyncClient, dash: str, existing: list[dict]) -> list[dict]:
    """Lay out the TrustRoom's own widgets around the bank's widgets, which never move. The two permanent widgets
    get a row of their own right below the bank's widgets: the bills calendar two columns wide, the subscription
    tracker in the third column. All other TrustRoom widgets (in their current reading order) take the first free
    spots. Returns the occupied positions afterwards."""
    fixed = [w for w in existing if (w.get("custom") or {}).get("created_by") != CREATED_BY]
    ours = [w for w in existing if (w.get("custom") or {}).get("created_by") == CREATED_BY]
    taken = [w.get("position") or {} for w in fixed]
    placed: list[tuple[dict, dict]] = []
    perm = {(w.get("custom") or {}).get("prompt"): w for w in ours if (w.get("custom") or {}).get("prompt") in PERMANENT_PROMPTS}
    if perm:
        row = max((_span(p)[1] + _span(p)[3] for p in taken), default=0)
        height = max(_stored_size(w)[1] for w in perm.values())
        slots = [(0, 2), (2, 1)] if len(perm) == 2 else [(0, COLUMNS)]   # (col, width): calendar 2 wide, tracker 1
        for (col, width), prompt in zip(slots, [p for p in PERMANENT_PROMPTS if p in perm]):
            pos = {"col": col, "row": row, "width": width, "height": height}
            taken.append(pos)
            placed.append((perm[prompt], pos))
        # nothing else goes into that row: block it off for the other widgets
        taken.append({"col": 0, "row": row, "width": COLUMNS, "height": height})
    rest = sorted((w for w in ours if w not in perm.values()),
                  key=lambda w: (_span(w.get("position") or {})[1], _span(w.get("position") or {})[0]))
    for w in rest:
        pos = first_free(taken, *_stored_size(w))
        taken.append(pos)
        placed.append((w, pos))
    for w, pos in placed:
        if _span(pos) != _span(w.get("position") or {}):
            await http.patch(f"/dashboards/{quote(dash, safe='')}/widgets/{quote(w['id'], safe='')}", json={"position": pos})
    return taken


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
        same = next((w for w in existing if w.get("type") == "custom" and w.get("title") == b.get("title")
                     and (w.get("custom") or {}).get("prompt") not in PERMANENT_PROMPTS), None)
        if same:   # the same widget again (e.g. asked twice): update it in place instead of adding a copy
            response = await http.patch(f"/dashboards/{quote(dash, safe='')}/widgets/{quote(same['id'], safe='')}",
                                        json={"title": b.get("title"), "custom": body["custom"]})
            if not response.is_error:
                await tidy_layout(http, dash, [w if w is not same else {**same, "custom": body["custom"]} for w in existing])
                calls.set_widget(cid, b["id"], same["id"], dash)
                forget(token)
                return {"widget_id": same["id"], "dashboard_id": dash, "live": bool(key)}
        # tables and charts need room: two of the three dashboard columns. The TrustRoom's widgets are packed into the
        # grid below the bank's own widgets, each in the first free spot, so they sit side by side instead of stacking.
        width, height = _stored_size(body)
        taken = await tidy_layout(http, dash, existing)
        body["position"] = first_free(taken, width, height)
        response = await http.post(f"/dashboards/{quote(dash, safe='')}/widgets", json=body)
    if response.is_error:
        raise HTTPException(response.status_code, "The bank could not save this widget.")
    widget_id = response.json()["id"]
    calls.set_widget(cid, b["id"], widget_id, dash)
    store.add_artifact(cid, "widget", b.get("title"), widget_id, meta={"dashboard_id": dash, "live": bool(key)})
    forget(token)
    return {"widget_id": widget_id, "dashboard_id": dash, "live": bool(key)}


# ------------------------------------------------------------------------------------------- permanent widgets
# Always on the customer's default dashboard. Installed (or refreshed) whenever the TrustRoom gets the customer's
# context, and by src/scripts/setup_dashboards.py at demo start. Each is a live widget: the e-banking re-fetches it
# from /api/widget-data/{key} on every dashboard load, so it always shows the current bills and subscriptions.
PERMANENT = [  # (tool, args, title, marker stored in custom.prompt)
    ("bills_calendar", {"days": 30}, "Bills calendar", "TrustRoom permanent widget: bills due in the next 30 days as a calendar"),
    ("subscription_tracker", {}, "Subscription tracker", "TrustRoom permanent widget: subscriptions, price increases and total per month"),
]
PERMANENT_PROMPTS = [p[3] for p in PERMANENT]


class SetupRequest(BaseModel):
    context: dict


@router.post("/api/dashboard/setup")
async def setup_dashboard(req: SetupRequest) -> dict:
    token = req.context.get("access_token")
    cid = str((await authenticated_customer(token))["customer_id"])
    led = await authorized_ledger(token, req.context)
    base = public_base()
    async with _pin_lock, httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=20) as http:
        dashboards = await http.get("/dashboards")
        dashboards.raise_for_status()
        items = dashboards.json()["items"]
        dash = next((d["id"] for d in items if d.get("is_default")), items[0]["id"] if items else None)
        if not dash:
            raise HTTPException(404, "No dashboard.")
        path = f"/dashboards/{quote(dash, safe='')}/widgets"
        existing = (await http.get(path)).json().get("items", [])
        installed = []
        for tool, args, title, prompt in PERMANENT:
            _, bl = run_tool(led, tool, args)
            if not bl:
                continue
            block_id = f"permanent:{cid}:{tool}"
            if not calls.by_block(cid, block_id):
                calls.record(cid, None, tool, args, led.today.isoformat(), block={"id": block_id, "kind": bl[0]["kind"]}, index=0)
            key = calls.make_live(cid, block_id, token)   # also renews the stored token for the refresh endpoint
            custom = {**widget_custom(redact_block({**bl[0], "title": title})), "prompt": prompt,
                      "refresh": {"mode": "endpoint", "url": f"{base}/api/widget-data/{key}"}}   # no interval: on every load
            have = next((w for w in existing if (w.get("custom") or {}).get("prompt") == prompt), None)
            if have:
                r = await http.patch(f"{path}/{quote(have['id'], safe='')}", json={"title": title, "custom": custom})
                wid = have["id"]
                have["custom"] = custom
            else:
                r = await http.post(path, json={"type": "custom", "title": title, "custom": custom,
                                                 "position": first_free([w.get("position") or {} for w in existing], *_stored_size({"custom": custom}))})
                wid = r.json().get("id") if r.is_success else None
                if wid:
                    existing.append(r.json())
            if r.is_error or not wid:
                raise HTTPException(r.status_code, "The bank could not save the permanent widgets.")
            calls.set_widget(cid, block_id, wid, dash)
            installed.append(wid)
        await tidy_layout(http, dash, existing)
    forget(token)
    return {"dashboard_id": dash, "widgets": installed}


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
    return JSONResponse({k: custom[k] for k in ("format", "spec", "html", "height", "source") if k in custom}, headers=cors)
