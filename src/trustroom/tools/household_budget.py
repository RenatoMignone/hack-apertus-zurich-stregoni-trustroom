"""TrustRoom tools for the everyday questions of the career starter (Jana) and the single parent on a tight
budget (Daniela). They work on any customer's ledger; nothing is hard-coded to a persona.

Every figure is computed here in integer centimes, every row carries the booking IDs it comes from, and every
result for the model is short (8k context) with a pre-computed `verdict` sentence the model can state as is.
No loans are promoted, no investment advice, no tax calculation (taxes: only from tax bills actually paid).
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
import statistics
from collections import defaultdict

from trustroom.banking import analytics as A
from trustroom.banking.ledger import Entry, Ledger

_c, _chf, _ids = A._c, A._chf, A._ids


def _div(a: int, b: int) -> int:
    """Average in centimes, rounded half up (not floored)."""
    q = abs(a) * 2 + b
    return (q // (2 * b)) * (1 if a >= 0 else -1)


def _p(desc: str, props: dict, required: list[str] | None = None) -> dict:
    return {"description": desc, "parameters": {"type": "object", "properties": props, **({"required": required} if required else {})}}


def fmt(x: float) -> str:
    """CHF amount as the customer reads it: 1'350.00"""
    s = f"{abs(x):,.2f}".replace(",", "'")
    return ("-" if x < 0 else "") + s


def dmy(d: str | dt.date) -> str:
    d = dt.date.fromisoformat(d) if isinstance(d, str) else d
    return d.strftime("%d.%m.%Y")


def _month_name(k: str) -> str:
    return dt.date.fromisoformat(k + "-01").strftime("%B %Y")


