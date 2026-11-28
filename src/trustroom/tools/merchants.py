"""Everything paid to (or received from) one merchant / payee / keyword — «my Zalando purchases», «what did I spend
at IKEA», «all my rent payments», «Migros this year». All time by default (36 months of data), so nothing is cut
off by a guessed period. Matches the counterparty AND the booking text (e.g. «Klarna *IKEA», «Kreditkarte ZALANDO»),
card purchases included; refunds are listed separately. Computed in code with the booking IDs of every line."""

from __future__ import annotations

import re
from collections import defaultdict

from trustroom.banking import analytics as A
from trustroom.banking.core import STOP
from trustroom.banking.ledger import Ledger

SYNONYMS = {  # customer words → words that really appear in Swiss booking texts
    "rent": ["miete", "mietzins"], "miete": ["miete", "mietzins"], "affitto": ["miete", "mietzins"], "loyer": ["miete", "loyer"],
    "salary": ["lohn", "salär", "gehalt"], "lohn": ["lohn", "salär"], "stipendio": ["lohn", "salär"], "salaire": ["lohn", "salaire"],
    "health insurance": ["krankenkasse", "assura", "helsana", "kpt", "css", "krankenversicherung", "sanitas", "swica", "visana"],
    "dentist": ["zahnarzt"], "dentista": ["zahnarzt"],
}


def _fmt(x: float) -> str:
    return f"{x:,.2f}".replace(",", "'")


def _terms(q: str) -> list[list[str]]:
    """Alternatives (any of) of required words (all of)."""
    ql = q.lower().strip()
    for k, v in SYNONYMS.items():
        if k in ql:
            return [[w] for w in v]
    words = [w for w in re.findall(r"[\wäöüéèàç&'.+-]+", ql) if w not in STOP]
    return [words] if words else [[ql]]


def purchases_at(led: Ledger, a: dict):
    q = (a.get("merchant") or a.get("q") or "").strip()
    if not q:
        return {"verdict": "Tell me the shop, payee or keyword (e.g. Zalando, IKEA, rent)."}, []
    if not [w for w in re.findall(r"[\wäöüéèàç&'.+-]+", q.lower()) if w not in STOP] and not any(k in q.lower() for k in SYNONYMS):
        return {"error": f"«{q}» is not a shop or payee. For total spending in a period use aggregate_bookings or monthly_spending_chart."}, []
    f, t = a.get("date_from") or "0000-01-01", a.get("date_to") or led.today.isoformat()
    alts = _terms(q)
    hits = [e for e in led.entries if f <= e.date <= t and e.date <= led.today.isoformat()
            and any(all(w in f"{e.counterparty} {e.text}".lower() for w in ws) for ws in alts)]
    widened = ""
    if not hits and (a.get("date_from") or a.get("date_to")):
        # nothing in the guessed period: look at the whole history instead of answering «none»
        f, t = "0000-01-01", led.today.isoformat()
        hits = [e for e in led.entries if e.date <= t and any(all(w in f"{e.counterparty} {e.text}".lower() for w in ws) for ws in alts)]
        widened = f"Nothing in the requested period ({a.get('date_from') or '…'} to {a.get('date_to') or '…'}); over your whole history: "
    if not hits:
        return {"verdict": f"I found no bookings for «{q}» between {f if f != '0000-01-01' else 'the start of your data'} and {t}."}, []
    out = [e for e in hits if e.amount < 0]
    back = [e for e in hits if e.amount > 0]
    tot_c, back_c = -sum(A._c(e.amount) for e in out), sum(A._c(e.amount) for e in back)
    per_year = defaultdict(int)
    for e in out:
        per_year[e.date[:4]] += -A._c(e.amount)
    first, last = hits[0].date, hits[-1].date
    years = ", ".join(f"{y}: CHF {_fmt(A._chf(v))}" for y, v in sorted(per_year.items()))
    period = f"{f} to {t}" if f != "0000-01-01" else f"all your history ({first} to {last})"
    verdict = (widened + f"TOTAL «{q}» for {period}: CHF {_fmt(A._chf(tot_c))} in {len(out)} payments"
               + (f" (per year: {years})" if len(per_year) > 1 else "")
               + ((f"; {len(back)} credits back CHF {_fmt(A._chf(back_c))}" if out else
                   f": no purchase, only {len(back)} refund{'s' if len(back) > 1 else ''} (money back) of CHF {_fmt(A._chf(back_c))}") if back else "")
               + ". Give the TOTAL; the single payments are in the table.")
    per_month = defaultdict(lambda: [0, []])
    for e in out:
        per_month[e.date[:7]][0] += -A._c(e.amount)
        per_month[e.date[:7]][1] += e.link_ids
    rows = [{"date": e.date, "text": (e.counterparty or "") + " · " + e.text[:60], "amount": e.amount, "_booking_ids": e.link_ids} for e in hits[::-1][:60]]
    blocks = [{"kind": "table", "title": f"«{q}»: all bookings", "pinnable": True, "booking_ids": [i for e in hits for i in e.link_ids][:400],
               "spec": {"type": "table", "title": f"«{q}»: all bookings", "currency": "CHF",
                        "columns": [{"key": "date", "label": "Date", "format": "date"}, {"key": "text", "label": ""},
                                    {"key": "amount", "label": "Amount", "format": "currency"}],
                        "rows": rows, "footnote": f"{len(hits)} bookings, newest first" + (" (60 shown)" if len(hits) > 60 else "") + "."}}]
    if len(per_month) > 1:
        blocks.append({"kind": "chart", "title": f"«{q}» per month", "pinnable": True, "booking_ids": [i for e in out for i in e.link_ids][:400],
                       "spec": {"type": "bar", "title": f"«{q}» per month", "currency": "CHF",
                                "data": [{"label": k, "value": A._chf(v[0]), "booking_ids": v[1][:200]} for k, v in sorted(per_month.items())]}})
    return {"verdict": verdict, "count": len(out), "total": A._chf(tot_c), "refunds": A._chf(back_c),
            "per_year": {y: A._chf(v) for y, v in per_year.items()}, "first": first, "last": last}, blocks


