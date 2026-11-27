"""The tools exposed to Apertus and the schema and ownership checks for their arguments."""

from __future__ import annotations

import datetime as dt
import importlib
import math

from trustroom.assistant import guardrails as G
from trustroom.banking.core import TOOLS
from trustroom.banking.ledger import Ledger


def _p(desc: str, props: dict, required: list[str] | None = None) -> dict:
    return {"description": desc, "parameters": {"type": "object", "properties": props, **({"required": required} if required else {})}}


DATE = {"type": "string", "description": "YYYY-MM-DD"}
TOOL_DEFS = {
    **{t["function"]["name"]: {"description": t["function"]["description"], "parameters": t["function"]["parameters"]}
       for t in TOOLS if t["function"]["name"] in ("search_bookings", "aggregate_bookings", "get_accounts", "get_upcoming_payments", "get_standing_orders", "get_loans", "create_widget")},
    "cashflow_overview": _p("Income, spending and what was left over per month for the last N full months (own transfers excluded). Use for «am I saving?», «how much did I save», monthly overview. Shows a bar chart.",
                            {"months": {"type": "integer", "description": "number of full months, default 6"}}),
    "spending_by_category": _p("Spending per category in a period, as a donut chart. Use for «where does my money go», «what did I spend on».",
                               {"date_from": DATE, "date_to": DATE, "q": {"type": "string"},
                                "category": {"type": "string"}, "group_by": {"type": "string"}}),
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

# The order is also the order in which tools appear in the model's routing prompt.
PLUGIN_MODULES = (
    "trustroom.tools.daily_balance",
    "trustroom.documents.analysis",
    "trustroom.tools.goals",
    "trustroom.tools.household_budget",
    "trustroom.tools.spending_patterns",
    "trustroom.tools.merchants",
    "trustroom.tools.mortgages",
    "trustroom.tools.overview",
    "trustroom.tools.payments",
    "trustroom.tools.affordability",
    "trustroom.tools.standing_orders",
    "trustroom.tools.everyday",
    "trustroom.tools.widget_cards",
    "trustroom.tools.search",
    "trustroom.tools.widget_builder",   # free «build me a widget that shows X» (last: specific tools first)
)
PLUGINS = {}
for module_name in PLUGIN_MODULES:
    try:
        module = importlib.import_module(module_name)
        for name, definition in module.TOOL_DEFS.items():
            TOOL_DEFS[name] = definition
            PLUGINS[name] = module
    except Exception as exc:
        print(f"plugin {module_name} not loaded: {exc}")

TOOL_DEFS["get_upcoming_payments"]["parameters"].pop("required", None)  # defaults to the next 30 days
TOOL_DEFS["get_upcoming_payments"]["parameters"]["properties"]["min_amount"] = {"type": "number", "description": "only payments of at least this CHF amount"}
TOOL_DEFS["get_upcoming_payments"]["parameters"]["properties"]["q"] = {"type": "string", "description": "payee or keyword, e.g. «KPT», «leasing», «premium»"}
TOOL_DEFS["create_widget"]["description"] = (
    "Preview a chart (pie, bar, line, histogram) or dashboard widget from a read-only data tool; the customer saves it separately. "
    "Use aggregate_bookings for histograms of individual transactions by amount range. "
    "For a custom chart of filtered bookings (a merchant or topic, a category per week, X vs Y, counts) use widget_builder."
)
WIDGET_TOOLS = TOOL_DEFS["create_widget"]["parameters"]["properties"]["data_tool"]["enum"]
WIDGET_TOOLS += ["spending_by_category", "bills_due_soon", "financial_overview", "cashflow_overview", "liquidity_forecast"]
WIDGET_TOOLS += ["bills_calendar", "subscription_tracker"]


def valid_value(value, spec: dict) -> bool:
    kind = spec.get("type")
    python_type = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
                   "object": dict, "array": list}.get(kind)
    if python_type and (not isinstance(value, python_type) or kind in ("integer", "number") and isinstance(value, bool)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    if "enum" in spec and value not in spec["enum"]:
        return False
    if kind in ("integer", "number") and not spec.get("minimum", -math.inf) <= value <= spec.get("maximum", math.inf):
        return False
    return kind != "array" or all(valid_value(item, spec.get("items", {})) for item in value)


def tool_error(led: Ledger, name: str, args: dict) -> str | None:
    if name not in TOOL_DEFS or not isinstance(args, dict):
        return "Unknown tool or invalid tool arguments."
    schema = TOOL_DEFS[name]["parameters"]
    props = schema["properties"]
    if any(args.get(key) is None for key in schema.get("required", [])):
        return "A required detail for this tool is missing."
    for key, value in args.items():
        if key in props and value is not None and not valid_value(value, props[key]):
            return f"Invalid {key}."
        if key in ("date_from", "date_to") and value:
            try:
                dt.date.fromisoformat(value)
            except (ValueError, TypeError):
                return f"Invalid {key}."
    return G.check_tool_args(led, name, args)


def _ensure_params():
    """Every tool needs at least one parameter for Apertus (ti&m example note); add an optional one where missing."""
    for d in TOOL_DEFS.values():
        par = d.setdefault("parameters", {"type": "object", "properties": {}})
        if not par.get("properties"):
            par["properties"] = {"note": {"type": "string", "description": "optional, leave empty"}}


_ensure_params()
