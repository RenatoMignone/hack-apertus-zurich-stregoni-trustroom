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
from finetune import trustroom_lib as L  # noqa: E402
from trustroom import analytics as A  # noqa: E402
from trustroom import store  # noqa: E402
from trustroom.ledger import BANKING_API_URL, Ledger, forget, ledger_for  # noqa: E402

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://127.0.0.1:18020/v1")
LLM_API_KEY = os.getenv("LLM_API_KEY", "none")
LLM_NAME = os.getenv("LLM_NAME", "trustroom")
MAX_ROUNDS = 5
STATIC = Path(__file__).parent / "static"

app = FastAPI(title="TrustRoom Stregoni")
llm = AsyncOpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, timeout=90)


class ChatRequest(BaseModel):
    messages: list[dict]
    context: dict
    conversation_id: int | None = None


class CtxRequest(BaseModel):
    context: dict
    conversation_id: int | None = None


class PinRequest(BaseModel):
    context: dict
    block: dict


# ------------------------------------------------------------------------------------------- tools
def _p(desc: str, props: dict, required: list[str] | None = None) -> dict:
    return {"description": desc, "parameters": {"type": "object", "properties": props, **({"required": required} if required else {})}}


DATE = {"type": "string", "description": "YYYY-MM-DD"}
TOOL_DEFS = {
    **{t["function"]["name"]: {"description": t["function"]["description"], "parameters": t["function"]["parameters"]}
       for t in L.TOOLS if t["function"]["name"] in ("search_bookings", "aggregate_bookings", "get_accounts", "get_upcoming_payments", "get_standing_orders", "get_loans")},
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
    "split_bill": _p("Split one payment equally with friends. First find the booking with search_bookings to get its id. Returns each person's share and who has already paid back (incoming TWINT).",
                     {"booking_id": {"type": "string"}, "people": {"type": "array", "items": {"type": "string"}}}, ["booking_id", "people"]),
    "search_past_conversations": _p("Search the customer's earlier TrustRoom conversations (questions, answers, created charts and widgets). Use when the customer refers to something discussed before.",
                                    {"query": {"type": "string", "description": "keyword(s)"}}, ["query"]),
    "tax_dossier": _p("Collect the items of the customer's own transactions that belong in the Swiss tax return (commute, childcare, pillar 3a, medical costs, premiums, donations, debt interest, child support), with the form line of the canton. Never computes tax.",
                      {"year": {"type": "integer"}}),
}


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


def run_tool(led: Ledger, name: str, a: dict) -> tuple[dict, list[dict]]:
    """Run a tool in code. Returns (result for the model, UI blocks)."""
    a = a or {}
    today = led.today
    blocks: list[dict] = []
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
                                "rows": [{"name": x["name"], "balance": x["balance"]} for x in accs] + [{"name": "Total", "balance": total}]}})
        return {"balances_booked_up_to": as_of, "accounts": accs, "total_balance": total}, blocks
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
        return r, blocks
    if name == "liquidity_forecast":
        r = A.liquidity_forecast(led, int(a.get("days") or 60))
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
                   "note": "Income that has not arrived is NOT counted. Do not recommend moving money to savings when the balance goes below zero."}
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
        blocks.append({"kind": "table", "title": f"Tax dossier {r.get('year')} ({r.get('canton')})", "pinnable": True,
                       "booking_ids": [x for i in items for x in i.get("ids", [])][:400],
                       "spec": {"type": "table", "title": f"Tax dossier {r.get('year')} ({r.get('canton')})", "currency": "CHF",
                                "columns": [{"key": "item", "label": "Item"}, {"key": "line", "label": "Form / line"},
                                            {"key": "total", "label": "From your transactions", "format": "currency"}, {"key": "status", "label": "Status"}],
                                "rows": [{"item": i["item_key"].replace("_", " "), "line": f"{i.get('form', '')} {i.get('line', '')}".strip(),
                                          "total": i["total"], "status": i["status"], "_booking_ids": i.get("ids", [])[:100]} for i in items],
                                "footnote": r.get("note", "No tax is calculated.")}})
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
        "- Get every fact from the tools. Only state numbers that appear exactly in a tool result. Never add, subtract or estimate amounts yourself; the tools compute everything.\n"
        "- Charts and tables are shown automatically under your answer, with links to the transactions. Do not repeat long lists; summarise the 2–3 most important points.\n"
        "- Answer briefly, warmly and without judgement, in the language of the customer's last message. Customers on a tight budget get encouragement and concrete, small steps.\n"
        "- Allowed: budget and saving tips, liquidity warnings, pointing out duplicate or expensive subscriptions, moving idle cash to the customer's own savings account, explaining documents and tax-relevant items.\n"
        "- Not allowed: investment advice, recommending a provider or product by name, promoting loans or overdrafts, calculating or predicting taxes, executing payments (only proposals the customer confirms).\n"
        "- If a tool result contains a 'verdict', your first sentence must state that verdict with exactly its date and amount. Never contradict it.\n"
        "- If a regular income has not arrived this month, say so calmly and suggest contacting the payer. When the balance is expected to go below zero, never suggest moving money to savings; suggest small concrete steps instead."
    )


