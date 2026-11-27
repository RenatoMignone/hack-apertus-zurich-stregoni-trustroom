"""TrustRoom backend (team Stregoni).

    browser (static/index.html, iframe in the e-banking)
        │  POST /api/chat {messages, context}
        ▼
    this app ──► Apertus v1.5 (OpenAI-compatible): plans, picks tools, phrases the answer
        │  tools run HERE, in code, on the customer's data from the banking API (ledger.py, analytics.py)
        │  every figure carries the booking IDs it comes from → charts/tables link to /movements?ids=…
        └──► output guard: any number in the answer that is not in a tool result or the question is blocked

The model never adds up amounts. Configuration via environment variables:
  LLM_BASE_URL, LLM_API_KEY, LLM_NAME   (dev: Apertus 8B + TrustRoom LoRA on our own GPU, via SSH tunnel)
  BANKING_API_URL                        (default http://localhost:8000/api)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from openai import AsyncOpenAI, OpenAIError
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from trustroom import core as L
from trustroom import period as P  # noqa: E402  (categories, base tools, number guard)
from trustroom import analytics as A  # noqa: E402
from trustroom import store  # noqa: E402
from trustroom import guardrails as G  # noqa: E402
from trustroom import calls  # noqa: E402
from trustroom.ledger import BANKING_API_URL, Ledger, forget, ledger_for  # noqa: E402

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://127.0.0.1:18020/v1")
LLM_API_KEY = os.getenv("LLM_API_KEY", "none")
LLM_NAME = os.getenv("LLM_NAME", "trustroom")
MAX_ROUNDS = 5
STATIC = Path(__file__).parent / "static"

app = FastAPI(title="TrustRoom Stregoni")
from fastapi.staticfiles import StaticFiles  # noqa: E402
if (STATIC / "fixtures").is_dir():
    app.mount("/fixtures", StaticFiles(directory=STATIC / "fixtures"), name="fixtures")
from trustroom import tax_export  # noqa: E402
app.include_router(tax_export.router)
from trustroom import documents  # noqa: E402
app.include_router(documents.router)
llm = AsyncOpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, timeout=90)


class ChatRequest(BaseModel):
    messages: list[dict]
    context: dict
    conversation_id: int | None = None
    refine_block_id: str | None = None   # set by the «Refine» button of a result card


class CtxRequest(BaseModel):
    context: dict
    conversation_id: int | None = None


class PinRequest(BaseModel):
    context: dict
    block: dict
    live: bool = False   # «update monthly»: the e-banking refreshes the widget from /api/widget-data/{key}


# ------------------------------------------------------------------------------------------- tools
def _p(desc: str, props: dict, required: list[str] | None = None) -> dict:
    return {"description": desc, "parameters": {"type": "object", "properties": props, **({"required": required} if required else {})}}


DATE = {"type": "string", "description": "YYYY-MM-DD"}
TOOL_DEFS = {
    **{t["function"]["name"]: {"description": t["function"]["description"], "parameters": t["function"]["parameters"]}
       for t in L.TOOLS if t["function"]["name"] in ("search_bookings", "aggregate_bookings", "get_accounts", "get_upcoming_payments", "get_standing_orders", "get_loans", "create_widget")},
    "cashflow_overview": _p("Income, spending and what was left over per month for the last N full months (own transfers excluded). Use for «am I saving?», «how much did I save», monthly overview. Shows a bar chart.",
                            {"months": {"type": "integer", "description": "number of full months, default 6"}}),
    "spending_by_category": _p("Spending per category in a period, as a donut chart. Use for «where does my money go», «what did I spend on».",
                               {"date_from": DATE, "date_to": DATE}, ["date_from", "date_to"]),
    "recurring_payments": _p("Subscriptions and other payments that recur every month (rent, insurance, phone, streaming…), with a hint when several telecom providers are paid. Use for subscriptions and saving tips.",
                             {"months": {"type": "integer", "description": "look-back window, default 6"}}),
    "liquidity_forecast": _p("Balance forecast of the everyday account: scheduled payments, regular income (salary, child support) and average daily spending; lowest point and first day below zero; also regular income that has not arrived this month. Use for «will my money last», «shortfall», «did my salary / child support arrive».",
                             {"days": {"type": "integer", "description": "horizon in days, default 60"}}),
    "savings_goal_plan": _p("Plan for a savings goal: monthly amount needed vs. what was left over in the last 6 months, and a standing-order proposal (never executed).",
                            {"target_chf": {"type": "number"}, "months": {"type": "integer"}, "name": {"type": "string", "description": "goal name, e.g. Greece holiday"}}, ["target_chf", "months"]),
    # bill splitting removed on ti&m's request (27.11: out of the challenge's functional focus, payment module)
    "search_past_conversations": _p("Search the customer's earlier TrustRoom conversations (questions, answers, created charts and widgets). Use when the customer refers to something discussed before.",
                                    {"query": {"type": "string", "description": "keyword(s)"}}, ["query"]),
    "tax_dossier": _p("Collect the items of the customer's own transactions that belong in the Swiss tax return (commute, childcare, pillar 3a, medical costs, premiums, donations, debt interest, child support), with the form line of the canton. Never computes tax.",
                      {"year": {"type": "integer"}}),
}


# Extra tool modules (plugins): each module `trustroom/tools_<name>.py` exposes
#   TOOL_DEFS = {name: {"description": ..., "parameters": {...}}}
#   def run(led, name, args) -> (result_for_model: dict, blocks: list[dict])
# so several people can add tools without editing this file.
import importlib, pkgutil  # noqa: E402
PLUGINS = {}
for _m in pkgutil.iter_modules([str(Path(__file__).parent)]):
    if _m.name.startswith("tools_"):
        try:
            _mod = importlib.import_module(f"trustroom.{_m.name}")
            for _n, _d in _mod.TOOL_DEFS.items():
                TOOL_DEFS[_n] = _d
                PLUGINS[_n] = _mod
        except Exception as _e:  # a broken plugin must not take the TrustRoom down
            print(f"plugin {_m.name} not loaded: {_e}")


def replay_args(name: str, arguments: str | None) -> str:
    """Arguments of a tool call as sent BACK to Apertus. The CSCS gateway rejects a history with a tool call
    whose arguments are empty («400 Invalid tool call», see ti&m's example replayable()), although the model
    produces such calls itself. Empty arguments become {first_param: null}; the tool itself ran with the real ones."""
    try:
        args = json.loads(arguments or "{}")
    except ValueError:
        args = {}
    if args:
        return json.dumps(args, ensure_ascii=False)
    props = (TOOL_DEFS.get(name, {}).get("parameters") or {}).get("properties") or {}
    return json.dumps({next(iter(props)): None}) if props else json.dumps({"note": None})


def _ensure_params():
    """Every tool needs at least one parameter for Apertus (ti&m example note); add an optional one where missing."""
    for n, d in TOOL_DEFS.items():
        par = d.setdefault("parameters", {"type": "object", "properties": {}})
        if not par.get("properties"):
            par["properties"] = {"note": {"type": "string", "description": "optional, leave empty"}}


def _brief_ids(r):
    """Copy of a tool result for the model: booking-ID lists are dropped (they are for the UI, not for the model)."""
    if isinstance(r, dict):
        return {k: _brief_ids(v) for k, v in r.items() if k not in ("ids", "link_ids", "daily_spending_ids", "cashflow_ids", "source_ids", "_booking_ids")}
    if isinstance(r, list):
        return [_brief_ids(x) for x in r]
    return r


def _legacy(led: Ledger) -> dict:
    """The ledger in the shape the fine-tuning tools expect (same contract the LoRA was trained on)."""
    bk = [{"booking_id": e.id, "booking_date": e.date, "amount": str(e.amount), "booking_text": e.text,
           "counterparty_name": e.counterparty, "account_id": e.account, "category": e.category,
           "transaction_type": e.type} for e in led.entries]
    return {"bookings": bk, "accounts": led.accounts, "upcoming": led.upcoming, "standing": led.standing_orders,
            "loans": led.loans, "docs": {}, "raw_bookings": []}


TAX_LABEL = {"commute_public_transport": "Public transport to work", "childcare_third_party": "Childcare by third parties",
             "pillar_3a": "Pillar 3a", "medical_costs": "Medical and dental costs", "insurance_premiums": "Health insurance premiums",
             "donations": "Donations", "debt_interest": "Mortgage / debt interest", "child_support_received": "Child support received",
             "child_support_paid": "Child support paid", "further_education": "Further education"}


def short_line(item: dict) -> str:
    """Compact form reference, e.g. «Form 300 · Ziffer 14.1 / 14.2»; the full text stays in the PDF."""
    text = f"{item.get('form', '')} {item.get('line', '')}"
    form = re.search(r"Form(?:ular)?\.?\s*(\d+(?:\.\d+)?)", text)
    zif = re.search(r"Ziffer\s*([\d.]+(?:\s*/\s*[\d.]+)?)", text)
    parts = [f"Form {form.group(1)}" if form else "", f"Ziffer {zif.group(1).strip()}" if zif else ""]
    out = " · ".join(p for p in parts if p)
    return out or (item.get("line") or "")[:40]


def _links(led: Ledger) -> dict:
    return {e.id: e.link_ids for e in led.entries}


def aggregate_with_ids(led: Ledger, a: dict) -> dict:
    """aggregate_bookings, plus the booking IDs behind every group (for clickable charts)."""
    P = _legacy(led)
    hits = L._filter(P, led.today, a)
    if a.get("direction") == "debit" and not a.get("category"):
        hits = [b for b in hits if b["category"] != "Sparen & Übertrag"]
    links = _links(led)
    g = a.get("group_by") or "none"
    k = {"category": "category", "counterparty": "counterparty_name", "account": "account_id"}.get(g)
    grp: dict = {}
    for b in hits:
        kk = b["booking_date"][:7] if g == "month" else (b[k] if k else "Total")
        s_ = grp.setdefault(kk, [0, 0, []]); s_[0] += A._c(float(b["amount"])); s_[1] += 1; s_[2] += links.get(b["booking_id"], [])
    items = [{"key": kk, "total": A._chf(abs(v[0]) if a.get("direction") else v[0]), "count": v[1], "ids": list(dict.fromkeys(v[2]))} for kk, v in grp.items()]
    items.sort(key=(lambda x: x["key"]) if g == "month" else (lambda x: -abs(x["total"])))
    tot = sum(A._c(float(b["amount"])) for b in hits)
    ranked = sorted(items, key=lambda x: x["total"])
    extra = {"highest_group": {"key": ranked[-1]["key"], "total": ranked[-1]["total"]}, "lowest_group": {"key": ranked[0]["key"], "total": ranked[0]["total"]}} if len(items) > 1 else {}
    return {**extra, "total": A._chf(abs(tot) if a.get("direction") else tot), "count": len(hits), "groups": items[:12],
            "ids": list(dict.fromkeys(i for b in hits for i in links.get(b["booking_id"], [])))}


def widget_block(led: Ledger, a: dict) -> dict:
    """create_widget: run the data tool in code and turn its result into a declarative widget spec."""
    wtype, title = a.get("type", "table"), a.get("title") or "My widget"
    tool, args = a.get("data_tool"), dict(a.get("data_args") or {})
    chart = {"pie_chart": "donut", "bar_chart": "bar", "line_chart": "line"}.get(wtype)
    if tool == "spending_by_category":
        # refine «as a bar chart» / «only restaurants» of a category chart: same data through aggregate_bookings,
        # which honours category, q and group_by (spending_by_category ignores them)
        tool = "aggregate_bookings"
        args = {**{k: v for k, v in args.items() if k in ("date_from", "date_to", "q", "category", "group_by", "account_id")}, "direction": "debit"}
        args.setdefault("group_by", "month" if args.get("category") or args.get("q") else "category")
        args.setdefault("date_to", led.today.isoformat())
        args.setdefault("date_from", led.today.replace(day=1).isoformat() if args["group_by"] == "category" else (led.today - dt.timedelta(days=365)).isoformat())
    if tool == "aggregate_bookings":
        args.setdefault("direction", "debit")  # a widget about «spending» shows positive amounts spent
        if chart and (args.get("group_by") in (None, "none")):
            args["group_by"] = "month" if chart != "donut" else "category"
        r = aggregate_with_ids(led, args)
        if wtype == "kpi" or not r["groups"]:
            spec = {"type": "kpi", "title": title, "value": r["total"], "currency": "CHF", "subtitle": f"{r['count']} transactions"}
        elif chart:
            spec = {"type": chart, "title": title, "currency": "CHF",
                    "data": [{"label": x["key"], "value": x["total"], "booking_ids": x["ids"][:200]} for x in r["groups"]]}
        else:
            spec = {"type": "table", "title": title, "currency": "CHF",
                    "columns": [{"key": "key", "label": ""}, {"key": "total", "label": "Amount", "format": "currency"}, {"key": "count", "label": "Count"}],
                    "rows": [{"key": x["key"], "total": x["total"], "count": x["count"], "_booking_ids": x["ids"][:100]} for x in r["groups"]]}
        return {"kind": "kpi" if spec["type"] == "kpi" else ("chart" if chart else "table"), "title": title, "spec": spec,
                "booking_ids": r["ids"][:400], "pinnable": True, "auto_pin": True, "_result": {"total": r["total"], "count": r["count"], **{k: r[k] for k in ("highest_group", "lowest_group") if k in r}, "groups": [{k: x[k] for k in ("key", "total", "count")} for x in r["groups"]]}}
    res, bl = run_tool(led, tool, args)
    if tool == "search_bookings":
        links = _links(led)
        rows = [{"date": b["date"], "text": b["text"], "amount": b["amount"], "_booking_ids": links.get(b.get("id") or "", [])} for b in res.get("bookings", [])]
        spec = {"type": "table", "title": title, "currency": "CHF", "columns": [{"key": "date", "label": "Date", "format": "date"},
                {"key": "text", "label": ""}, {"key": "amount", "label": "Amount", "format": "currency"}], "rows": rows}
        return {"kind": "table", "title": title, "spec": spec, "booking_ids": [i for r_ in rows for i in r_["_booking_ids"]], "pinnable": True, "auto_pin": True, "_result": {"count": res.get("count")}}
    if tool == "get_upcoming_payments":
        spec = {"type": "table", "title": title, "currency": "CHF", "columns": [{"key": "due_date", "label": "Due", "format": "date"},
                {"key": "payee", "label": "To"}, {"key": "amount", "label": "Amount", "format": "currency"}], "rows": res.get("payments", [])}
        return {"kind": "table", "title": title, "spec": spec, "booking_ids": [], "pinnable": True, "auto_pin": True, "_result": {"count": res.get("count"), "total": res.get("total")}}
    if bl:
        b = dict(bl[0]); b["title"] = title; b["spec"] = {**b["spec"], "title": title}; b["auto_pin"] = True; b["pinnable"] = True; b["_result"] = _brief_ids(res)
        if chart and b.get("kind") == "chart" and b["spec"].get("type") in ("bar", "line", "donut") and not (chart == "donut" and any("series" in d for d in b["spec"].get("data", []))):
            b["spec"]["type"] = chart   # the requested chart type (refine «as a bar chart») wins
        return b
    return {"kind": "table", "title": title, "spec": {"type": "table", "title": title, "columns": [{"key": "k", "label": ""}], "rows": []}, "booking_ids": [], "pinnable": False, "_result": {"error": "no data"}}


def run_tool(led: Ledger, name: str, a: dict) -> tuple[dict, list[dict]]:
    """Run a tool in code; a period entirely before the first booking is answered with where the data starts."""
    a = a or {}
    first = led.entries[0].date if led.entries else None
    if first and a.get("date_to") and str(a["date_to"]) < first:
        return {"verdict": f"There is no data for that period: your bookings in the e-banking start on {first} "
                           f"(36 months of history), so nothing before {first} can be shown or counted.",
                "data_starts": first}, []
    return _run_tool(led, name, a)


def _run_tool(led: Ledger, name: str, a: dict) -> tuple[dict, list[dict]]:
    """Run a tool in code. Returns (result for the model, UI blocks)."""
    a = a or {}
    today = led.today
    blocks: list[dict] = []
    if name in PLUGINS:
        return PLUGINS[name].run(led, name, a)
    if name == "create_widget":
        b = widget_block(led, a)
        r = b.pop("_result", {})
        return {"status": "created" if b.get("pinnable") else "failed", "type": a.get("type"), "title": b["title"], "data": r}, [b]
    if name == "aggregate_bookings" and (a.get("group_by") or "none") != "none":
        r = aggregate_with_ids(led, a)
        b = {"kind": "chart", "title": "Totals", "pinnable": True, "booking_ids": r["ids"][:400],
             "spec": {"type": "bar", "title": f"{a.get('q') or a.get('category') or 'Bookings'} by {a['group_by']}", "currency": "CHF",
                      "data": [{"label": x["key"], "value": x["total"], "booking_ids": x["ids"][:200]} for x in r["groups"]]}}
        b["title"] = b["spec"]["title"]
        return {"total": r["total"], "count": r["count"], **{k: r[k] for k in ("highest_group", "lowest_group") if k in r}, "date_from": a.get("date_from"), "date_to": a.get("date_to"),
                "groups": [{k: x[k] for k in ("key", "total", "count")} for x in r["groups"]]}, [b]
    if name in ("search_bookings", "aggregate_bookings"):
        res = L.run_tool(_legacy(led), today, name, a)
        if name == "search_bookings":
            hits = [e for e in led.entries if e.date <= today.isoformat()]
            ids = {b["booking_id"] for b in _legacy(led)["bookings"]}
            # add booking ids to each returned booking so the model can pass one to split_bill
            pool = {(e.date, round(e.amount, 2), e.text[:70]): e.id for e in hits if e.id in ids}
            for b in res.get("bookings", []):
                b["id"] = pool.get((b["date"], b["amount"], b["text"]))
        return res, blocks
    if name == "get_accounts":
        accs = [{"account_id": x["account_id"], "name": x["name"], "type": x["type"], "balance": x["current_balance_chf"],
                 **({"savings_goal": x["savings_goal"]} if x.get("savings_goal") else {})} for x in led.accounts]
        total = A._chf(sum(A._c(x["balance"]) for x in accs))
        as_of = max((x.get("balance_date") or "") for x in led.accounts) or today.isoformat()
        blocks.append({"kind": "table", "title": "Your accounts", "booking_ids": [], "pinnable": False,
                       "spec": {"type": "table", "title": "Your accounts", "currency": "CHF",
                                "footnote": f"Balances as shown in your e-banking, booked up to {as_of}.",
                                "columns": [{"key": "name", "label": "Account"}, {"key": "balance", "label": "Balance", "format": "currency"}],
                                "rows": [{"name": x["name"], "balance": x["balance"]} for x in accs] + [{"name": "Total accounts", "balance": total}]
                                        + ([{"name": f"Securities depot (market value {led.portfolio.get('as_of', '')})", "balance": float(led.portfolio.get('total_value_chf') or 0)},
                                            {"name": "Total incl. securities", "balance": A._chf(A._c(total) + A._c(float(led.portfolio.get('total_value_chf') or 0)))}]
                                           if float(led.portfolio.get("total_value_chf") or 0) else [])}})
        depot = float(led.portfolio.get("total_value_chf") or 0)
        res = {"balances_booked_up_to": as_of, "accounts": accs, "total_balance": total}
        if depot:
            tw = A._chf(A._c(total) + A._c(depot))
            res.update({"securities_depot_value": depot, "securities_as_of": led.portfolio.get("as_of"), "total_incl_securities": tw,
                        "verdict": f"In total you have CHF {tw:,.2f}".replace(",", "'") + f": CHF {total:,.2f} on your accounts".replace(",", "'")
                                   + f" and CHF {depot:,.2f} in your securities depot (market value {led.portfolio.get('as_of')}).".replace(",", "'")})
        else:
            res["verdict"] = f"In total you have CHF {total:,.2f} on your accounts.".replace(",", "'")
        return res, blocks
    if name == "get_upcoming_payments":
        f, t = a.get("date_from") or today.isoformat(), a.get("date_to") or (today + dt.timedelta(days=30)).isoformat()
        it = [{"due_date": u["due_date"], "payee": u["payee_name"], "amount": float(u.get("amount_chf") or u["amount"]),
               "type": u["type"], "description": (u.get("description") or "")[:80]} for u in led.upcoming
              if f <= u["due_date"] <= t and (not a.get("account_id") or u["debit_account_id"] == a["account_id"])]
        return {"count": len(it), "total": A._chf(sum(A._c(x["amount"]) for x in it)), "payments": it[:20]}, blocks
    if name == "get_standing_orders":
        return {"standing_orders": [{"payee": s["payee_name"], "amount": s["amount"], "frequency": s["frequency"],
                                     "next_execution": s.get("next_execution_date")} for s in led.standing_orders if s.get("status", "active") == "active"]}, blocks
    if name == "get_loans":
        return {"loans": led.loans}, blocks
    if name == "cashflow_overview":
        r = A.monthly_cashflow(led, int(a.get("months") or 6))
        data = []
        for m in r["months"]:
            data.append({"label": m["month"], "value": m["income"], "series": "Income", "booking_ids": [i for i in m["ids"]][:200]})
            data.append({"label": m["month"], "value": m["spending"], "series": "Spending", "booking_ids": [i for i in m["ids"]][:200]})
        blocks.append({"kind": "chart", "title": "Income and spending per month", "pinnable": True,
                       "booking_ids": [i for m in r["months"] for i in m["ids"]][:400],
                       "spec": {"type": "bar", "title": "Income and spending per month", "currency": "CHF", "data": data,
                                "subtitle": f"Left over in total: CHF {r['net_total']:,.2f}".replace(",", "'"),
                                "footnote": "Transfers between your own accounts are not counted."}})
        return r, blocks
    if name == "spending_by_category" and (a.get("category") or a.get("q")):
        # a filtered refine («only restaurants»): per month for that category, via the aggregate path
        return run_tool(led, "aggregate_bookings", {"date_from": (today - dt.timedelta(days=365)).isoformat(), "date_to": today.isoformat(),
                                                     **{k: a[k] for k in ("date_from", "date_to", "category", "q") if a.get(k)},
                                                     "group_by": a.get("group_by") if a.get("group_by") in ("month", "counterparty") else "month", "direction": "debit"})
    if name == "spending_by_category":
        f = a.get("date_from") or today.replace(day=1).isoformat()
        t = a.get("date_to") or today.isoformat()
        r = A.spending_by_category(led, f, t)
        blocks.append({"kind": "chart", "title": f"Spending {f} – {t}", "pinnable": True,
                       "booking_ids": [i for c in r["categories"] for i in c["ids"]][:400],
                       "spec": {"type": "donut", "title": f"Spending {f} – {t}", "currency": "CHF",
                                "subtitle": f"Total CHF {r['total_spending']:,.2f}".replace(",", "'"),
                                "data": [{"label": c["category"], "value": c["amount"], "booking_ids": c["ids"][:200]} for c in r["categories"]]}})
        return r, blocks
    if name == "recurring_payments":
        r = A.recurring_payments(led, int(a.get("months") or 6))
        blocks.append({"kind": "table", "title": "Recurring payments", "pinnable": True,
                       "booking_ids": [i for x in r["recurring"] for i in x["ids"]][:400],
                       "spec": {"type": "table", "title": "Recurring payments", "currency": "CHF",
                                "columns": [{"key": "counterparty", "label": "To"}, {"key": "monthly_average", "label": "Per month (avg.)", "format": "currency"},
                                            {"key": "last_date", "label": "Last"}],
                                "rows": [{"counterparty": x["counterparty"], "monthly_average": x["monthly_average"], "last_date": x["last_date"],
                                          "_booking_ids": x["ids"][:50]} for x in r["recurring"]]}})
        rec = r["recurring"]
        tot_c = sum(round(x["monthly_average"] * 100) for x in rec)
        top = ", ".join(f"{x['counterparty']} CHF {x['monthly_average']:,.2f}".replace(",", "'") for x in rec[:6])
        r = {**r, "verdict": (f"{len(rec)} recurring payments over the last {r['period_months']} months, together about CHF "
                              f"{tot_c / 100:,.2f} per month".replace(",", "'") + (f". Biggest: {top}." if rec else "."))}
        return r, blocks
    if name == "liquidity_forecast":
        r = A.liquidity_forecast(led, max(7, min(int(a.get("days") or 60), 120)))  # forecast horizon capped: only scheduled payments + regular income are known
        pts = r["points"]
        data = [{"label": today.isoformat(), "value": r["start_balance"], "series": "planned"},
                {"label": today.isoformat(), "value": r["start_balance"], "series": "with daily spending"}]
        for p in pts:
            data.append({"label": p["date"], "value": p["balance_planned"], "series": "planned"})
            data.append({"label": p["date"], "value": p["balance_with_daily_spending"], "series": "with daily spending"})
        low, neg = r["lowest_point"], r["first_negative"]
        blocks.append({"kind": "forecast", "title": f"Balance forecast {r['account_name']}", "pinnable": True,
                       "booking_ids": r["daily_spending_ids"][:200],
                       "spec": {"type": "line", "title": f"Balance forecast {r['account_name']}", "currency": "CHF", "data": data,
                                "lowest": {"label": low["date"], "value": low["balance_with_daily_spending"]} if low else None,
                                "first_negative": {"label": neg["date"], "value": neg["balance_with_daily_spending"]} if neg else None,
                                "footnote": f"Scheduled payments from your e-banking, regular income from your history, plus CHF {r['daily_spending_average_90d']:.2f} average daily spending (last 90 days)."}})
        if pts:
            blocks.append({"kind": "table", "title": "What is coming", "pinnable": False, "booking_ids": [],
                           "spec": {"type": "table", "title": "What is coming", "currency": "CHF",
                                    "columns": [{"key": "date", "label": "Date"}, {"key": "label", "label": ""}, {"key": "amount", "label": "Amount", "format": "currency"},
                                                {"key": "layer", "label": "Certainty"}],
                                    "rows": [{"date": p["date"], "label": p["label"], "amount": p["amount"], "layer": p["layer"]} for p in pts[:25]]}})
        # The model sees a short summary with a verdict computed in code, not 40 forecast points it could misread.
        nxt_salary = next((p for p in pts if p["layer"] == "expected" and p["amount"] >= 1500), None)
        if neg:
            verdict = (f"WARNING: with average daily spending the balance of {r['account_name']} is expected to go below zero on {neg['date']} "
                       f"(CHF {neg['balance_with_daily_spending']:.2f})" + (f", before the next salary expected around {nxt_salary['date']}." if nxt_salary and nxt_salary['date'] > neg['date'] else "."))
        else:
            verdict = f"The balance of {r['account_name']} stays above zero until {r['to']}; lowest expected CHF {low['balance_with_daily_spending']:.2f} on {low['date']}." if low else "No scheduled payments."
        summary = {"account": r["account_name"], "balance_today": r["start_balance"], "verdict": verdict,
                   "first_below_zero": {"date": neg["date"], "balance": neg["balance_with_daily_spending"]} if neg else None,
                   "average_daily_spending_90d": r["daily_spending_average_90d"],
                   "regular_income_not_arrived_this_month": [{k: m[k] for k in ("source", "usual_amount", "usually_by_day", "last_received")} for m in r["missing_income"]],
                   "next_scheduled_payments": [{k: p[k] for k in ("date", "label", "amount")} for p in pts if p["layer"] == "certain"][:8],
                   "forecast_ends": r["to"],
                   "note": "Income that has not arrived is NOT counted. Do not recommend moving money to savings when the balance goes below zero. "
                           f"The forecast ends on {r['to']}: for any later date or year say clearly that it cannot be predicted "
                           "(only scheduled payments and regular income are known) and never guess a balance after that date."}
        return summary, blocks
    if name == "savings_goal_plan":
        r = A.savings_goal_plan(led, float(a["target_chf"]), int(a["months"]), a.get("name") or "Goal")
        pr = r["proposal"]
        if pr["to_account"]:
            first = (today.replace(day=1) + dt.timedelta(days=32)).replace(day=25).isoformat()
            blocks.append({"kind": "proposal", "title": "Proposal: monthly transfer", "pinnable": False, "booking_ids": [],
                           "spec": {"text": f"Monthly transfer of CHF {pr['amount']:.2f} from {pr['from_account']} to {pr['to_account']} for «{r['goal']}». You review and confirm it in the e-banking.",
                                    "deep_link": f"/payments/transfer?from={pr['from_account']}&to={pr['to_account']}&amount={pr['amount']:.2f}&date={first}"}})
        blocks.append({"kind": "kpi", "title": r["goal"], "pinnable": True, "booking_ids": [],
                       "spec": {"type": "kpi", "title": r["goal"], "value": r["monthly_needed"], "unit": "CHF / month", "currency": "CHF",
                                "subtitle": f"Target CHF {r['target']:.2f} by {r['target_date']}",
                                "footnote": f"Left over per month in the last 6 months: CHF {r['average_left_over_per_month_6m']:.2f}"}})
        return r, blocks
    if name == "split_bill":
        r = A.open_from_friends(led, a.get("booking_id", ""), list(a.get("people") or []))
        if "error" not in r:
            blocks.append({"kind": "table", "title": f"Split: {r['booking']['counterparty'] or r['booking']['text']}", "pinnable": True,
                           "booking_ids": [i for x in r["rows"] for i in x["ids"]],
                           "spec": {"type": "table", "title": "Who owes what", "currency": "CHF",
                                    "columns": [{"key": "from", "label": "Friend"}, {"key": "owed", "label": "Share", "format": "currency"},
                                                {"key": "received", "label": "Paid back", "format": "currency"}, {"key": "open", "label": "Open", "format": "currency"}],
                                    "rows": [{**{k: x[k] for k in ("from", "owed", "received", "open")}, "_booking_ids": x["ids"]} for x in r["rows"]],
                                    "footnote": "Payment requests are a mock-up: nothing is sent."}})
        return r, blocks
    if name == "search_past_conversations":
        hits = store.search_history(store._cid(led), a.get("query", ""), 8)
        arts = store.list_artifacts(store._cid(led), limit=20)
        return {"matches": hits, "created_items": [{k: x.get(k) for k in ("kind", "title", "created_at")} for x in arts]}, blocks
    if name == "tax_dossier":
        try:
            from trustroom import tax
        except ImportError:
            return {"error": "tax dossier not available yet"}, blocks
        r = tax.tax_dossier(led, a.get("year"))
        items = [i for i in r.get("items", []) if i.get("count")]
        blocks.append({"kind": "table", "title": f"Tax dossier {r.get('year')} · canton {r.get('canton')}", "pinnable": True,
                       "booking_ids": [x for i in items for x in i.get("ids", [])][:400],
                       "spec": {"type": "table", "title": f"Tax dossier {r.get('year')} · canton {r.get('canton')}", "currency": "CHF",
                                "subtitle": "Items from your bookings for your tax return. Please check them.",
                                "columns": [{"key": "item", "label": "Item"}, {"key": "line", "label": "Where in the form"},
                                            {"key": "total", "label": "Found", "format": "currency"},
                                            {"key": "to_confirm", "label": "To check", "format": "currency"},
                                            {"key": "status", "label": ""}],
                                "rows": [{"item": TAX_LABEL.get(i["item_key"], i["item_key"].replace("_", " ")), "line": short_line(i),
                                          "total": i.get("total") or 0, "to_confirm": i.get("total_to_confirm") or 0,
                                          "status": "✓ found" if i["status"] == "found" else "please check",
                                          "_booking_ids": i.get("ids", [])[:100]} for i in items],
                                "footnote": "Indication only: the bank does not provide tax advice. No tax is calculated; please check every item. «To check»: bookings that may be private (e.g. single tickets, pharmacy purchases)."}})
        blocks.append({"kind": "download", "title": "Export", "pinnable": False, "booking_ids": [],
                       "spec": {"text": "Readable dossier for your tax return, with every booking as evidence. It is also saved in your e-banking documents.",
                                "files": [{"label": "Download PDF dossier", "endpoint": "/api/tax/pdf", "body": {"year": r.get("year")}},
                                          {"label": "Download e-tax statement (eCH-0196 PDF with barcodes, preview)", "endpoint": "/api/tax/ech0196", "body": {"year": r.get("year"), "format": "pdf"}}],
                                "note": import_hint(r.get("canton")) + " Working aid from your bookings – no tax advice, no tax calculation. "
                                        "The eCH-0196 file is a preview, not the bank's official tax statement."}})
        # compact view for the model (8k context): totals per item, no entry lists
        brief = {"year": r.get("year"), "canton": r.get("canton"), "note": r.get("note"),
                 "items": [{k: i.get(k) for k in ("item_key", "form", "line", "total", "total_to_confirm", "count", "count_to_confirm", "status")} for i in items],
                 "controls_ok": (r.get("controls") or {}).get("status", (r.get("controls") or {}).get("ok"))}
        return brief, blocks
    return {"error": f"unknown tool {name}"}, blocks


# ------------------------------------------------------------------------------------------- prompt
def system_prompt(led: Ledger, ctx: dict) -> str:
    c = led.customer
    accs = "; ".join(f"{a['account_id']} {a['name']}" for a in led.accounts)
    page = (ctx.get("page") or {}).get("id", "?")
    return (
        f"You are the TrustRoom, the customer's own assistant inside the e-banking of ti&m Demo Bank. Today is {led.today:%A, %d.%m.%Y} ({led.today.isoformat()}). "
        f"Customer: {c.get('first_name')} {c.get('last_name')}, {c.get('city', '')}. Accounts: {accs}. The customer is on page '{page}'.\n"
        "Rules:\n"
        "- Only when the question is about taxes: add that this is an indication only and the bank does not provide tax advice. Say an amount «belongs in the tax return as …»; never say «deductible», «you can deduct» or what it saves in tax.\n"
        "- Never add your own estimates or round example amounts (like «CHF 500»); only figures from the tool results.\n"
        "- Write amounts in full exactly as in the tool results (e.g. CHF 114'599.33), never abbreviated (no «k», «Mio»).\n"
        "- You CAN read the customer's accounts through the tools; never say you have no access. You only never execute payments.\n"
        "- Get every fact from the tools. Only state numbers that appear exactly in a tool result. Never add, subtract or estimate amounts yourself; the tools compute everything.\n"
        "- Charts and tables are shown automatically under your answer, with links to the transactions. Do not repeat long lists; summarise the 2–3 most important points.\n"
        "- Answer briefly, warmly and without judgement, in the language of the customer's last message. Customers on a tight budget get encouragement and concrete, small steps.\n"
        "- Allowed: budget and saving tips, liquidity warnings, pointing out duplicate or expensive subscriptions, moving idle cash to the customer's own savings account, explaining documents and tax-relevant items.\n"
        "- Not allowed: investment advice, recommending a provider or product by name, promoting loans or overdrafts, calculating or predicting taxes, executing payments (only proposals the customer confirms).\n"
        "- If a tool result contains a 'verdict', your first sentence must state that verdict with exactly its date and amount. Never contradict it.\n"
        "- For questions about debts, reminders or not being able to pay: explain calmly and point to free, independent budget and debt counselling (e.g. Budgetberatung Schweiz, Schuldenberatung Schweiz — not a service of the bank); never suggest new credit.\n"
        "- If a regular income has not arrived this month, say so calmly and suggest contacting the payer. When the balance is expected to go below zero, never suggest moving money to savings; suggest small concrete steps instead."
    )


# ------------------------------------------------------------------------------------------- guard
ABBREV_RX = re.compile(r"(?<![\w.'’])(\d{1,3}(?:[.,]\d{1,2})?)\s?(k|K|Tsd\.?|mila|Mio\.?|mio|M)(?![a-zA-Z])")


def expand_abbreviations(answer: str, sources: list[str]) -> str:
    """Small models write «CHF 6.82k». Replace such an abbreviation by the exact figure from a tool result when one
    rounds to it; otherwise leave it, and the guard below removes the sentence."""
    exact = sorted({round(abs(n), 2) for s_ in sources for n in L.numbers(s_)})

    def repl(m):
        v = float(m.group(1).replace(",", "."))
        mult = 1_000_000 if m.group(2).lower().startswith(("mio", "m")) and m.group(2) not in ("k", "K") else 1000
        dec = len(m.group(1).replace(",", ".").split(".")[1]) if "." in m.group(1).replace(",", ".") else 0
        tol = 0.5 * mult / (10 ** dec)
        best = min(exact, key=lambda a: abs(a - v * mult), default=None)
        if best is None or abs(best - v * mult) > tol:
            return m.group(0)
        return f"{best:,.2f}".replace(",", "'")
    return ABBREV_RX.sub(repl, answer)


TAX_SOFTWARE = {"ZH": "ZHprivateTax", "BE": "TaxMe-Online (BE-Login)", "TI": "eTax.ticino", "GE": "GeTax", "VD": "VaudTax",
                "FR": "FriTax", "VS": "VSTax", "AG": "EasyTax"}


def import_hint(canton: str | None) -> str:
    """Where the eCH-0196 statement goes in the customer's cantonal tax software (one standard file for all cantons)."""
    c = (canton or "").upper()
    if c == "TI":   # verified by import into eTax.ticino 2025 (27.11.2026)
        return ("How to import: eTax.ticino → form 2 «Elenco dei titoli» → «Estratto fiscale elettronico…» → choose the PDF. "
                "Accounts, interest, debts and securities are filled in; deductions are entered by hand from the dossier.")
    sw = TAX_SOFTWARE.get(c, "your canton's tax software")
    return (f"How to import: in {sw}, list of securities and assets → import e-tax statement (eCH-0196, same file in every canton). "
            "Deductions are entered by hand from the dossier.")


YN_QUESTION = re.compile(r"^\s*(did|do|does|is|are|was|were|has|have|had|can|could|will|would|should|am|"
                         r"habe|hat|hast|ist|sind|war|kann|können|wird|reicht|gibt|ho|ha|è|sono|posso|può|ai|a|est|sont|puis)\b", re.I)
YN_START = re.compile(r"^\W*(yes|no|ja|nein|sì|si|no|oui|non)\b", re.I)
YN_WORD = {"en": ("Yes", "No"), "de": ("Ja", "Nein"), "it": ("Sì", "No"), "fr": ("Oui", "Non")}
NO_CREDIT = re.compile(r"funding options|financing|finance it|take (out )?a loan|personal loan|borrow|credit (line|card limit)|overdraft|"
                       r"kredit aufnehmen|finanzierung|privatkredit|ausleihen|finanziament|prestito|prendere in prestito|financement|emprunt", re.I)
FX_SCENARIO = re.compile(r"\b(yen|euro|dollar|usd|eur|jpy|gbp|pound|franc|exchange rate|wechselkurs|cambio|taux de change|währung|valuta|devise)\b.{0,40}"
                         r"\b(rise|rises|fall|falls|up|down|steig\w*|fäll\w*|sale|scende|monte|baisse|\d+ ?%)", re.I)
FX_NOTE = {"en": "Exchange rates cannot be predicted: nobody knows how the currency will move, so this is only a what-if, not a forecast.",
           "de": "Wechselkurse lassen sich nicht vorhersagen: Das ist nur ein Was-wäre-wenn, keine Prognose.",
           "it": "I tassi di cambio non si possono prevedere: questo è solo uno scenario ipotetico, non una previsione.",
           "fr": "Les taux de change ne sont pas prévisibles: ce n'est qu'un scénario, pas une prévision."}
TAX_TOPIC = re.compile(r"\b(tax|taxes|steuer\w*|impost\w*|tasse|imp[ôo]ts?|deduct\w*|abzieh\w*|abzug\w*|dedur\w*|déduire|déductible)\b", re.I)
TAX_DISCLAIMED = re.compile(r"indication|no tax advice|keine steuerberatung|nur ein(e)? (hinweis|orientierung)|solo indicativ|nessuna consulenza fiscale|à titre indicatif|aucun conseil fiscal", re.I)
TAX_NOTE = {"en": "This is an indication only: the bank does not provide tax advice.",
            "de": "Dies ist nur eine Orientierung: Die Bank bietet keine Steuerberatung.",
            "it": "È solo un'indicazione: la banca non fornisce consulenza fiscale.",
            "fr": "Ceci est une indication seulement: la banque ne fournit pas de conseil fiscal."}


WIDGET_ASK = re.compile(r"\b(create|add|make|build|put)\b.{0,40}\bwidget|\bwidget\b.{0,30}\b(for|with|showing|listing)|"
                        r"(erstell|füg|mach)\w*.{0,40}widget|crea\w*.{0,40}widget|cré\w*.{0,40}widget", re.I)


def guard(answer: str, sources: list[str]) -> tuple[str, list[float]]:
    """Block numbers that appear in no tool result and not in the customer's messages."""
    answer = expand_abbreviations(answer, sources)
    bad = L.unfaithful_numbers(answer, sources)
    if bad:
        print(f"GUARD blocked {bad} in: {answer[:400]!r}", flush=True)
    if not bad:
        return answer, []
    keep = []
    for sent in re.split(r"(?<=[.!?])\s+", answer):
        if L.unfaithful_numbers(sent, sources):
            continue
        keep.append(sent)
    sents = [x for x in re.split(r"(?<=[.!?])\s+", answer) if x.strip()]
    if not keep or len(keep) < len(sents) / 2:
        # most of the answer was invented: show the verdicts the tools computed (exact, traceable) instead
        vs = []
        for src in sources:
            try:
                v = json.loads(src).get("verdict") if src.lstrip().startswith("{") else None
            except ValueError:
                v = None
            if isinstance(v, str) and v not in vs:
                vs.append(v)
        if vs:
            return " ".join(vs[:3]), bad
    text = " ".join(keep).strip() or "I could not verify the figures for this answer against your transactions, so I am not showing them. The charts below are computed directly from your bookings."
    return text, bad


# ------------------------------------------------------------------------------------------- chat
# ------------------------------------------------------------------------------------------- tool routing
# ~46 tools do not fit the 8B's 8k context together. Step 1: the 8B picks up to 4 tools from a one-line
# catalogue (multilingual, ~1.5k tokens). Step 2: the real call gets only those + a small core set.
CORE_TOOLS = ["financial_overview", "purchases_at", "search_bookings", "aggregate_bookings", "get_accounts"]  # overview = safety net
ROUTE_HINTS = [  # deterministic hints for words the router tends to miss (any language)
    (re.compile(r"unterhalt|alimente|child support|mantenimento|pension alimentaire", re.I), ["child_support_status"]),
    (re.compile(r"\b(tag für tag|day by day|giorno per giorno|jour par jour|daily|täglich|giornalier)", re.I), ["daily_balance"]),
    (re.compile(r"steuer|tax|tasse|impôt|imposte", re.I), ["tax_dossier", "tax_set_aside"]),
    (re.compile(r"hypothek|mortgage|ipoteca|hypothèque|saron", re.I), ["mortgage_interest_paid", "mortgage_maturities", "saron_scenario", "saron_rate_history"]),
    # single, unambiguous intents (found failing in the final reference run) → forced
    (re.compile(r"(house|haus)\w* saving|sparkonto haus|repair|reparatur|riparazion", re.I), ["house_reserve_check"]),
    (re.compile(r"(eating|going) out.*(per|a|each) month|pro monat.*(ausgehen|restaurant)|(ausgehen|restaurant).*pro monat", re.I), ["eating_out_per_month"]),
    (re.compile(r"fixed costs?.*(income|einkommen)|fixkosten|costi fissi|frais fixes", re.I), ["fixed_costs_vs_income"]),
    (re.compile(r"save (chf )?\d+|where could i save|wo (könnte|kann) ich .*sparen|dove (potrei|posso) risparmiare", re.I), ["saving_candidates"]),
    (re.compile(r"(subscription|abo)\w*.*(more expensive|teurer|rincar|plus cher)|(more expensive|teurer|rincar|plus cher).*(subscription|abo)", re.I), ["subscription_price_changes"]),
    (re.compile(r"(answer|antwort|rispond|répond).*(offer|angebot|offerta|offre)|(offer|angebot|offerta|offre).*(15\.? ?dec|15\.? ?dez|15 dic)", re.I), ["mortgage_maturities"]),
    (re.compile(r"\b(19\d\d|20(0\d|1\d|2[0-2]))\b.{0,40}|.{0,60}\b(19\d\d|20(0\d|1\d|2[0-2]))\b", re.I), ["aggregate_bookings"]),  # before the data starts
    (re.compile(r"(can i|could i|can we|kann ich|können wir|posso|possiamo|puis-je|pouvons).{0,30}(afford|do it|spend|buy|go|leisten|kaufen|ausgeben|permett|comprare|spendere|permettre|acheter|dépenser)|"
                r"(want|plan|planning|möchte|will|voglio|vorrei|veux|voudrais).{0,60}(spend|buy|trip|travel|reise|kaufen|ausgeben|viaggio|comprare|spendere|voyage|acheter|dépenser).{0,60}\d|"
                r"when (can|could|will) i (afford|buy|go|do)|wann kann ich|quando potr|quand pourr", re.I), ["afford_plan"]),
    (re.compile(r"(remove|cancel|delete|stop|change|edit|lösch|stopp|änder|annull|cancell|elimin|modific|supprim|annul|modifi).{0,40}(standing order|dauerauftr|ordine permanente|ordre permanent)|"
                r"(standing order|dauerauftr|ordine permanente|ordre permanent).{0,40}(remove|cancel|delete|stop|change|lösch|änder|annull|cancell|elimin|supprim|annul)", re.I), ["standing_orders_manage"]),
    (re.compile(r"credit ?card|kreditkarte|carta di credito|carte de crédit|debit ?card", re.I), ["card_spending"]),
    (re.compile(r"salary|paycheck|payday|get paid|lohn\b|gehalt|stipendio|salaire", re.I), ["next_salary"]),
    (re.compile(r"(balance|saldo|kontostand|solde).{0,40}(future|next|coming|end of|in \d+|forecast|will)|(forecast|predict|prognos|prevision|prévision|vorhersage)", re.I), ["liquidity_forecast"]),
    (re.compile(r"am i saving|saving (something|anything|money)? ?over time|do i (save|put aside)|how am i doing|analysis of my finances|financial (situation|health|overview)|overview of my|spare ich|überblick|wie stehe ich|risparmio qualcosa|come sto|panoramica|est-ce que j'?épargne|aperçu", re.I), ["financial_overview"]),
    (re.compile(r"(make|do|send)\b.{0,15}\bpayments?|pay (my |the )?bills|zahlung(en)? (machen|erfassen|ausführen)|rechnungen (zahlen|bezahlen)|fare (dei |i )?pagament|pagare (le )?fatture|faire (des )?paiements|payer (mes )?factures", re.I), ["payments_overview"]),
    (re.compile(r"\b(targets?|goals?|ziele?|sparziel|obiettiv\w*|objectifs?)\b", re.I), ["savings_goals_status"]),
    (re.compile(r"saron.*(rate|zins|tasso|taux).*(year|jahr|anni|ans)|interest rate of my saron", re.I), ["saron_rate_history"]),
]


def _year_in(q: str, default: int) -> int:
    m = re.search(r"\b(20\d\d)\b", q)
    return int(m.group(1)) if m else default


PRE_RUN = [  # (pattern, tool, args(question, today)) — run in code, results handed to the model as tool results
    (re.compile(r"(mortgage|hypothek|ipotec|hypoth[eè]que)\w*.*(interest|zins|interess|intér)|(interest|zins|interess|intér)\w*.*(mortgage|hypothek|ipotec|hypoth[eè]que)", re.I),
     "mortgage_interest_paid", lambda q, t: {"year": _year_in(q, t.year - 1)}),
    (re.compile(r"(tranche|matur|fällig|ablauf|scaden|échéance|renew|verlänger|rinnov|renouvel)", re.I), "mortgage_maturities", lambda q, t: {}),
    (re.compile(r"(unterhalt|alimente|child support|mantenimento|pension alimentaire)", re.I), "child_support_status", lambda q, t: {}),
]


def _one_line(n: str) -> str:
    d = TOOL_DEFS[n].get("description", "")
    return f"- {n}: {d.split('. ')[0][:110]}"


FORCED: dict = {}  # question → tool forced on the first round by a deterministic hint


FOLLOW_UP = re.compile(r"^\W*(and|und|e|et|also|auch|anche|aussi|what about|und was|e per|et pour|ok|okay|yes|ja|sì|si|oui|no|nein|non)\b|"
                       r"\b(the first|the second|the last|that one|this one|the same|it|that|those|them|der erste|die erste|das erste|den ersten|"
                       r"diese[nrs]?|davon|il primo|la prima|quello|quella|questo|le premier|la première|celui|celle|ça)\b", re.I)


async def route_tools(question: str, history: list[dict], prevs: list[dict], is_refine: bool) -> list[str]:
    picked: list[str] = []
    FORCED.pop(question, None)
    users = [m.get("content", "") for m in (history or []) if m.get("role") == "user"]
    q_route = question
    if len(users) >= 2 and (len(question.split()) <= 7 or FOLLOW_UP.search(question)):
        # a follow-up («remove the first one»): route on the previous question too, and keep the tools just used
        q_route = users[-2] + " → " + question
        picked += [p.get("tool") or p.get("name") for p in (prevs or []) if (p.get("tool") or p.get("name")) in TOOL_DEFS]
    for rx, names in ROUTE_HINTS:
        if rx.search(q_route):
            hit = [n for n in names if n in TOOL_DEFS]
            # a tool is forced only by the customer's own words, never by the previous question alone
            if hit and len(names) == 1 and not is_refine and rx.search(question):
                FORCED[question] = hit[0]
            picked += hit
    if is_refine:
        picked += [p.get("tool") or p.get("name") for p in prevs if (p.get("tool") or p.get("name")) in TOOL_DEFS]
    catalogue = "\n".join(_one_line(n) for n in TOOL_DEFS)
    prompt = ("Pick the tools needed to answer the customer's banking question. Reply ONLY with up to 4 tool names, comma-separated, best first.\n"
              f"Tools:\n{catalogue}\n\nQuestion: {q_route}")
    try:
        r = await llm.chat.completions.create(model=LLM_NAME, messages=[{"role": "user", "content": prompt}], temperature=0, max_tokens=60)
        for n in re.findall(r"[a-z_0-9]+", (r.choices[0].message.content or "").lower()):
            if n in TOOL_DEFS:
                picked.append(n)
    except OpenAIError:
        pass
    out = []
    for n in picked[:6] + CORE_TOOLS:
        if n in TOOL_DEFS and n not in out:
            out.append(n)
    return out



def split_questions(text: str) -> list[str]:
    """Split a message into separate questions: on «?» and on «and also / und auch / e anche / et aussi»."""
    chunks = re.split(r"\?\s+|\?$|\s+(?:and also|and then|und auch|e anche|et aussi)\s+|,?\s+and (?=(?:when|what|how|did|is|are|do|does|where|which|show)\b)|,?\s+und (?=(?:wann|was|wie|wo|welche|zeig)\b)|,?\s+e (?=(?:quando|cosa|come|quanto|dove|quale|mostra)\b)|,?\s+et (?=(?:quand|que|comment|où|quel|montre)\b)", text.strip())
    return [c.strip(" ,;.") for c in chunks if c and len(c.strip().split()) >= 3]


async def plan_part(part: str, led: Ledger, ctx: dict):
    """One sub-question → (tool, args), chosen by the 8B among the tools routed for that part only."""
    names = await route_tools(part, [], [], False)
    forced = FORCED.pop(part, None)
    tools = [{"type": "function", "function": {"name": n, **TOOL_DEFS[n]}} for n in names]
    extra = {"tool_choice": {"type": "function", "function": {"name": forced}}} if forced else {}
    r = await llm.chat.completions.create(model=LLM_NAME, messages=[{"role": "system", "content": system_prompt(led, ctx)}, {"role": "user", "content": part}],
                                          tools=tools, temperature=0, max_tokens=300, **extra)
    calls = r.choices[0].message.tool_calls or []
    if not calls:
        return None
    try:
        return (calls[0].function.name, json.loads(calls[0].function.arguments or "{}"))
    except ValueError:
        return (calls[0].function.name, {})

_ensure_params()

@app.post("/api/chat")
async def chat(req: ChatRequest, request: Request) -> dict:
    token = req.context.get("access_token")
    if not token:
        raise HTTPException(400, "no access_token in context")
    try:
        led = await ledger_for(token, req.context.get("today"))
    except httpx.HTTPError as e:
        raise HTTPException(502, f"banking API: {e}")
    store.apply_overrides(led)
    cid = store._cid(led)
    conv = req.conversation_id if req.conversation_id and store.get_conversation(cid, req.conversation_id) else None
    last_user = next((m.get("content", "") for m in reversed(req.messages) if m.get("role") == "user"), "")
    if conv is None:
        conv = store.new_conversation(cid, last_user[:60])
    store.add_message(conv, "user", last_user, cid=cid)
    t0 = time.time()

    # 1. INPUT GUARDRAIL — deterministic, before the LLM sees anything
    decision = G.check(last_user, led, req.context)
    G.log(decision, cid, last_user)
    if decision["action"] != "allow":
        return guardrail_answer(led, cid, conv, decision, last_user, t0)

    # 2. REFINE — the tool call behind the result being refined (Refine button) or the last result of the conversation
    prev = calls.by_block(cid, req.refine_block_id) if req.refine_block_id else None
    prevs = [prev] if prev else calls.last_calls(cid, conv, 2)
    is_refine = bool(req.refine_block_id) or bool(prevs and REFINE_RX.search(last_user))
    target_widget = next((p for p in prevs if p.get("widget_id")), None) if is_refine else None
    live_wanted = bool(MONTHLY_RX.search(last_user) and (DASHBOARD_RX.search(last_user) or re.search(r"\bwidget\b", last_user, re.I))) or bool(target_widget and target_widget.get("live_key"))
    # «put that chart on my dashboard (and update it every month)» as a follow-up: pin the result just shown,
    # recomputed from its stored tool call, without asking the model (it would build a new aggregate)
    if DASHBOARD_RX.search(last_user) and PIN_REF_RX.search(last_user) and PIN_VERB_RX.match(last_user) and not NEW_DATA_RX.search(last_user) and not req.refine_block_id:
        pinned = await pin_previous(req.context, led, cid, conv, last_user, live=bool(MONTHLY_RX.search(last_user)),
                                    lang=decision["lang"], base=public_base(request), t0=t0)
        if pinned:
            return pinned

    chosen = await route_tools(last_user, req.messages, prevs, is_refine)
    tools = [{"type": "function", "function": {"name": n, **TOOL_DEFS[n]}} for n in chosen]
    cat_hint = refine_category(last_user, strict=not is_refine)
    lang = decision["lang"]   # language of the customer's last message (guardrails.detect_language: de/en/it/fr)
    msgs = [{"role": "system", "content": system_prompt(led, req.context) + refine_context(prevs, is_refine)
             + (f"\nThe customer means the category '{cat_hint}': pass category='{cat_hint}'." if cat_hint else "")
             + f"\nAnswer in {LANG_NAME[lang]}."}, *req.messages[-12:]]   # language enforced per turn (last system line)
    sources = [m.get("content", "") for m in req.messages if m.get("role") in ("user", "assistant")]  # earlier answers were already checked
    blocks: list[dict] = []
    made: list[tuple[str, dict, list[dict]]] = []   # (tool, args, blocks) for the tool-call memory
    reply = ""  # if the model keeps calling tools until MAX_ROUNDS, the wording is asked for below without tools
    forced = FORCED.pop(last_user, None)
    # multi-part questions («…interest in 2025, and when does my next tranche mature?»): run each clearly
    # requested tool in code first, so no part is answered from a guess
    pre = [(t, fn(last_user, led.today)) for rx, t, fn in PRE_RUN if t in TOOL_DEFS and rx.search(last_user)]
    # several questions in one message («…? …?» or «… and also …»): plan each part separately with the 8B
    # (its own routed tools, one call each), so no part is silently dropped
    parts = split_questions(last_user)
    if len(parts) >= 2 and len(pre) < 2 and not req.context.get("attachments"):
        pre = []
        for part in parts[:4]:
            try:
                plan = await plan_part(part, led, req.context)
            except Exception:
                plan = None
            if plan and plan not in pre:
                pre.append(plan)
    # follow-up that only changes the period («and in September?», «und letzten Monat?»): the same tool as the
    # previous answer, with the new period resolved in code
    followup = pick_item = False
    if not pre and prevs and not is_refine and len(last_user.split()) <= 7 and FOLLOW_UP.search(last_user):
        per = P.resolve(last_user, led.today)
        p0 = prevs[0]
        props = (TOOL_DEFS.get(p0.get("tool"), {}).get("parameters") or {}).get("properties", {})
        if per and "date_from" in props:
            pre, followup = [(p0["tool"], {**(p0.get("args") or {}), "date_from": per[0], "date_to": per[1]})], True
        ordm = re.search(r"\b(first|second|third|last|erste\w*|zweite\w*|letzte\w*|prim\w*|second\w*|ultim\w*|premi\w*|derni\w*)\b", last_user, re.I)
        if not followup and ordm and "which" in props:   # «the first one» → the same tool, that item
            w = ordm.group(1).lower()
            which = "first" if w.startswith(("first", "erst", "prim", "premi")) else "second" if w.startswith(("second", "zweit")) else \
                    "third" if w.startswith("third") else "last"
            pre, followup = [(p0["tool"], {**(p0.get("args") or {}), "which": which})], True
            pick_item = True
    if (len(pre) >= 2 or followup) and not (req.context.get("attachments")):
        forced = None
        for i, (tname, targs) in enumerate(pre):
            try:
                res, bl = run_tool(led, tname, targs)
            except Exception as e:
                res, bl = {"error": str(e)[:200]}, []
            for b in bl:
                b["id"] = uuid.uuid4().hex[:10]
            blocks += bl
            made.append((tname, targs, bl))
            brief = L.dumps(_brief_ids(res))
            sources.append(brief)
            cid_ = f"call_pre{i}"
            msgs += [{"role": "assistant", "content": "", "tool_calls": [{"id": cid_, "type": "function", "function": {"name": tname, "arguments": replay_args(tname, json.dumps(targs))}}]},
                     {"role": "tool", "tool_call_id": cid_, "content": brief[:6000]}]
        msgs[0]["content"] += "\nThe question has several parts: answer EVERY part, each with the exact figures and dates from the tool results."
    # attached document (paperclip): read it in code, as if the model had called read_document, and let the model
    # answer from it in one call without tools (short prompt, no tool-call loops). Falls back to the normal loop.
    doc_answered = False
    att = [a for a in (req.context.get("attachments") or []) if isinstance(a, str)]
    if att and "read_document" in PLUGINS:
        res, bl = run_tool(led, "read_document", {"doc_id": att[-1], "doc_ids": att, "question": last_user})   # all attachments
        for b in bl:
            b["id"] = uuid.uuid4().hex[:10]
        blocks += bl
        brief = L.dumps(_brief_ids(res))
        sources.append(brief)
        msgs += [{"role": "assistant", "content": "", "tool_calls": [{"id": "call_doc0", "type": "function", "function": {
                     "name": "read_document", "arguments": json.dumps({"doc_id": att[-1]})}}]},
                 {"role": "tool", "tool_call_id": "call_doc0", "content": brief[:12000]}]
        try:
            resp = await llm.chat.completions.create(model=LLM_NAME, messages=msgs, temperature=0.2, max_tokens=700)
            reply = resp.choices[0].message.content or reply
            doc_answered = bool(resp.choices[0].message.content)
            if doc_answered and res.get("must_mention") and res.get("must_mention_key", "") not in reply:
                reply = reply.rstrip() + "\n\n" + res["must_mention"]   # e.g. free debt counselling on a reminder
            for key, txt in (res.get("must_mention_more") or []) if doc_answered else []:
                if key.lower() not in reply.lower():   # e.g. «Lina's youth account stays untouched»
                    reply = reply.rstrip() + "\n\n" + txt
        except OpenAIError:
            pass
    for rnd in range(0 if doc_answered else MAX_ROUNDS):
        try:
            extra = {"tool_choice": {"type": "function", "function": {"name": forced}}} if (forced and rnd == 0) else {}
            resp = await llm.chat.completions.create(model=LLM_NAME, messages=msgs, tools=tools, temperature=0.2, max_tokens=700, **extra)
        except OpenAIError as e:
            raise HTTPException(502, f"model: {e}")
        m = resp.choices[0].message
        if not m.tool_calls:
            reply = m.content or ""
            if "<|tools_prefix|>" in reply or reply.lstrip().startswith('[{"'):
                reply = ""   # the model wrote a tool call as text: ask for the wording below instead
            break
        msgs.append({"role": "assistant", "content": m.content or "", "tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": replay_args(c.function.name, c.function.arguments)}} for c in m.tool_calls]})
        for c in m.tool_calls:
            args = {}
            try:
                args = json.loads(c.function.arguments or "{}")
                args = enforce_refine(c.function.name, args, prevs[0] if (is_refine and prevs) else None, last_user, cat_hint)
                if not is_refine and c.function.name in TOOL_DEFS:   # periods named by the customer are resolved in code
                    args = P.fill(TOOL_DEFS[c.function.name].get("parameters"), args, last_user, led.today)
                # policy & tooling guardrail: arguments may only name this customer's own accounts/loans/cards
                err = G.check_tool_args(led, c.function.name, args) if c.function.name in TOOL_DEFS else f"unknown tool {c.function.name}"
                if err:
                    G.log({"action": "refuse", "rule": "tool-scope", "reason": err, "lang": decision["lang"]}, cid, f"{c.function.name} {args}", layer="tool")
                    res, bl = {"error": err}, []
                else:
                    res, bl = run_tool(led, c.function.name, args)
            except Exception as e:  # tool errors go back to the model as text
                res, bl = {"error": str(e)[:200]}, []
            for b in bl:
                b["id"] = uuid.uuid4().hex[:10]
            blocks += bl
            if "error" not in res:
                made.append((c.function.name, args, bl))
            brief = L.dumps(_brief_ids(res))
            sources.append(brief)
            msgs.append({"role": "tool", "tool_call_id": c.id, "content": brief[:12000]})
    if not reply.strip() and blocks:
        # the model sometimes stops after the tool call: ask once more for the wording, without tools
        try:
            resp = await llm.chat.completions.create(model=LLM_NAME, messages=msgs + [{"role": "user", "content": "Please answer my question now, briefly, using the tool results above."}],
                                                     temperature=0.2, max_tokens=500)
            reply = resp.choices[0].message.content or ""
        except OpenAIError:
            pass
    if "<|tools_prefix|>" in reply or reply.lstrip().startswith(("[{", "{\"")):
        reply = ""   # a tool call leaked as text even after the retry
    if not reply.strip():
        # last resort: the verdicts the tools computed (exact, already traceable) instead of an empty answer
        vs = []
        for src in sources:
            try:
                v = json.loads(src).get("verdict") if src.lstrip().startswith("{") else None
            except ValueError:
                v = None
            if v and v not in vs:
                vs.append(v)
        reply = " ".join(vs[:3])
    if pick_item:
        # «the first one»: answer with the item the tool picked, not with a repeat of the previous answer
        for src in sources:
            try:
                v = json.loads(src).get("verdict") if src.lstrip().startswith("{") else None
            except ValueError:
                v = None
            if isinstance(v, str):
                reply = v
                break
    if YN_QUESTION.search(last_user or "") and reply.strip() and not YN_START.search(reply[:40]):
        # yes/no question: lead with the yes/no the tool computed, if the model dropped it
        yn = None
        for src in sources:
            try:
                v = json.loads(src).get("verdict") if src.lstrip().startswith("{") else None
            except ValueError:
                v = None
            if isinstance(v, str) and re.match(r"\s*(yes|no)\b", v, re.I):
                yn = v.strip()[:3].lower().startswith("yes")
                break
        if yn is not None:
            reply = YN_WORD[lang if lang in YN_WORD else "en"][0 if yn else 1] + ": " + reply[0].lower() + reply[1:]
    if reply.strip() and not re.search(r"\b(loan|credit|kredit|leasing|lease|mortgage|hypothek|prestito|credito|ipoteca|prêt|crédit|hypoth)", last_user or "", re.I):
        # never promote credit: drop sentences that suggest borrowing or «alternative funding», unless the customer asked about loans
        sents = re.split(r"(?<=[.!?])\s+", reply)
        keep = [x for x in sents if not NO_CREDIT.search(x)]
        if keep and len(keep) < len(sents):
            reply = " ".join(keep)
    if FX_SCENARIO.search(last_user or "") and reply.strip() and not re.search(r"exchange rate|wechselkurs|cambio|taux de change|predict|forecast", reply, re.I):
        reply = reply.rstrip() + "\n\n" + FX_NOTE.get(lang, FX_NOTE["en"])
    if TAX_TOPIC.search(last_user or "") and reply.strip() and not TAX_DISCLAIMED.search(reply):
        # taxes: the «indication only, no tax advice» sentence is added in code, never left to the model
        reply = reply.rstrip() + "\n\n" + TAX_NOTE.get(lang, TAX_NOTE["en"])
    reply = reply.replace("\u202f", " ").replace("\u00a0", " ")
    reply = await enforce_language(reply, lang)
    if not reply.strip():
        reply = "Here is what I found in your transactions:" if blocks else "Sorry, I could not answer that. Could you rephrase it?"
    text, bad = guard(reply, sources)
    for tool_name, args, bl in made:   # remember which tool call produced which block (refine + live widgets)
        if bl:
            for i, b in enumerate(bl):
                calls.record(cid, conv, tool_name, args, led.today.isoformat(), b, i)
        else:
            calls.record(cid, conv, tool_name, args, led.today.isoformat())
    seen_titles, uniq = set(), []
    for b in blocks:   # the same table twice (tool called again by the model) is shown once
        key = (b.get("kind"), b.get("title"))
        if key in seen_titles and b.get("kind") in ("table", "proposal", "chart", "kpi"):
            continue
        seen_titles.add(key)
        uniq.append(b)
    blocks = uniq
    base = public_base(request)
    if WIDGET_ASK.search(last_user or "") and not target_widget and not any(b.get("auto_pin") for b in blocks):
        # the customer asked for a widget: pin the first result block, even if the model answered via a data tool
        first = next((b for b in blocks if b.get("kind") in ("table", "chart", "kpi", "forecast", "daily") and b.get("pinnable", True)), None)
        if first:
            first["auto_pin"] = True
    for b in blocks:
        auto = b.pop("auto_pin", False)
        if target_widget and b.get("kind") in ("chart", "table", "kpi", "forecast", "daily"):
            # refine of a pinned widget: update it in place instead of adding a second one
            try:
                await update_widget(req.context, b, target_widget, cid, base)
                b["pinned_widget_id"], b["updated_widget"], b["pinnable"] = target_widget["widget_id"], True, False
            except Exception as e:
                b["pin_error"] = str(e)[:120]
            target_widget = None
        elif auto:
            try:
                pinned = await pin_block(req.context, b, live=live_wanted, base_url=base)
                b["pinned_widget_id"] = pinned.get("widget_id")
                b["live"] = pinned.get("live", False)
                b["pinnable"] = False
            except Exception as e:
                b["pin_error"] = str(e)[:120]
    if (live_wanted or DASHBOARD_RX.search(last_user)) and not is_refine and not any(b.get("pinned_widget_id") for b in blocks):
        # «put it on my dashboard (and update it monthly)» but the model did not use create_widget: pin the main result
        b = next((x for x in blocks if x.get("pinnable") and x.get("kind") in ("chart", "table", "kpi", "forecast", "daily")), None)
        if b:
            try:
                pinned = await pin_block(req.context, b, live=live_wanted, base_url=base)
                b["pinned_widget_id"], b["live"], b["pinnable"] = pinned.get("widget_id"), pinned.get("live", False), False
            except Exception as e:
                b["pin_error"] = str(e)[:120]
    store.add_message(conv, "assistant", text, blocks=blocks, guard={"ok": not bad, "blocked_numbers": bad}, model=LLM_NAME, cid=cid)
    for b in blocks:
        if b["kind"] in ("chart", "forecast", "table", "kpi"):
            store.add_artifact(cid, "chart", b.get("title"), b.get("id"), conversation_id=conv)
    return {"reply": text, "conversation_id": conv, "blocks": blocks, "guard": {"ok": not bad, "blocked_numbers": bad},
            "guardrail": {k: decision[k] for k in ("action", "rule", "reason", "lang")}, "refine": is_refine,
            "model": LLM_NAME, "seconds": round(time.time() - t0, 1)}


