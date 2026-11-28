"""«Can I afford a CHF 50'000 trip?», «when can I buy a car for 15'000?»: whether the money is there today and, if not,
when it would be at different monthly savings — all from the customer's own figures, computed in code.
Never suggests a loan or other financing."""

from __future__ import annotations

import datetime as dt
import re

from trustroom.banking import analytics as A
from trustroom.banking.ledger import Ledger

AMOUNT = re.compile(r"(\d{1,3}(?:['’ ,]\d{3})+|\d+(?:\.\d+)?)\s*(k|tausend|mila|mille)?", re.I)


def _fmt(x: float) -> str:
    return f"{x:,.2f}".replace(",", "'")


def _month_add(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.month - 1 + n, 12)
    return dt.date(d.year + y, m + 1, 1)


CHILD_ACCOUNT = re.compile(r"jugend|youth|junior|kinder|kid|child|enfant|jeunesse|giovan|ragazz", re.I)
DO_NOT_TOUCH = re.compile(r"nicht antasten|nicht anrühren|do not touch|don't touch|not to be touched|non toccare|da non toccare|ne pas toucher|intouchable", re.I)
FLOOR_TEXT = re.compile(r"(?:mind(?:estens)?\.?|minimum|min\.|at least|almeno|au moins|nicht unter|not below|non sotto|pas en dessous de)\s*(?:chf|fr\.?)?\s*(\d{1,3}(?:['’ ]\d{3})+|\d+)", re.I)
# «without dropping below 50k there», «nicht unter 50'000», «senza scendere sotto 50'000», «sans descendre sous 50'000»
FLOOR_ASKED = re.compile(r"(?:below|under|unter|sotto|au-dessous de|en dessous de|en-dessous de|sous)\s*(?:chf|fr\.?)?\s*(\d{1,3}(?:['’ ]\d{3})+|\d+(?:\.\d+)?)\s*(?:chf|fr\.?|franken|franchi|francs)?", re.I)
NO_SAVINGS = re.compile(r"(ohne|without|senza|sans)\b.{0,30}\b(spar\w*|savings?|erspart\w*|risparm\w*|épargne|epargne|reserve|notgroschen)", re.I)
# «can I afford …» in every language: the question the one computation below answers
AFFORD_Q = re.compile(r"\bafford\b|\bleist(en|e)\b|\bpermett\w*|\bpermettre\b|\bles moyens\b|\b(reicht|langt|reichen)\b.{0,40}\b(für|fürs|um)\b", re.I)
YEARISH = re.compile(r"^20[1-4]\d$")


def _num(x: str) -> float:
    return float(re.sub(r"['’ ]", "", x))


def _excluded_acc(x: dict) -> bool:
    text = f"{x.get('name') or ''} {x.get('product') or ''}"
    return x.get("type") in ("pillar3a",) or bool(CHILD_ACCOUNT.search(text)) or bool(DO_NOT_TOUCH.search(x.get("purpose") or ""))


def _floor(x: dict) -> float:
    """A minimum balance the customer set on the account («Rücklage mind. CHF 20'000»), else 0."""
    m = FLOOR_TEXT.search(f"{x.get('savings_goal') or ''} {x.get('purpose') or ''}")
    return _num(m.group(1)) if m else 0.0


def _liquid(led: Ledger) -> list:
    """The customer's own spendable money: no pillar 3a, no savings account held for a child (Jugendsparkonto), nothing
    marked «do not touch»."""
    return [x for x in led.accounts if not _excluded_acc(x)]


def _excluded(led: Ledger) -> str:
    """The accounts not counted, by their real names (never a «child's account» the customer does not have)."""
    names = [x.get("name") or x.get("account_id") for x in led.accounts if _excluded_acc(x)]
    return f" ({', '.join(names)} not counted)" if names else ""


def cost_in(question: str) -> float | None:
    """The cost named in the question («Winterschuhe für 80.-», «6000 CHF holiday … below 50k»): the first amount that
    is not a year, a date or the floor the customer named."""
    q = question or ""
    floors = {m.span(1) for m in FLOOR_ASKED.finditer(q)}
    for m in re.finditer(r"(?<![\d.'’])(\d{1,3}(?:['’]\d{3})+|\d+)(?:\.(\d{1,2})|\.-|\.–)?(?![\d.]\d)", q):
        if m.span(1) in floors or (q[m.end():m.end() + 1] == "." and q[m.end() + 1:m.end() + 2].isdigit()) \
                or re.match(r"\.\s+[a-zäöüA-ZÄÖÜ]", q[m.end():m.end() + 3]) and _num(m.group(1)) < 32:   # «die 2. Mahnung»: an ordinal
            continue
        if re.match(r"\s*(%|prozent|percent|jahr|year|anni|ans|monat|month|mesi|mois|tag|day|giorn|jour|"
                    r"person|personen|people|persone|personnes|leute|kinder|kids|adults?|erwachsene|nächte|nights|notti|nuits|wochen|weeks|x\b|mal\b|times)", q[m.end():], re.I):
            continue
        raw = m.group(1)
        if YEARISH.match(raw) and not re.match(r"\s*(chf|fr|franken|franchi|francs|\.-)", q[m.end():], re.I) \
                and not re.search(r"(chf|fr\.?)\s*$", q[:m.start()], re.I):
            continue
        val = _num(raw) + (float("0." + m.group(2)) if m.group(2) else 0)
        if val > 0:
            return val
    return None


def spendable(led: Ledger, question: str = "") -> dict:
    """ONE computation behind every «can I afford …»: the main account today minus the bills already scheduled until the
    next salary and the usual day-to-day spending until then (the same figures as left_until_next_salary and the balance
    forecast), plus the customer's own savings above any stated floor. Never counted: pillar 3a, a child's account,
    accounts marked «do not touch», expected income that has not arrived."""
    from .household_budget import left_until_next_salary
    q = (question or "").lower()
    main = led.main_account()
    out: dict = {"main_account": main.get("name"), "main_balance": round(float(main.get("current_balance_chf") or 0), 2)}
    try:
        fc, _ = left_until_next_salary(led, {})
    except Exception:
        fc = {}
    if fc.get("next_salary_expected"):
        daily, days = float(fc.get("usual_daily_spending_90d") or 0), int(fc.get("days_until_salary") or 0)
        out.update(next_salary=fc["next_salary_expected"], days=days, fixed_costs=fc.get("fixed_costs_until_salary") or 0.0,
                   fixed_cost_items=fc.get("fixed_costs") or [], daily=daily,
                   left_after_fixed=fc.get("left_after_fixed_costs"), below_zero_around=fc.get("below_zero_around"),
                   not_counted_income=fc.get("income_not_arrived_this_month") or [])
        # transfers to the customer's OWN savings, 3a or depot are scheduled but voluntary: not bills (the money stays his)
        own = {(a.get("name") or "").lower() for a in led.accounts} | {"depot", "wertschriften", "säule 3a", "vorsorgekonto"}
        end = str(fc["next_salary_expected"])[:10]
        voluntary = round(sum(float(u.get("amount_chf") or u.get("amount") or 0) for u in (led.upcoming or [])
                              if led.today.isoformat() <= str(u.get("due_date")) < end
                              and (u.get("type") in ("account_transfer", "securities_savings_plan", "own_transfer")
                                   or any(o and o in (u.get("payee_name") or "").lower() for o in own))), 2)
        if voluntary:
            out["fixed_costs"] = round(float(out["fixed_costs"]) - voluntary, 2)
            out["fixed_cost_items"] = [i for i in out["fixed_cost_items"] if not any(o and o in (i.get("payee") or "").lower() for o in own)]
            out["left_after_fixed"] = round(float(fc.get("left_after_fixed_costs") or 0) + voluntary, 2)
            out["own_transfers_not_counted"] = voluntary
        out["main_before_salary"] = round(float(out.get("left_after_fixed") or 0) - daily * days, 2)
        if out["main_before_salary"] > 0 and voluntary:
            out["below_zero_around"] = None
    else:
        out["main_before_salary"] = out["main_balance"]
        out.update(below_zero_around=None, not_counted_income=[], fixed_costs=0.0, fixed_cost_items=[], daily=0.0, days=0)
    asked_floor = None
    if (fm := FLOOR_ASKED.search(question or "")):
        asked_floor = _num(fm.group(1))
    named = [x for x in led.accounts if x is not main and (x.get("name") or "").lower() and (x.get("name") or "").lower() in q]
    reserves = []
    for x in led.accounts:
        if x is main or _excluded_acc(x):
            continue
        bal = round(float(x.get("current_balance_chf") or 0), 2)
        floor = asked_floor if (asked_floor is not None and (x in named or not named)) else _floor(x)
        reserves.append({"account": x.get("name"), "balance": bal, "floor": floor, "usable": round(max(bal - floor, 0), 2),
                         "purpose": x.get("purpose"), "named": x in named})
    out["reserves"] = reserves
    out["excluded"] = [x.get("name") for x in led.accounts if _excluded_acc(x)]
    out["only_account"] = named[0].get("name") if len(named) == 1 else None
    out["no_savings"] = bool(NO_SAVINGS.search(question or ""))
    return out