# ------------------------------------------------------------------------------------------- guard
def guard(answer: str, sources: list[str]) -> tuple[str, list[float]]:
    """Block numbers that appear in no tool result and not in the customer's messages."""
    bad = L.unfaithful_numbers(answer, sources)
    if not bad:
        return answer, []
    keep = []
    for sent in re.split(r"(?<=[.!?])\s+", answer):
        if L.unfaithful_numbers(sent, sources):
            continue
        keep.append(sent)
    text = " ".join(keep).strip() or "I could not verify the figures for this answer against your transactions, so I am not showing them. The charts below are computed directly from your bookings."
    return text, bad


# ------------------------------------------------------------------------------------------- chat
@app.post("/api/chat")
async def chat(req: ChatRequest) -> dict:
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
    tools = [{"type": "function", "function": {"name": n, **d}} for n, d in TOOL_DEFS.items()]
    msgs = [{"role": "system", "content": system_prompt(led, req.context)}, *req.messages[-12:]]
    sources = [m.get("content", "") for m in req.messages if m.get("role") == "user"]
    blocks: list[dict] = []
    t0 = time.time()
    reply = "Sorry, I needed too many steps for that question."
    for _ in range(MAX_ROUNDS):
        try:
            resp = await llm.chat.completions.create(model=LLM_NAME, messages=msgs, tools=tools, temperature=0.2, max_tokens=700)
        except OpenAIError as e:
            raise HTTPException(502, f"model: {e}")
        m = resp.choices[0].message
        if not m.tool_calls:
            reply = m.content or ""
            break
        msgs.append({"role": "assistant", "content": m.content or "", "tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments or "{}"}} for c in m.tool_calls]})
        for c in m.tool_calls:
            try:
                args = json.loads(c.function.arguments or "{}")
                res, bl = run_tool(led, c.function.name, args)
            except Exception as e:  # tool errors go back to the model as text
                res, bl = {"error": str(e)[:200]}, []
            for b in bl:
                b["id"] = uuid.uuid4().hex[:10]
            blocks += bl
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
    reply = reply.replace("\u202f", " ").replace("\u00a0", " ")
    if not reply.strip():
        reply = "Here is what I found in your transactions:" if blocks else "Sorry, I could not answer that. Could you rephrase it?"
    text, bad = guard(reply, sources)
    store.add_message(conv, "assistant", text, blocks=blocks, guard={"ok": not bad, "blocked_numbers": bad}, model=LLM_NAME, cid=cid)
    for b in blocks:
        if b["kind"] in ("chart", "forecast", "table", "kpi"):
            store.add_artifact(cid, "chart", b.get("title"), b.get("id"), conversation_id=conv)
    return {"reply": text, "conversation_id": conv, "blocks": blocks, "guard": {"ok": not bad, "blocked_numbers": bad},
            "model": LLM_NAME, "seconds": round(time.time() - t0, 1)}


# ------------------------------------------------------------------------------------------- pin
@app.post("/api/pin")
async def pin(req: PinRequest) -> dict:
    token = req.context.get("access_token")
    b = req.block
    spec = dict(b.get("spec") or {})
    if b.get("kind") == "forecast":
        spec = {k: spec[k] for k in ("type", "title", "currency", "data", "footnote") if k in spec}
    if b.get("kind") not in ("chart", "table", "kpi", "forecast"):
        raise HTTPException(400, "this block cannot be pinned")
    body = {"type": "custom", "title": b.get("title"),
            "custom": {"format": "declarative", "created_by": "TrustRoom (Apertus)", "spec": spec,
                       "source": {"booking_ids": (b.get("booking_ids") or [])[:400]}}}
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
        store.add_artifact(store._cid(led), "widget", b.get("title"), r.json().get("id"), meta={"dashboard_id": dash})
    except Exception:
        pass
    return {"widget_id": r.json().get("id"), "dashboard_id": dash}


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
    return JSONResponse({"error": "voice not available yet"}, status_code=501)


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True, "model": LLM_NAME, "llm": LLM_BASE_URL}


@app.get("/")
def index() -> FileResponse:
    f = STATIC / "index.html"
    if not f.exists():
        f = Path(__file__).resolve().parents[2] / "starter" / "example-trustroom" / "index.html"
    return FileResponse(f)