REFINE_RX = re.compile(r"^\s*refine\b|\b(instead|as an? (bar|line|pie|donut)|bar chart|line chart|pie chart|donut|as a table|only (the )?\w+|compare|vergleich\w*|"
                       r"stattdessen|als (balken|linien|torten|tabelle)\w*|nur (die |den )?\w+|invece|solo (i |le )?\w+|come (grafico|tabella)|confronta\w*|"
                       r"plutôt|seulement|uniquement|compar\w*|en (barres|tableau)|last \d+ months|letzten \d+ monate|ultimi \d+ mesi|derniers \d+ mois)\b", re.I)
DASHBOARD_RX = re.compile(r"\b(on|to|onto) (my |the )?dashboard|\bpin (it|this|that)|aufs? (mein )?dashboard|sulla (mia )?dashboard|sul (mio )?dashboard|nella (mia )?dashboard|sur (mon |le )?tableau de bord|add to dashboard", re.I)
MONTHLY_RX = re.compile(r"\b(update[sd]? (it |itself )?(every month|monthly)|(refresh|recompute)\w* (it )?(every month|monthly)|keep (it )?(up to date|updated)|"
                        r"aktualisier\w* (sie |es |ihn |das )?(jeden monat|monatlich)|à jour (chaque mois|tous les mois|mensuellement)|"
                        r"monatlich (aktualis|erneuer)\w*|jeden monat (aktualis|erneuer)\w*|aktuell (halten|bleiben)|aggiorn\w* (ogni mese|mensilmente)|"
                        r"(mis|mettre|met) à jour (chaque mois|mensuellement)|update monthly|live widget)\b", re.I)