TOOL_DEFS = {
    "purchases_at": {
        "description": "All payments to ONE shop, payee or keyword over the whole history (default) or a period: «my Zalando purchases», "
                       "«what did I spend at IKEA», «all rent payments», «Migros this year», «Swisscom bills». Includes card and Klarna purchases; refunds separately.",
        "parameters": {"type": "object", "properties": {
            "merchant": {"type": "string", "description": "shop/payee name or keyword, e.g. Zalando, IKEA, rent"},
            "date_from": {"type": "string", "description": "YYYY-MM-DD, optional (default: all history)"},
            "date_to": {"type": "string", "description": "YYYY-MM-DD, optional"}}, "required": ["merchant"]},
    }
}


def run(led: Ledger, name: str, args: dict):
    return purchases_at(led, args or {})


def card_spending(led: Ledger, a: dict):
    """Purchases made with a card (credit card by default) in a period; default = last full month."""
    kind = (a.get("card") or "credit").lower()
    types = {"credit": {"credit_card"}, "debit": {"debit_card"}, "any": {"credit_card", "debit_card"}}.get(kind, {"credit_card"})
    m = A.last_full_months(led.today, 1)[0]
    f = a.get("date_from") or m + "-01"
    t = a.get("date_to") or (A._month_add(__import__("datetime").date.fromisoformat(m + "-01"), 1) - __import__("datetime").timedelta(days=1)).isoformat()
    es = [e for e in led.entries if e.type in types and f <= e.date <= t]
    if not any(e.type in types for e in led.entries):
        return {"verdict": f"You have no {kind} card purchases in your data (no such card)."}, []
    out = [e for e in es if e.amount < 0]
    back = [e for e in es if e.amount > 0]   # returns credited back to the card
    tot = -sum(A._c(e.amount) for e in out)
    back_c = sum(A._c(e.amount) for e in back)
    by_cat = defaultdict(int)
    for e in out:
        by_cat[e.category] += -A._c(e.amount)
    top = sorted(by_cat.items(), key=lambda x: -x[1])[:4]
    verdict = (f"{kind.capitalize()} card purchases from {f} to {t}: {len(out)} purchases, CHF {_fmt(A._chf(tot))}"
               + (" (" + ", ".join(f"{c} CHF {_fmt(A._chf(v))}" for c, v in top) + ")" if top else "")
               + (f"; returns credited back CHF {_fmt(A._chf(back_c))}, so net CHF {_fmt(A._chf(tot - back_c))}" if back else "") + ".")
    rows = [{"date": e.date, "text": e.counterparty or e.text[:50], "category": e.category, "amount": e.amount, "_booking_ids": e.link_ids} for e in es[::-1][:60]]
    return {"verdict": verdict, "count": len(out), "total": A._chf(tot)}, [
        {"kind": "table", "title": f"{kind.capitalize()} card {f} – {t}", "pinnable": True, "booking_ids": [i for e in es for i in e.link_ids][:400],
         "spec": {"type": "table", "title": f"{kind.capitalize()} card {f} – {t}", "currency": "CHF",
                  "columns": [{"key": "date", "label": "Date", "format": "date"}, {"key": "text", "label": ""}, {"key": "category", "label": "Category"},
                              {"key": "amount", "label": "Amount", "format": "currency"}], "rows": rows,
                  "footnote": "Card purchases one by one (the monthly card bill on the account is not counted twice).",
                  # the purchases behind each figure of the verdict (figure links in the answer)
                  "evidence": [{"label": "Card purchases", "value": A._chf(tot), "booking_ids": A._ids(out)[:400]},
                               *({"label": c, "value": A._chf(v), "booking_ids": A._ids([e for e in out if e.category == c])[:400]} for c, v in top),
                               *([{"label": "Returns credited back", "value": A._chf(back_c), "booking_ids": A._ids(back)},
                                  {"label": "Net card spending", "value": A._chf(tot - back_c), "booking_ids": A._ids(es)[:400]}] if back else [])]}}]