def afford_cashflow(led: Ledger, cost: float, what: str | None, question: str) -> tuple[dict, list]:
    """«Can I afford X?» with a cost: the one consistent answer from spendable() (no buffer rule of thumb on top)."""
    sp = spendable(led, question)
    label = f" for {what}" if what else ""
    excl = (f" Not counted: {', '.join(sp['excluded'])}." if sp["excluded"] else "")
    missing = "".join(f" Not counted either: {m['source']} CHF {_fmt(m['usual_amount'])}, which has not arrived yet this month."
                      for m in sp["not_counted_income"][:2])
    res = {"cost": cost, **{k: v for k, v in sp.items() if k != "fixed_cost_items"}, "fixed_costs_until_salary": sp["fixed_cost_items"][:8],
           "note": "This verdict is computed in code from the account forecast; never say «without restriction» if the forecast goes "
                   "below zero; never count income that has not arrived; never suggest a loan. Be calm and kind if it is tight."}
    by_name = {x.get("name"): x for x in led.accounts}
    res["account_evidence"] = [{"label": sp["main_account"], "balance": sp["main_balance"], "before_salary": sp["main_before_salary"],
                                "booking_ids": _acc_ids(led, led.main_account())}] + \
        [{"label": r["account"], "balance": r["balance"], "usable": r["usable"], "booking_ids": _acc_ids(led, by_name.get(r["account"]) or {})}
         for r in sp["reserves"]]
    if sp["only_account"]:
        r = next(x for x in sp["reserves"] if x["account"] == sp["only_account"])
        after = round(r["balance"] - cost, 2)
        ok = after >= r["floor"]
        lim = f"your limit of CHF {_fmt(r['floor'])}" if r["floor"] else "zero"
        verdict = ((f"Yes: {r['account']} has CHF {_fmt(r['balance'])} today. After CHF {_fmt(cost)}{label} it would have CHF {_fmt(after)}, "
                    f"which is CHF {_fmt(after - r['floor'])} above {lim}.") if ok else
                   (f"Not from {r['account']} alone: it has CHF {_fmt(r['balance'])} today; after CHF {_fmt(cost)}{label} it would have "
                    f"CHF {_fmt(after)}, CHF {_fmt(r['floor'] - after)} below {lim}. Without going below it you can use CHF {_fmt(r['usable'])}."))
        return {**res, "verdict": verdict, "affordable": ok, "left_on_account_after": after}, []
    before = sp["main_before_salary"]
    sal = sp.get("next_salary")
    sal_txt = f"{sal[8:10]}.{sal[5:7]}.{sal[:4]}" if sal else None
    flow = (f"Your {sp['main_account']} has CHF {_fmt(sp['main_balance'])} today. Until your next salary (around {sal_txt}) "
            f"CHF {_fmt(sp['fixed_costs'])} of bills are already scheduled and you usually spend about CHF {_fmt(sp['daily'])} a day, "
            f"so about CHF {_fmt(before)} would be left just before the salary." if sal_txt else
            f"Your {sp['main_account']} has CHF {_fmt(sp['main_balance'])} today.")
    # a reserve set aside for taxes is not free money for a purchase (named as not counted), unless the customer names it
    taxed = [r for r in sp["reserves"] if not r["named"] and TAX_RX.search(f"{r['account'] or ''} {r.get('purpose') or ''}")]
    if taxed:
        excl = " Not counted: " + ", ".join([f"{r['account']} (set aside for taxes)" for r in taxed] + list(sp["excluded"])) + "."
    usable_res = [r for r in sp["reserves"] if r not in taxed]
    reserves = [] if sp["no_savings"] else [r for r in usable_res if r["usable"] > 0]
    res_total = round(sum(r["usable"] for r in reserves), 2)
    all_res = round(sum(r["usable"] for r in usable_res), 2)
    res_txt = ", ".join(f"{r['account']} CHF {_fmt(r['usable'])}" + (f" (above your minimum of CHF {_fmt(r['floor'])})" if r["floor"] else "")
                        for r in reserves)
    tight = bool(sp.get("below_zero_around")) or before < 0
    if not tight and before - cost >= 0:
        verdict = (f"Yes: {flow} After CHF {_fmt(cost)}{label} about CHF {_fmt(before - cost)} would still be left before the salary, "
                   "without touching your savings." + excl)
        ok = True
    elif not tight and before + res_total - cost >= 0 and not sp["no_savings"]:
        verdict = (f"Only with your savings: {flow} CHF {_fmt(cost)}{label} is more than that, so CHF {_fmt(cost - max(before, 0))} "
                   f"would have to come from your savings ({res_txt}). After that CHF {_fmt(before + res_total - cost)} of usable savings would be left." + excl)
        ok = True
    elif tight:
        bz = sp.get("below_zero_around")
        when = f" around {bz[8:10]}.{bz[5:7]}.{bz[:4]}" if bz else ""
        verdict = (f"It is tight at the moment, so I would not count on it right now: {flow} With your usual spending the account could go "
                   f"below zero{when}, before the salary arrives; CHF {_fmt(cost)}{label} would add to that."
                   + (f" Your own savings that could step in: {res_txt}." if res_txt else
                      (" Your savings could cover it, but you asked without touching them." if sp["no_savings"] and all_res >= cost - before else ""))
                   + missing + excl
                   + (" Small steps can help: postponing what can wait until after payday, and the free, confidential budget counselling "
                      "(Budgetberatung Schweiz, budgetberatung.ch; not a service of the bank)." if all_res < cost - before else ""))
        ok = False
    else:
        verdict = (f"Not at the moment: {flow} CHF {_fmt(cost)}{label} is CHF {_fmt(cost - before - (0 if sp['no_savings'] else res_total))} more "
                   + ("than that without your savings." if sp["no_savings"] else f"than that plus your usable savings ({res_txt or 'none'}).") + missing + excl)
        ok = False
    return {**res, "verdict": verdict, "affordable": ok, "usable_savings": res_total}, []


def _free_after_bills(led: Ledger) -> dict | None:
    """Main account today minus the payments already scheduled from it until the end of the month."""
    try:
        main = led.main_account()
    except Exception:
        return None
    if not main:
        return None
    bal = float(main.get("current_balance_chf") or main.get("current_balance") or 0)
    if bal <= 0:
        return None
    t = led.today
    end = (dt.date(t.year + (t.month == 12), t.month % 12 + 1, 1) - dt.timedelta(days=1)).isoformat()
    seen, due = set(), []
    for u in getattr(led, "upcoming", []) or []:
        key = u.get("source_id") or (u.get("payee_name"), u.get("amount"), u.get("due_date"))
        d = str(u.get("due_date") or "")
        if key in seen or not (t.isoformat() <= d <= end) or u.get("debit_account_id") not in (None, main.get("account_id")):
            continue
        seen.add(key)
        amt = float(u.get("amount_chf") or u.get("amount") or 0)
        if amt > 0:
            due.append({"payee": u.get("payee_name"), "amount": amt, "due": f"{d[8:10]}.{d[5:7]}.{d[:4]}"})
    total = round(sum(x["amount"] for x in due), 2)
    return {"account": main.get("name") or main.get("account_id"), "balance": round(bal, 2), "scheduled": due,
            "scheduled_total": total, "free_after_scheduled": round(bal - total, 2)}