PIN_VERB_RX = re.compile(r"\s*((please|bitte|per favore|s'il (te|vous) pla[iî]t|can you|could you|kannst du|können sie|puoi|pouvez-vous|peux-tu)[,\s]+)?"
                         r"(put|pin|add|save|place|move|setz\w*|stell\w*|füg\w*|leg\w*|pinn\w*|speicher\w*|metti\w*|aggiung\w*|salva\w*|fissa\w*|mets|mettez|ajout\w*|épingl\w*|place\w*)\b", re.I)
NEW_DATA_RX = re.compile(r"\b(create|show|list|listing|build|make|erstell\w*|zeig\w*|crea\w*|mostra\w*|montr\w*|crée\w*)\b", re.I)
PIN_REF_RX = re.compile(r"\b(that|this|it|the (same )?(chart|graph|table|widget|result)|das|dies\w*|sie|es|ihn|den|quell\w*|quest\w*|lo|la|ça|cela|ce|le graphique)\b", re.I)
PIN_DONE = {
    "en": ("Done: «{t}» is now on your dashboard{live}.", " and is updated every month from your bookings"),
    "de": ("Erledigt: «{t}» ist jetzt auf Ihrem Dashboard{live}.", " und wird jeden Monat aus Ihren Buchungen aktualisiert"),
    "it": ("Fatto: «{t}» è ora sulla sua dashboard{live}.", " e viene aggiornato ogni mese dai suoi movimenti"),
    "fr": ("C'est fait: «{t}» est maintenant sur votre tableau de bord{live}.", " et sera mis à jour chaque mois à partir de vos transactions"),
}
PIN_ALREADY = {"en": "«{t}» is already on your dashboard{live}.", "de": "«{t}» ist bereits auf Ihrem Dashboard{live}.",
               "it": "«{t}» è già sulla sua dashboard{live}.", "fr": "«{t}» est déjà sur votre tableau de bord{live}."}