def next_salary(led: Ledger, a: dict):
    """When the next salary is expected, from the salary credits of the last months."""
    sal = [e for e in led.entries if e.type == "salary" and e.amount > 0]
    if not sal:
        return {"verdict": "I found no salary credits in your accounts."}, []
    last = sal[-1]
    days = sorted(int(e.date[8:10]) for e in sal[-6:])
    typical = days[len(days) // 2]
    import datetime as _dt
    nm = A._month_add(led.today.replace(day=1), 0 if led.today.day < typical and last.date[:7] != led.today.strftime("%Y-%m") else 1)
    nxt = nm.replace(day=min(typical, 28))
    try:   # one shared computation with «will my money last until payday» (same month last year, e.g. 24.12 before Christmas)
        from trustroom.tools.household_budget import _next_salary
        shared, _ = _next_salary(led)
    except Exception:
        shared = None
    same_month_note = ""
    if shared:
        if shared.day != typical:
            same_month_note = f" (in {shared:%B} last year it came on day {shared.day})"
        nxt = shared
    amounts = [e.amount for e in sal[-6:]]
    verdict = (f"Your last salary was CHF {_fmt(last.amount)} on {last.date} ({last.counterparty}). It usually arrives around day {typical} of the month, "
               f"so the next one is expected around {nxt.isoformat()}{same_month_note} (expected, not yet booked). Last 6 salaries: " + ", ".join(f"CHF {_fmt(x)}" for x in amounts) + ".")
    this_month = last.date[:7] == led.today.strftime("%Y-%m")   # «has my salary arrived?» → yes/no computed here, not by the model
    from trustroom.assistant.guardrails import TURN_LANG
    d_ = f"{last.date[8:10]}.{last.date[5:7]}.{last.date[:4]}"
    allowance = {   # child allowance (Kinderzulage) is paid by the employer together with the salary, not separately
        "en": f"Child allowance is paid by your employer together with the salary: it is included in the salary credit of {d_} (CHF {_fmt(last.amount)}); your payslip shows it as its own line.",
        "de": f"Die Kinderzulage zahlt Ihr Arbeitgeber zusammen mit dem Lohn aus: Sie ist in der Lohngutschrift vom {d_} (CHF {_fmt(last.amount)}) enthalten; auf der Lohnabrechnung steht sie als eigene Zeile.",
        "it": f"Gli assegni familiari li versa il datore di lavoro insieme allo stipendio: sono compresi nell'accredito dello stipendio del {d_} (CHF {_fmt(last.amount)}); nella busta paga figurano su una riga separata.",
        "fr": f"Les allocations familiales sont versées par votre employeur avec le salaire: elles sont comprises dans le versement du salaire du {d_} (CHF {_fmt(last.amount)}); votre fiche de paie les indique sur une ligne séparée.",
    }.get(TURN_LANG.get(), None)
    extra = {"must_mention": allowance, "must_mention_key": d_,
             "must_mention_when": r"kindergeld|kinderzulage|familienzulage|child allowance|family allowance|assegn\w* familiar|assegni per (i )?figli|allocations? familiales?"} if allowance else {}
    return {"verdict": verdict, "last": {"date": last.date, "amount": last.amount}, "typical_day": typical, "next_expected": nxt.isoformat(),
            "arrived_this_month": this_month, "yes_no": "yes" if this_month else "no", **extra}, [
        {"kind": "table", "title": "Salary credits", "pinnable": False, "booking_ids": [i for e in sal[-6:] for i in e.link_ids],
         "spec": {"type": "table", "title": "Salary credits (last 6)", "currency": "CHF",
                  "columns": [{"key": "date", "label": "Date", "format": "date"}, {"key": "from", "label": "From"}, {"key": "amount", "label": "Amount", "format": "currency"}],
                  "rows": [{"date": e.date, "from": e.counterparty, "amount": e.amount, "_booking_ids": e.link_ids} for e in sal[-6:][::-1]],
                  "footnote": f"Next salary expected around {nxt.isoformat()} (from the usual day)."}}]


TOOL_DEFS.update({
    "card_spending": {
        "description": "«How much did I spend on my credit card in October?», «debit card purchases last month»: card purchases one by one in a period (default last full month).",
        "parameters": {"type": "object", "properties": {"card": {"type": "string", "enum": ["credit", "debit", "any"]},
                       "date_from": {"type": "string", "description": "YYYY-MM-DD"}, "date_to": {"type": "string", "description": "YYYY-MM-DD"}}},
    },
    "next_salary": {
        "description": "«When is my next salary?», «when do I get paid?», «last salary»: last salary credit and the expected date of the next one.",
        "parameters": {"type": "object", "properties": {"note": {"type": "string", "description": "optional, leave empty"}}},
    },
})
_run_purchases = run


def run(led: Ledger, name: str, args: dict):  # noqa: F811
    if name == "card_spending":
        return card_spending(led, args or {})
    if name == "next_salary":
        return next_salary(led, args or {})
    return _run_purchases(led, name, args)