def _months_between(a: str, b: str) -> list[str]:
    """All YYYY-MM keys from a to b inclusive."""
    y, m = int(a[:4]), int(a[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= b:
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def _bar(title: str, data: list[dict], ids: list[str], subtitle: str = "", footnote: str = "") -> dict:
    spec = {"type": "bar", "title": title, "currency": "CHF", "data": data}
    if subtitle:
        spec["subtitle"] = subtitle
    if footnote:
        spec["footnote"] = footnote
    return {"kind": "chart", "title": title, "pinnable": True, "booking_ids": list(dict.fromkeys(ids))[:400], "spec": spec}


def _table(title: str, columns: list[dict], rows: list[dict], subtitle: str = "", footnote: str = "", pinnable: bool = True) -> dict:
    spec = {"type": "table", "title": title, "currency": "CHF", "columns": columns, "rows": rows}
    if subtitle:
        spec["subtitle"] = subtitle
    if footnote:
        spec["footnote"] = footnote
    ids = [i for r in rows for i in r.get("_booking_ids", [])]
    return {"kind": "table", "title": title, "pinnable": pinnable, "booking_ids": list(dict.fromkeys(ids))[:400], "spec": spec}


def _past(led: Ledger) -> list[Entry]:
    return A.external(led)


def _main(led: Ledger) -> dict:
    return led.main_account()


TAX_RE = re.compile(r"steuerverwaltung|steueramt|steuerbezug|steuern\b|staatssteuer|bundessteuer|gemeindesteuer|tax office|impôt|imposte", re.I)
NOT_TAX_RE = re.compile(r"serafe|haushaltabgabe|radio/tv|hundesteuer|kirchensteuer?amt?\s*$", re.I)


def _is_tax(e: Entry) -> bool:
    t = f"{e.counterparty} {e.text}"
    return bool(TAX_RE.search(t)) and not NOT_TAX_RE.search(t)


RATE_RE = re.compile(r"\bRate\s+(\d+)\s*/\s*(\d+)", re.I)
NOT_PLAN_RE = re.compile(r"serafe|haushaltabgabe|steuer|prämie|praemie|versicherung", re.I)  # fees paid in parts are not instalment plans


# ================================================================================================ JANA
# ------------------------------------------------------------------------------------------------ 1
def _job_start(led: Ledger) -> tuple[Entry | None, list[Entry]]:
    """First salary of a regular job: a salary clearly higher (>= 1.8x) than the median of the salaries before,
    with all later salaries (except a 13th month) staying above 1.5x that median."""
    acc = _main(led)["account_id"]
    sal = [e for e in led.entries if e.type == "salary" and e.amount > 0 and e.account == acc and e.date <= led.today.isoformat()]
    regular = [e for e in sal if not re.search(r"13\.\s*monat|bonus|gratifikation", e.text, re.I)]
    for i in range(1, len(regular)):
        before = [x.amount for x in regular[max(0, i - 6):i]]
        med = statistics.median(before)
        if regular[i].amount >= 1.8 * med and all(x.amount >= 1.5 * med for x in regular[i:]):
            return regular[i], sal
    return None, sal


def spending_since_job_start(led: Ledger, a: dict):
    start, sal = _job_start(led)
    since = str(a.get("since") or "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", since) and since <= led.today.isoformat():
        start_date = since
    elif start:
        start_date = start.date
    else:
        first = sal[0].date if sal else None
        return {"verdict": "I could not find a change from student or part-time pay to a regular job salary in your bookings"
                + (f" (salaries since {dmy(first)} stay at a similar level)." if first else "."),
                "hint": "Use cashflow_overview for the monthly overview."}, []
    start_month = start_date[:7]
    last_full = A.last_full_months(led.today, 1)[0]
    after_keys = _months_between(start_month, last_full)
    sm = dt.date.fromisoformat(start_month + "-01")
    before_keys = [A._month_add(sm, -i).strftime("%Y-%m") for i in range(12, 0, -1)]
    first_data = min(e.date for e in led.entries)[:7]
    before_keys = [k for k in before_keys if k >= first_data]
    out_m: dict[str, list[Entry]] = defaultdict(list)
    in_m: dict[str, int] = defaultdict(int)
    cat: dict[tuple[str, str], int] = defaultdict(int)
    for e in _past(led):
        k = e.date[:7]
        if e.amount < 0:
            out_m[k].append(e)
            cat[(e.category, "after" if k in after_keys else "before" if k in before_keys else "")] += -_c(e.amount)
        else:
            in_m[k] += _c(e.amount)

    def avg(keys, f):
        return _div(sum(f(k) for k in keys), max(len(keys), 1))

    sp = lambda k: -sum(_c(e.amount) for e in out_m[k])  # noqa: E731
    b_sp, a_sp = avg(before_keys, sp), avg(after_keys, sp)
    b_in, a_in = avg(before_keys, lambda k: in_m[k]), avg(after_keys, lambda k: in_m[k])
    cats = {c for c, _ in cat}
    rows = []
    for c in cats:
        b = _div(cat[(c, "before")], max(len(before_keys), 1))
        af = _div(cat[(c, "after")], max(len(after_keys), 1))
        if b or af:
            rows.append({"category": c, "before_per_month": _chf(b), "since_job_per_month": _chf(af), "change_per_month": _chf(af - b)})
    rows.sort(key=lambda r: -abs(r["change_per_month"]))
    diff = a_sp - b_sp
    pct = round(100 * diff / b_sp) if b_sp else None
    up = [r for r in rows if r["change_per_month"] > 0][:3]
    verdict = (f"Since your first job salary on {dmy(start_date)}, you spend on average CHF {fmt(_chf(a_sp))} per month "
               f"({len(after_keys)} months, {_month_name(after_keys[0])} to {_month_name(after_keys[-1])}), compared with CHF {fmt(_chf(b_sp))} per month "
               f"in the {len(before_keys)} months before: CHF {fmt(_chf(diff))} {'more' if diff >= 0 else 'less'} per month"
               + (f" ({'+' if pct >= 0 else ''}{pct} %)." if pct is not None else ".")
               + (" The biggest increases: " + ", ".join(f"{r['category']} +CHF {fmt(r['change_per_month'])}" for r in up) + " per month." if up else ""))
    data, ids = [], []
    for k in before_keys + after_keys:
        es = out_m[k]
        ids += _ids(es)
        data.append({"label": k, "value": _chf(sp(k)), "series": "Before your job" if k in before_keys else "Since your job",
                     "booking_ids": _ids(es)[:200]})
    block = _bar("Monthly spending before and since your first job", data, ids,
                 subtitle=f"Average CHF {fmt(_chf(b_sp))} before → CHF {fmt(_chf(a_sp))} since {dmy(start_date)}",
                 footnote="Spending = all money going out, without transfers between your own accounts.")
    tbl = _table("What changed per month", [{"key": "category", "label": "Category"},
                                            {"key": "before_per_month", "label": "Before", "format": "currency"},
                                            {"key": "since_job_per_month", "label": "Since job", "format": "currency"},
                                            {"key": "change_per_month", "label": "Change", "format": "currency"}], rows[:8], pinnable=False)
    res = {"verdict": verdict, "first_job_salary": {"date": start_date, "amount": start.amount if start else None, "id": start.id if start else None},
           "before": {"months": f"{before_keys[0]} to {before_keys[-1]}", "spending_per_month": _chf(b_sp), "income_per_month": _chf(b_in)},
           "since_job": {"months": f"{after_keys[0]} to {after_keys[-1]}", "spending_per_month": _chf(a_sp), "income_per_month": _chf(a_in)},
           "change_per_month": _chf(diff), "change_pct": pct, "biggest_changes": rows[:5]}
    return res, [block, tbl]


# ------------------------------------------------------------------------------------------------ 2
EAT_CATS = {"Restaurant & Ausgang"}
DELIVERY = re.compile(r"uber\s*\*?eats|smood|just eat|eat\.ch|take\s*away|takeaway|dieci|domino", re.I)
CANTEEN = re.compile(r"mensa|sv restaurant|kantine|personalrestaurant|cafeteria", re.I)
TWINT_OUT = re.compile(r"«\s*(bier|pizza|znacht|zmittag|fondue|raclette|kafi|kaffee|ap[ée]ro|drinks?|essen|brunch|kino|konzert|party|bar|sushi|burger|döner|kebab)\b", re.I)


def _eat_kind(e: Entry) -> str | None:
    t = f"{e.counterparty} {e.text}"
    if e.type == "twint_p2p":
        return "Shares sent to friends (TWINT)" if TWINT_OUT.search(e.text) else None
    if e.category not in EAT_CATS:
        return None
    if DELIVERY.search(t):
        return "Delivery & takeaway"
    if CANTEEN.search(t):
        return "Canteen & lunch"
    return "Restaurants, cafés & bars"


def eating_out_per_month(led: Ledger, a: dict):
    n = int(a.get("months") or 6)
    keys = A.last_full_months(led.today, n)
    cur = led.today.strftime("%Y-%m")
    per: dict[str, list[Entry]] = defaultdict(list)
    kinds: dict[str, list[Entry]] = defaultdict(list)
    for e in _past(led):
        if e.amount >= 0:
            continue
        k = _eat_kind(e)
        if not k:
            continue
        if e.date[:7] in keys:
            per[e.date[:7]].append(e)
            kinds[k].append(e)
        elif e.date[:7] == cur:
            per[cur].append(e)
    tot = lambda es: -sum(_c(e.amount) for e in es)  # noqa: E731
    total = sum(tot(per[k]) for k in keys)
    avg = _div(total, n)
    hi = max(keys, key=lambda k: tot(per[k]))
    lo = min(keys, key=lambda k: tot(per[k]))
    krows = sorted(({"kind": k, "per_month": _chf(_div(tot(v), n)), "count": len(v), "ids": _ids(v)} for k, v in kinds.items()), key=lambda r: -r["per_month"])
    verdict = (f"Over the last {n} full months ({_month_name(keys[0])} to {_month_name(keys[-1])}) you spent on average CHF {fmt(_chf(avg))} per month "
               f"on eating out and going out (CHF {fmt(_chf(total))} in total). Highest: {_month_name(hi)} with CHF {fmt(_chf(tot(per[hi])))}; "
               f"lowest: {_month_name(lo)} with CHF {fmt(_chf(tot(per[lo])))}."
               + (f" This month so far (to {dmy(led.today)}): CHF {fmt(_chf(tot(per[cur])))}." if per.get(cur) else ""))
    data = [{"label": k, "value": _chf(tot(per[k])), "booking_ids": _ids(per[k])[:200]} for k in keys]
    if per.get(cur):
        data.append({"label": f"{cur} (so far)", "value": _chf(tot(per[cur])), "booking_ids": _ids(per[cur])[:200]})
    block = _bar("Eating out and going out per month", data, [i for d in data for i in d["booking_ids"]],
                 subtitle=f"Average CHF {fmt(_chf(avg))} per month over {n} full months",
                 footnote="Restaurants, bars, cafés, canteen, delivery and takeaway, plus TWINT shares to friends marked for food, drinks or cinema.")
    tbl = _table("Eating out by type (average per month)", [{"key": "kind", "label": "Type"}, {"key": "per_month", "label": "Per month", "format": "currency"},
                                                            {"key": "count", "label": "Payments"}],
                 [{"kind": r["kind"], "per_month": r["per_month"], "count": r["count"], "_booking_ids": r["ids"][:100]} for r in krows], pinnable=False)
    if a.get("date_from") and a.get("date_to"):
        # a period named in the question («in Q3», «im Summer», «Q3 vs Q3 last year»): exactly that period (and the reference period)
        eat = [e for e in _past(led) if e.amount < 0 and _eat_kind(e)]
        f1, t1 = a["date_from"], a["date_to"]
        es1 = [e for e in eat if f1 <= e.date <= t1]
        verdict = f"From {dmy(f1)} to {dmy(t1)} you spent CHF {fmt(_chf(tot(es1)))} on eating out and going out ({len(es1)} payments)."
        res = {"date_from": f1, "date_to": t1, "total": _chf(tot(es1)), "count": len(es1)}
        data = [{"label": f"{dmy(f1)}–{dmy(t1)}", "value": _chf(tot(es1)), "booking_ids": _ids(es1)[:200]}]
        if a.get("compare_from") and a.get("compare_to"):
            f2, t2 = a["compare_from"], a["compare_to"]
            es2 = [e for e in eat if f2 <= e.date <= t2]
            diff = tot(es1) - tot(es2)
            pct_ = round(diff / tot(es2) * 100) if tot(es2) else None
            verdict += (f" From {dmy(f2)} to {dmy(t2)}: CHF {fmt(_chf(tot(es2)))} ({len(es2)} payments), so CHF {fmt(_chf(abs(diff)))} "
                        f"{'more' if diff >= 0 else 'less'}" + (f" ({'+' if diff >= 0 else '−'}{abs(pct_)} %)" if pct_ is not None else "") + ".")
            res |= {"compare_from": f2, "compare_to": t2, "compare_total": _chf(tot(es2)), "compare_count": len(es2), "difference": _chf(diff)}
            data.append({"label": f"{dmy(f2)}–{dmy(t2)}", "value": _chf(tot(es2)), "booking_ids": _ids(es2)[:200]})
        block = _bar("Eating out and going out", data, [i for d in data for i in d["booking_ids"]],
                     footnote="Restaurants, bars, cafés, canteen, delivery and takeaway, plus TWINT shares to friends marked for food, drinks or cinema.")
        return {"verdict": verdict, **res}, [block]
    if a.get("compare_last_year"):
        # «compared to last year»: the same calendar period one year earlier (this year so far vs. the same months last year)
        y = led.today.year
        start_now, end_now = f"{y}-01-01", led.today.isoformat()
        start_ly, end_ly = f"{y - 1}-01-01", led.today.replace(year=y - 1).isoformat() if not (led.today.month == 2 and led.today.day == 29) else f"{y - 1}-02-28"
        eat = [e for e in _past(led) if e.amount < 0 and _eat_kind(e)]
        now_es = [e for e in eat if start_now <= e.date <= end_now]
        ly_es = [e for e in eat if start_ly <= e.date <= end_ly]
        if ly_es:
            t_now, t_ly = tot(now_es), tot(ly_es)
            diff = t_now - t_ly
            pct_ = round(diff / t_ly * 100) if t_ly else None
            verdict = (f"From 1 January to {dmy(led.today)} you spent CHF {fmt(_chf(t_now))} on eating out and going out ({len(now_es)} payments); "
                       f"in the same period last year (1 January to {dmy(end_ly)}) CHF {fmt(_chf(t_ly))} ({len(ly_es)} payments): "
                       f"CHF {fmt(_chf(abs(diff)))} {'more' if diff >= 0 else 'less'}" + (f" ({'+' if diff >= 0 else '−'}{abs(pct_)} %)" if pct_ is not None else "")
                       + ". " + verdict)
        else:
            verdict = f"There are no eating-out payments from the same period last year in your bookings, so no comparison is possible. " + verdict
    res = {"verdict": verdict, "average_per_month": _chf(avg), "total": _chf(total), "months": n,
           "per_month": [{"month": k, "amount": _chf(tot(per[k])), "count": len(per[k])} for k in keys],
           "by_type_per_month": [{k: r[k] for k in ("kind", "per_month", "count")} for r in krows],
           "this_month_so_far": _chf(tot(per[cur])) if per.get(cur) else 0.0}
    return res, [block, tbl]


# ------------------------------------------------------------------------------------------------ 3
LOAN_WORDS = re.compile(r"darlehen|rückzahlung|rueckzahlung|kredit|leasing|abzahlung|ratenvertrag|loan|repayment", re.I)


def _instalment_plans(led: Ledger) -> dict:
    today = led.today.isoformat()
    plans: dict[str, dict] = {}
    for e in led.entries:
        m = RATE_RE.search(e.text)
        if not m or e.amount >= 0 or e.date > today or NOT_PLAN_RE.search(f"{e.counterparty} {e.text}"):
            continue
        key = f"{e.counterparty}|{RATE_RE.sub('', e.text).split(',', 1)[-1].strip()}"
        p = plans.setdefault(key, {"payee": e.counterparty, "what": RATE_RE.sub("", e.text).split(",", 1)[-1].strip(" ,"), "paid": [], "of": int(m.group(2))})
        p["paid"].append((int(m.group(1)), e))
    out_open, out_done = [], []
    for p in plans.values():
        p["paid"].sort(key=lambda x: x[0])
        last_n, last_e = p["paid"][-1]
        rate = -last_e.amount
        remaining_n = p["of"] - last_n
        sched = sorted((u for u in led.upcoming if u.get("payee_name") == p["payee"] and RATE_RE.search(u.get("description") or "")
                        and (u.get("description") or "").split(",")[0] in (p["what"].split(",")[0], u.get("description", "").split(",")[0])),
                       key=lambda u: u["due_date"])
        sched = [u for u in sched if int(RATE_RE.search(u["description"]).group(1)) > last_n]
        last_paid = last_e.date
        if remaining_n <= 0:
            out_done.append({"payee": p["payee"], "what": p["what"].strip(), "rate": rate, "rates": p["of"], "total_paid": _chf(sum(-_c(x.amount) for _, x in p["paid"])),
                             "paid_off_on": last_paid, "ids": [x.id for _, x in p["paid"]]})
            continue
        if sched:
            n_last, u_last = max(((int(RATE_RE.search(u["description"]).group(1)), u) for u in sched), key=lambda x: x[0])
            payoff = dt.date.fromisoformat(u_last["due_date"])
            payoff = A._month_add(payoff, p["of"] - n_last)
            exact = n_last == p["of"]
        else:
            payoff = A._month_add(dt.date.fromisoformat(last_paid), remaining_n)
            exact = False
        out_open.append({"payee": p["payee"], "what": p["what"].strip(), "rate": rate, "paid_rates": last_n, "rates": p["of"],
                         "remaining_rates": remaining_n, "remaining": _chf(_c(rate) * remaining_n),
                         "next_due": sched[0]["due_date"] if sched else None,
                         "last_payment": payoff.isoformat(), "last_payment_is_estimate": not exact,
                         "ids": [x.id for _, x in p["paid"]]})
    # standing orders with an end date to someone else: private loans, leasing
    for s in led.standing_orders:
        if s.get("status", "active") != "active" or not s.get("end_date") or s.get("credit_account_id"):
            continue
        if s["end_date"] < today or not LOAN_WORDS.search(f"{s.get('message', '')} {s.get('payee_name', '')}"):
            continue
        nxt = dt.date.fromisoformat(s.get("next_execution_date") or today)
        end = dt.date.fromisoformat(s["end_date"])
        n = (end.year - nxt.year) * 12 + end.month - nxt.month + 1
        stated = re.search(r"\brest\b.*?chf\s*(\d{1,3}(?:['’]\d{3})*(?:\.\d{2})?)", s.get("message") or "", re.I)
        rem = _c(float(stated.group(1).replace("'", "").replace("’", ""))) if stated else _c(s["amount"]) * n
        paid = [e for e in led.entries if e.amount < 0 and e.counterparty == s["payee_name"] and e.type == "standing_order" and e.date <= today]
        out_open.append({"payee": s["payee_name"], "what": s.get("message") or "standing order", "rate": s["amount"],
                         "paid_rates": len(paid), "remaining_rates": n, "remaining": _chf(rem),
                         "remaining_source": "stated in the standing order" if stated else "rate × remaining months until the end date",
                         "next_due": nxt.isoformat(), "last_payment": end.isoformat(), "last_payment_is_estimate": False,
                         "standing_order_id": s["standing_order_id"], "ids": _ids(paid)})
    # pay-later purchases still to be debited
    later = [u for u in led.upcoming if re.search(r"klarna|zahlung nach|pay later|ratenkauf", f"{u.get('payee_name')} {u.get('description')}", re.I)
             and not RATE_RE.search(u.get("description") or "")]
    return {"open": out_open, "paid_off": out_done, "pay_later_due": later}


def instalments_owed(led: Ledger, a: dict):
    r = _instalment_plans(led)
    op = sorted(r["open"], key=lambda x: x["last_payment"])
    done = [d for d in r["paid_off"] if d["paid_off_on"] >= (led.today - dt.timedelta(days=400)).isoformat()]
    total = sum(_c(x["remaining"]) for x in op)
    if op:
        parts = [f"{x['payee']} CHF {fmt(x['remaining'])} ({x['remaining_rates']} more payments of CHF {fmt(x['rate'])}"
                 + (f", next on {dmy(x['next_due'])}" if x.get("next_due") else "")
                 + f", final payment {'around ' if x['last_payment_is_estimate'] else 'on '}{dmy(x['last_payment'])})" for x in op]
        verdict = (f"You still owe CHF {fmt(_chf(total))} on instalments: " + "; ".join(parts) + ". "
                   f"Everything is paid off {'around ' if op[-1]['last_payment_is_estimate'] else 'on '}{dmy(op[-1]['last_payment'])}.")
    else:
        verdict = "You have no open instalment plans in your bookings."
    if done:
        verdict += " Already paid off: " + ", ".join(f"{d['payee']} {d['what']} ({d['rates']}/{d['rates']} on {dmy(d['paid_off_on'])})" for d in done) + "."
    rows = [{"payee": x["payee"], "what": x["what"][:50], "rate": x["rate"], "left": f"{x['remaining_rates']} of {x.get('rates') or (x['paid_rates'] + x['remaining_rates'])}",
             "remaining": x["remaining"], "until": x["last_payment"], "_booking_ids": x["ids"][:100]} for x in op]
    rows += [{"payee": d["payee"], "what": d["what"][:50], "rate": d["rate"], "left": "paid off", "remaining": 0.0, "until": d["paid_off_on"],
              "_booking_ids": d["ids"][:100]} for d in done]
    blocks = [_table("Instalments and repayments", [{"key": "payee", "label": "To"}, {"key": "what", "label": ""},
                                                    {"key": "rate", "label": "Rate", "format": "currency"}, {"key": "left", "label": "Rates left"},
                                                    {"key": "remaining", "label": "Still owed", "format": "currency"}, {"key": "until", "label": "Last payment", "format": "date"}],
                     rows, subtitle=f"Still owed: CHF {fmt(_chf(total))}",
                     footnote="From your instalment debits («Rate x/y») and standing orders with an end date. Mortgages at the bank are under Loans.")] if rows else []
    res = {"verdict": verdict, "total_still_owed": _chf(total),
           "open": [{"payee": x["payee"], "what": x["what"], "rate": x["rate"], "payments_left": x["remaining_rates"], "still_owed": x["remaining"],
                     "next_payment": x["next_due"], "final_payment_date": x["last_payment"], "final_date_is_estimate": x["last_payment_is_estimate"]} for x in op],
           "paid_off_last_12_months": [{k: d[k] for k in ("payee", "what", "rates", "total_paid", "paid_off_on")} for d in done],
           "pay_later_still_to_be_debited": [{"date": u["due_date"], "payee": u["payee_name"], "amount": u["amount"]} for u in r["pay_later_due"]]}
    return res, blocks


# ------------------------------------------------------------------------------------------------ 4
def monthly_budget(led: Ledger, a: dict):
    n = int(a.get("months") or 3)
    keys = A.last_full_months(led.today, n)
    acc = _main(led)["account_id"]
    rec = {r["counterparty"] for r in A.recurring_payments(led, 6)["recurring"]}
    yearly, _ = _yearly_bills(led, rec)
    yearly_names = {r["counterparty"] for r in yearly}
    tax12 = _tax_paid_12m(led)
    inc: dict[str, list[Entry]] = defaultdict(list)
    fixed: dict[str, list[Entry]] = defaultdict(list)
    var: dict[str, list[Entry]] = defaultdict(list)
    taxes_in_window: list[Entry] = []
    for e in _past(led):
        if e.date[:7] not in keys:
            continue
        if e.amount > 0:
            if e.account == acc:
                inc["Salary" if e.type == "salary" else "Other income"].append(e)
        elif _is_tax(e):
            taxes_in_window.append(e)
        elif e.counterparty in yearly_names:
            continue  # spread over 12 months below
        elif e.counterparty in rec or (e.type in ("standing_order", "ebill") and e.category not in ("Gesundheit",)) or RATE_RE.search(e.text):
            fixed[e.counterparty or e.category].append(e)
        else:
            var[e.category].append(e)
    sav = [e for e in led.entries if e.own_transfer and e.account == acc and e.date[:7] in keys]
    sav_c = _div(-sum(_c(e.amount) for e in sav), n)
    m = lambda es: _div(-sum(_c(e.amount) for e in es), n)  # noqa: E731
    inc_rows = [{"group": "Income", "item": k, "amount": _chf(_div(sum(_c(e.amount) for e in v), n)), "_booking_ids": _ids(v)[:100]} for k, v in inc.items()]
    fix_rows = [{"group": "Fixed costs", "item": k, "amount": _chf(m(v)), "_booking_ids": _ids(v)[:100]} for k, v in fixed.items()]
    fix_rows += [{"group": "Fixed costs", "item": f"{r['counterparty']} (yearly/quarterly, ÷ 12)", "amount": r["per_month_equivalent"], "_booking_ids": r["ids"][:100]} for r in yearly]
    fix_rows.sort(key=lambda r: -r["amount"])
    var_rows = sorted(({"group": "Variable spending", "item": k, "amount": _chf(m(v)), "_booking_ids": _ids(v)[:100]} for k, v in var.items()), key=lambda r: -r["amount"])
    inc_c = sum(_c(r["amount"]) for r in inc_rows)
    fix_c = sum(_c(r["amount"]) for r in fix_rows)
    var_c = sum(_c(r["amount"]) for r in var_rows)
    tax_c = tax12["per_month_c"]
    left_c = inc_c - fix_c - tax_c - var_c - max(sav_c, 0)
    rows = sorted(inc_rows, key=lambda r: -r["amount"]) + fix_rows
    if tax_c:
        rows.append({"group": "Fixed costs", "item": "Taxes (set aside: tax bills paid in the last 12 months ÷ 12)", "amount": _chf(tax_c), "_booking_ids": tax12["ids"][:100]})
    rows += var_rows
    if sav_c > 0:
        rows.append({"group": "Saving", "item": "To your own savings / pillar 3a accounts", "amount": _chf(sav_c), "_booking_ids": _ids(sav)[:100]})
    rows.append({"group": "Result", "item": "Left over per month" if left_c >= 0 else "Missing per month", "amount": _chf(left_c), "_booking_ids": []})
    if sav_c < 0:
        rows.append({"group": "Result", "item": "Taken from your savings per month", "amount": _chf(-sav_c), "_booking_ids": _ids(sav)[:100]})
    verdict = (f"Budget per month, based on {_month_name(keys[0])} to {_month_name(keys[-1])}: income CHF {fmt(_chf(inc_c))}; fixed costs CHF {fmt(_chf(fix_c + tax_c))} "
               f"(incl. CHF {fmt(_chf(tax_c))} to set aside for taxes); variable spending CHF {fmt(_chf(var_c))}"
               + (f"; saving CHF {fmt(_chf(sav_c))}" if sav_c > 0 else "")
               + (f"; left over CHF {fmt(_chf(left_c))} per month." if left_c >= 0 else f"; CHF {fmt(_chf(-left_c))} per month more goes out than comes in.")
               + (f" In these months you took on average CHF {fmt(_chf(-sav_c))} per month from your savings." if sav_c < 0 else ""))
    top_var = var_rows[:3]
    if top_var:
        verdict += " Largest variable items: " + ", ".join(f"{r['item']} CHF {fmt(r['amount'])}" for r in top_var) + "."
    block = _table(f"Monthly budget (average {keys[0]} – {keys[-1]})",
                   [{"key": "group", "label": ""}, {"key": "item", "label": "Item"}, {"key": "amount", "label": "Per month", "format": "currency"}], rows,
                   subtitle=f"Left over: CHF {fmt(_chf(left_c))} per month",
                   footnote="Averages of your real bookings. Taxes are spread over 12 months from the tax bills you actually paid (no tax calculation). Transfers to your own accounts are shown as saving.")
    res = {"verdict": verdict, "months": f"{keys[0]} to {keys[-1]}", "income": _chf(inc_c), "fixed_costs_incl_taxes": _chf(fix_c + tax_c), "of_which_taxes_set_aside": _chf(tax_c),
           "variable_spending": _chf(var_c), "saving_to_own_accounts": _chf(max(sav_c, 0)), "taken_from_savings": _chf(max(-sav_c, 0)), "left_over": _chf(left_c),
           "fixed_items": [{k: r[k] for k in ("item", "amount")} for r in fix_rows[:10]],
           "variable_items": [{k: r[k] for k in ("item", "amount")} for r in var_rows[:8]],
           "note": "Tax bills and yearly/quarterly bills are spread over 12 months (from the last 12 months), so one big bill does not distort the budget."}
    return res, [block]


# ------------------------------------------------------------------------------------------------ 5
def _tax_paid_12m(led: Ledger) -> dict:
    since = (led.today - dt.timedelta(days=365)).isoformat()
    es = [e for e in _past(led) if _is_tax(e) and e.date > since]
    paid = [e for e in es if e.amount < 0]
    refunds = [e for e in es if e.amount > 0]
    net = -sum(_c(e.amount) for e in es)
    return {"since": since, "paid": paid, "refunds": refunds, "net_c": net, "per_month_c": _div(max(net, 0), 12), "ids": _ids(es)}


def tax_set_aside(led: Ledger, a: dict):
    t = _tax_paid_12m(led)
    upcoming = [u for u in led.upcoming if TAX_RE.search(f"{u.get('payee_name')} {u.get('description')}") and not NOT_TAX_RE.search(f"{u.get('payee_name')} {u.get('description')}")
                and u["due_date"] <= (led.today + dt.timedelta(days=60)).isoformat()]
    if not t["paid"]:
        return {"verdict": "I found no tax bills paid in the last 12 months, so I cannot derive a monthly amount from your own payments. I do not calculate taxes; your tax office or a tax advisor can estimate them.",
                "upcoming_tax_bills": [{"date": u["due_date"], "payee": u["payee_name"], "amount": u["amount"], "what": u.get("description")} for u in upcoming]}, []
    pm = _chf(t["per_month_c"])
    verdict = (f"In the last 12 months you paid CHF {fmt(_chf(t['net_c']))} in tax bills ({len(t['paid'])} payments"
               + (f", minus {len(t['refunds'])} refund(s)" if t["refunds"] else "") + f"). Spread over 12 months that is CHF {fmt(pm)} per month to put aside.")
    if upcoming:
        verdict += " Already scheduled: " + ", ".join(f"CHF {fmt(u['amount'])} on {dmy(u['due_date'])} ({u.get('description', '')[:50]})" for u in upcoming) + "."
    verdict += " This is based only on bills you actually paid, not a tax calculation; your next bills can be higher or lower (e.g. after a salary increase)."
    rows = [{"date": e.date, "what": e.text.split(",", 1)[-1].strip()[:60], "amount": -e.amount, "_booking_ids": e.link_ids} for e in t["paid"]]
    rows += [{"date": e.date, "what": "Refund: " + e.text[:50], "amount": -e.amount, "_booking_ids": e.link_ids} for e in t["refunds"]]
    rows += [{"date": u["due_date"], "what": f"Scheduled: {u.get('description', '')[:50]}", "amount": u["amount"], "_booking_ids": []} for u in upcoming]
    blocks = [{"kind": "kpi", "title": "Put aside for taxes", "pinnable": True, "booking_ids": t["ids"][:400],
               "spec": {"type": "kpi", "title": "Put aside for taxes", "value": pm, "unit": "CHF / month", "currency": "CHF",
                        "subtitle": f"Tax bills paid in the last 12 months: CHF {fmt(_chf(t['net_c']))} ÷ 12",
                        "footnote": "From the tax bills you actually paid. No tax calculation."}},
              _table("Tax bills", [{"key": "date", "label": "Date", "format": "date"}, {"key": "what", "label": ""}, {"key": "amount", "label": "Amount", "format": "currency"}],
                     rows, pinnable=False)]
    res = {"verdict": verdict, "paid_last_12_months": _chf(t["net_c"]), "per_month": pm,
           "bills": [{"date": e.date, "what": e.text.split(",", 1)[-1].strip()[:60], "amount": -e.amount} for e in t["paid"]],
           "upcoming_tax_bills": [{"date": u["due_date"], "amount": u["amount"], "what": u.get("description")} for u in upcoming],
           "note": "Not a tax calculation: only the tax bills actually paid. For an estimate of future taxes: the tax office's online calculator or a tax advisor."}
    return res, blocks


# ------------------------------------------------------------------------------------------------ 6
UNTOUCHABLE = re.compile(r"nicht antasten|jugendspar|kinder|kid|youth|child|mietkaution|deposit", re.I)


def savings_runway(led: Ledger, a: dict):
    n = int(a.get("months") or 6)
    keys = A.last_full_months(led.today, n)
    usable, excluded = [], []
    for x in led.accounts:
        if x["type"] in ("current", "savings") and not UNTOUCHABLE.search(f"{x['name']} {x.get('purpose') or ''}"):
            usable.append(x)
        else:
            excluded.append(x)
    liquid = sum(_c(x["current_balance_chf"]) for x in usable)
    outs = [e for e in _past(led) if e.amount < 0 and e.date[:7] in keys]
    spend = _div(-sum(_c(e.amount) for e in outs), n)
    rec = A.recurring_payments(led, 6)["recurring"]
    fixed = sum(_c(r["monthly_average"]) for r in rec)
    months = liquid / spend if spend else 0
    months_fixed = liquid / fixed if fixed else 0
    m1 = int(months * 10) / 10
    m2 = int(months_fixed * 10) / 10
    until = led.today + dt.timedelta(days=int(months * 365 / 12))
    verdict = (f"Your available money is CHF {fmt(_chf(liquid))} ({', '.join(x['name'] for x in usable)}). At your average spending of CHF {fmt(_chf(spend))} "
               f"per month (last {n} full months) it would last about {m1} months, until around {dmy(until)}. "
               f"If you paid only your regular fixed costs (CHF {fmt(_chf(fixed))} per month) it would last about {m2} months.")
    if excluded:
        verdict += " Not counted: " + ", ".join(f"{x['name']} (CHF {fmt(x['current_balance_chf'])})" for x in excluded) + "."
    verdict += " Unemployment benefits are not included."
    data = [{"label": "Available money", "value": _chf(liquid), "booking_ids": []},
            {"label": "Spending per month", "value": _chf(spend), "booking_ids": _ids(outs)[:200]},
            {"label": "Fixed costs per month", "value": _chf(fixed), "booking_ids": [i for r in rec for i in r["ids"]][:200]}]
    blocks = [{"kind": "kpi", "title": "How long your savings last", "pinnable": True, "booking_ids": _ids(outs)[:400],
               "spec": {"type": "kpi", "title": "How long your savings last", "value": m1, "unit": "months", "currency": "",
                        "subtitle": f"CHF {fmt(_chf(liquid))} ÷ CHF {fmt(_chf(spend))} average spending per month",
                        "footnote": f"Only fixed costs: about {m2} months. Pillar 3a and money set aside for others not counted; no unemployment benefits included."}},
              _bar("Available money vs. monthly spending", data, _ids(outs))]
    res = {"verdict": verdict, "available_money": _chf(liquid), "accounts_counted": [{"name": x["name"], "balance": x["current_balance_chf"]} for x in usable],
           "not_counted": [{"name": x["name"], "balance": x["current_balance_chf"], "type": x["type"]} for x in excluded],
           "average_spending_per_month": _chf(spend), "months_at_usual_spending": m1, "lasts_until_about": until.isoformat(),
           "regular_fixed_costs_per_month": _chf(fixed), "months_with_fixed_costs_only": m2,
           "note": "A common rule of thumb is an emergency fund of 3–6 months of expenses; mention it neutrally, no product advice."}
    return res, blocks


# ------------------------------------------------------------------------------------------------ 7
ANNUAL_RE = re.compile(r"halbtax|jahresabo|jahresbeitrag|mitgliedschaft|serafe|haushaltabgabe|versicherung|hausrat|kaution|strom|wasser|\bQ[1-4]\b", re.I)


def _yearly_bills(led: Ledger, monthly_names: set[str]) -> tuple[list[dict], list[Entry]]:
    """Quarterly and yearly bills of the last 12 months (electricity, household insurance, travel card, radio/TV fee),
    plus TWINT payments to friends for shared streaming."""
    since = (led.today - dt.timedelta(days=365)).isoformat()
    groups: dict[str, list[Entry]] = defaultdict(list)
    shares: list[Entry] = []
    for e in _past(led):
        if e.amount >= 0 or e.date <= since or _is_tax(e):
            continue
        if e.type == "twint_p2p" and re.search(r"«\s*(netflix|spotify|disney|youtube|abo)", e.text, re.I):
            shares.append(e)
            continue
        if e.counterparty in monthly_names or RATE_RE.search(e.text) or re.search(r"klarna", e.counterparty, re.I):
            continue
        if e.type in ("ebill", "direct_debit", "standing_order", "qr_bill", "debit_card", "credit_card") and ANNUAL_RE.search(f"{e.counterparty} {e.text}"):
            if e.type in ("debit_card", "credit_card") and not re.search(r"halbtax|abo|mitglied", e.text, re.I):
                continue
            groups[e.counterparty].append(e)
    yearly = []
    for cp, es in groups.items():
        yr = -sum(_c(e.amount) for e in es)
        yearly.append({"counterparty": cp, "category": es[-1].category, "times_last_12_months": len(es), "per_year": _chf(yr),
                       "per_month_equivalent": _chf(_div(yr, 12)), "last_date": es[-1].date, "last_amount": -es[-1].amount, "ids": _ids(es)})
    yearly.sort(key=lambda r: -r["per_year"])
    return yearly, shares


def subscriptions_overview(led: Ledger, a: dict):
    rec = A.recurring_payments(led, 6)
    monthly = rec["recurring"]
    yearly, shares = _yearly_bills(led, {r["counterparty"] for r in monthly})
    m_c = sum(_c(r["monthly_average"]) for r in monthly)
    y_c = sum(_c(r["per_month_equivalent"]) for r in yearly)
    share_c = -sum(_c(e.amount) for e in shares)
    subs = [r for r in monthly if r["category"] == "Abos & Telekom" or r["category"] == "Freizeit & Ferien"]
    verdict = (f"You have {len(monthly)} payments that recur every month, CHF {fmt(_chf(m_c))} per month in total, and {len(yearly)} quarterly or yearly bills "
               f"worth CHF {fmt(_chf(y_c))} per month spread over the year: together CHF {fmt(_chf(m_c + y_c))} per month."
               + (f" Subscriptions and memberships among them: " + ", ".join(f"{r['counterparty']} CHF {fmt(r['last_amount'])}" for r in subs) + "." if subs else "")
               + (f" You also sent friends CHF {fmt(_chf(share_c))} via TWINT for shared streaming in the last 12 months ({len(shares)} times)." if shares else ""))
    rows = [{"to": r["counterparty"], "category": r["category"], "rhythm": "monthly", "amount": r["last_amount"], "per_month": r["monthly_average"],
             "_booking_ids": r["ids"][:50]} for r in monthly]
    rows += [{"to": r["counterparty"], "category": r["category"], "rhythm": "quarterly" if r["times_last_12_months"] >= 3 else "yearly",
              "amount": r["last_amount"], "per_month": r["per_month_equivalent"], "_booking_ids": r["ids"][:50]} for r in yearly]
    if shares:
        rows.append({"to": "Friends via TWINT (streaming share)", "category": "Abos & Telekom", "rhythm": "irregular", "amount": -shares[-1].amount,
                     "per_month": _chf(_div(share_c, 12)), "_booking_ids": _ids(shares)})
    block = _table("Subscriptions and recurring payments", [{"key": "to", "label": "To"}, {"key": "rhythm", "label": "Rhythm"},
                                                            {"key": "amount", "label": "Last amount", "format": "currency"},
                                                            {"key": "per_month", "label": "Per month", "format": "currency"}], rows,
                   subtitle=f"Together about CHF {fmt(_chf(m_c + y_c))} per month",
                   footnote="Monthly: paid in at least 4 of the last 6 months. Quarterly/yearly bills: last 12 months, shown per month. Taxes and one-off purchases are not included.")
    res = {"verdict": verdict, "monthly_total": _chf(m_c), "yearly_bills_per_month": _chf(y_c), "total_per_month": _chf(m_c + y_c),
           "monthly": [{k: r[k] for k in ("counterparty", "category", "last_amount", "monthly_average")} for r in monthly],
           "quarterly_or_yearly": [{k: r[k] for k in ("counterparty", "per_year", "per_month_equivalent", "last_date")} for r in yearly],
           "streaming_shares_to_friends_12m": _chf(share_c),
           "telecom_hint": rec["hint"] and {k: rec["hint"][k] for k in ("providers", "monthly_total")},
           "note": "Several telecom contracts can be normal (mobile + internet). Never recommend a provider."}
    return res, [block]


# ------------------------------------------------------------------------------------------------ 8
FAMILY = re.compile(r"mama|mami|mutter|papa|vater|eltern|parents|mom|dad|grosi|oma|opa", re.I)


def family_loan_payoff(led: Ledger, a: dict):
    who = (a.get("person") or "").strip().lower()
    if FAMILY.search(who) or who in ("family", "familie", "my parents", "eltern"):
        who = ""  # «my parents» is not a name in the bookings
    today = led.today.isoformat()
    received = [e for e in _past(led) if e.amount > 0 and re.search(r"darlehen|loan|leihe|vorschuss", e.text, re.I)
                and (not who or who in f"{e.counterparty} {e.text}".lower())]
    lenders = {e.counterparty for e in received}
    sos = [s for s in led.standing_orders if LOAN_WORDS.search(s.get("message") or "") and not s.get("credit_account_id")
           and (not who or who in (s["payee_name"] + " " + (s.get("message") or "")).lower() or s["payee_name"] in lenders)]
    if sos:
        lenders |= {s["payee_name"] for s in sos}
    if not lenders and who:
        return family_loan_payoff(led, {})
    if not lenders:
        return {"verdict": "I found no loan from your family in your bookings (no incoming «Darlehen» and no repayment standing order). If you agreed it without bank transfers, I cannot see it."}, []
    repaid = [e for e in _past(led) if e.amount < 0 and e.counterparty in lenders and (LOAN_WORDS.search(e.text) or e.type == "standing_order")]
    got_c = sum(_c(e.amount) for e in received if e.counterparty in lenders)
    paid_c = -sum(_c(e.amount) for e in repaid)
    so = next((s for s in sos if s.get("status", "active") == "active"), None)
    stated = re.search(r"\brest\b.*?chf\s*(\d{1,3}(?:['’]\d{3})*(?:\.\d{2})?)", (so or {}).get("message") or "", re.I)
    if stated:
        rem_c, src = _c(float(stated.group(1).replace("'", "").replace("’", ""))), "stated in your standing order"
    elif got_c:
        rem_c, src = max(got_c - paid_c, 0), "loan received minus repayments"
    else:
        rem_c, src = None, None
    lender = ", ".join(sorted(lenders))
    other_support = [e for e in _past(led) if e.amount > 0 and e.counterparty in lenders and e not in received]
    if rem_c is None:
        verdict = (f"I can see CHF {fmt(_chf(paid_c))} paid back to {lender} so far ({len(repaid)} payments), but the amount of the loan is not stated anywhere in your bookings, "
                   "so I cannot say when it will be paid off.")
        payoff = None
    else:
        payoff = None
        if so and rem_c:
            n = -(-rem_c // _c(so["amount"]))
            nxt = dt.date.fromisoformat(so.get("next_execution_date") or today)
            payoff = A._month_add(nxt, n - 1)
            if so.get("end_date") and abs((dt.date.fromisoformat(so["end_date"]) - payoff).days) < 20:
                payoff = dt.date.fromisoformat(so["end_date"])
        verdict = (f"You have paid back CHF {fmt(_chf(paid_c))} to {lender} so far ({len(repaid)} payments"
                   + (f" since {dmy(repaid[0].date)}" if repaid else "") + ")"
                   + (f" of the CHF {fmt(_chf(got_c))} loan received on {dmy(received[0].date)}" if got_c else "")
                   + f". Still open: CHF {fmt(_chf(rem_c))} ({src})."
                   + (f" With your standing order of CHF {fmt(so['amount'])} per month ({n} more payments) the last payment is on {dmy(payoff)}." if payoff else ""))
        if got_c and stated and got_c - paid_c != rem_c:
            verdict += f" Note: loan minus repayments gives CHF {fmt(_chf(got_c - paid_c))}, which differs from the amount in the standing order."
    if other_support:
        verdict += f" Other money from {lender} without the word «Darlehen» (CHF {fmt(_chf(sum(_c(e.amount) for e in other_support)))}, e.g. support during studies or gifts) is not counted as loan."
    rows = [{"date": e.date, "what": e.text[:60], "amount": e.amount, "_booking_ids": e.link_ids} for e in received if e.counterparty in lenders]
    rows += [{"date": e.date, "what": e.text[:60], "amount": e.amount, "_booking_ids": e.link_ids} for e in repaid]
    if so and payoff:
        nxt = dt.date.fromisoformat(so.get("next_execution_date") or today)
        planned = [A._month_add(nxt, k) for k in range(n)]
        planned[-1] = payoff
        rows += [{"date": d.isoformat(), "what": "Planned (standing order)", "amount": -so["amount"], "_booking_ids": []} for d in planned]
    blocks = [_table(f"Loan from {lender}", [{"key": "date", "label": "Date", "format": "date"}, {"key": "what", "label": ""},
                                             {"key": "amount", "label": "Amount", "format": "currency"}], rows,
                     subtitle=(f"Still open: CHF {fmt(_chf(rem_c))}" + (f" · paid off on {dmy(payoff)}" if payoff else "")) if rem_c is not None else "Loan amount unknown",
                     footnote="Received loan, repayments so far and the planned standing-order payments.")]
    res = {"verdict": verdict, "lender": lender, "loan_received": _chf(got_c), "paid_back_so_far": _chf(paid_c), "payments_so_far": len(repaid),
           "still_open": _chf(rem_c) if rem_c is not None else None, "remaining_source": src,
           "monthly_repayment": so["amount"] if so else None, "last_payment": payoff.isoformat() if payoff else None}
    return res, blocks


# ============================================================================================== DANIELA
# ------------------------------------------------------------------------------------------------ 9
def _next_salary(led: Ledger) -> tuple[dt.date | None, list[Entry]]:
    acc = _main(led)["account_id"]
    sal = [e for e in led.entries if e.type == "salary" and e.account == acc and e.amount > 0 and e.date <= led.today.isoformat()
           and not re.search(r"13\.\s*monat", e.text, re.I)]
    if not sal:
        return None, []
    last = dt.date.fromisoformat(sal[-1].date)
    if last.strftime("%Y-%m") == led.today.strftime("%Y-%m") or last.day > 20 and (led.today - last).days < 20:
        target = A._month_add(last.replace(day=1), 1)
    else:
        target = led.today.replace(day=1)
    same = [e for e in sal if e.date[:7] == f"{target.year - 1:04d}-{target.month:02d}"]
    day = int(same[-1].date[8:10]) if same else int(statistics.median(int(e.date[8:10]) for e in sal[-6:]))
    d = target.replace(day=min(day, calendar.monthrange(target.year, target.month)[1]))
    return (d if d > led.today else led.today + dt.timedelta(days=1)), sal


def left_until_next_salary(led: Ledger, a: dict):
    acc = _main(led)
    aid = acc["account_id"]
    nxt, sal = _next_salary(led)
    if not nxt:
        return {"verdict": "I found no salary on your account, so I cannot tell when the next one comes. Try the balance forecast instead."}, []
    today = led.today
    sched, seen_ = [], set()
    for u in sorted((u for u in led.upcoming if u["debit_account_id"] == aid and today.isoformat() <= u["due_date"] < nxt.isoformat()), key=lambda u: u["due_date"]):
        key = u.get("source_id") or (u.get("payee_name"), u.get("amount"), u.get("due_date"))
        if key not in seen_:   # the same QR bill listed twice is paid once
            seen_.add(key)
            sched.append(u)
    # regular payments by card that are not scheduled in the e-banking (e.g. a monthly travel pass)
    payees = {u["payee_name"] for u in led.upcoming}
    extra = []
    for r in A.recurring_payments(led, 6)["recurring"]:
        if r["counterparty"] in payees:
            continue
        es = [e for e in _past(led) if e.counterparty == r["counterparty"] and e.amount < 0]
        day = int(statistics.median(int(e.date[8:10]) for e in es[-6:]))
        for i in (0, 1):
            ms = A._month_add(today.replace(day=1), i)
            d = ms.replace(day=min(day, calendar.monthrange(ms.year, ms.month)[1]))
            if today <= d < nxt and not any(e.date[:7] == ms.strftime("%Y-%m") for e in es):
                extra.append({"date": d.isoformat(), "payee": r["counterparty"], "amount": r["last_amount"], "kind": "regular, not scheduled", "ids": r["ids"][-3:]})
    bal = _c(acc["current_balance_chf"])
    sched_c = sum(_c(float(u.get("amount_chf") or u["amount"])) for u in sched)
    extra_c = sum(_c(x["amount"]) for x in extra)
    left = bal - sched_c - extra_c
    days = (nxt - today).days
    per_day = left // days if days else left
    fc = A.liquidity_forecast(led, max(days, 1))
    daily = _c(fc["daily_spending_average_90d"])
    # day by day: fixed costs on their dates plus usual day-to-day spending
    events = [(u["due_date"], _c(float(u.get("amount_chf") or u["amount"]))) for u in sched] + [(x["date"], _c(x["amount"])) for x in extra]
    run, short = bal, None
    for i in range(days):
        d = (today + dt.timedelta(days=i)).isoformat()
        run -= sum(c for dd, c in events if dd == d) + daily
        if run < 0 and not short:
            short = d
    missing = fc["missing_income"]
    verdict = (f"Your balance today is CHF {fmt(_chf(bal))}. Until your next salary (expected around {dmy(nxt)}, in {days} days) fixed costs of "
               f"CHF {fmt(_chf(sched_c + extra_c))} are still due"
               + (" (" + ", ".join(f"{u['payee_name']} CHF {fmt(float(u.get('amount_chf') or u['amount']))} on {dmy(u['due_date'])}" for u in sched[:5]) + ")" if sched else "")
               + f". That leaves CHF {fmt(_chf(left))} for everything else, about CHF {fmt(_chf(max(per_day, 0)))} per day.")
    if short:
        from trustroom.assistant.guardrails import tight_note
        verdict += (f" Your usual day-to-day spending is CHF {fmt(_chf(daily))} per day (groceries, cash, TWINT, last 90 days). "
                    + tight_note(dmy(short), None, None, dmy(nxt)))
    if missing:
        m = missing[0]
        verdict += f" Not counted: {m['source']} CHF {fmt(m['usual_amount'])}, which usually arrives by day {m['usually_by_day']} and has not come in yet this month."
    with_res = None
    if a.get("include"):
        # «and if I add my emergency fund?»: the named own savings on top, with the same forecast (never a child's
        # account, pillar 3a or income that has not arrived)
        from .affordability import _excluded_acc, _floor
        want = str(a["include"]).lower()
        own = [x for x in led.accounts if x is not acc and not _excluded_acc(x)]
        pick = [x for x in own if any(w in want for w in re.findall(r"[a-zäöü]{5,}", (x.get("name") or "").lower()) + [(x.get("purpose") or "").lower()[:12]] if w)] \
            or [x for x in own if x.get("type") == "savings"]
        if pick:
            add_c = sum(max(_c(float(x.get("current_balance_chf") or 0)) - _c(_floor(x)), 0) for x in pick)
            end_c = left + add_c - daily * days
            names = ", ".join(f"{x.get('name')} CHF {fmt(float(x.get('current_balance_chf') or 0))}" for x in pick)
            not_c = [x.get("name") for x in led.accounts if _excluded_acc(x)]
            with_res = {"added": names, "added_total": _chf(add_c), "left_with_savings": _chf(left + add_c),
                        "before_salary_with_savings": _chf(end_c)}
            verdict = (f"With {names} added: your balance today CHF {fmt(_chf(bal))} plus CHF {fmt(_chf(add_c))} makes CHF {fmt(_chf(bal + add_c))}. "
                       f"After the fixed costs of CHF {fmt(_chf(sched_c + extra_c))} until your next salary (around {dmy(nxt)}) CHF {fmt(_chf(left + add_c))} "
                       f"would be left; with your usual day-to-day spending of CHF {fmt(_chf(daily))} per day for {days} days that is "
                       + (f"still about CHF {fmt(_chf(end_c))} just before the salary." if end_c >= 0 else
                          f"still a gap: the account would be about CHF {fmt(_chf(-end_c))} in the minus just before the salary, so even with it, it stays tight.")
                       + (f" Not counted: {m['source']} CHF {fmt(m['usual_amount'])} (not arrived yet)." if missing else "")
                       + (f" Not counted either: {', '.join(not_c)}." if not_c else "")
                       + " Your emergency savings are there for exactly such moments; using them is your decision.")
    past = _past(led)

    def _paid_before(payee: str) -> list[str]:
        """The last payments to the same payee: the evidence behind a scheduled fixed cost."""
        return _ids([e for e in past if e.amount < 0 and e.counterparty == payee][-3:])
    rows = [{"date": u["due_date"], "payee": u["payee_name"], "what": (u.get("description") or "")[:60], "amount": float(u.get("amount_chf") or u["amount"]),
             "_booking_ids": _paid_before(u["payee_name"])} for u in sched]
    rows += [{"date": x["date"], "payee": x["payee"], "what": "regular payment (usually around this day)", "amount": x["amount"], "_booking_ids": x["ids"]} for x in extra]
    rows.sort(key=lambda r: r["date"])
    kpi_ids = list(dict.fromkeys(_ids(sal[-1:]) + [i for r_ in rows for i in r_["_booking_ids"]]))   # last salary + the fixed costs
    blocks = [{"kind": "kpi", "title": "Left until next salary", "pinnable": True, "booking_ids": kpi_ids,
               "spec": {"type": "kpi", "title": "Left until next salary", "value": _chf(left), "currency": "CHF",
                        "subtitle": f"Balance CHF {fmt(_chf(bal))} − fixed costs CHF {fmt(_chf(sched_c + extra_c))} until {dmy(nxt)}",
                        "footnote": f"About CHF {fmt(_chf(max(per_day, 0)))} per day for {days} days. Your usual day-to-day spending: CHF {fmt(_chf(daily))} per day.",
                        # the bookings behind the figures in the subtitle and footnote (figure links in the answer)
                        "evidence": [{"label": "Fixed costs until the salary", "value": _chf(sched_c + extra_c), "booking_ids": [i for r_ in rows for i in r_["_booking_ids"]]},
                                     {"label": "Usual day-to-day spending per day", "value": _chf(daily), "booking_ids": list(fc.get("daily_spending_ids") or [])[:200]}]}},
              _table(f"Fixed costs until {dmy(nxt)}", [{"key": "date", "label": "Date", "format": "date"}, {"key": "payee", "label": "To"},
                                                      {"key": "what", "label": ""}, {"key": "amount", "label": "Amount", "format": "currency"}], rows, pinnable=False)]
    res = {"verdict": verdict, "balance_today": _chf(bal), "next_salary_expected": nxt.isoformat(), "days_until_salary": days,
           "fixed_costs_until_salary": _chf(sched_c + extra_c), "left_after_fixed_costs": _chf(left), "per_day": _chf(max(per_day, 0)),
           "usual_daily_spending_90d": _chf(daily), "below_zero_around": short,
           "fixed_costs": [{k: r[k] for k in ("date", "payee", "amount")} for r in rows][:12],
           "income_not_arrived_this_month": [{k: m[k] for k in ("source", "usual_amount", "usually_by_day")} for m in missing],
           **({"with_savings": with_res} if with_res else {}),
           "note": "Be calm and encouraging. Never suggest a loan, overdraft or moving money to savings. If it gets tight: small concrete steps, contact the payer of missing income, free, independent budget counselling (Budgetberatung Schweiz; not a service of the bank)."}
    return res, blocks


# ------------------------------------------------------------------------------------------------ 10
SUPPORT_RE = re.compile(r"unterhalt|alimente|kinderalimente|child support|pension alimentaire|contributo", re.I)


def child_support_status(led: Ledger, a: dict):
    who = (a.get("payer") or "").strip().lower()
    all_es = [e for e in _past(led) if e.amount > 0 and SUPPORT_RE.search(e.text)]
    es = [e for e in all_es if who and who in f"{e.counterparty} {e.text}".lower()] or all_es  # a payer guess like «Ehemann» must not hide the payments
    if not es:
        return {"verdict": "I found no incoming child support payments (no «Unterhalt»/«Alimente» in the booking texts)."}, []
    payer = statistics.mode(e.counterparty for e in es)
    usual = statistics.median(e.amount for e in es[-12:])
    usual_c = _c(usual)
    cur = led.today.strftime("%Y-%m")
    keys = A.last_full_months(led.today, 12) + [cur]
    year = int(a.get("year") or 0)
    if not year and (ym := re.search(r"\b(20\d\d)\b", str(a.get("_question") or ""))):
        year = int(ym.group(1))
    if year and year < led.today.year:   # «did he pay every month in 2025?»: exactly the twelve months of that year
        keys = [f"{year:04d}-{m:02d}" for m in range(1, 13)]
    elif year == led.today.year:
        keys = [f"{year:04d}-{m:02d}" for m in range(1, led.today.month + 1)]
    by: dict[str, list[Entry]] = defaultdict(list)
    for e in es:
        by[e.date[:7]].append(e)
    days = [int(e.date[8:10]) for k in keys[:-1] for e in by.get(k, [])[:1]]
    usual_day = int(statistics.median(days)) if days else 5
    late_after = usual_day + 5
    rows, notes = [], []
    for k in keys:
        got = by.get(k, [])
        tot = sum(_c(e.amount) for e in got)
        first_day = int(got[0].date[8:10]) if got else None
        if not got:
            status = "not arrived yet" if k == cur else "missing"
        elif tot < usual_c:
            status = "partial"
        elif len(got) > 1:
            status = f"in {len(got)} parts"
        elif tot > usual_c:
            status = "more than usual (back payment)"
        elif first_day > late_after:
            status = "late"
        else:
            status = "on time"
        if tot > usual_c and rows and rows[-1]["status"] in ("missing", "partial"):
            status = f"includes the catch-up for {_month_name(rows[-1]['month'])}"
            rows[-1]["status"] += f" (caught up on {dmy(got[-1].date)})"
            if notes:
                notes[-1] += f", caught up on {dmy(got[-1].date)}"
        rows.append({"month": k, "dates": ", ".join(dmy(e.date) for e in got) or "—", "amount": _chf(tot), "expected": usual, "status": status,
                     "_booking_ids": _ids(got)})
        if status not in ("on time",) and k != cur:
            notes.append(f"{_month_name(k)} {status}" + (f" (" + " + ".join(f"CHF {fmt(e.amount)} on {dmy(e.date)}" for e in got) + ")" if got else ""))
    this = by.get(cur, [])
    last = es[-1]
    if this:
        head = f"Yes: the child support from {payer} arrived this month: CHF {fmt(_chf(sum(_c(e.amount) for e in this)))} on {dmy(this[-1].date)}."
    else:
        head = (f"No: the child support of CHF {fmt(usual)} from {payer} has not arrived this month yet (as of {dmy(led.today)}). "
                f"The last payment was CHF {fmt(last.amount)} on {dmy(last.date)}.")
    span = (f"In {keys[0][:4]}" if keys[0][:4] == keys[-1][:4] and (year or 0) else "In the last 12 months")
    exp_c = usual_c * len([k for k in keys if k != cur])
    got_c = sum(_c(e.amount) for k in keys if k != cur for e in by.get(k, []))
    if year and year < led.today.year:
        head = (f"{span} you received CHF {fmt(_chf(got_c))} of child support from {payer}, against CHF {fmt(_chf(exp_c))} expected "
                f"(12 × CHF {fmt(usual)})" + ("; over the whole year nothing is missing." if got_c >= exp_c else f"; CHF {fmt(_chf(exp_c - got_c))} is missing.") )
    if year and year < led.today.year:
        # the exceptions first (the question is «which months were missing or less?»), then the year's total
        verdict = ((f"{span} not every month was regular. {len(notes)} exceptions: " + "; ".join(notes) + ". Every other month the usual "
                    f"CHF {fmt(usual)} arrived on time (usually around day {usual_day}). " if notes else
                    f"{span} the child support arrived every month on time (usually around day {usual_day}). ") + head)
    else:
        verdict = (head + f" {span} it usually came around day {usual_day} of the month"
                   + (f". {len(notes)} exceptions: " + "; ".join(notes) + "." if notes else ", always on time."))
    data = [{"label": r["month"], "value": r["amount"], "booking_ids": r["_booking_ids"]} for r in rows]
    blocks = [_table(f"Child support from {payer}", [{"key": "month", "label": "Month"}, {"key": "expected", "label": "Expected", "format": "currency"},
                                                     {"key": "dates", "label": "Received on"},
                                                     {"key": "amount", "label": "Amount", "format": "currency"}, {"key": "status", "label": ""}], rows,
                     subtitle=f"Usual amount CHF {fmt(usual)}, usually around day {usual_day}",
                     footnote="Incoming payments with «Unterhalt»/«Alimente» in the booking text."),
              _bar("Child support received per month", data, [i for d in data for i in d["booking_ids"]])]
    res = {"verdict": verdict, "payer": payer, "usual_amount": usual, "usual_day": usual_day, "arrived_this_month": bool(this),
           "last_payment": {"date": last.date, "amount": last.amount},
           "months": [{k: r[k] for k in ("month", "dates", "amount", "status")} for r in rows],
           **({"year": year, "received_in_year": _chf(got_c), "expected_in_year": _chf(exp_c)} if year else {}),
           **({"must_mention": ("What you can do: first a short, friendly message to the payer often helps. If payments keep coming late or not at all, "
                                "your municipality helps free of charge: the social services offer help with collecting child support (Inkassohilfe) and, "
                                "if the conditions are met, advance payments of child support (Alimentenbevorschussung). Ask your municipality's social "
                                "services which office handles this. This is general information, not legal advice."),
               "must_mention_when": r"what can i do|what should i do|what are my options|help|was kann ich|was soll ich|hilfe|cosa posso|che cosa posso|aiuto|"
                                    r"que (puis|peux)-je|quoi faire|aide",
               "must_mention_key": "Alimentenbevorschussung"} if not this or any(r["status"] == "late" for r in rows[-3:]) else {}),
           "note": ("Say it calmly. Suggest a short friendly message to the payer. If payments keep missing, the municipality's child-support collection "
                    "service (Alimentenhilfe / Inkassohilfe) helps free of charge. Never suggest a loan.")}
    return res, blocks


# ------------------------------------------------------------------------------------------------ 11
REMINDER_RE = re.compile(r"mahnung|mahngebühr|reminder|rappel|sollecito", re.I)


def sched_lede(n: int, total: float, balance: float | None = None) -> str:
    """«2 payments · CHF 2'080.00 · balance after CHF 995.16» (or «… · CHF 120.00 short»)."""
    head = f"{n} payment{'' if n == 1 else 's'} · CHF {fmt(total)}"
    if balance is None or not n:
        return head
    rest = round(balance - total, 2)
    return head + (f" · balance after CHF {fmt(rest)}" if rest >= 0 else f" · CHF {fmt(-rest)} short")


def bills_due_soon(led: Ledger, a: dict):
    days = int(a.get("days") or 14)
    end = led.today + dt.timedelta(days=days - 1)   # «next 30 days» = today and the following 29 days
    acc = _main(led)
    it = sorted((u for u in led.upcoming if led.today.isoformat() <= u["due_date"] <= end.isoformat()), key=lambda u: u["due_date"])
    if a.get("min_amount"):   # «only the ones above CHF 100»
        it = [u for u in it if float(u.get("amount_chf") or u["amount"]) >= float(a["min_amount"])]
    total = sum(_c(float(u.get("amount_chf") or u["amount"])) for u in it)
    bal = _c(acc["current_balance_chf"])
    rows = []
    for u in it:
        flag = "reminder – please pay by the due date" if REMINDER_RE.search(u.get("description") or "") else ("instalment " + RATE_RE.search(u["description"]).group(0) if RATE_RE.search(u.get("description") or "") else "")
        rows.append({"due_date": u["due_date"], "payee": u["payee_name"], "what": (u.get("description") or "")[:70], "amount": float(u.get("amount_chf") or u["amount"]),
                     "type": u["type"], "note": flag, "_booking_ids": []})
    rem = [r for r in rows if r["note"].startswith("reminder")]
    verdict = (f"In the next {days} days (until {dmy(end)}) {len(rows)} payments are due, CHF {fmt(_chf(total))} in total: "
               + "; ".join(f"{dmy(r['due_date'])} {r['payee']} CHF {fmt(r['amount'])}" for r in rows) + ". "
               + (f"Your balance today (CHF {fmt(_chf(bal))}) covers them; after paying them CHF {fmt(_chf(bal - total))} remain for groceries and daily needs."
                  if bal >= total else f"Your balance today (CHF {fmt(_chf(bal))}) is CHF {fmt(_chf(total - bal))} short of covering them."))
    if rem:
        verdict += " " + " ".join(f"The bill from {r['payee']} (CHF {fmt(r['amount'])}) is a reminder due on {dmy(r['due_date'])}; if paying it all at once is hard, you can call them and ask for instalments." for r in rem)
    blocks = [_table(f"Bills due until {dmy(end)}", [{"key": "due_date", "label": "Due", "format": "date"}, {"key": "payee", "label": "To"},
                                                     {"key": "what", "label": ""}, {"key": "amount", "label": "Amount", "format": "currency"}, {"key": "note", "label": ""}],
                     rows, subtitle=f"Total CHF {fmt(_chf(total))} · balance today CHF {fmt(_chf(bal))}",
                     footnote="Scheduled in your e-banking: standing orders, eBills, direct debits and QR bills.")]
    blocks[0]["lede"] = sched_lede(len(rows), _chf(total), _chf(bal))   # computed one-liner for the results card, never the chat text
    res = {"verdict": verdict, "until": end.isoformat(), "count": len(rows), "total": _chf(total), "balance_today": _chf(bal),
           "bills": [{k: r[k] for k in ("due_date", "payee", "amount", "note")} for r in rows]}
    return res, blocks


# ------------------------------------------------------------------------------------------------ 12
FIXED_CATS = {"Wohnen & Nebenkosten", "Versicherungen", "Steuern & Gebühren", "Kredite & Leasing", "Einkommen", "Sparen & Übertrag",
              "Kinder & Familie", "Gesundheit"}  # never suggest cutting on the child or on health


def saving_candidates(led: Ledger, a: dict):
    target = float(a.get("target_chf") or 100)
    keys3 = A.last_full_months(led.today, 3)
    prev3 = [A._month_add(dt.date.fromisoformat(k + "-01"), -12).strftime("%Y-%m") for k in keys3]
    cands = []
    # 1. categories that grew compared with the same months last year
    grid: dict[str, dict[str, list[Entry]]] = defaultdict(lambda: defaultdict(list))
    fixed_payees = {r["counterparty"] for r in A.recurring_payments(led, 12)["recurring"]}
    for e in _past(led):
        if e.amount < 0 and e.category not in FIXED_CATS and e.type != "atm" and e.counterparty not in fixed_payees:
            grid[e.category]["now" if e.date[:7] in keys3 else "then" if e.date[:7] in prev3 else "x"].append(e)
    for cat, g in grid.items():
        now = _div(-sum(_c(e.amount) for e in g["now"]), 3)
        then = _div(-sum(_c(e.amount) for e in g["then"]), 3)
        if then and now - then >= 2000 and now >= then * 1.1:
            cands.append({"idea": f"{cat}: CHF {fmt(_chf(now))} per month now vs. CHF {fmt(_chf(then))} in the same months last year",
                          "kind": "grew", "per_month_now": _chf(now), "possible_per_month": _chf(now - then),
                          "ids": _ids(g["now"])})
    # 2. cash withdrawals
    atm = [e for e in _past(led) if e.type == "atm" and e.amount < 0 and e.date[:7] in keys3]
    atm_c = _div(-sum(_c(e.amount) for e in atm), 3)
    if atm_c >= 10000:
        cands.append({"idea": f"Cash withdrawals: CHF {fmt(_chf(atm_c))} per month ({len(atm)} withdrawals in 3 months); cash is hard to track afterwards",
                      "kind": "cash", "per_month_now": _chf(atm_c), "possible_per_month": None, "ids": _ids(atm)})
    # 3. telecom / subscriptions
    rec = A.recurring_payments(led, 6)
    if rec["hint"]:
        cands.append({"idea": f"{len(rec['hint']['providers'])} telecom contracts ({', '.join(rec['hint']['providers'])}): CHF {fmt(rec['hint']['monthly_total'])} per month; "
                              "check whether both plans still fit what you use",
                      "kind": "telecom", "per_month_now": rec["hint"]["monthly_total"], "possible_per_month": None,
                      "ids": [i for r in rec["recurring"] if r["telecom"] for i in r["ids"]]})
    streams = [r for r in rec["recurring"] if r["category"] == "Abos & Telekom" and not r["telecom"]]
    if streams:
        s_c = sum(_c(r["monthly_average"]) for r in streams)
        cands.append({"idea": f"Subscriptions ({', '.join(r['counterparty'] for r in streams)}): CHF {fmt(_chf(s_c))} per month",
                      "kind": "subscriptions", "per_month_now": _chf(s_c), "possible_per_month": None, "ids": [i for r in streams for i in r["ids"]]})
    # 4. instalment plans that end soon (money that becomes free by itself)
    for p in _instalment_plans(led)["open"]:
        if p["remaining_rates"] <= 12:
            free = A._month_add(dt.date.fromisoformat(p["last_payment"]).replace(day=1), 1)
            cands.append({"idea": f"{p['payee']} {'instalment' if p.get('rates') else 'repayment'} ends with the last payment {'around ' if p['last_payment_is_estimate'] else 'on '}{dmy(p['last_payment'])}: "
                                  f"from {_month_name(free.strftime('%Y-%m'))} CHF {fmt(p['rate'])} per month are free again",
                          "kind": "ends_soon", "per_month_now": p["rate"], "possible_per_month": p["rate"], "from": free.isoformat(), "ids": p["ids"]})
    # 5. reminder fees
    fees = [u for u in led.upcoming if REMINDER_RE.search(u.get("description") or "")]
    fee_amt = []
    for u in fees:
        m = re.search(r"mahngebühr\s*(?:chf\s*)?(\d+(?:\.\d{2})?)", u.get("description") or "", re.I)
        if m:
            fee_amt.append((u, float(m.group(1))))
    for u, f in fee_amt:
        cands.append({"idea": f"Reminder fee of CHF {fmt(f)} on the {u['payee_name']} bill: paying bills by the first due date avoids such fees",
                      "kind": "fees", "per_month_now": None, "possible_per_month": None, "one_off": f, "ids": []})
    order = {"ends_soon": 0, "grew": 1, "cash": 2, "telecom": 3, "subscriptions": 4, "fees": 5}
    cands.sort(key=lambda c: (order[c["kind"]], -(c["possible_per_month"] or 0), -(c["per_month_now"] or 0)))
    grew = [c for c in cands if c["kind"] == "grew"]
    grew_c = sum(_c(c["possible_per_month"]) for c in grew)
    reach_c = grew_c + sum(_c(c["possible_per_month"]) for c in cands if c["kind"] == "ends_soon")
    verdict = (f"I found {len(cands)} places in your own bookings where there may be room for CHF {fmt(target)} per month: "
               + "; ".join(f"({i + 1}) {c['idea']}" for i, c in enumerate(cands)) + ".")
    if grew:
        verdict += (f" If the categories that grew went back to last year's level, that alone would be CHF {fmt(_chf(grew_c))} per month"
                    + (" – together these could cover the target, step by step; there is no extra money today, it would come from spending a bit less in these categories." if grew_c >= _c(target) else "."))
    rows = [{"idea": c["idea"][:110], "now": c["per_month_now"] if c["per_month_now"] is not None else c.get("one_off"),
             "possible": c["possible_per_month"], "_booking_ids": c["ids"][:100]} for c in cands]
    blocks = [_table(f"Where CHF {fmt(target)} per month could come from", [{"key": "idea", "label": "Idea"}, {"key": "now", "label": "Now per month", "format": "currency"},
                                                                         {"key": "possible", "label": "Room per month", "format": "currency"}], rows,
                     footnote="From your own bookings: last 3 full months compared with the same months last year. Ideas only, you decide.")]
    res = {"verdict": verdict, "target": target, "candidates": [{k: c.get(k) for k in ("idea", "per_month_now", "possible_per_month", "one_off", "from")} for c in cands],
           "back_to_last_year_level_per_month": _chf(grew_c),
           "note": "Be warm and respectful, the customer is already careful. Present ideas, not instructions; never blame. Never suggest a loan or credit; for open bills or reminders mention free budget and debt counselling (Budgetberatung Schweiz, Schuldenberatung Schweiz)."}
    return res, blocks


# ------------------------------------------------------------------------------------------------ 13
EMERGENCY = re.compile(r"notgroschen|notfall|emergency|reserve|puffer", re.I)


def emergency_fund_usage(led: Ledger, a: dict):
    year = int(a.get("year") or led.today.year)
    sav = [x for x in led.accounts if x["type"] == "savings"]
    acc = next((x for x in sav if EMERGENCY.search(f"{x['name']} {x.get('purpose') or ''} {x.get('savings_goal') or ''}")), None)
    if not acc:
        rows = []
        for x in sav:
            o = [e for e in led.entries if e.account == x["account_id"] and e.amount < 0 and e.date[:4] == str(year) and e.date <= led.today.isoformat()]
            rows.append(f"{x['name']}: {len(o)} withdrawals, CHF {fmt(_chf(-sum(_c(e.amount) for e in o)))}")
        return {"verdict": "None of your accounts is marked as an emergency fund." + (f" Withdrawals from your savings accounts in {year}: " + "; ".join(rows) + "." if rows else ""),
                "hint": "Ask which account the customer uses as emergency fund."}, []
    y = str(year)
    outs = [e for e in led.entries if e.account == acc["account_id"] and e.amount < 0 and e.date[:4] == y and e.date <= led.today.isoformat()]
    ins = [e for e in led.entries if e.account == acc["account_id"] and e.amount > 0 and e.date[:4] == y and e.type != "interest" and e.date <= led.today.isoformat()]
    tot = -sum(_c(e.amount) for e in outs)
    tin = sum(_c(e.amount) for e in ins)
    by: dict[str, list[Entry]] = defaultdict(list)
    for e in outs:
        by[e.date[:7]].append(e)
    goal = acc.get("savings_goal")
    if outs:
        verdict = (f"In {year} you took money out of your {acc['name']} {len(outs)} times, CHF {fmt(_chf(tot))} in total: "
                   + "; ".join(f"{_month_name(k)} {len(v)}× (" + ", ".join(f"{dmy(e.date)} CHF {fmt(-e.amount)}" for e in v) + ")" for k, v in by.items()) + ".")
    else:
        verdict = f"In {year} you did not take any money out of your {acc['name']}."
    verdict += (f" Paid in during {year}: CHF {fmt(_chf(tin))}." if ins else f" Nothing was paid in during {year}.")
    verdict += f" Balance today: CHF {fmt(acc['current_balance_chf'])}" + (f" (goal: {goal})." if goal else ".")
    rows = [{"date": e.date, "what": e.text[:60], "amount": e.amount, "_booking_ids": e.link_ids} for e in sorted(outs + ins, key=lambda e: e.date)]
    data = [{"label": k, "value": _chf(-sum(_c(e.amount) for e in by.get(k, []))), "booking_ids": _ids(by.get(k, []))}
            for k in _months_between(f"{y}-01", min(f"{y}-12", led.today.strftime("%Y-%m")))]
    blocks = [_bar(f"Taken from {acc['name']} per month in {year}", data, _ids(outs),
                   subtitle=f"{len(outs)} withdrawals, CHF {fmt(_chf(tot))} in total · balance CHF {fmt(acc['current_balance_chf'])}",
                   footnote="Transfers from the savings account to your private account.")]
    if rows:
        blocks.append(_table(f"Movements {acc['name']} {year}", [{"key": "date", "label": "Date", "format": "date"}, {"key": "what", "label": ""},
                                                               {"key": "amount", "label": "Amount", "format": "currency"}], rows, pinnable=False))
    res = {"verdict": verdict, "account": acc["name"], "year": year, "times_used": len(outs), "total_taken": _chf(tot), "paid_in": _chf(tin),
           "per_month": [{"month": k, "times": len(v), "amount": _chf(-sum(_c(e.amount) for e in v))} for k, v in by.items()],
           "balance_today": acc["current_balance_chf"], "goal": goal,
           "note": "Using the emergency fund is what it is for: say this without judgement."}
    return res, blocks


# ------------------------------------------------------------------------------------------------ 14
def fixed_costs_vs_income(led: Ledger, a: dict):
    n = int(a.get("months") or 6)
    keys = A.last_full_months(led.today, n)
    rec12 = {r["counterparty"] for r in A.recurring_payments(led, 12)["recurring"]}
    acc = _main(led)["account_id"]
    inc: dict[str, list[Entry]] = defaultdict(list)
    fix: dict[str, list[Entry]] = defaultdict(list)
    names: dict[str, int] = defaultdict(int)
    for e in _past(led):
        k = e.date[:7]
        if k not in keys:
            continue
        if e.amount > 0:
            if e.account == acc:
                inc[k].append(e)
        elif (e.counterparty in rec12 and not re.search(r"klarna", e.counterparty, re.I)) or RATE_RE.search(e.text) \
                or (e.type in ("standing_order", "ebill") and e.category != "Gesundheit"):
            fix[k].append(e)
            names[e.counterparty] += -_c(e.amount)
    s = lambda es: abs(sum(_c(e.amount) for e in es))  # noqa: E731
    i_c = _div(sum(s(inc[k]) for k in keys), n)
    f_c = _div(sum(s(fix[k]) for k in keys), n)
    pct = round(100 * f_c / i_c) if i_c else None
    data = []
    for k in keys:
        data.append({"label": k, "value": _chf(s(inc[k])), "series": "Income", "booking_ids": _ids(inc[k])[:200]})
        data.append({"label": k, "value": _chf(s(fix[k])), "series": "Fixed costs", "booking_ids": _ids(fix[k])[:200]})
    top = sorted(names.items(), key=lambda kv: -kv[1])[:6]
    verdict = (f"Over the last {n} full months ({_month_name(keys[0])} to {_month_name(keys[-1])}) your fixed costs were on average CHF {fmt(_chf(f_c))} per month, "
               f"your income CHF {fmt(_chf(i_c))} per month: fixed costs take {pct} % of your income and CHF {fmt(_chf(i_c - f_c))} per month remain for everything else."
               + " Largest fixed costs per month: " + ", ".join(f"{cp} CHF {fmt(_chf(_div(v, n)))}" for cp, v in top) + ".")
    blocks = [_bar("Fixed costs compared with income", data, [i for d in data for i in d["booking_ids"]],
                   subtitle=f"Fixed costs {pct} % of income (average CHF {fmt(_chf(f_c))} of CHF {fmt(_chf(i_c))})",
                   footnote="Fixed costs: rent, insurance, childcare, taxes, phone/internet, travel pass, instalments and other bills that come regularly. Income: salary, child support and other money received.")]
    res = {"verdict": verdict, "months": f"{keys[0]} to {keys[-1]}", "income_per_month": _chf(i_c), "fixed_costs_per_month": _chf(f_c), "fixed_share_pct": pct,
           "remaining_per_month": _chf(i_c - f_c),
           "per_month": [{"month": k, "income": _chf(s(inc[k])), "fixed_costs": _chf(s(fix[k]))} for k in keys],
           "largest_fixed_costs_per_month": [{"to": cp, "amount": _chf(_div(v, n))} for cp, v in top]}
    return res, blocks


def taxes_paid(led: Ledger, a: dict):
    """«How much tax have I paid this year?»: the tax bills actually paid in the period (tax office payments in the
    bookings), plus the tax bills still scheduled in it. Facts from the bookings, no tax calculation."""
    f = a.get("date_from") or f"{led.today.year}-01-01"
    t = a.get("date_to") or led.today.isoformat()
    es = [e for e in _past(led) if _is_tax(e) and f <= e.date <= t]
    paid = [e for e in es if e.amount < 0]
    back = [e for e in es if e.amount > 0]
    net = -sum(_c(e.amount) for e in es)
    end_sched = max(t, f"{t[:4]}-12-31") if t[:4] == str(led.today.year) else t
    sched = [u for u in led.upcoming if TAX_RE.search(f"{u.get('payee_name')} {u.get('description')}")
             and not NOT_TAX_RE.search(f"{u.get('payee_name')} {u.get('description')}")
             and led.today.isoformat() <= u["due_date"] <= end_sched]
    if not es:
        v = f"I found no tax payments from {dmy(f)} to {dmy(t)} in your bookings."
    else:
        v = (f"From {dmy(f)} to {dmy(t)} you paid CHF {fmt(_chf(net))} in taxes ({len(paid)} payment{'s' if len(paid) != 1 else ''}"
             + (f", minus {len(back)} credit(s) from the tax office" if back else "") + "): "
             + "; ".join(f"{dmy(e.date)} {e.counterparty} CHF {fmt(-e.amount)} ({e.text.split(',', 2)[-1].strip()[:45]})" for e in paid) + ".")
    if sched:
        v += " Still scheduled: " + "; ".join(f"CHF {fmt(float(u.get('amount_chf') or u['amount']))} on {dmy(u['due_date'])} ({(u.get('description') or '')[:45]})" for u in sched) + "."
    rows = [{"date": e.date, "to": e.counterparty, "what": e.text.split(",", 2)[-1].strip()[:60], "amount": -e.amount, "_booking_ids": e.link_ids} for e in es]
    blocks = [_table("Taxes paid", [{"key": "date", "label": "Date", "format": "date"}, {"key": "to", "label": "To"}, {"key": "what", "label": ""},
                                    {"key": "amount", "label": "Amount", "format": "currency"}], rows,
                     subtitle=f"Total CHF {fmt(_chf(net))}", footnote="Tax bills paid, from your bookings. No tax is calculated.")] if rows else []
    return {"verdict": v, "date_from": f, "date_to": t, "total_paid": _chf(net),
            "payments": [{k: r[k] for k in ("date", "to", "what", "amount")} for r in rows],
            "scheduled": [{"date": u["due_date"], "amount": u.get("amount_chf") or u["amount"], "what": u.get("description")} for u in sched]}, blocks


# «How much is usually left before my salary?» (the proactive hint's question): a fact from the past, never advice
LEFT_BEFORE_SALARY_Q = re.compile(
    r"(usually|normally|typically|on average|average|normalerweise|üblicherweise|gewöhnlich|meistens|durchschnittlich|im (durch)?schnitt|"
    r"di solito|solitamente|normalmente|in media|mediamente|d'habitude|habituellement|en moyenne|généralement)"
    r".{0,60}\b(before|vor|prima|avant)\b.{0,25}(salary|pay ?day|paycheck|lohn|gehalt|salär|zahltag|stipendio|salaire|paie)|"
    r"\bday before (the |my )?(salary|pay ?day)|\btag vor dem (lohn|zahltag|gehalt)|giorno prima dello stipendio|veille (du|de mon) salaire", re.I)


def left_before_salary(led: Ledger, a: dict):
    """Balance of the everyday account at the end of the day before each salary of the last 6 months, and the average.
    A neutral fact: no investment, product or saving advice."""
    b = A.balance_before_salary(led, 6)
    if not b:
        return {"verdict": "I found too few salary payments on your account in the last 6 months to say what is usually left before the salary."}, []
    rows = [{"salary_date": r["salary_date"], "day_before": r["day_before"], "balance": r["balance"],
             "_booking_ids": [r["balance_booking_id"], r["salary_id"]]} for r in reversed(b["rows"])]
    verdict = (f"On average CHF {fmt(b['average'])} was still on your {b['account_name']} the day before the salary "
               f"(last {b['months']} salaries, {dmy(b['rows'][0]['salary_date'])} to {dmy(b['rows'][-1]['salary_date'])}); "
               f"the lowest was CHF {fmt(b['minimum'])}.")
    res = {"verdict": verdict, "account": b["account_name"], "average_balance_day_before_salary": b["average"],
           "lowest": b["minimum"], "per_salary": [{k: v for k, v in r.items()} for r in rows],
           "note": "State these facts only. No investment advice, no product, no suggestion what to do with the money."}
    tbl = _table(f"{b['account_name']}: balance the day before the salary",
                 [{"key": "salary_date", "label": "Salary", "format": "date"}, {"key": "day_before", "label": "Day before", "format": "date"},
                  {"key": "balance", "label": "Balance that evening", "format": "currency"}],
                 rows, subtitle=f"Average CHF {fmt(b['average'])}, last {b['months']} salaries")
    return res, [tbl]


# ================================================================================================ plugin
TOOL_DEFS = {
    "spending_since_job_start": _p("«How has my spending changed since I started working / since my first job?» Finds the first job salary itself; monthly spending before vs. since, by category, chart.",
                                   {"since": {"type": "string", "description": "optional YYYY-MM-DD, leave empty"}}),
    "eating_out_per_month": _p("«What do I spend on eating out and going out per month?» Restaurants, bars, delivery, TWINT shares; average and bars per month.",
                               {"months": {"type": "integer"},
                                "compare_last_year": {"type": "boolean", "description": "true for «compared to last year»: same period this year vs. last year"},
                                "date_from": {"type": "string", "description": "YYYY-MM-DD, only if the customer named a period"},
                                "date_to": {"type": "string", "description": "YYYY-MM-DD"},
                                "compare_from": {"type": "string", "description": "YYYY-MM-DD, start of the reference period of a comparison"},
                                "compare_to": {"type": "string", "description": "YYYY-MM-DD"}}),
    "instalments_owed": _p("«How much do I still owe on instalments, when are they paid off?» Instalment plans (Rate x/y), leasing, repayment standing orders.", {}),
    "monthly_budget": _p("«Build me a simple monthly budget» from the last 3 months: income, fixed costs, taxes, variable, saving, left over.",
                         {"months": {"type": "integer"}}),
    "tax_set_aside": _p("«How much should I put aside for taxes every month?» From tax bills actually paid in the last 12 months ÷ 12. No tax calculation.", {}),
    "savings_runway": _p("«How long would my savings last if I lost my job?» Available money ÷ average monthly spending.", {}),
    "subscriptions_overview": _p("«Show me ALL subscriptions and recurring payments»: complete list incl. streaming, fitness, phone, rent, insurance AND quarterly/yearly bills (electricity, travel card, radio/TV fee), total per month. Prefer this over recurring_payments for a full list.", {}),
    "family_loan_payoff": _p("«When will I have paid back my parents?» Private family loan: received, repaid, open, final payment date.",
                             {"person": {"type": "string"}}),
    "left_until_next_salary": _p("«How much money do I have left until my next salary after fixed costs?» Balance minus fixed costs due before payday, per day, warning.", {}),
    "child_support_status": _p("«Has the child support (Unterhalt) arrived this month? When did it come in past months?»", {"payer": {"type": "string"}}),
    "bills_due_soon": _p("«Which bills are due in the next two weeks?» Table, total, balance check, reminders flagged. Widgets: use create_widget.",
                         {"days": {"type": "integer", "description": "default 14"},
                          "min_amount": {"type": "number", "description": "only bills of at least this CHF amount"}}),
    "saving_candidates": _p("«Where could I save CHF 100 per month?» Concrete candidates from the customer's own bookings.",
                            {"target_chf": {"type": "number"}}),
    "emergency_fund_usage": _p("«How often did I have to use my emergency fund this year?» Withdrawals from the emergency savings account.",
                               {"year": {"type": "integer"}}),
    "taxes_paid": _p("«How much tax have I paid this year / in 2025?» Tax bills actually paid (tax office payments in the bookings) in a period, and those still scheduled. No tax calculation.",
                     {"date_from": {"type": "string", "description": "YYYY-MM-DD"}, "date_to": {"type": "string", "description": "YYYY-MM-DD"}}),
    "left_before_salary": _p("«How much is usually left before my salary?» Balance of the everyday account the day before each salary (last 6 months) and the average. A fact from the past, not a forecast.", {}),
    "fixed_costs_vs_income": _p("«Show me my fixed costs compared to my income (as a chart)»: shows the bar chart itself (no widget needed), with the share of income.", {"months": {"type": "integer"}}),
}

_FUN = {"spending_since_job_start": spending_since_job_start, "eating_out_per_month": eating_out_per_month, "instalments_owed": instalments_owed,
        "monthly_budget": monthly_budget, "tax_set_aside": tax_set_aside, "savings_runway": savings_runway,
        "subscriptions_overview": subscriptions_overview, "family_loan_payoff": family_loan_payoff,
        "left_until_next_salary": left_until_next_salary, "child_support_status": child_support_status, "bills_due_soon": bills_due_soon,
        "saving_candidates": saving_candidates, "emergency_fund_usage": emergency_fund_usage, "fixed_costs_vs_income": fixed_costs_vs_income,
        "taxes_paid": taxes_paid, "left_before_salary": left_before_salary}


def run(led: Ledger, name: str, args: dict):
    res, blocks = _FUN[name](led, args or {})
    return res, blocks