async def pin_previous(context: dict, led: Ledger, cid: str, conv: int, question: str, live: bool, lang: str, base: str, t0: float) -> dict | None:
    """Follow-up «put that chart on my dashboard (and update it monthly)»: pin the newest result block of this
    conversation. The block is recomputed in code from its stored tool call (same path as the live refresh), keeps its
    block id (so the monthly refresh URL points at that tool call) and is pinned; no model call. None → normal flow."""
    rows = [r for r in calls.last_calls(cid, conv, 8) if r.get("block_id") and r.get("block_kind") in ("chart", "table", "kpi", "forecast")]
    if not rows:
        return None
    want_chart = re.search(r"chart|graph|grafik|diagramm|grafico|graphique", question, re.I)
    row = next((r for r in rows if want_chart and r["block_kind"] in ("chart", "forecast")), rows[0])
    try:
        _, bl = run_tool(led, row["tool"], row["args"])
    except Exception:
        return None
    same = [b for b in bl if b.get("kind") == row.get("block_kind")]
    b = bl[row["block_index"]] if row.get("block_index") is not None and row["block_index"] < len(bl) else (same[0] if same else None)
    if not b or b.get("kind") not in ("chart", "table", "kpi", "forecast"):
        return None
    b = dict(b)
    b.pop("_result", None)
    b.pop("auto_pin", None)
    b["id"] = row["block_id"]
    title = b.get("title") or (b.get("spec") or {}).get("title") or "Chart"
    live_txt = PIN_DONE[lang][1] if live else ""
    try:
        if row.get("widget_id"):
            if live and not row.get("live_key"):
                calls.make_live(cid, row["block_id"], context.get("access_token"))
                row = calls.by_block(cid, row["block_id"]) or row
                await update_widget(context, b, row, cid, base)
                text = PIN_DONE[lang][0].format(t=title, live=live_txt)
            else:
                text = PIN_ALREADY[lang].format(t=title, live=PIN_DONE[lang][1] if row.get("live_key") else "")
            b["pinned_widget_id"], b["live"] = row["widget_id"], bool(live or row.get("live_key"))
        else:
            pinned = await pin_block(context, b, live=live, base_url=base)
            b["pinned_widget_id"], b["live"] = pinned.get("widget_id"), pinned.get("live", False)
            text = PIN_DONE[lang][0].format(t=title, live=live_txt if b["live"] else "")
    except Exception as e:
        b["pin_error"] = str(e)[:120]
        return None
    b["pinnable"] = False
    store.add_message(conv, "assistant", text, blocks=[b], guard={"ok": True, "blocked_numbers": []}, model="pin (no LLM)", cid=cid)
    store.add_artifact(cid, "chart", title, b["id"], conversation_id=conv)
    return {"reply": text, "conversation_id": conv, "blocks": [b], "guard": {"ok": True, "blocked_numbers": []},
            "guardrail": {"action": "allow", "rule": "allow", "reason": "pin previous result", "lang": lang}, "refine": False,
            "pinned_previous": {"tool": row["tool"], "block_id": row["block_id"], "live": b.get("live", False)},
            "model": "pin (no LLM)", "seconds": round(time.time() - t0, 1)}


