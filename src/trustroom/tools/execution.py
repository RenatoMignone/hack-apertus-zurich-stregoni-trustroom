"""Run checked tools and build result blocks, including read-only widget previews."""

from __future__ import annotations

import datetime as dt
import re

from trustroom.assistant import guardrails as G
from trustroom.banking import analytics as A, core as L, trace
from trustroom.banking.ledger import Ledger
from trustroom.persistence import store

from .charts import CHART_TYPES, amount_histogram, with_other
from .registry import PLUGINS, TOOL_DEFS, tool_error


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


def _matching_bookings(led: Ledger, a: dict) -> list[dict]:
    hits = L._filter(_legacy(led), led.today, a)
    if a.get("direction") == "debit" and not a.get("category"):
        return [b for b in hits if b["category"] != "Sparen & Übertrag"]
    return hits


def aggregate_with_ids(led: Ledger, a: dict, *, limit: int | None = 12) -> dict:
    """aggregate_bookings, plus the booking IDs behind every group (for clickable charts)."""
    hits = _matching_bookings(led, a)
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
    return {**extra, "total": A._chf(abs(tot) if a.get("direction") else tot), "count": len(hits), "groups": items[:limit],
            "ids": list(dict.fromkeys(i for b in hits for i in links.get(b["booking_id"], [])))}


def _histogram_block(led: Ledger, title: str, args: dict, bins: int) -> dict:
    bookings = _matching_bookings(led, args)
    if not bookings:
        return {"pinnable": False, "_result": {"error": "No transactions match the histogram filters."}}
    buckets = amount_histogram(bookings, _links(led), bins)
    period = f"{args['date_from']} – {args['date_to']}"
    spec = {"type": "bar", "title": title, "subtitle": period, "x_label": "Transaction amount (CHF)",
            "y_label": "Transactions", "footnote": "Bars count transactions in each CHF amount range.", "data": buckets}
    ids = list(dict.fromkeys(booking_id for bucket in buckets for booking_id in bucket["booking_ids"]))
    return {"kind": "chart", "view": "histogram", "title": title, "spec": spec, "pinnable": True,
            "booking_ids": ids[:400], "_result": {"count": len(bookings), "period": period,
            "ranges": [{"amount_range_chf": bucket["label"], "transaction_count": bucket["value"]} for bucket in buckets]}}