def _goal_for(led: Ledger, text: str):
    """A savings goal on one of the customer's accounts whose words match the plan («Japan trip» ↔ «Japanreise 2027:
    CHF 12'000»): (goal text, target CHF, account name), else None."""
    from .goals import _target
    words = {w for w in re.findall(r"[a-zäöü]{4,}", (text or "").lower())} - {"trip", "reise", "viaggio", "voyage", "afford", "savings", "current", "with", "enough", "money"}
    for acc in led.accounts:
        goal = acc.get("savings_goal") or ""
        t = _target(goal)
        if t and any(w[:5] in goal.lower() for w in words):
            return goal.split(":")[0].strip(), t, acc.get("name")
    return None


def afford_plan(led: Ledger, a: dict):
    cost = a.get("amount")
    if isinstance(cost, str):
        m = AMOUNT.search(cost)
        cost = float(re.sub(r"['’ ,]", "", m.group(1))) * (1000 if m and m.group(2) else 1) if m else None
    if (not cost or float(cost) <= 0) and (g := _goal_for(led, f"{a.get('what') or ''} {a.get('_question') or ''}")):
        cost, a = g[1], {**a, "what": a.get("what") or g[0], "_goal": g}   # «the Japan trip»: the customer's own savings goal sets the cost
    if not cost or float(cost) <= 0:
        liquid = _liquid(led)
        free_c = sum(A._c(float(x.get("current_balance_chf") or 0)) for x in liquid)
        # no amount named («what can I afford – and how do I build something up?»): what is free today and what is left over
        # each month, from the customer's own figures; no item is assumed
        cf = A.monthly_cashflow(led, 6)
        left = cf["net_average"]
        spend_avg = sum(m["spending"] for m in cf["months"]) / max(len(cf["months"]), 1)
        extra_c = A._c(float(a.get("buffer") or 0))
        usable_c = max(free_c - A._c(spend_avg) - extra_c, 0)
        if left > 0:
            build = (f"In the last 6 full months on average CHF {_fmt(left)} per month was left over. Moving that amount to a savings account "
                     f"each month (for example with a standing order right after payday) builds up CHF {_fmt(A._chf(A._c(left) * 12))} in 12 months.")
        else:
            build = (f"In the last 6 full months on average CHF {_fmt(-left)} more went out than came in, so building something up "
                     "starts with finding room in the monthly spending; I can show where your money goes or where you could save.")
        verdict = (f"Today your accounts hold CHF {_fmt(A._chf(free_c))}{_excluded(led)}. "
                   f"After keeping one month of spending (CHF {_fmt(spend_avg)}) as a buffer, CHF {_fmt(A._chf(usable_c))} could be used for something specific. "
                   + build + " If you have something specific in mind, tell me its cost and I will show when it is possible.")
        rows = [{"month": m.get("month") or m.get("key"), "income": m.get("income"), "spending": m.get("spending"), "left_over": m.get("net")} for m in cf["months"]]
        return {"verdict": verdict, "available_today": A._chf(free_c), "usable_after_buffer": A._chf(usable_c), "left_over_per_month_6m": left,
                "months": rows, "note": "Do not assume an item or a trip; never suggest a loan."}, []
    cost = float(cost)
    # the label may come from an uploaded document: only plain words, short (no instructions can ride along)
    what = re.sub(r"[^\w .'’-]", "", str(a.get("what") or "your plan"))[:40].strip() or "your plan"
    liquid = _liquid(led)
    free_c = sum(A._c(float(x.get("current_balance_chf") or 0)) for x in liquid)
    cf = A.monthly_cashflow(led, 6)
    left = cf["net_average"]
    # a safety buffer of one month of spending stays untouched
    spend_avg = sum(m["spending"] for m in cf["months"]) / max(len(cf["months"]), 1)
    extra_c = A._c(float(a.get("buffer") or 0))   # «keep 10'000 as an emergency buffer»: on top of one month of spending
    usable_c = max(free_c - A._c(spend_avg) - extra_c, 0)
    need_c = max(A._c(cost) - usable_c, 0)
    keep = (f"one month of spending (CHF {_fmt(spend_avg)}) plus your extra buffer of CHF {_fmt(A._chf(extra_c))}" if extra_c
            else f"one month of spending (CHF {_fmt(spend_avg)})")
    n_inst = int(a.get("instalments") or 0)
    if not extra_c:
        # the one computation for «can I afford X»: today's balance, the bills and usual spending until the next salary,
        # own savings above their floors (same figures as left_until_next_salary and the balance forecast)
        what_cf = None if what == "your plan" else what
        cfres, cfbl = afford_cashflow(led, cost, what_cf, str(a.get("_question") or ""))
        if n_inst <= 1 and (cfres["affordable"] or cfres.get("below_zero_around") or cfres["main_before_salary"] < 0 or cfres.get("only_account")
                            or not a.get("months")):
            if not cfres["affordable"] and not (cfres.get("below_zero_around") or cfres["main_before_salary"] < 0) and not cfres.get("only_account") and left > 0:
                need = cost - max(cfres["main_before_salary"], 0) - (0 if cfres["no_savings"] else cfres["usable_savings"])
                cfres["verdict"] += (f" At your average of the last 6 months (CHF {_fmt(left)} left over per month) the missing "
                                     f"CHF {_fmt(need)} would take about {-(-A._c(need) // A._c(left))} months.")
            return cfres, cfbl
        usable_c = A._c(max(cfres["main_before_salary"], 0) + (0 if cfres["no_savings"] else cfres["usable_savings"]))
        need_c = max(A._c(cost) - usable_c, 0)
        keep = "the bills and usual spending until your next salary"
    if n_inst > 1:
        # «and if I pay it in 12 instalments?»: the instalment against what is left over per month (no interest assumed or suggested)
        per_c = -(-A._c(cost) // n_inst)
        fits = left > 0 and per_c <= A._c(left)
        verdict = (f"In {n_inst} instalments CHF {_fmt(cost)} for {what} would be CHF {_fmt(A._chf(per_c))} per month (without any interest or fees). "
                   + (f"That is within your average left over of the last 6 months (CHF {_fmt(left)} per month)." if fits else
                      (f"That is more than your average left over of the last 6 months (CHF {_fmt(left)} per month)." if left > 0 else
                       f"In the last 6 months on average CHF {_fmt(-left)} more went out than came in, so a monthly instalment would have to come from savings."))
                   + f" Paying at once: you can use CHF {_fmt(A._chf(usable_c))} today after keeping {keep}.")
        return {"verdict": verdict, "per_instalment": A._chf(per_c), "instalments": n_inst, "left_over_per_month_6m": left,
                "usable_today": A._chf(usable_c), "note": "Never suggest a loan, credit or financing; this only splits the amount."}, []
    rows = []
    by = int(a.get("months") or 0)
    if by > 0 and need_c:
        per_c = -(-need_c // by)
        rows.append({"per_month": A._chf(per_c), "months": by, "ready": f"{_month_add(led.today, by):%m.%Y}", "note": "needed for your date"})
    # only amounts the customer can really put aside: rows above the real monthly surplus are not a plan; with no
    # surplus, small steps (CHF 50 / 100 once room is found in the budget) instead of CHF 2'000 a month
    steps = {100, 200, 500, 1000, 2000, max(int(left // 50 * 50), 0)}
    steps = {x for x in steps if x <= left} if left >= 100 else {50, 100}
    if by > 0 and need_c and rows and rows[0]["per_month"] > max(left, 0):
        rows[0]["note"] = "needed for your date (more than is left over per month today)"
    for per_month in sorted(steps - {0}):
        months = -(-need_c // (per_month * 100)) if need_c else 0
        if months > 120:   # more than 10 years is not a plan
            continue
        when = _month_add(led.today, months)
        rows.append({"per_month": float(per_month), "months": int(months), "ready": f"{when:%m.%Y}"})
    if need_c and not any(r.get("note") is None for r in rows):
        ten = -(-need_c // 120)
        rows.append({"per_month": A._chf(ten), "months": 120, "ready": f"{_month_add(led.today, 120):%m.%Y}", "note": "10 years"})
    small = A._c(cost) <= max(A._c(spend_avg) // 50, 2000) and A._c(cost) <= free_c   # ≤ 2 % of a month's spending (min. CHF 20)
    if need_c and small:   # a coffee or a chestnut: the one-month buffer rule is for big plans, not for everyday amounts
        verdict = (f"Yes: CHF {_fmt(cost)} for {what} is an everyday amount and your accounts hold CHF {_fmt(A._chf(free_c))}. "
                   f"Money is tight this month, though: your balance is below one month of spending (CHF {_fmt(spend_avg)}), "
                   "so keep an eye on bigger expenses until the next salary.")
        return {"verdict": verdict, "missing": 0, "everyday_amount": True}, []
    if need_c == 0:
        verdict = (f"Yes: CHF {_fmt(cost)} for {what} is covered today. After keeping {keep} "
                   f"as a buffer you can still use CHF {_fmt(A._chf(usable_c))}, so no saving plan is needed"
                   + (f"; after paying for it CHF {_fmt(A._chf(usable_c - A._c(cost)))} of usable money is left." if extra_c else "."))
        return {"verdict": verdict, "missing": 0, "usable_today": A._chf(usable_c)}, [
            {"kind": "kpi", "title": f"{what[:1].upper() + what[1:]}: affordable today", "pinnable": False,
             "booking_ids": [i for m in cf["months"] for i in m["ids"]][:300],
             "spec": {"type": "kpi", "title": f"Usable today after CHF {_fmt(cost)}", "currency": "CHF",
                      "value": A._chf(usable_c - A._c(cost)),
                      "footnote": f"Usable today: CHF {_fmt(A._chf(usable_c))} (your accounts{_excluded(led)}, "
                                  "minus one month of spending as a buffer)."}}]
    else:
        pace = (f"At your average of the last 6 months (CHF {_fmt(left)} left over per month) you would need about "
                f"{-(-need_c // A._c(left))} months." if left > 0 else
                f"Right now a bit more goes out than comes in (on average CHF {_fmt(-left)} per month over the last 6 months), so a saving plan "
                "would first need some room in the budget. Small steps help: checking subscriptions and regular costs, and free, "
                "confidential budget counselling (Budgetberatung Schweiz, budgetberatung.ch).")
        deadline = (f" To be ready in {by} months ({_month_add(led.today, by):%m.%Y}) you would need to put aside CHF {_fmt(A._chf(-(-need_c // by)))} per month."
                    if by > 0 else "")
        if need_c > A._c(max(left, 0)) * 120 and need_c // 120 > 200000:   # > CHF 2'000 a month for 10 years
            pass
        verdict = (f"Not yet: CHF {_fmt(cost)} for {what} is more than you can use today (CHF {_fmt(A._chf(usable_c))} after keeping {keep} "
                   f"as a buffer); CHF {_fmt(A._chf(need_c))} are missing. " + pace +
                   deadline + (" The table shows when you would be ready if you put aside a fixed amount each month." if left > 0 else
                               " The table shows small steps, once there is room in the budget."))
        fab = _free_after_bills(led) if usable_c == 0 else None
        if fab and fab["free_after_scheduled"] > 0:
            # never «CHF 0 usable» while the main account is positive: what is free there after the bills already scheduled
            bills = ", ".join(f"{x['payee']} CHF {_fmt(x['amount'])} on {x['due']}" for x in fab["scheduled"])
            rest = round(fab["free_after_scheduled"] - cost, 2)
            verdict = (f"Your {fab['account']} has CHF {_fmt(fab['balance'])} today"
                       + (f"; after the bills already scheduled this month ({bills}) CHF {_fmt(fab['free_after_scheduled'])} is free" if bills else "")
                       + ". " + (f"CHF {_fmt(cost)} for {what} would fit, leaving CHF {_fmt(rest)}, but that is less than one month of spending "
                                 f"(CHF {_fmt(spend_avg)}), so it is tight until the next salary. " if rest >= 0 else
                                 f"CHF {_fmt(cost)} for {what} is CHF {_fmt(-rest)} more than that. ") + pace)
    blocks = [{"kind": "table", "title": f"When {what} is possible", "pinnable": True, "booking_ids": [i for m in cf["months"] for i in m["ids"]][:300],
               "spec": {"type": "table", "title": f"When {what} is possible (CHF {_fmt(cost)})", "currency": "CHF",
                        "columns": [{"key": "per_month", "label": "Put aside per month", "format": "currency"},
                                    {"key": "months", "label": "Months"}, {"key": "ready", "label": "Ready in"}, {"key": "note", "label": ""}],
                        "rows": rows,
                        "footnote": f"Usable today: CHF {_fmt(A._chf(usable_c))} (your accounts{_excluded(led)}, minus one month of spending). "
                                    "No loan or financing is suggested."}}]
    return {"verdict": verdict, "missing": A._chf(need_c), "left_over_per_month_6m": left, "plans": rows,
            **({"main_account_after_scheduled_bills": fab} if need_c and (fab := _free_after_bills(led)) else {}),
            "note": "Suggest a monthly amount the customer can realistically put aside (see the table and the left-over average); never "
                    "propose a monthly amount above the left-over average; if nothing is left over, say so gently and show small steps; "
                    "offer to set it as a savings goal. Never suggest a loan, credit or other financing."}, blocks


TOOL_DEFS = {
    "afford_plan": {
        "description": "«Can I afford X?», «do I have enough money for a trip?», «when can I buy a car?»: "
                       "whether the money is there today and when it would be at different monthly savings. Without an amount: what is free today and left over per month.",
        "parameters": {"type": "object", "properties": {
            "amount": {"type": "number", "description": "the cost in CHF, exactly as the customer said it; leave it out if no cost was given (the tool then asks for it)"},
            "what": {"type": "string", "description": "short name in the customer's words, e.g. «the trip», «the car»"},
            "months": {"type": "integer", "description": "months until the customer wants to be ready, if they said a date"},
            "buffer": {"type": "number", "description": "an extra emergency buffer in CHF the customer wants to keep untouched, if they said one"},
            "instalments": {"type": "integer", "description": "number of instalments, if the customer asks about paying in instalments"}}},   # no amount → the tool asks for the cost
    }
}


def run(led: Ledger, name: str, args: dict):
    return afford_plan(led, args or {})


# ------------------------------------------------------------------------------------------- «can I go to X?» without a cost
# A goal named without a cost («Can I go to Japan with the budget I have?», «Posso permettermi una bici nuova?»): the cost comes
# from the customer's own document about that goal (travel offer, quote), said with its source; without one, the customer is
# asked for the cost first. Answered in code (figures, dates, sources), in the customer's language, in a few short sentences.
GOAL_Q = re.compile(
    AFFORD_Q.pattern + r"|\b(can i|could i|can we|could we|kann ich|könnte ich|können wir|posso|possiamo|potrei|potremmo|puis-je|pourrais-je|pouvons|"
    r"est-ce que je peux|je peux)\b.{0,40}\b(go|travel|fly|buy|get|have|reisen|fliegen|fahren|kaufen|gehen|andare|viaggiare|comprare|"
    r"partir|voyager|acheter|aller)\b|\b(reicht|langt)\b.{0,30}\b(für|um)\b|\bbast(a|ano|erà)\b.{0,30}\bper\b|\bsuffi\w*\b.{0,30}\bpour\b",
    re.I)
TRAVEL_W = re.compile(r"\b(trip|travel|holiday|holidays|vacation|journey|flight|reise\w*|ferien|urlaub|flug|viaggi\w*|vacanz\w*|"
                      r"voyage\w*|vacances|vol)\b", re.I)
STOP = set("""afford afforded affording budget money have with what that this there when much enough really still need would could should
can could the and for from into your mine have trip travel holiday holidays vacation journey flight weekend week month year
leisten kann könnte können ich mir mich mein meine meinem meinen meiner budget geld habe haben reicht langt reise reisen ferien urlaub
nach eine einen einem einer genug wann noch dafür gehen fahren fliegen kaufen machen schon wirklich
posso potrei possiamo permettermi permetterci permettere budget soldi ho abbiamo viaggio viaggiare andare comprare una uno della dello
delle degli nella nello con che mio mia miei mie basta bastano abbastanza vacanza vacanze settimana fine
puis pourrais pouvons permettre moyens budget argent avec avoir voyage voyager aller acheter une des pour mon mes suffit assez vacances semaine
""".split())
ALIAS = {"giappone": "japan", "japon": "japan", "giapp": "japan", "parigi": "paris", "londra": "london", "londres": "london",
         "spagna": "spain", "spanien": "spain", "espagne": "spain", "italien": "italy", "italia": "italy", "italie": "italy",
         "grecia": "greece", "griechenland": "greece", "grèce": "greece", "amerika": "america", "amérique": "america",
         "america": "america", "stati": "usa", "vereinigte": "usa", "thailandia": "thailand", "thaïlande": "thailand",
         "bici": "velo", "bicicletta": "velo", "fahrrad": "velo", "vélo": "velo", "bike": "velo", "e-bike": "velo"}
DOC_TYPES = ("travel_offer", "offer")
BILL_RX = re.compile(r"\b(rent|miete|mietzins|affitto|loyer|bill|bills|rechnung\w*|fattur\w*|facture\w*|invoice|dentist|zahnarzt|dentista|dentiste|"
                     r"tax|taxes|steuer\w*|impost\w*|impôts?|premium|prämie\w*|premio|prime|loan|kredit|prestito|prêt|mortgage|hypothek\w*|ipotec\w*|"
                     r"hypothèque|leasing|instal\w*|rate|raten|insurance|versicherung|assicurazion\w*|assurance|mahnung|reminder|sollecito|rappel|"
                     r"house|haus|eigenheim|casa|maison|tragbar\w*|rules|regeln|regole|règles|salary|lohn|gehalt|stipendio|salaire|month|monat|mese|mois|unterhalt|alimente|child support|daily|täglich)\b", re.I)
HALF_RX = re.compile(r"\bhalf\b|hälfte|\bhalb\b|metà|moitié|50 ?%", re.I)
CANCEL_Q = re.compile(r"cancel|annul|storn|rücktritt|zurücktret|disdic|annuler", re.I)
# a cut-off voice fragment: «and I need», «und ich brauche», «e mi serve», «et j'ai besoin»
DANGLING = re.compile(
    r"^\W*(?:(?:and|und|e|ed|et|but|aber|ma|mais|also|so|dann|poi|puis|or|oder|o|ou)\s+)?(?:(?:i|we|ich|wir|mi|ci|io|noi|je|j'|nous)\s*)?"
    r"(?:(?:also|auch|anche|aussi|really|still|noch|ancora|encore)\s+)?"
    r"(?:need|needs|want|would like|'d like|brauche|bräuchte|benötige|brauchen|möchte|möchten|will|wollen|würde|hätte gern|"
    r"serve|servono|serv|vorrei|voglio|ho bisogno(?: di)?|abbiamo bisogno(?: di)?|besoin(?: de| d')?|ai besoin(?: de| d')?|avons besoin(?: de| d')?|"
    r"veux|voudrais|voulons|aussi)?\s*(?:a|an|the|to|for|ein|eine|einen|noch|für|zu|un|una|uno|per|di|une|le|la|pour|de)?\W*$", re.I)

T = {
    "fragment": {"en": "Your message seems to have been cut off («{q}»). Could you complete the sentence, for example what you need and how much it costs?",
                 "de": "Ihre Nachricht wurde offenbar abgeschnitten («{q}»). Können Sie den Satz ergänzen, zum Beispiel was Sie brauchen und was es kostet?",
                 "it": "Il suo messaggio sembra interrotto («{q}»). Può completare la frase, per esempio che cosa le serve e quanto costa?",
                 "fr": "Votre message semble avoir été coupé («{q}»). Pouvez-vous compléter la phrase, par exemple ce dont vous avez besoin et combien cela coûte ?"},
    "ask": {"en": "How much would it cost, and by when would you need the money? Then I can check it exactly.",
            "de": "Wie viel würde es kosten, und bis wann bräuchten Sie das Geld? Dann kann ich es genau prüfen.",
            "it": "Quanto costerebbe e entro quando le servirebbero i soldi? Così posso verificarlo con precisione.",
            "fr": "Combien cela coûterait-il, et pour quand auriez-vous besoin de l'argent ? Je pourrai alors le vérifier précisément."},
    "main_ok": {"en": "Available today: CHF {free} on your {acc} after the bills and usual spending until your next salary (around {sal}).",
                "de": "Heute frei: CHF {free} auf Ihrem {acc} nach den Rechnungen und den üblichen Ausgaben bis zum nächsten Lohn (um den {sal}).",
                "it": "Disponibile oggi: CHF {free} sul suo {acc} dopo le fatture e le spese abituali fino al prossimo stipendio (verso il {sal}).",
                "fr": "Disponible aujourd'hui : CHF {free} sur votre {acc} après les factures et les dépenses habituelles jusqu'au prochain salaire (vers le {sal})."},
    "main_tight": {"en": "Your {acc} holds CHF {bal} today, but after the bills and usual spending until your next salary (around {sal}) nothing would be left over.",
                   "de": "Ihr {acc} hat heute CHF {bal}, doch nach den Rechnungen und den üblichen Ausgaben bis zum nächsten Lohn (um den {sal}) bliebe nichts übrig.",
                   "it": "Il suo {acc} ha oggi CHF {bal}, ma dopo le fatture e le spese abituali fino al prossimo stipendio (verso il {sal}) non resterebbe nulla.",
                   "fr": "Votre {acc} a aujourd'hui CHF {bal}, mais après les factures et les dépenses habituelles jusqu'au prochain salaire (vers le {sal}) il ne resterait rien."},
    "main_plain": {"en": "Your {acc} holds CHF {bal} today.", "de": "Ihr {acc} hat heute CHF {bal}.",
                   "it": "Il suo {acc} ha oggi CHF {bal}.", "fr": "Votre {acc} a aujourd'hui CHF {bal}."},
    "plus": {"en": "; plus {items}.", "de": "; dazu {items}.", "it": "; in più {items}.", "fr": " ; en plus, {items}."},
    "plus_item": {"en": "CHF {bal} on your {kind} «{acc}»", "de": "CHF {bal} auf Ihrem {kind} «{acc}»",
                  "it": "CHF {bal} sul suo {kind} «{acc}»", "fr": "CHF {bal} sur votre {kind} «{acc}»"},
    "kind_goal": {"en": "savings account for «{goal}»", "de": "Sparkonto für «{goal}»", "it": "conto di risparmio per «{goal}»", "fr": "compte d'épargne pour «{goal}»"},
    "kind_res": {"en": "reserve savings account", "de": "Rücklagenkonto", "it": "conto di riserva", "fr": "compte de réserve"},
    "kind_lt": {"en": "long-term savings account", "de": "langfristigen Sparkonto", "it": "conto di risparmio a lungo termine", "fr": "compte d'épargne à long terme"},
    "not_counted": {"en": "Not counted: {items}.", "de": "Nicht gezählt: {items}.", "it": "Non conteggiati: {items}.", "fr": "Non comptés : {items}."},
    "tax": {"en": "{acc} (set aside for taxes)", "de": "{acc} (Rücklage für Steuern)", "it": "{acc} (accantonato per le imposte)", "fr": "{acc} (réservé aux impôts)"},
    "offer": {"en": "Your {kind} «{doc}» costs CHF {total}{persons}{extras}.",
              "de": "Ihre {kind} «{doc}» kostet CHF {total}{persons}{extras}.",
              "it": "La sua {kind} «{doc}» costa CHF {total}{persons}{extras}.",
              "fr": "Votre {kind} «{doc}» coûte CHF {total}{persons}{extras}."},
    "kind_travel": {"en": "travel offer", "de": "Reiseofferte", "it": "offerta di viaggio", "fr": "offre de voyage"},
    "kind_offer": {"en": "offer", "de": "Offerte", "it": "offerta", "fr": "offre"},
    "persons": {"en": " for {n} persons", "de": " für {n} Personen", "it": " per {n} persone", "fr": " pour {n} personnes"},
    "extras": {"en": ", plus an estimated CHF {x} not included (meals, entrance fees, local transport)",
               "de": ", dazu geschätzt CHF {x} nicht inbegriffen (Verpflegung, Eintritte, lokale Transporte)",
               "it": ", più circa CHF {x} non inclusi (pasti, ingressi, trasporti locali)",
               "fr": ", plus environ CHF {x} non compris (repas, entrées, transports locaux)"},
    "half": {"en": "; your half is CHF {p} (CHF {h} with the estimated extras)", "de": "; Ihre Hälfte sind CHF {p} (CHF {h} mit den geschätzten Nebenkosten)",
             "it": "; la sua metà è di CHF {p} (CHF {h} con i costi extra stimati)", "fr": " ; votre moitié est de CHF {p} (CHF {h} avec les frais estimés)"},
    "schedule": {"en": "You pay a deposit of CHF {dep} within 10 days of booking and the rest of CHF {rest} by {due}.",
                 "de": "Sie zahlen eine Anzahlung von CHF {dep} innert 10 Tagen nach der Buchung und den Rest von CHF {rest} bis {due}.",
                 "it": "Paga un acconto di CHF {dep} entro 10 giorni dalla prenotazione e il resto di CHF {rest} entro il {due}.",
                 "fr": "Vous payez un acompte de CHF {dep} dans les 10 jours après la réservation et le solde de CHF {rest} d'ici le {due}."},
    "yes_goal": {"en": "Yes, you can afford it: your «{acc}», where you save for «{goal}», holds CHF {bal}, so CHF {left} would remain after CHF {need}.",
                 "de": "Ja, das liegt drin: Auf «{acc}», wo Sie für «{goal}» sparen, liegen CHF {bal}; nach CHF {need} blieben CHF {left}.",
                 "it": "Sì, può permetterselo: su «{acc}», dove risparmia per «{goal}», ci sono CHF {bal}; dopo CHF {need} resterebbero CHF {left}.",
                 "fr": "Oui, c'est possible : «{acc}», où vous épargnez pour «{goal}», contient CHF {bal} ; après CHF {need}, il resterait CHF {left}."},
    "yes_free": {"en": "Yes, you can afford it: CHF {need} is covered by your free money and reserve savings (CHF {avail}), so CHF {left} would remain.",
                 "de": "Ja, das liegt drin: CHF {need} sind mit Ihrem freien Geld und den Rücklagen (CHF {avail}) gedeckt; es blieben CHF {left}.",
                 "it": "Sì, può permetterselo: CHF {need} sono coperti dal denaro libero e dalle riserve (CHF {avail}); resterebbero CHF {left}.",
                 "fr": "Oui, c'est possible : CHF {need} sont couverts par votre argent disponible et vos réserves (CHF {avail}) ; il resterait CHF {left}."},
    "yes_lt": {"en": "Yes, but only with your long-term savings: free money and reserves (CHF {avail}) do not cover CHF {need}, so CHF {miss} would come from «{acc}».",
               "de": "Ja, aber nur mit dem langfristigen Sparen: freies Geld und Rücklagen (CHF {avail}) decken CHF {need} nicht, CHF {miss} kämen von «{acc}».",
               "it": "Sì, ma solo con il risparmio a lungo termine: denaro libero e riserve (CHF {avail}) non coprono CHF {need}, CHF {miss} verrebbero da «{acc}».",
               "fr": "Oui, mais seulement avec l'épargne à long terme : l'argent disponible et les réserves (CHF {avail}) ne couvrent pas CHF {need}, CHF {miss} viendraient de «{acc}»."},
    "no": {"en": "Not yet: CHF {need} is CHF {miss} more than what you can use today (CHF {avail}).",
           "de": "Noch nicht: CHF {need} sind CHF {miss} mehr, als Sie heute einsetzen können (CHF {avail}).",
           "it": "Non ancora: CHF {need} sono CHF {miss} in più di quanto può usare oggi (CHF {avail}).",
           "fr": "Pas encore : CHF {need}, c'est CHF {miss} de plus que ce que vous pouvez utiliser aujourd'hui (CHF {avail})."},
    "cancel": {"en": "If you cancel {days} days before departure, your offer «{doc}» charges {pct} % of the total price of CHF {total}: CHF {cost}.",
               "de": "Wenn Sie {days} Tage vor Abreise annullieren, verlangt Ihre Offerte «{doc}» {pct} % des Totalpreises von CHF {total}: CHF {cost}.",
               "it": "Se annulla {days} giorni prima della partenza, la sua offerta «{doc}» prevede il {pct} % del prezzo totale di CHF {total}: CHF {cost}.",
               "fr": "Si vous annulez {days} jours avant le départ, votre offre «{doc}» prévoit {pct} % du prix total de CHF {total} : CHF {cost}."},
    "cancel_flat": {"en": "If you cancel {days} days before departure, your offer «{doc}» charges CHF {per} per person: CHF {cost} for {n} persons.",
                    "de": "Wenn Sie {days} Tage vor Abreise annullieren, verlangt Ihre Offerte «{doc}» CHF {per} pro Person: CHF {cost} für {n} Personen.",
                    "it": "Se annulla {days} giorni prima della partenza, la sua offerta «{doc}» prevede CHF {per} a persona: CHF {cost} per {n} persone.",
                    "fr": "Si vous annulez {days} jours avant le départ, votre offre «{doc}» prévoit CHF {per} par personne : CHF {cost} pour {n} personnes."},
    "cancel_ins": {"en": "The offer's optional cancellation insurance costs CHF {ins} for both travellers together.",
                   "de": "Die optionale Annullationsversicherung der Offerte kostet CHF {ins} für beide Reisenden zusammen.",
                   "it": "L'assicurazione annullamento facoltativa dell'offerta costa CHF {ins} per entrambi i viaggiatori.",
                   "fr": "L'assurance annulation facultative de l'offre coûte CHF {ins} pour les deux voyageurs ensemble."},
}


def _t(key: str, lang: str, **kw) -> str:
    return T[key].get(lang, T[key]["en"]).format(**kw)


def is_fragment(text: str) -> bool:
    """A cut-off message: at most five words, no figure, no question mark, and it ends on a word that needs an object."""
    t = (text or "").strip()
    if not t or "?" in t or re.search(r"\d", t) or len(t.split()) > 5:
        return False
    return bool(DANGLING.match(t)) and len(re.findall(r"\w+", t)) >= 2


def goal_words(question: str) -> set:
    ws = {w for w in re.findall(r"[a-zäöüéèàìòùç-]{4,}", (question or "").lower())}
    return {ALIAS.get(w, ALIAS.get(w[:5], w)) for w in ws if w not in STOP}


def _matches(words: set, text: str) -> bool:
    t = (text or "").lower()
    vocab = {ALIAS.get(w, w) for w in re.findall(r"[a-zäöüéèàìòùç-]{4,}", t)} | set(re.findall(r"[a-zäöüéèàìòùç-]{4,}", t))
    return any(any(v.startswith(w[:5]) or w.startswith(v[:5]) and len(v) >= 5 for v in vocab) for w in words)


def find_goal_document(led: Ledger, cid: str, question: str) -> dict | None:
    """The customer's own most recent offer/quote whose title area names the goal («Japan» ↔ «Offerte …: Japan zur Kirschblüte»).
    Only offers made out to this customer; only figures and dates are taken from it (never its wording)."""
    from trustroom.documents import ask, uploads
    from trustroom.persistence import store
    words = goal_words(question)
    try:
        uploads._ensure()
        rows = store._q("SELECT * FROM document_texts WHERE customer_id=? AND doc_type IN (?,?) ORDER BY created_at DESC, rowid DESC LIMIT 40",
                        (cid, *DOC_TYPES))
    except Exception:
        return None
    seen = set()
    for r in rows:
        if r["filename"] in seen:
            continue
        seen.add(r["filename"])
        head = r["filename"].replace("_", " ") + " " + r["text"][:600]
        hit = _matches(words, head) if words else (TRAVEL_W.search(question or "") and r["doc_type"] == "travel_offer")
        if hit and ask.owner(r["text"], led).get("own", True):
            return r
    return None


def offer_figures(text: str) -> dict:
    """Total, deposit, rest with due date, persons and the not-included estimate of an offer, read in code."""
    from trustroom.documents import analysis as AN
    t = " ".join((text or "").split())
    total = AN._last(text, r"^Total") or None
    if not total:
        ts = [AN.num(x) for x in re.findall(r"total[^0-9]{0,80}?(\d{1,3}(?:'\d{3})*\.\d{2})", t, re.I)]
        total = max(ts) if ts else None
    persons = re.search(r"für (\d+) Personen|for (\d+) persons|per (\d+) persone|pour (\d+) personnes", t, re.I)
    dep = re.search(r"Anzahlung (\d+) ?% \(CHF ([\d'.]+)\)", t)
    rest = re.search(r"Restzahlung \(CHF ([\d'.]+)\) bis (?:spätestens )?(\d\d\.\d\d\.\d{4})", t)
    extra = AN._last(text, r"^Verpflegung")
    ins = re.search(r"Annullationskosten- und Reiseabbruchversicherung.{0,200}?(\d{1,3}(?:'\d{3})*\.\d{2})", t)
    return {"total": total, "persons": int(next(g for g in persons.groups() if g)) if persons else None,
            "deposit": AN.num(dep[2]) if dep else None, "deposit_pct": int(dep[1]) if dep else None,
            "rest": AN.num(rest[1]) if rest else None, "rest_due": rest[2] if rest else None,
            "not_included": extra, "insurance": AN.num(ins[1]) if ins else None}


def _acc_ids(led: Ledger, acc: dict, n: int = 20) -> list:
    aid = acc.get("account_id")
    return [e.id for e in getattr(led, "entries", []) or [] if e.account == aid][-n:]


TAX_RX = re.compile(r"steuer|tax|impost|impôt|impot", re.I)
LT_RX = re.compile(r"langfrist|long[- ]?term|lungo termine|long terme|vermögensaufbau", re.I)


def available(led: Ledger, words: set) -> dict:
    """What is there for a goal, transparently: the main account after bills and usual spending until the salary, savings
    earmarked for this goal, reserve savings, long-term savings (named separately); tax reserves, pillar 3a, a child's account
    and «do not touch» accounts are not counted."""
    sp = spendable(led)
    main = led.main_account()
    out = {"main": main, "main_balance": sp["main_balance"], "main_free": max(round(sp["main_before_salary"], 2), 0.0),
           "main_tight": bool(sp.get("below_zero_around")) or sp["main_before_salary"] <= 0, "salary": sp.get("next_salary"),
           "goal": [], "reserve": [], "long_term": [], "tax": [], "excluded": list(sp["excluded"])}
    for x in led.accounts:
        if x is main or _excluded_acc(x):
            continue
        bal = round(float(x.get("current_balance_chf") or 0), 2)
        usable = round(max(bal - _floor(x), 0), 2)
        goal = (x.get("savings_goal") or "")
        row = {"acc": x, "name": x.get("name"), "balance": bal, "usable": usable, "goal_text": goal.split(":")[0].strip()}
        text = f"{x.get('name') or ''} {x.get('purpose') or ''}"
        if goal and words and _matches(words, goal):
            out["goal"].append(row)
        elif TAX_RX.search(text):
            out["tax"].append(row)
        elif LT_RX.search(text):
            out["long_term"].append(row)
        else:
            out["reserve"].append(row)
    return out


def _date(iso: str | None) -> str:
    return f"{iso[8:10]}.{iso[5:7]}.{iso[:4]}" if iso else ""


def _available_sentences(av: dict, lang: str, skip_goal: bool = False) -> list[str]:
    acc = av["main"].get("name")
    if av["salary"] and not av["main_tight"]:
        s = [_t("main_ok", lang, free=_fmt(av["main_free"]), acc=acc, sal=_date(av["salary"]))]
    elif av["salary"]:
        s = [_t("main_tight", lang, bal=_fmt(av["main_balance"]), acc=acc, sal=_date(av["salary"]))]
    else:
        s = [_t("main_plain", lang, bal=_fmt(av["main_balance"]), acc=acc)]
    items = [_t("plus_item", lang, bal=_fmt(r["usable"]), kind=_t("kind_goal", lang, goal=r["goal_text"]), acc=r["name"])
             for r in ([] if skip_goal else av["goal"]) if r["usable"] > 0]
    items += [_t("plus_item", lang, bal=_fmt(r["usable"]), kind=_t("kind_res", lang), acc=r["name"]) for r in av["reserve"] if r["usable"] > 0]
    items += [_t("plus_item", lang, bal=_fmt(r["usable"]), kind=_t("kind_lt", lang), acc=r["name"]) for r in av["long_term"] if r["usable"] > 0]
    if items:   # one sentence: the main account and the savings named separately
        s[0] = s[0].rstrip(".") + _t("plus", lang, items=", ".join(items))
    nc = [_t("tax", lang, acc=r["name"]) for r in av["tax"]] + av["excluded"]
    if nc:
        s.append(_t("not_counted", lang, items=", ".join(nc)))
    return s


def _evidence(led: Ledger, av: dict, extra: list | None = None) -> dict:
    """Booking evidence for the account figures of the answer (the account's latest movements)."""
    rows = [{"label": av["main"].get("name"), "balance": av["main_balance"], "free": av["main_free"], "booking_ids": _acc_ids(led, av["main"])}]
    for k in ("goal", "reserve", "long_term", "tax"):
        rows += [{"label": r["name"], "balance": r["balance"], "usable": r["usable"], "booking_ids": _acc_ids(led, r["acc"])} for r in av[k]]
    return {"accounts": rows + (extra or [])}


def goal_candidate(question: str) -> bool:
    """A goal named without a cost (checked before any data is read)."""
    q = question or ""
    if not GOAL_Q.search(q) or cost_in(q) is not None or CANCEL_Q.search(q) or BILL_RX.search(q):
        return False   # bills, rent, taxes, loans: known payments, answered by their own tools
    return bool(goal_words(q) or TRAVEL_W.search(q))   # «what can I afford?» with no goal: the general afford_plan answer stays


def cancel_candidate(question: str, last_bot: str) -> bool:
    return bool(CANCEL_Q.search(question or "") and re.search(r"\d", question or "") and re.search(r"«[^»]+\.(?:pdf|png|jpe?g|docx)»", last_bot or "", re.I))


def goal_answer(led: Ledger, cid: str, question: str, lang: str) -> dict | None:
    """«Can I go to Japan with my budget?» (no cost named): the reply, its evidence and the document used, or None."""
    if not goal_candidate(question):
        return None
    words = goal_words(question)
    doc = find_goal_document(led, cid, question)
    f = offer_figures(doc["text"]) if doc else {}
    av = available(led, words | (goal_words(doc["text"][:300]) if doc else set()) if doc else words)
    if not doc or not f.get("total"):
        reply = " ".join([_t("ask", lang), *_available_sentences(av, lang)])
        return {"reply": reply, "evidence": _evidence(led, av), "doc": None, "asks": True}
    total = f["total"]
    share = 0.5 if HALF_RX.search(question or "") else 1.0
    need = round((total + (f.get("not_included") or 0)) * share, 2)
    kind = _t("kind_travel" if doc["doc_type"] == "travel_offer" else "kind_offer", lang)
    s = [_t("offer", lang, kind=kind, doc=doc["filename"], total=_fmt(total),
            persons=_t("persons", lang, n=f["persons"]) if f.get("persons") else "",
            extras=(_t("extras", lang, x=_fmt(f["not_included"])) if f.get("not_included") else "")
            + (_t("half", lang, p=_fmt(total * share), h=_fmt(need)) if share < 1 else ""))]
    f = {**f, "half_package": round(total * share, 2), "half_with_extras": need} if share < 1 else f
    if f.get("deposit") and f.get("rest") and f.get("rest_due"):
        s.append(_t("schedule", lang, dep=_fmt(f["deposit"]), rest=_fmt(f["rest"]), due=f["rest_due"]))
    goal_acc = max(av["goal"], key=lambda r: r["usable"]) if av["goal"] else None
    free = round(av["main_free"] + sum(r["usable"] for r in av["reserve"]), 2)
    lt = sum(r["usable"] for r in av["long_term"])
    extra_ev = []
    if goal_acc and goal_acc["usable"] >= need:
        left = round(goal_acc["usable"] - need, 2)
        s.append(_t("yes_goal", lang, acc=goal_acc["name"], goal=goal_acc["goal_text"], bal=_fmt(goal_acc["usable"]), left=_fmt(left), need=_fmt(need)))
        extra_ev.append({"label": goal_acc["name"], "left": left, "booking_ids": _acc_ids(led, goal_acc["acc"])})
        s += _available_sentences(av, lang, skip_goal=True)
        affordable = True
    else:
        avail = round(free + (goal_acc["usable"] if goal_acc else 0), 2)
        if avail >= need:
            s.append(_t("yes_free", lang, need=_fmt(need), avail=_fmt(avail), left=_fmt(avail - need)))
            affordable = True
        elif avail + lt >= need and av["long_term"]:
            src = max(av["long_term"], key=lambda r: r["usable"])
            s.append(_t("yes_lt", lang, avail=_fmt(avail), need=_fmt(need), miss=_fmt(need - avail), acc=src["name"]))
            affordable = True
        else:
            s.append(_t("no", lang, need=_fmt(need), miss=_fmt(need - avail - lt), avail=_fmt(avail + lt)))
            affordable = False
        s += _available_sentences(av, lang)
    # the goal widget offer, as on the cost+date path (tools/afford_horizon.py): the total with the not-included estimate,
    # due by the offer's rest payment date, saved on the account set aside for it (else the largest savings account)
    widget = None
    due = _due_date(f.get("rest_due"))
    if due and due > led.today:
        from trustroom.tools import afford_horizon as AH
        pool = av["goal"] or sorted(av["reserve"] + av["long_term"], key=lambda r: -r["usable"])
        sav = (goal_acc or (pool[0] if pool else None) or {"name": av["main"].get("name")})["name"]
        miss = 0.0 if affordable else round(need - avail - lt, 2)
        widget = AH.offer_widget(led, AH.goal_label(question, lang)[1], need, due, sav, miss, affordable, lang, question, bool(goal_acc))
        s += widget["lines"]
        extra_ev += widget["evidence"]
    ev = _evidence(led, av, extra_ev)
    out = {"reply": " ".join(s), "evidence": ev, "doc": doc, "figures": f, "affordable": affordable, "need": need}
    if widget:
        out.update(block=widget["block"], goal_args=widget["goal_args"])
    return out


def _due_date(text) -> dt.date | None:
    """«04.03.2027» (the offer's rest payment date) as a date, or None."""
    m = re.fullmatch(r"\s*(\d{1,2})\.(\d{1,2})\.(\d{4})\s*", str(text or ""))
    try:
        return dt.date(int(m[3]), int(m[2]), int(m[1])) if m else None
    except ValueError:
        return None


def doc_evidence(doc: dict, figures: dict | None = None) -> dict:
    """The lines of the document that carry the figures used, in the shape of a read_document result (figure links)."""
    nums = {round(v, 2) for v in (figures or {}).values() if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 31}
    lines = []
    f = figures or {}
    if f.get("total") and f.get("not_included"):   # the sum the answer uses, from the two figures of the offer
        lines.append(f"Total CHF {_fmt(f['total'])} + not included (estimate) CHF {_fmt(f['not_included'])} = CHF {_fmt(f['total'] + f['not_included'])}")
    if f.get("half_package"):
        lines.append(f"Half of CHF {_fmt(f['total'])} = CHF {_fmt(f['half_package'])}; half of CHF {_fmt(f['total'] + (f.get('not_included') or 0))} = CHF {_fmt(f['half_with_extras'])}")
    for ln in (doc.get("text") or "").splitlines():
        found = {round(float(x.replace("'", "")), 2) for x in re.findall(r"\d{1,3}(?:'\d{3})*\.\d{2}|\d{1,3}(?:'\d{3})+", ln)}
        if (found & nums) or re.search(r"Annullationskosten pro Person|Anzahlung|Restzahlung", ln):
            lines.append(ln.strip())
    return {"doc_id": doc["doc_id"], "document": doc["filename"], "excerpt": "\n".join(lines)[:4000]}


def cancel_answer(led: Ledger, cid: str, question: str, lang: str, last_bot: str) -> dict | None:
    """«and if we cancel 20 days before?» right after an answer from an offer: the offer's cancellation scale, in code."""
    from trustroom.documents import ask
    if not CANCEL_Q.search(question or "") or not re.search(r"\d", question or ""):
        return None
    doc = None
    for name in re.findall(r"«([^»]+\.(?:pdf|png|jpe?g|docx))»", last_bot or "", re.I):
        from trustroom.persistence import store
        r = store._q("SELECT * FROM document_texts WHERE customer_id=? AND filename=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (cid, name))
        if r and r[0]["doc_type"] in DOC_TYPES:
            doc = r[0]
            break
    if not doc:
        return None
    fact = ask.cancellation_fact(doc["text"], question)
    if not fact:
        return None
    if lang == "en":   # a short follow-up is easily misread as English: keep the language of the answer it follows
        lang = next((lg for lg in ("de", "it", "fr") if (last_bot or "").startswith(tuple(T[k][lg].split("{")[0] for k in ("offer", "cancel", "ask")))), lang)
    days = int(re.search(r"Cancelling (\d+) days", fact).group(1))
    f = offer_figures(doc["text"])
    m = re.search(r"→ ([\d.,]+) % of the total price CHF ([\d'.,]+) = CHF ([\d'.,]+)", fact)
    if m:
        cost = round(float(m[3].replace("'", "")), 2)
        reply = _t("cancel", lang, days=days, doc=doc["filename"], pct=m[1], total=m[2], cost=_fmt(cost))
    else:
        p = re.search(r"CHF ([\d'.]+) per person, CHF ([\d'.]+) for (\d+) persons", fact)
        if not p:
            return None
        cost = float(p[2].replace("'", ""))
        reply = _t("cancel_flat", lang, days=days, doc=doc["filename"], per=p[1], cost=p[2], n=p[3])
    if f.get("insurance"):
        reply += " " + _t("cancel_ins", lang, ins=_fmt(f["insurance"]))
    return {"reply": reply, "doc": doc, "figures": {**f, "cancel_cost": cost}, "evidence": {}}