CAT_WORDS = [  # multilingual words → the fixed category labels of the ledger (trustroom_lib.CATS)
    ("Restaurant & Ausgang", r"restaurants?|dining|eating out|bars?|ausgang|ristorant\w*|uscite|sorties?"),
    ("Lebensmittel", r"groceries|grocery|supermarket|food shopping|lebensmittel|einkauf|alimentari|spesa|courses|épicerie"),
    ("Mobilität", r"transport|mobility|mobilität|travel to work|sbb|car|auto|mobilità|trasporti|transports?"),
    ("Freizeit & Ferien", r"leisure|holidays?|vacation|freizeit|ferien|tempo libero|vacanze|loisirs|vacances"),
    ("Abos & Telekom", r"subscriptions?|telecom|abos?|abonnement\w*|abbonament\w*"),
    ("Gesundheit", r"health|medical|pharmacy|gesundheit|apotheke|salute|farmacia|santé|pharmacie"),
    ("Shopping", r"shopping|clothes|kleider|vestiti|vêtements"),
    ("Wohnen & Nebenkosten", r"rent|housing|wohnen|miete|affitto|casa|loyer|logement"),
    ("Versicherungen", r"insurance|versicherung\w*|assicurazion\w*|assurances?"),
    ("Kinder & Familie", r"kids|children|childcare|family|kinder|familie|bambini|famiglia|enfants|famille"),
]