def widget_block(led: Ledger, a: dict) -> dict:
    """create_widget: run the data tool in code and turn its result into a declarative widget spec."""
    wtype, title = a.get("type", "table"), a.get("title") or "My widget"
    tool, args = a.get("data_tool"), dict(a.get("data_args") or {})
    chart = CHART_TYPES.get(wtype)
    if tool == "spending_by_category":
        # refine «as a bar chart» / «only restaurants» of a category chart: same data through aggregate_bookings,
        # which honours category, q and group_by (spending_by_category ignores them)
        tool = "aggregate_bookings"
        args = {**{k: v for k, v in args.items() if k in ("date_from", "date_to", "q", "category", "group_by", "account_id")}, "direction": "debit"}
        args.setdefault("group_by", "month" if args.get("category") or args.get("q") else "category")
        args.setdefault("date_to", led.today.isoformat())
        args.setdefault("date_from", led.today.replace(day=1).isoformat() if args["group_by"] == "category" else (led.today - dt.timedelta(days=365)).isoformat())
    top_n = a.get("top_n")
    histogram = wtype == "histogram"
    if histogram and tool != "aggregate_bookings":
        return {"pinnable": False, "_result": {"error": "A histogram needs individual bookings from aggregate_bookings."}}
    if top_n is not None and (tool != "aggregate_bookings" or wtype not in ("pie_chart", "bar_chart")):
        return {"pinnable": False, "_result": {"error": "Top groups are available for pie and bar charts of bookings."}}
    if chart and tool == "aggregate_bookings":
        defaults = {"date_from": led.today.replace(day=1).isoformat(), "date_to": led.today.isoformat(),
                    "group_by": "none" if histogram else "category" if chart == "donut" or top_n is not None else "month",
                    "direction": "debit"}
        for key, value in defaults.items():
            if args.get(key) is None:
                args[key] = value
    if err := tool_error(led, tool, args):
        return {"pinnable": False, "_result": {"error": err}}
    if tool == "aggregate_bookings":
        args.setdefault("direction", "debit")  # a widget about «spending» shows positive amounts spent
        if histogram:
            return _histogram_block(led, title, args, a.get("bins") or 8)
        if chart and (args.get("group_by") in (None, "none")):
            args["group_by"] = "category" if chart == "donut" or top_n is not None else "month"
        combine = top_n is not None or chart == "donut"
        r = aggregate_with_ids(led, args, limit=None if combine else 12)
        if top_n is not None or (chart == "donut" and len(r["groups"]) > 12):
            r["groups"] = with_other(r["groups"], top_n or 11)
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
                "booking_ids": r["ids"][:400], "pinnable": True, "_result": {"total": r["total"], "count": r["count"], **{k: r[k] for k in ("highest_group", "lowest_group") if k in r}, "groups": [{k: x[k] for k in ("key", "total", "count")} for x in r["groups"]]}}
    res, bl = run_tool(led, tool, args)
    if tool == "search_bookings":
        links = _links(led)
        rows = [{"date": b["date"], "text": b["text"], "amount": b["amount"], "_booking_ids": links.get(b.get("id") or "", [])} for b in res.get("bookings", [])]
        spec = {"type": "table", "title": title, "currency": "CHF", "columns": [{"key": "date", "label": "Date", "format": "date"},
                {"key": "text", "label": ""}, {"key": "amount", "label": "Amount", "format": "currency"}], "rows": rows}
        return {"kind": "table", "title": title, "spec": spec, "booking_ids": [i for r_ in rows for i in r_["_booking_ids"]], "pinnable": True, "_result": {"count": res.get("count")}}
    if tool == "get_upcoming_payments":
        spec = {"type": "table", "title": title, "currency": "CHF", "columns": [{"key": "due_date", "label": "Due", "format": "date"},
                {"key": "payee", "label": "To"}, {"key": "amount", "label": "Amount", "format": "currency"}], "rows": res.get("payments", [])}
        return {"kind": "table", "title": title, "spec": spec, "booking_ids": [], "pinnable": True, "_result": {"count": res.get("count"), "total": res.get("total")}}
    if bl:
        b = dict(bl[0]); b["title"] = title; b["spec"] = {**b["spec"], "title": title}; b["pinnable"] = True; b["_result"] = G.brief_ids(res)
        if chart and b.get("kind") == "chart" and b["spec"].get("type") in ("bar", "line", "donut") and not (chart == "donut" and any("series" in d for d in b["spec"].get("data", []))):
            b["spec"]["type"] = chart   # the requested chart type (refine «as a bar chart») wins
        return b
    return {"kind": "table", "title": title, "spec": {"type": "table", "title": title, "columns": [{"key": "k", "label": ""}], "rows": []}, "booking_ids": [], "pinnable": False, "_result": {"error": "no data"}}


BUILDER_KEYS = {"measure", "merchant"}
BUILDER_FIELDS = {"measure", "merchant", "category", "account_id", "card_id", "min_amount", "max_amount", "direction",
                  "date_from", "date_to", "months", "group_by", "chart", "title"}


def _builder_args(a: dict) -> dict | None:
    """create_widget arguments that are really a widget_builder request (builder-only fields), mapped; else None."""
    inner = a.get("data_args") if isinstance(a.get("data_args"), dict) else {}
    if not (BUILDER_KEYS & set(a) or BUILDER_KEYS & set(inner)):
        return None
    out = {k: v for k, v in {**a, **inner}.items() if k in BUILDER_FIELDS}
    out["title"] = a.get("title") or inner.get("title")
    chart = {"pie_chart": "donut", "bar_chart": "bar", "line_chart": "line", "table": "table", "kpi": "kpi"}.get(a.get("type"))
    if chart and not out.get("chart"):
        out["chart"] = chart
    if out.get("chart") not in (None, "bar", "line", "donut", "table", "kpi"):
        out["chart"] = {"bar_chart": "bar", "line_chart": "line", "pie_chart": "donut"}.get(out["chart"])
    return {k: v for k, v in out.items() if v is not None}


