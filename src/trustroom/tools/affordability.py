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
    reserves = [] if sp["no_savings"] else [r for r in sp["reserves"] if r["usable"] > 0]
    res_total = round(sum(r["usable"] for r in reserves), 2)
    all_res = round(sum(r["usable"] for r in sp["reserves"]), 2)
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