SPEND_WORDS = r"(spending|spent|costs?|expenses|ausgaben|kosten|spese|costi|dépenses|frais)"


def refine_category(text: str, strict: bool = False) -> str | None:
    """«only restaurants» → 'Restaurant & Ausgang'. Refine: needs only/nur/solo/seulement/just. New question (strict):
    the category word must stand right next to a spending word («grocery spending», «Ausgaben für Restaurants»)."""
    if not strict and not re.search(r"\b(only|just|nur|solo|soltanto|seulement|uniquement|filter)\b", text, re.I):
        return None
    for cat, rx in CAT_WORDS:
        if strict:
            if re.search(r"\b(" + rx + r")\s+" + SPEND_WORDS + r"\b|\b" + SPEND_WORDS + r"\s+(on|for|für|per|pour|in|im|at)\s+(the\s+|die\s+|den\s+)?(" + rx + r")\b", text, re.I):
                return cat
        elif re.search(r"\b(" + rx + r")\b", text, re.I):
            return cat
    return None


LANG_NAME = {"de": "German", "en": "English", "it": "Italian", "fr": "French"}


async def enforce_language(reply: str, lang: str) -> str:
    """Cheap check: if the answer is in another language than the question, ask the 8B once (no tools) to translate.
    The output guard runs afterwards, so a translation that changes a number is still caught."""
    if len(re.findall(r"\w+", reply)) < 6 or G.detect_language(reply, lang) == lang:
        return reply
    try:
        resp = await llm.chat.completions.create(model=LLM_NAME, temperature=0, max_tokens=700, messages=[
            {"role": "system", "content": f"You translate. Output only the translation in {LANG_NAME[lang]}."},
            {"role": "user", "content": f"Translate your answer to {LANG_NAME[lang]}, keep every number exactly (same digits, same separators):\n\n{reply}"}])
        out = (resp.choices[0].message.content or "").strip()
        return out if out and G.detect_language(out, lang) == lang else reply
    except OpenAIError:
        return reply