ACCOUNT_ARGS = ("account_id", "account", "from_account", "to_account")


def resolve_account_args(led: Ledger, a):
    """The model may pass an account by name or type («Sparkonto Haus», «house savings», «3a»): resolved to this
    customer's own account ID in code, so nobody has to ask the customer for an internal ID."""
    if not isinstance(a, dict):
        return a
    from .search import resolve_account
    own = {x["account_id"] for x in led.accounts} | {e.account for e in led.entries if e.type == "credit_card"}
    out = dict(a)
    for k in ACCOUNT_ARGS:
        v = out.get(k)
        if isinstance(v, str) and v and v not in own and (acc := resolve_account(led, v)):
            out[k] = acc
    return out


def _convert_view(led: Ledger, a: dict) -> tuple[dict, list[dict]]:
    """A previous result shown as another view (bar / line / donut / table, top N + Other): the inner tool call is
    re-run in code and its block converted, so a pinned live widget keeps refreshing the same way. Not offered to the model."""
    from .widget_builder import convert_block, view_summary
    inner, inner_args = a.get("tool"), a.get("args") if isinstance(a.get("args"), dict) else {}
    if not isinstance(inner, str) or inner == "convert_view" or (inner not in TOOL_DEFS and inner != "widget_builder"):
        return {"error": "No previous result to convert."}, []
    res, bl = _run_tool(led, inner, inner_args)
    if not bl:
        return {"error": res.get("error", "No previous result to convert.")}, []
    idx = a.get("index") if isinstance(a.get("index"), int) and 0 <= a["index"] < len(bl) else 0
    b = convert_block(bl[idx], a.get("view") or "bar", a.get("top_n"), a.get("title"))
    if not b:
        b = next((convert_block(x, a.get("view") or "bar", a.get("top_n"), a.get("title")) for x in bl if convert_block(x, "table")), None)
    if not b:
        return {"error": "This result has no amounts to chart."}, []
    return {"status": "preview", **view_summary(b)}, [b]


def _compare_periods(led: Ledger, a: dict) -> tuple[dict, list[dict]]:
    """«compare with last year»: the same widget_builder filters over the same months of another year, side by side."""
    base = dict(a.get("args") or {})
    if not base.get("date_from") or not base.get("date_to"):
        return {"error": "No period to compare."}, []
    f, t = dt.date.fromisoformat(base["date_from"][:10]), dt.date.fromisoformat(base["date_to"][:10])
    year = a.get("year") if isinstance(a.get("year"), int) and a["year"] != f.year else f.year - 1
    try:
        f0, t0 = f.replace(year=year), t.replace(year=year + (t.year - f.year))
    except ValueError:
        f0, t0 = f.replace(year=year, day=28), t.replace(year=year + (t.year - f.year), day=28)
    grouped = base.get("group_by") in ("category", "merchant", "account")
    runs = []
    for d0, d1 in ((f0, t0), (f, t)):
        res, bl = _run_tool(led, "widget_builder", {**base, "date_from": d0.isoformat(), "date_to": d1.isoformat(),
                                                     "group_by": base["group_by"] if grouped else "none", "chart": "table"})
        if "error" in res:
            res = {"total": 0, "values": []}
        runs.append((str(d0.year) if d0.year == d1.year else f"{d0.year}/{d1.year}", res, bl))
    if not any(r[1].get("total") for r in runs):
        return {"verdict": "There are no matching transactions in either period, so there is nothing to compare."}, []
    if grouped:
        cur = sorted(runs[1][1].get("values") or [], key=lambda v: -v["value"])[:8]
        labels = [v["label"] for v in cur] or [v["label"] for v in (runs[0][1].get("values") or [])][:8]
        data = [{"label": lab, "series": name, "value": next((v["value"] for v in (r.get("values") or []) if v["label"] == lab), 0)}
                for lab in labels for name, r, _ in runs]
    else:
        data = [{"label": name, "value": r.get("total") or 0} for name, r, _ in runs]
    title = f"{(runs[1][2][0]['title'] if runs[1][2] else 'Spending')} · {runs[0][0]} vs {runs[1][0]}"
    ids = [i for _, _, bl in runs for b in bl for i in b.get("booking_ids", [])]
    spec = {"type": "bar", "title": title, "currency": "CHF", "data": data,
            "subtitle": f"{f0.isoformat()} – {t0.isoformat()} vs {f.isoformat()} – {t.isoformat()}"}
    b = {"kind": "chart", "title": title, "pinnable": True, "booking_ids": ids[:400], "spec": spec}
    tot = [r.get("total") or 0 for _, r, _ in runs]
    return {"status": "preview", "title": title, "type": "bar", "periods": [runs[0][0], runs[1][0]], "totals": tot,
            "verdict": f"{runs[1][0]}: CHF {tot[1]:,.2f}; {runs[0][0]}: CHF {tot[0]:,.2f} (same months).".replace(",", "'")}, [b]