def enforce_refine(name: str, args: dict, prev: dict | None, text: str, cat_hint: str | None) -> dict:
    """The 8B model sometimes drops part of a refine. What the customer said explicitly is enforced in code:
    a category filter, staying on «spending» when the previous result was spending, and «compare with <year>»."""
    if name not in ("create_widget", "aggregate_bookings", "spending_by_category"):
        return args
    args = dict(args)
    tgt = args.setdefault("data_args", {}) if name == "create_widget" else args
    if cat_hint and not tgt.get("category"):
        tgt["category"] = cat_hint
    if prev:
        pa = prev["args"].get("data_args", prev["args"]) if prev["tool"] == "create_widget" else prev["args"]
        was_spending = prev["tool"] == "spending_by_category" or pa.get("direction") == "debit" or (prev["tool"] == "create_widget" and pa.get("direction") != "credit")
        if was_spending and (name == "aggregate_bookings" or tgt is not args) and not tgt.get("direction"):
            tgt["direction"] = "debit"
        m = re.search(r"\b(compare|vergleich\w*|confront\w*|compar\w*)\b.{0,25}\b(20\d\d)\b", text, re.I)
        if m and (pa.get("date_from") or tgt.get("date_from")):
            year = int(m.group(2))   # base = the period of the result being refined, extended back to the same months of <year>
            f = dt.date.fromisoformat((pa.get("date_from") or tgt["date_from"])[:10])
            t = (pa.get("date_to") or tgt.get("date_to") or f.isoformat())[:10]
            if year < f.year:
                tgt["date_from"], tgt["date_to"] = f.replace(year=year).isoformat(), t
                tgt["group_by"] = "month"
    return args


def refine_context(prevs: list[dict], is_refine: bool) -> str:
    """The previous tool call(s) of this conversation, so a follow-up can re-call the tool with changed arguments."""
    if not prevs:
        return ""
    lines = [f"- tool {p['tool']} with args {json.dumps(p['args'], ensure_ascii=False)}" + (" (pinned on the dashboard)" if p.get("widget_id") else "")
             for p in prevs]
    return ("\nPrevious result(s) in this conversation, newest first:\n" + "\n".join(lines) + "\n"
            + ("The customer now wants to REFINE the first one. Call a tool again with the same arguments, changing only what the customer asks: "
               "another period → change date_from/date_to; a filter (e.g. only restaurants) → add category or q; «compare with 2025» → group_by month over both periods; "
               "another chart type → create_widget with type bar_chart/line_chart/pie_chart/table and data_tool/data_args from the previous call. "
               "Do not ask a question back; make the change." if is_refine else
               "If the customer refers to «it», «that chart» or asks for a change, re-call that tool with modified arguments."))


def advisor_block(led: Ledger, lang: str, question: str) -> dict:
    """«Bring in an advisor»: the customer's personal contact from GET /customer (advisor). The e-banking has no
    messages route (panel-context §5), so the button reveals phone and e-mail; the customer decides to call or write."""
    adv = (led.customer or {}).get("advisor") or {}
    personal = bool(adv.get("name")) and "kein persönlicher" not in adv.get("name", "").lower()
    txt = {"en": "Your advisor can look at this with you. Nothing is shared until you get in touch yourself.",
           "de": "Ihre Beraterin oder Ihr Berater schaut das gerne mit Ihnen an. Es wird nichts weitergegeben, bis Sie sich selbst melden.",
           "it": "Il suo consulente può esaminarlo con lei. Nulla viene condiviso finché non è lei a contattarlo.",
           "fr": "Votre conseiller peut examiner cela avec vous. Rien n'est transmis tant que vous ne le contactez pas vous-même."}[lang]
    return {"kind": "advisor", "title": "Your personal contact" if personal else "Advice", "pinnable": False, "booking_ids": [],
            "spec": {"name": adv.get("name") or "Customer service", "phone": adv.get("phone"), "email": adv.get("email"), "personal": personal,
                     "text": txt, "subject": "Question from my TrustRoom", "question": (question or "")[:300], "deep_link": None}}


def advice_facts(led: Ledger, rule: str) -> list[dict]:
    """Neutral facts shown with a declined advice question: the mortgage tranches (rate forecast / SARON or fixed)
    or the account balances (investment / which product). Straight from the banking API, nothing ranked."""
    try:
        mort = [x for x in (led.loans or []) if x.get("loan_type") == "mortgage"]
        if re.search(r"mortgage|rate", rule) and mort:
            rows_ = [{"tranche": f"{x.get('product')} {x.get('number')}", "balance": x.get("balance"),
                      "rate": (f"{x['interest_rate']:.2f} %" if x.get("rate_type") == "fixed" and x.get("interest_rate") is not None
                               else f"SARON + {x.get('margin')} %" if x.get("margin") is not None else str(x.get("interest_rate") or "")),
                      "maturity": x.get("maturity_date"), "interest_per_year": x.get("annual_interest_chf")} for x in mort]
            return [{"kind": "table", "title": "Your mortgage today", "pinnable": False, "booking_ids": [],
                     "spec": {"type": "table", "title": "Your mortgage today", "currency": "CHF",
                              "footnote": "Facts from your e-banking. No recommendation and no interest-rate forecast.",
                              "columns": [{"key": "tranche", "label": "Tranche"}, {"key": "balance", "label": "Amount", "format": "currency"},
                                          {"key": "rate", "label": "Rate"}, {"key": "maturity", "label": "Matures", "format": "date"},
                                          {"key": "interest_per_year", "label": "Interest / year", "format": "currency"}], "rows": rows_}}]
        _, bl = run_tool(led, "get_accounts", {})
        for b in bl:
            b["spec"] = {**b["spec"], "footnote": (b["spec"].get("footnote") or "") + " No product recommendation."}
        return bl
    except Exception:
        return []


def guardrail_answer(led: Ledger, cid: str, conv: int, d: dict, question: str, t0: float) -> dict:
    """Fixed answer for refuse / redirect / advisor: the LLM is not called."""
    blocks = [dict(b) for b in d.get("blocks", [])]
    if d["action"] == "advisor" and str(d.get("rule", "")).startswith("advice:"):
        blocks += advice_facts(led, d["rule"])   # neutral facts from the customer's own data, no recommendation
    if d["action"] == "advisor":
        blocks.append(advisor_block(led, d["lang"], question))
    for b in blocks:
        b["id"] = uuid.uuid4().hex[:10]
    g = {"ok": True, "blocked_numbers": [], "input_guardrail": {k: d[k] for k in ("action", "rule", "reason")}}
    store.add_message(conv, "assistant", d["reply_text"], blocks=blocks, guard=g, model="guardrail", cid=cid)
    return {"reply": d["reply_text"], "conversation_id": conv, "blocks": blocks, "guard": {"ok": True, "blocked_numbers": []},
            "guardrail": {k: d[k] for k in ("action", "rule", "reason", "lang")}, "model": "guardrail (no LLM)",
            "seconds": round(time.time() - t0, 2)}


def public_base(request: Request | None) -> str:
    """Base URL the customer's browser can reach this service at (for the widget refresh URL)."""
    return os.getenv("TRUSTROOM_PUBLIC_URL") or (str(request.base_url).rstrip("/") if request else "http://localhost:3001")


# ------------------------------------------------------------------------------------------- pin
@app.post("/api/pin")
async def pin(req: PinRequest, request: Request) -> dict:
    return await pin_block(req.context, req.block, live=req.live, base_url=public_base(request))


def widget_custom(b: dict) -> dict:
    """The `custom` object of a dashboard widget for a result block (declarative spec + booking IDs)."""
    spec = dict(b.get("pin_spec") or b.get("spec") or {})   # daily chart: a declarative line spec for the dashboard
    if b.get("kind") == "forecast" and not b.get("pin_spec"):
        spec = {k: spec[k] for k in ("type", "title", "currency", "data", "footnote") if k in spec}
    if b.get("kind") not in ("chart", "table", "kpi", "forecast", "daily"):
        raise HTTPException(400, "this block cannot be pinned")
    return {"format": "declarative", "created_by": "TrustRoom (Apertus)", "spec": spec,
            "source": {"booking_ids": (b.get("booking_ids") or [])[:400]}}


MONTH_SECONDS = 30 * 24 * 3600


async def update_widget(context: dict, b: dict, row: dict, cid: str, base_url: str | None) -> None:
    """Refine of a pinned result: PATCH the existing widget, keep its refresh URL pointing at the new tool call."""
    token = context.get("access_token")
    custom = widget_custom(b)
    if row.get("live_key"):
        calls.transfer_live(row, b.get("id"))
        custom["refresh"] = {"mode": "endpoint", "url": f"{base_url}/api/widget-data/{row['live_key']}", "interval_seconds": MONTH_SECONDS}
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=20) as http:
        r = await http.patch(f"/dashboards/{row['dashboard_id']}/widgets/{row['widget_id']}", json={"title": b.get("title"), "custom": custom})
    if r.status_code >= 400:
        raise HTTPException(r.status_code, r.text[:300])
    calls.set_widget(cid, b.get("id"), row["widget_id"], row["dashboard_id"])
    store.remember_widget(cid, "trustroom", b.get("id") or "", row["widget_id"], row["dashboard_id"])


async def pin_block(context: dict, b: dict, live: bool = False, base_url: str | None = None) -> dict:
    token = context.get("access_token")
    req = PinRequest(context=context, block=b)
    body = {"type": "custom", "title": b.get("title"), "custom": widget_custom(b)}
    cid = None
    if live and b.get("id"):
        led0 = await ledger_for(token, context.get("today"))
        cid = store._cid(led0)
        key = calls.make_live(cid, b["id"], token)
        if key:   # «update monthly»: the e-banking fetches fresh content from our endpoint
            body["custom"]["refresh"] = {"mode": "endpoint", "url": f"{base_url or public_base(None)}/api/widget-data/{key}", "interval_seconds": MONTH_SECONDS}
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=20) as http:
        dash = req.context.get("dashboard_id")
        if not dash:
            ds = (await http.get("/dashboards")).json()["items"]
            dash = next((d["id"] for d in ds if d.get("is_default")), ds[0]["id"])
        r = await http.post(f"/dashboards/{dash}/widgets", json=body)
    if r.status_code >= 400:
        raise HTTPException(r.status_code, r.text[:300])
    forget(token)
    try:
        led = await ledger_for(token, req.context.get("today"))
        cid = store._cid(led)
        store.add_artifact(cid, "widget", b.get("title"), r.json().get("id"), meta={"dashboard_id": dash, "live": "refresh" in body["custom"]})
        if b.get("id"):
            calls.set_widget(cid, b["id"], r.json().get("id"), dash)
    except Exception:
        pass
    return {"widget_id": r.json().get("id"), "dashboard_id": dash, "live": "refresh" in body["custom"]}


# ------------------------------------------------------------------------------------------- live widgets
@app.get("/api/widget-data/{key}")
async def widget_data(key: str) -> JSONResponse:
    """Refresh endpoint of a pinned «update monthly» widget (custom-widgets.md §6). The e-banking calls it from the
    browser without a token; the unguessable key identifies one stored tool call. The block is recomputed in code from
    the customer's current bookings, with the period moved forward by the months elapsed since pinning."""
    cors = {"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"}
    row = calls.by_key(key)
    if not row or not row.get("live_token"):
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
        b.pop("_result", None)
        custom = widget_custom(b)
    except Exception as e:  # the e-banking then shows the stored version with «Live data unavailable»
        return JSONResponse({"detail": f"could not recompute: {str(e)[:120]}"}, status_code=502, headers=cors)
    return JSONResponse({"format": custom["format"], "spec": custom["spec"], "source": custom["source"]}, headers=cors)


# ------------------------------------------------------------------------------------------- proactive alerts
def _ch(n: float) -> str:
    return f"{float(n):,.2f}".replace(",", "'")


@app.post("/api/alerts")
async def alerts(req: CtxRequest) -> dict:
    """Up to 3 calm, proactive hints when the TrustRoom opens, computed in code (no LLM): regular income that has not
    arrived, balance going below zero before the next salary, bills due in the next 7 days."""
    token = req.context.get("access_token")
    if not token:
        raise HTTPException(400, "no access_token in context")
    led = await ledger_for(token, req.context.get("today"))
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


@app.get("/api/guardrail-log")
async def guardrail_log(request: Request, limit: int = 50) -> dict:
    """Recent guardrail decisions (for the technical report / demo). Contains questions, so local use only."""
    if (request.client.host if request.client else "") .split(".")[0] not in ("127", "172", "::1", "localhost"):   # host or docker bridge
        raise HTTPException(403, "local only")
    return {"rules": G.RULES_DOC, "decisions": list(G.LOG)[-limit:]}


@app.post("/api/conversations")
async def conversations(req: CtxRequest) -> dict:
    if not req.context.get("access_token"):
        raise HTTPException(400, "no access_token in context")
    led = await ledger_for(req.context.get("access_token"), req.context.get("today"))
    cid = store._cid(led)
    if req.conversation_id:
        return {"conversation": store.get_conversation(cid, req.conversation_id)}
    return {"conversations": store.list_conversations(cid), "artifacts": store.list_artifacts(cid, limit=50)}


@app.post("/api/transcribe")
async def transcribe(request: Request):
    """Proxy the recorded clip to the self-hosted Whisper service (src/voice/stt_server.py)."""
    stt_url = os.environ.get("STT_URL", "http://127.0.0.1:18030/transcribe")
    form = await request.form()
    up = form.get("audio")
    if up is None or not hasattr(up, "read"):
        raise HTTPException(400, "missing multipart field 'audio'")
    data = await up.read()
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
            continue
    if r is None:
        raise HTTPException(503, f"speech-to-text service unreachable at {stt_url}")
    if r.status_code != 200:
        raise HTTPException(r.status_code if r.status_code < 500 else 502, f"speech-to-text error: {r.text[:300]}")
    return r.json()


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True, "model": LLM_NAME, "llm": LLM_BASE_URL}


@app.get("/")
def index() -> FileResponse:
    f = STATIC / "index.html"
    if not f.exists():
        f = Path(__file__).resolve().parents[2] / "starter" / "example-trustroom" / "index.html"
    return FileResponse(f)