def run_tool(led: Ledger, name: str, a: dict) -> tuple[dict, list[dict]]:
    """Run a tool in code. Returns (result for the model, UI blocks). Every block gets its account booking IDs and
    card purchase IDs as two lists, plus the e-banking links (banking/trace.py)."""
    res, blocks = _run_tool(led, name, a)
    return res, [trace.enrich(led, b) for b in blocks]


def _run_tool(led: Ledger, name: str, a: dict) -> tuple[dict, list[dict]]:
    a = resolve_account_args(led, a)
    if name == "convert_view":
        return _convert_view(led, a)
    if name == "compare_periods":
        return _compare_periods(led, a)
    if name == "create_widget" and _builder_args(a) is not None:
        # the 8B sometimes calls create_widget with the free builder's fields (measure, merchant, …): same intent
        return run_tool(led, "widget_builder", _builder_args(a))
    if name == "goal_progress":   # a saved goal widget refreshing (not a tool of the model: its arguments come from code)
        from trustroom.tools import afford_horizon
        return afford_horizon.run(led, name, a)
    if err := tool_error(led, name, a):
        G.log({"action": "refuse", "rule": "tool-policy"}, layer="tool")
        return {"error": err}, []
    first = led.entries[0].date if led.entries else None
    if first and a.get("date_to") and str(a["date_to"]) < first:
        return {"verdict": f"There is no data for that period: your bookings in the e-banking start on {first} "
                           f"(36 months of history), so nothing before {first} can be shown or counted.",
                "data_starts": first}, []
    today = led.today
    blocks: list[dict] = []
    if name in PLUGINS:
        return PLUGINS[name].run(led, name, a)
    if name == "create_widget":
        b = widget_block(led, a)
        r = b.pop("_result", {})
        if not b.get("pinnable"):
            return {"error": r.get("error", "No preview available.")}, []
        return {"status": "preview", "type": a.get("type"), "title": b["title"], "data": r}, [b]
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
        from trustroom.assistant.periods import month_words
        words = [w.lower() for w in re.findall(r"[\wäöüéèàç&'.+-]{3,}", str(a.get("q") or ""))]
        mw = month_words(f, t) if a.get("date_from") else []   # «the premium for January 2027» is due in December: its description names the month

        def _hit(u, any_date=False):
            txt = f"{u['payee_name']} {u.get('description') or ''}".lower()
            if words and not any(w in txt for w in words):
                return False
            if a.get("account_id") and u["debit_account_id"] != a["account_id"]:
                return False
            return any_date or f <= u["due_date"] <= t or any(m in txt for m in mw)
        sel_u = [u for u in led.upcoming if _hit(u)]
        if not sel_u and words:   # the payee named, nothing in that window: the next scheduled ones of that payee
            sel_u = [u for u in led.upcoming if _hit(u, True) and u["due_date"] >= today.isoformat()][:3]
            if sel_u:
                f, t = min(u["due_date"] for u in sel_u), max(u["due_date"] for u in sel_u)
        it = [{"due_date": u["due_date"], "payee": u["payee_name"], "amount": float(u.get("amount_chf") or u["amount"]),
               "type": u["type"], "description": (u.get("description") or "")[:80]} for u in sel_u]
        if a.get("min_amount"):
            it = [x for x in it if x["amount"] >= float(a["min_amount"])]
        it.sort(key=lambda x: x["due_date"])
        tot = A._chf(sum(A._c(x["amount"]) for x in it))
        title = f"Payments due {f[8:10]}.{f[5:7]}. – {t[8:10]}.{t[5:7]}.{t[:4]}" + (f" (from CHF {float(a['min_amount']):g})" if a.get("min_amount") else "")
        from .household_budget import sched_lede
        blocks.append({"kind": "table", "title": title, "pinnable": True, "booking_ids": [], "lede": sched_lede(len(it), tot),
                       "spec": {"type": "table", "title": title, "currency": "CHF",
                                "subtitle": f"{len(it)} payments, CHF {tot:,.2f} in total".replace(",", "'").replace("payments' CHF", "payments, CHF"),
                                "columns": [{"key": "due_date", "label": "Due", "format": "date"}, {"key": "payee", "label": "To"},
                                            {"key": "amount", "label": "CHF", "format": "currency"}],
                                "rows": [{"due_date": x["due_date"], "payee": x["payee"], "amount": x["amount"]} for x in it],
                                "footnote": "Scheduled in your e-banking: standing orders, eBills, direct debits and QR bills."}})
        verdict = ((f"Scheduled in your e-banking for «{a.get('q')}»: " if words else f"{len(it)} payments are due from {f} to {t}: CHF {tot:,.2f} in total. ".replace(",", "'"))
                   + "; ".join(f"{x['due_date']} {x['payee']} CHF {x['amount']:,.2f}".replace(",", "'")
                               + (f" ({x['description']})" if words and x.get("description") else "") for x in it[:12]) + ".")
        return {"verdict": verdict, "count": len(it), "total": tot, "payments": it[:20]}, blocks
    if name == "get_standing_orders":
        return {"standing_orders": [{"payee": s["payee_name"], "amount": s["amount"], "frequency": s["frequency"],
                                     "next_execution": s.get("next_execution_date")} for s in led.standing_orders if s.get("status", "active") == "active"]}, blocks
    if name == "get_loans":
        from .mortgages import loans_overview
        ov = loans_overview(led, lease_first=bool((a or {}).get("lease_first")))
        return {**ov, "loans": led.loans}, blocks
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
            from trustroom.assistant.guardrails import tight_note   # gentle wording, in the customer's language
            verdict = tight_note(neg["date"], neg["balance_with_daily_spending"], r["account_name"],
                                 nxt_salary["date"] if nxt_salary and nxt_salary["date"] > neg["date"] else None)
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
        # evidence: what went into the savings account in the last 6 months (the «left over per month» behind the plan)
        since = (today - dt.timedelta(days=186)).isoformat()
        goal_ids = list(dict.fromkeys(i for e in led.entries if pr.get("to_account") and e.account == pr["to_account"]
                                      and e.amount > 0 and since <= e.date <= today.isoformat() for i in e.link_ids))[:400]
        if pr["to_account"]:
            first = (today.replace(day=1) + dt.timedelta(days=32)).replace(day=25).isoformat()
            nm = lambda i: (led.account(i) or {}).get("name") or i   # noqa: E731  (account names, never internal IDs)
            blocks.append({"kind": "proposal", "title": "Proposal: first monthly transfer", "pinnable": False, "booking_ids": goal_ids,
                           "spec": {"text": f"First transfer of CHF {pr['amount']:.2f} from {nm(pr['from_account'])} to {nm(pr['to_account'])} for «{r['goal']}», "
                                            f"on {first[8:10]}.{first[5:7]}.{first[:4]}. To repeat it every month, set it up as a standing order in the e-banking. "
                                            "You review and confirm everything yourself.",
                                    "deep_link": f"/payments/transfer?from={pr['from_account']}&to={pr['to_account']}&amount={pr['amount']:.2f}&date={first}"}})
        blocks.append({"kind": "kpi", "title": r["goal"], "pinnable": True, "booking_ids": goal_ids,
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
            from trustroom.tax import dossier as tax
        except ImportError:
            return {"error": "tax dossier not available yet"}, blocks
        r = tax.tax_dossier(led, a.get("year"))
        items = [i for i in r.get("items", []) if i.get("count")]
        from trustroom.tax import answer as tax_answer
        blocks.append({"kind": "table", "title": f"Tax dossier {r.get('year')} · canton {r.get('canton')}", "pinnable": True,
                       "lede": tax_answer.lede(items),   # computed summary for the results card, never the model's wording
                       "booking_ids": [x for i in items for x in i.get("ids", [])][:400],
                       "spec": {"type": "table", "title": f"Tax dossier {r.get('year')} · canton {r.get('canton')}", "currency": "CHF",
                                "subtitle": "Items from your bookings for your tax return. Please check them.",
                                "columns": [{"key": "item", "label": "Item"}, {"key": "line", "label": "Where in the form"},
                                            {"key": "total", "label": "Found", "format": "currency"},
                                            {"key": "to_confirm", "label": "To check", "format": "currency"},
                                            {"key": "status", "label": "Status", "format": "badge", "tones": {"✓ found": "ok", "please check": "warn"}}],
                                "rows": [{"item": TAX_LABEL.get(i["item_key"], i["item_key"].replace("_", " ")), "line": short_line(i),
                                          "total": i.get("total") or 0, "to_confirm": i.get("total_to_confirm") or None,
                                          "status": "✓ found" if i["status"] == "found" else "please check",
                                          "_booking_ids": i.get("ids", [])[:100]} for i in items],
                                "footnote": "Indication only: the bank does not provide tax advice. No tax is calculated; please check every item. «To check»: bookings that may be private (e.g. single tickets, pharmacy purchases)."}})
        blocks.append({"kind": "download", "title": "Export", "pinnable": False, "booking_ids": [],
                       "spec": {"text": "Readable dossier for your tax return, with every booking as evidence. It is also saved in your e-banking documents.",
                                "files": [{"label": "Download PDF dossier", "endpoint": "/api/tax/pdf", "body": {"year": r.get("year")}},
                                          {"label": "Download e-tax statement (eCH-0196 PDF with barcodes, preview)", "endpoint": "/api/tax/ech0196", "body": {"year": r.get("year"), "format": "pdf"}}],
                                "note": tax.import_hint(r.get("canton")) + " Working aid from your bookings – no tax advice, no tax calculation. "
                                        "The eCH-0196 file is a preview, not the bank's official tax statement."}})
        # compact view for the model (8k context): totals per item, no entry lists
        brief = {"year": r.get("year"), "canton": r.get("canton"), "note": r.get("note"),
                 "items": [{**{k: i.get(k) for k in ("item_key", "total", "total_to_confirm", "count", "count_to_confirm", "status")},
                            "item": TAX_LABEL.get(i["item_key"], i["item_key"].replace("_", " ")), "where": short_line(i)} for i in items],
                 "controls_ok": (r.get("controls") or {}).get("status", (r.get("controls") or {}).get("ok"))}
        # the e-tax statement also lists the bank's own mortgages/loans and the debt interest paid: the chat answer says
        # so in one sentence (chat.py), figures linked to the interest (and amortisation) bookings
        try:
            from trustroom.tax import holdings as H
            et = H.etax_summary(led, int(r.get("year") or today.year))
        except Exception:  # noqa: BLE001 — the dossier answer never fails because of the e-tax summary
            et = None
        if et and et.get("loans"):
            loan_ids = list(dict.fromkeys(et["debt_interest_bookings"]
                                          + [i for e in led.entries if e.type == "loan_amortisation" and e.date[:4] == str(et["year"])
                                             and e.date <= et["reference_date"] for i in e.link_ids]))
            brief["etax_statement"] = {
                "year": et["year"], "reference_date": et["reference_date"], "loans": et["loans"],
                "debt_total": et["debt_total"], "debt_interest": et["debt_interest"],
                "debt_interest_bookings": et["debt_interest_bookings"],
                "evidence": [{"label": "Schulden (Hypotheken/Kredite)", "debt_total": et["debt_total"], "booking_ids": loan_ids},
                             {"label": "Schuldzinsen", "debt_interest": et["debt_interest"], "booking_ids": et["debt_interest_bookings"]}]
                + [{"label": x["name"], "balance": x["balance"], "interest_paid": x["interest_paid"], "booking_ids": x["booking_ids"]}
                   for x in et["debts"] if x["booking_ids"]]}
        return brief, blocks
    return {"error": f"unknown tool {name}"}, blocks
