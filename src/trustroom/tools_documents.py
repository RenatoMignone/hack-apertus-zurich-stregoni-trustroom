"""Chat tool `read_document`: the customer's uploaded document (OCR text stored by documents.py), reduced to what the
question needs, plus deterministic facts parsed in code and cross-checks against the customer's own bookings.

Every amount the model may quote is parsed or computed here (regex on the OCR Markdown), so the output guard
(numbers must appear in a tool result) holds. The model only explains.

Supported checks:
  payslip              gross → deductions → net → allowances → payout; each %-deduction recomputed; payout vs salary booking
  rental_contract      notice period, excluded month, next possible termination dates and the day the notice must arrive
  reminder             amount, fee, due date, days left, instalment split offered by the creditor, already paid?, help offers
  instalment_contract  instalments paid (direct debits found) vs remaining, remaining amount, early repayment rule
  renewal_offer        options sorted by yearly cost, SARON break-even per fixed option, deadline and default if no answer
  interest_statement   every interest line of the statement matched against the loan-interest debits of that year
"""

from __future__ import annotations

import calendar
import datetime as dt
import re

from trustroom import documents as D
from trustroom import store

TOOL_DEFS = {
    "read_document": {
        "description": "Text of a document the customer uploaded or attached (payslip, rental contract, reminder, instalment contract, "
                       "mortgage offer or statement), with its amounts parsed and checked against the customer's bookings. "
                       "Use doc_id 'latest' for the document just attached. Quote amounts and dates exactly as given.",
        "parameters": {"type": "object", "properties": {
            "doc_id": {"type": "string", "description": "document id, or 'latest'"},
            "question": {"type": "string", "description": "the customer's question, to pick the relevant part"}},
            "required": ["doc_id"]},
    },
}

EXCERPT_MAX = 2500

# ------------------------------------------------------------------------------------------- parsing helpers
MONEY_RE = re.compile(r"^[-+]?\d{1,3}(?:['’]\d{3})*\.\d{2}$|^[-+]?\d+\.\d{2}$")
DATE_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
MONTHS = {  # en / de / fr / it month names → month number
    **{m.lower(): i for i, m in enumerate(calendar.month_name) if m},
    "januar": 1, "februar": 2, "märz": 3, "maerz": 3, "april": 4, "mai": 5, "juni": 6, "juli": 7, "august": 8,
    "september": 9, "oktober": 10, "november": 11, "dezember": 12,
    "janvier": 1, "février": 2, "mars": 3, "avril": 4, "juin": 6, "juillet": 7, "août": 8, "septembre": 9,
    "octobre": 10, "novembre": 11, "décembre": 12,
    "gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4, "maggio": 5, "giugno": 6, "luglio": 7, "agosto": 8,
    "settembre": 9, "ottobre": 10, "dicembre": 12,
}


def num(s: str) -> float:
    return float(s.replace("'", "").replace("’", "").replace(" ", ""))


def ddate(s: str | None) -> dt.date | None:
    m = DATE_RE.search(s or "")
    return dt.date(int(m[3]), int(m[2]), int(m[1])) if m else None


def fmt(d: dt.date | None) -> str | None:
    return d.strftime("%d.%m.%Y") if d else None


def rows(text: str) -> list[list[str]]:
    """Table-ish rows of the OCR Markdown (| a | b |) or of a plain-text layout (cells split on 2+ spaces)."""
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or re.fullmatch(r"\|?[\s:|-]+\|?", s):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")] if s.startswith("|") else re.split(r"\s{2,}", s)
        cells = [c for c in cells if c != ""]
        if len(cells) >= 2:
            out.append(cells)
    return out


def money(cells: list[str]) -> list[float]:
    return [num(c.replace("CHF", "").strip()) for c in cells if MONEY_RE.match(c.replace("CHF", "").strip())]


def pct(cells: list[str]) -> float | None:
    for c in cells:
        m = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)\s*%", c.strip())
        if m:
            return float(m[1])
    return None


def row(text: str, label_re: str) -> list[str] | None:
    for r in rows(text):
        if re.search(label_re, r[0], re.I):
            return r
    return None


def amt(text: str, label_re: str, i: int = 0) -> float | None:
    r = row(text, label_re)
    m = money(r[1:]) if r else []
    return m[i] if len(m) > abs(i) else None


def r2(x: float) -> float:
    return round(x + 0.0, 2)


def add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.month - 1 + n, 12)
    return dt.date(d.year + y, m + 1, min(d.day, calendar.monthrange(d.year + y, m + 1)[1]))


def month_end(y: int, m: int) -> dt.date:
    return dt.date(y, m, calendar.monthrange(y, m)[1])


def _entry(e) -> dict:
    return {"date": fmt(dt.date.fromisoformat(e.date)), "amount": e.amount, "text": e.text[:80]}


# ------------------------------------------------------------------------------------------- excerpt
SYN = {  # question word (en/de/fr/it) → words to look for in the German document
    "net": ["netto", "abzüge", "auszahlung"], "gross": ["brutto"], "deduct": ["abzüge", "ahv", "alv", "bvg"],
    "salary": ["lohn"], "child": ["kinder", "zulage"], "allowance": ["zulage"], "correct": ["total", "auszahlung"],
    "cancel": ["kündig"], "notice": ["kündig", "frist"], "flat": ["miet"], "rent": ["miet"], "deposit": ["sicherheit", "kaution"],
    "remind": ["mahnung", "zahlbar"], "instal": ["rate", "ratenzahlung"], "owe": ["rate", "betrag"], "early": ["vorzeitig"],
    "pay": ["zahl", "betrag"], "cheap": ["zins/jahr", "variante", "zinssatz"], "risk": ["saron", "steigt", "weisung"],
    "option": ["variante", "optionen"], "offer": ["konditionen", "optionen"], "answer": ["weisung", "rückmeldung", "entscheid"],
    "december": ["weisung", "15.12", "dezember"], "interest": ["zins"], "debit": ["belastet", "zins"], "statement": ["zins"],
    "mortgage": ["hypothek"], "pension": ["vorsorge", "bvg"],
}
DEFAULT_KEYS = {
    "payslip": ["brutto", "netto", "abzüge", "auszahlung", "zulage", "hinweise"],
    "rental_contract": ["kündig", "mietzins", "sicherheit"],
    "reminder": ["mahnung", "total zahlbar", "ratenzahlung", "inkasso"],
    "instalment_contract": ["monatsrate", "vorzeitig", "verzug", "zahlungsplan"],
    "renewal_offer": ["variante", "weisung", "saron", "optionen"],
    "interest_statement": ["schuldzinsen", "belastete zinsen", "total"],
}


def excerpt(text: str, question: str, dtype: str, limit: int = EXCERPT_MAX) -> str:
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    q = question.lower()
    keys = set(DEFAULT_KEYS.get(dtype, []))
    for w, extra in SYN.items():
        if w in q:
            keys.update(extra)
    keys.update(w for w in re.findall(r"[a-zäöüéèà]{5,}", q) if w not in ("about", "which", "what", "there", "would", "could", "should"))
    scored = []
    for i, b in enumerate(blocks):
        bl = b.lower()
        s = sum(bl.count(k) for k in keys) + (3 if i == 0 or b.startswith("## ") and i < 3 else 0)
        scored.append((s, i))
    keep, size = set(), 0
    for s, i in sorted(scored, key=lambda x: (-x[0], x[1])):
        if s <= 0 and keep:
            break
        b = blocks[i]
        if size + len(b) > limit:
            continue
        keep.add(i)
        size += len(b) + 2
    out = "\n\n".join(blocks[i] for i in sorted(keep))
    return out[:limit]


# ------------------------------------------------------------------------------------------- payslip
EXPLAIN = {
    "AHV": "AHV/IV/EO: state old-age, disability and income-compensation insurance (1st pillar)",
    "ALV": "ALV: unemployment insurance",
    "NBU": "NBU: non-occupational accident insurance",
    "KTG": "KTG: sickness daily-allowance insurance (salary if you are ill)",
    "Pensionskasse": "Pensionskasse/BVG: occupational pension fund (2nd pillar), builds your own retirement savings",
    "Quellensteuer": "Quellensteuer: withholding tax",
}


def payslip(text: str, led, q: str) -> dict:
    period = re.search(r"Lohnabrechnung\s+(\w+)\s+(\d{4})", text)
    gross = amt(text, r"^Bruttolohn")
    deductions = []
    for r in rows(text):
        if re.match(r"^\d{4}\s", r[0]):
            m = money(r[1:])
            neg = [x for x in m if x < 0]
            if neg:
                base = next((x for x in m if x > 0), None)
                rate = pct(r[1:])
                d = {"item": r[0][5:].strip(), "amount": neg[0]}
                if rate is not None and base:
                    d.update(rate_pct=rate, recomputed_ok=abs(r2(base * rate / 100) + neg[0]) < 0.011)
                deductions.append(d)
    total = amt(text, r"^Total Abz")
    net = amt(text, r"^Nettolohn")
    allowances = [{"item": r[0], "amount": money(r[1:])[0]} for r in rows(text)
                  if re.search(r"zulage", r[0], re.I) and money(r[1:]) and money(r[1:])[0] > 0]
    payout = amt(text, r"^Auszahlung$")
    pay_date = ddate((re.search(r"Auszahlungsdatum\D{0,40}?(\d\d\.\d\d\.\d{4})", text, re.S) or [None, None])[1]) \
        or ddate((re.search(r"Valuta\s*(\d\d\.\d\d\.\d{4})", text) or [None, None])[1])
    f = {"period": f"{period[1]} {period[2]}" if period else None, "gross_salary": gross, "deductions": deductions,
         "total_deductions": total, "net_salary": net, "allowances": allowances, "payout": payout, "payout_date": fmt(pay_date)}
    checks, notes = {}, []
    if gross and total is not None:
        f["deductions_share_of_gross_pct"] = round(-total / gross * 100, 1)
        checks["gross_minus_deductions_equals_net"] = net is not None and abs(r2(gross + total) - net) < 0.011
    if deductions and total is not None:
        checks["deductions_add_up_to_total"] = abs(r2(sum(d["amount"] for d in deductions)) - total) < 0.011
    rated = [d for d in deductions if "recomputed_ok" in d]
    if rated:
        checks["percent_deductions_recomputed_ok"] = all(d["recomputed_ok"] for d in rated)
    if net is not None and payout is not None:
        checks["net_plus_allowances_equals_payout"] = abs(r2(net + sum(a["amount"] for a in allowances)) - payout) < 0.011
    # salary booking in the month of the payout
    booking = None
    if payout is not None:
        ym = (pay_date or led.today).strftime("%Y-%m")
        sal = [e for e in led.entries if e.amount > 0 and e.date.startswith(ym) and (e.type == "salary" or "lohn" in e.text.lower())]
        hit = next((e for e in sal if abs(e.amount - payout) < 0.011), None)
        booking = hit or (sal[0] if sal else None)
        checks["payout_matches_salary_booking"] = bool(hit)
        f["salary_booking"] = _entry(booking) if booking else None
        if booking and not hit:
            f["difference_booking_minus_payout"] = r2(booking.amount - payout)
    f["explanations"] = [v for k, v in EXPLAIN.items() if any(k.lower() in d["item"].lower() for d in deductions)]
    if allowances:
        notes.append("Family/child allowances are paid on top of the net salary and have no social-insurance deductions.")
    all_ok = all(checks.values()) if checks else None
    ql = q.lower()
    if allowances and re.search(r"child|kinder|allocation|assegn|zulage", ql):
        a = allowances[0]
        verdict = (f"Yes: the child allowance of CHF {a['amount']:.2f} is included; it is added after the deductions, "
                   f"so the payout is CHF {payout:.2f}" + (f", credited on {booking and _entry(booking)['date']}." if booking else "."))
    elif re.search(r"lower|gross|brutto|why|warum|net", ql) and gross and net is not None:
        verdict = (f"Your gross salary is CHF {gross:.2f}; deductions of CHF {-total:.2f} ({f['deductions_share_of_gross_pct']} % of gross) "
                   f"for social insurances and the pension fund leave a net salary of CHF {net:.2f}.")
    elif all_ok is not None:
        verdict = (("All amounts on the payslip add up and the payout of CHF %.2f matches the salary credited on %s."
                    % (payout, _entry(booking)["date"])) if all_ok and booking else
                   "Not everything matches: see the checks marked false.")
    else:
        verdict = None
    return {"facts": f, "checks": checks, "all_checks_ok": all_ok, "notes": notes, "verdict": verdict,
            "_table": ("Payslip " + (f["period"] or ""), [{"item": "Gross salary", "amount": gross}] + deductions +
                       [{"item": "Net salary", "amount": net}] + allowances + [{"item": "Payout", "amount": payout}],
                       [booking] if booking else [])}


# ------------------------------------------------------------------------------------------- rental contract
def rental(text: str, led, q: str) -> dict:
    t = " ".join(text.split())
    notice = re.search(r"Kündigungsfrist von (\d+) Monaten", t)
    months = int(notice[1]) if notice else 3
    excl = re.search(r"ausgenommen Ende (\w+)", t)
    excl_m = MONTHS.get(excl[1].lower()) if excl else None
    first = ddate((re.search(r"erstmals auf den (\d\d\.\d\d\.\d{4})", t) or [None, None])[1])
    f = {"notice_period_months": months, "termination_dates": "end of every month" + (f" except end of {calendar.month_name[excl_m]}" if excl_m else ""),
         "earliest_termination_by_contract": fmt(first), "form": "written; must reach the landlord at the latest on the last day before the notice period starts",
         "net_rent_month": amt(text, r"Nettomietzins"), "service_charges_month": amt(text, r"Akontozahlung|Nebenkosten"),
         "gross_rent_month": amt(text, r"Bruttomietzins")}
    dep = re.search(r"Sicherheitsleistung beträgt[^(]*\(CHF ([\d'.]+)\)", t)
    if dep:
        f["deposit"] = num(dep[1])
    prem = re.search(r"Jahresprämie CHF ([\d'.]+)", t)
    if prem:
        f["deposit_insurance_premium_year"] = num(prem[1])
    if re.search(r"Art\. 264 OR|Nachmieter", t):
        f["early_move_out"] = "Earlier than the termination date only with an acceptable, solvent replacement tenant (Art. 264 OR)."
    today = led.today
    options = []
    y, m = today.year, today.month
    for _ in range(18):
        end = month_end(y, m)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        if excl_m and end.month == excl_m or (first and end < first):
            continue
        start = add_months(end.replace(day=1), -(months - 1))  # first day of the notice period
        deadline = start - dt.timedelta(days=1)
        if deadline >= today:
            options.append({"move_out_end_of": end.strftime("%B %Y"), "termination_date": fmt(end), "notice_must_arrive_by": fmt(deadline),
                            "days_left": (deadline - today).days})
        if len(options) >= 5:
            break
    f["next_possible_termination_dates"] = options
    asked = next((MONTHS[w] for w in re.findall(r"[a-zäöüéû]+", q.lower()) if w in MONTHS), None)
    verdict = None
    if asked:
        o = next((o for o in options if dt.datetime.strptime(o["termination_date"], "%d.%m.%Y").month == asked), None)
        if asked == excl_m:
            verdict = f"No: the contract excludes the end of {calendar.month_name[asked]} as a termination date."
        elif o:
            verdict = (f"Yes: you can cancel for {o['termination_date']} if your written notice reaches the landlord by "
                       f"{o['notice_must_arrive_by']} at the latest ({months}-month notice period).")
    elif options:
        o = options[0]
        verdict = (f"The notice period is {months} months; the next possible termination date is {o['termination_date']}, "
                   f"with written notice arriving by {o['notice_must_arrive_by']}.")
    return {"facts": f, "verdict": verdict, "_table": ("Possible termination dates", options, [])}


# ------------------------------------------------------------------------------------------- reminder
def reminder(text: str, led, q: str) -> dict:
    t = " ".join(text.split())
    level = re.search(r"(\d)\.\s*Mahnung", t)
    creditor = None
    for line in text.splitlines():
        s = re.sub(r"^#+\s*", "", line).strip()
        if s and not re.search(r"mahnung|\d", s, re.I):
            creditor = re.sub(r"^[A-Z]\s+(?=[A-Z])", "", s)
            break
    inv = re.search(r"Rechnung(?: Nr\.?)?\s+([\w]+-[\w-]+)(?: vom (\d\d\.\d\d\.\d{4}))?", t)
    total_r = row(text, r"^Total zahlbar")
    total = money(total_r[1:])[0] if total_r and money(total_r[1:]) else None
    due = ddate(total_r[0]) if total_r else None
    if total is None:
        m = re.search(r"Betrag von CHF ([\d'.]+) bis (?:spätestens )?(\d{1,2}\. \w+ \d{4}|\d\d\.\d\d\.\d{4})", t)
        total = num(m[1]) if m else None
    f = {"reminder_level": int(level[1]) if level else None, "creditor": creditor, "invoice_no": inv[1] if inv else None,
         "invoice_date": inv[2] if inv and inv[2] else None, "invoice_amount": amt(text, r"^Rechnungsbetrag"),
         "reminder_fee": amt(text, r"Mahngebühr"), "total_due": total, "due_date": fmt(due)}
    orig_due = re.search(r"Rechnungsbetrag \(fällig am (\d\d\.\d\d\.\d{4})\)", t)
    if orig_due:
        f["original_due_date"] = orig_due[1]
    iban = re.search(r"CH\d{2}(?: ?\d{4}){4} ?\d", t)
    if iban:
        f["pay_to_iban"] = iban[0]
    today = led.today
    if due:
        f["days_until_due"] = (due - today).days
    if re.search(r"Inkasso", t):
        f["if_unpaid"] = "The creditor says it will hand the claim to a debt-collection agency, which adds further costs."
    offer = re.search(r"(\d+)\s*Monatsraten( ohne weitere Gebühren)?", t)
    if offer and total:
        n = int(offer[1])
        part = r2(total / n)
        last = r2(total - part * (n - 1))
        f["instalments_offered_by_creditor"] = {"count": n, "without_extra_fees": bool(offer[2]),
                                                "per_instalment": part, "last_instalment": last,
                                                "how": "contact the creditor by phone or e-mail before the due date" +
                                                       (f" ({fmt(due)})" if due else "")}
    if re.search(r"Schulzahnpflege", t):
        f["possible_cost_contribution"] = "Families living in Winterthur can apply for a cost contribution from the school dental service (Schulzahnpflege)."
    # already paid? any debit to this creditor / invoice after the invoice date
    words = [w for w in re.findall(r"[A-ZÄÖÜ][\wäöü]{4,}", creditor or "") if w.lower() not in ("praxis", "zahnarztpraxis")]
    key = [w.lower() for w in words] + ([f["invoice_no"].lower()] if f["invoice_no"] else [])
    since = ddate(f["invoice_date"]) or (today - dt.timedelta(days=120))
    paid = [e for e in led.entries if e.amount < 0 and e.date >= since.isoformat()
            and any(k in (e.text + " " + e.counterparty).lower() for k in key)]
    f["payment_found_in_account"] = [_entry(e) for e in paid] or None
    try:
        main = led.main_account()
        f["everyday_account_balance"] = main.get("current_balance_chf", main.get("balance"))
    except Exception:
        pass
    help_ = ("If paying is difficult, free and confidential budget and debt counselling is available from Schuldenberatung Schweiz (schulden.ch) "
             "and Budgetberatung Schweiz (budgetberatung.ch); an instalment plan agreed with the creditor is better than a new loan or an overdraft.")
    verdict = None
    if total and due:
        nth = {1: "first", 2: "second", 3: "third"}.get(f["reminder_level"], "")
        verdict = (f"This is the {nth} reminder for an unpaid invoice: CHF {total:.2f} (including a reminder fee"
                   + (f" of CHF {f['reminder_fee']:.2f}" if f["reminder_fee"] else "") + f") must be paid by {fmt(due)}.").replace("the  reminder", "a reminder")
        if offer:
            verdict += f" The practice offers {offer[1]} monthly instalments" + (" without extra fees" if offer[2] else "") + "."
    return {"verdict": verdict, "must_mention": help_, "must_mention_key": "Schuldenberatung", "facts": f,
            "_table": ("Reminder", [{"item": "Invoice", "amount": f["invoice_amount"]}, {"item": "Reminder fee", "amount": f["reminder_fee"]},
                                    {"item": "Total due " + (fmt(due) or ""), "amount": total}], paid)}


# ------------------------------------------------------------------------------------------- instalment contract
def instalment(text: str, led, q: str) -> dict:
    t = " ".join(text.split())
    rate = amt(text, r"^Monatsrate")
    n = amt(text, r"Anzahl Monatsraten")
    if n is None:
        r = row(text, r"Anzahl Monatsraten")
        n = int(re.sub(r"\D", "", r[-1])) if r and re.sub(r"\D", "", r[-1]) else None
    n = int(n) if n else None
    contract = re.search(r"Nr\.\s*([A-Z]{2,}-[\w-]+)", t)
    lender = re.search(r"([A-ZÄÖÜ]\w+ (?:Finanz|Bank|Leasing|Kredit) AG)", t) or re.search(r"Kreditgeberin\s+([^,]+AG)", t)
    first = ddate((re.search(r"erstmals am (\d\d\.\d\d\.\d{4})", t) or [None, None])[1])
    last = ddate((re.search(r"letztmals am (\d\d\.\d\d\.\d{4})", t) or [None, None])[1])
    eff = pct((row(text, r"Effektiver Jahreszins") or ["", ""])[1:])
    f = {"lender": lender[1] if lender else None, "contract_no": contract[1] if contract else None,
         "cash_price": amt(text, r"Barzahlungspreis"), "down_payment": amt(text, r"^Anzahlung"),
         "net_credit": amt(text, r"Nettokreditbetrag"), "number_of_instalments": n, "monthly_instalment": rate,
         "total_of_instalments": amt(text, r"Gesamtbetrag der Raten"), "credit_cost_interest": amt(text, r"Gesamtkosten"),
         "effective_annual_rate_pct": eff, "first_instalment": fmt(first), "last_instalment": fmt(last)}
    key = [k.lower() for k in ((f["lender"] or "").split()[:1] + ([f["contract_no"][:7]] if f["contract_no"] else []))]
    paid = [e for e in led.entries if rate and abs(e.amount + rate) < 0.011 and e.date <= led.today.isoformat()
            and (not first or e.date >= (first - dt.timedelta(days=10)).isoformat())
            and any(k in (e.text + " " + e.counterparty).lower() for k in key)]
    ck = {"instalments_paid_found_in_account": len(paid), "paid_so_far": r2(len(paid) * rate) if rate else None}
    if paid:
        ck["last_paid"] = _entry(paid[-1])
    if n and rate:
        rem = max(n - len(paid), 0)
        ck["instalments_remaining"] = rem
        ck["remaining_to_pay_if_instalments_continue"] = r2(rem * rate)
        if first:
            ck["next_instalment_date"] = fmt(next((d for d in (add_months(first, i) for i in range(n)) if d > led.today), None))
        if eff and rem:
            i = (1 + eff / 100) ** (1 / 12) - 1
            payoff = r2(rate * (1 - (1 + i) ** -rem) / i)
            ck["estimated_early_payoff_today"] = payoff
            ck["estimated_interest_saved"] = r2(rem * rate - payoff)
            ck["estimate_note"] = "Estimate from the effective annual rate; ask the lender for the exact payoff amount."
    if re.search(r"vorzeitig", t):
        f["early_repayment"] = ("Allowed at any time, fully or partly; the interest for the unused credit period is waived (Art. 17 KKG)."
                                if re.search(r"erlassen", t) else "Early repayment is mentioned in the contract (see excerpt).")
    if re.search(r"Eigentumsvorbehalt", t):
        f["ownership"] = "The item remains the lender's property until fully paid."
    verdict = None
    if "remaining_to_pay_if_instalments_continue" in ck:
        verdict = (f"{ck['instalments_paid_found_in_account']} of {n} instalments of CHF {rate:.2f} have been debited; "
                   f"{ck['instalments_remaining']} remain, CHF {ck['remaining_to_pay_if_instalments_continue']:.2f} in total"
                   + (f", the last on {f['last_instalment']}." if f["last_instalment"] else "."))
    return {"facts": f, "check": ck, "verdict": verdict,
            "_table": ("Instalments", [{"item": "Paid (debits found)", "amount": ck["paid_so_far"]},
                                       {"item": "Still to pay", "amount": ck.get("remaining_to_pay_if_instalments_continue")},
                                       {"item": "Estimated payoff today", "amount": ck.get("estimated_early_payoff_today")}], paid)}


# ------------------------------------------------------------------------------------------- renewal offer
def renewal(text: str, led, q: str) -> dict:
    t = " ".join(text.split())
    variants = []
    for r in rows(text):
        if re.search(r"hypothek", r[0], re.I) and not re.match(r"^\d{4}-", r[0]):
            m = money(r[1:])
            if not m:
                continue
            rate_cell = next((c for c in r[1:] if "%" in c), "")
            term = next((c for c in r[1:] if re.search(r"bis|variabel", c)), None)
            v = {"option": r[0], "rate": rate_cell, "interest_per_year": m[0], "difference_to_today": m[1] if len(m) > 1 else None, "term": term}
            fixed = pct([rate_cell])
            v["type"] = "fixed" if fixed is not None and "saron" not in rate_cell.lower() else "variable (SARON)"
            if fixed is not None and v["type"] == "fixed":
                v["rate_pct"] = fixed
            yrs = re.search(r"(\d+)\s*Jahre", r[0])
            if yrs and v["type"] == "fixed":
                v["years"] = int(yrs[1])
                v["interest_over_term"] = r2(m[0] * int(yrs[1]))
            variants.append(v)
    cur = re.search(r"Heutiger Zins:\s*([\d.]+)\s*%\s*=\s*CHF\s*([\d'.]+)", t)
    amount = re.search(r"Betrag CHF ([\d']+)", t) or re.search(r"Festhypothek über CHF ([\d']+)", t)
    margin = re.search(r"SARON \+ ([\d.]+)\s*%", t)
    deadline = ddate((re.search(r"Keine Weisung[^.]*?(\d\d\.\d\d\.\d{4})", t) or re.search(r"Entscheid bis (?:spätestens )?(\d\d\.\d\d\.\d{4})", t) or [None, None])[1])
    if not deadline:
        m = re.search(r"bis spätestens (\d{1,2})\. (\w+) (\d{4})", t)
        if m and m[2].lower() in MONTHS:
            deadline = dt.date(int(m[3]), MONTHS[m[2].lower()], int(m[1]))
    default = re.search(r"Keine Weisung:\s*(.+?\.)(?=\s+[^\d\s]|\s*$)", t)
    f = {"tranche_amount": num(amount[1]) if amount else None, "current_rate_pct": float(cur[1]) if cur else None,
         "current_interest_per_year": num(cur[2]) if cur else None, "new_start": (re.search(r"ab (\d\d\.\d\d\.\d{4})", t) or [None, None])[1],
         "answer_deadline": fmt(deadline), "if_no_answer": default[1] if default else None}
    if default and "SARON" in default[1]:
        start = (re.search(r"per (\d\d\.\d\d\.\d{4})", default[1]) or [None, f["new_start"]])[1]
        frame = re.search(r"Rahmenlaufzeit (\d+) Jahre", default[1])
        f["if_no_answer"] = (f"Without an answer by {fmt(deadline)} the bank automatically moves the tranche on {start} into a SARON mortgage"
                             + (f" ({frame[1]}-year framework)" if frame else "") + " at the conditions valid at that time.")
    if deadline:
        f["days_until_deadline"] = (deadline - led.today).days
    if re.search(r"ganz oder teilweise ohne Kosten zurück", t):
        f["repayment_at_maturity"] = "The tranche can be repaid fully or partly at maturity without costs."
    if re.search(r"Aufteilung", t):
        f["split"] = (re.search(r"(Eine Aufteilung[^.]*\.)", t) or [None, None])[1]
    ranked = sorted(variants, key=lambda v: v["interest_per_year"])
    sar = next((v for v in variants if "SARON" in v["type"]), None)
    mg = float(margin[1]) if margin else None
    risks = {"variable (SARON)": "Cheapest today only because SARON is 0 %; the rate is set quarterly in arrears and rises when SARON rises, so the yearly cost is not fixed.",
             "fixed": "Rate and cost fixed for the whole term (plannable), but higher than SARON today; leaving before maturity usually costs a prepayment penalty, and you do not benefit if rates fall."}
    for v in ranked:
        v.pop("years", None); v.pop("interest_over_term", None)
        if mg is not None and v.get("rate_pct") is not None and f["tranche_amount"]:
            v["fixed_cheaper_if_saron_above_pct"] = round(v.pop("rate_pct") - mg, 2)
    if sar and mg is not None and f["tranche_amount"]:
        f["saron_sensitivity"] = [{"saron_pct": s, "interest_per_year": r2(f["tranche_amount"] * (s + mg) / 100)} for s in (0.5, 1.0)]
    f["options_sorted_by_cost_today"] = ranked
    f["risks"] = risks
    cheapest = ranked[0] if ranked else None
    verdict = None
    if cheapest:
        verdict = (f"Today the cheapest option is {cheapest['option']} with CHF {cheapest['interest_per_year']:.2f} interest per year"
                   + (f" (today you pay CHF {f['current_interest_per_year']:.2f})" if f["current_interest_per_year"] else "") + ".")
    if re.search(r"answer|don.t|no reply|15|deadline|reagier|antwort|répond|rispond", q.lower()) and f["if_no_answer"]:
        verdict = (f"If you do not answer by {f['answer_deadline']}, the bank says: {f['if_no_answer']}")
    return {"facts": f, "verdict": verdict,
            "note": "Neutral comparison of the offer only; TrustRoom gives no recommendation. The choice depends on how much interest-rate risk you can carry; the bank's mortgage adviser can discuss it.",
            "_table": ("Renewal options (cost per year today)", [{"item": v["option"], "amount": v["interest_per_year"], "rate": v["rate"]} for v in ranked], [])}


# ------------------------------------------------------------------------------------------- interest statement
def interest(text: str, led, q: str) -> dict:
    year = re.search(r"(?:Saldobestätigung|Zinsausweis|Steuererklärung)\s+(\d{4})", text)
    yr = year[1] if year else str(led.today.year - 1)
    lines = []
    for r in rows(text):
        d = ddate(r[0])
        if d and len(r) >= 3 and re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", r[0].strip()):
            m = money(r[1:])
            tr = next((c for c in r[1:] if re.fullmatch(r"\d{4}-\d{4}\.\d{2}", c)), None)
            if m:
                lines.append({"value_date": d, "tranche": tr, "interest": m[-1]})
    tot = row(text, r"^Total$")
    tm = money(tot[1:]) if tot else []
    stated_interest = tm[2] if len(tm) >= 4 else (tm[-1] if tm else None)
    stated_amort = tm[3] if len(tm) >= 4 else None
    debits = [e for e in led.entries if e.type == "loan_interest" and e.date.startswith(yr)]
    used, out, booking_ids = set(), [], []
    for l in lines:
        hit = next((e for e in debits if e.id not in used and e.date == l["value_date"].isoformat() and abs(-e.amount - l["interest"]) < 0.011
                    and (not l["tranche"] or l["tranche"] in e.text)), None)
        if hit:
            used.add(hit.id)
            booking_ids.append(hit)
        out.append({"value_date": fmt(l["value_date"]), "tranche": l["tranche"], "statement": l["interest"],
                    "debited": -hit.amount if hit else None, "match": bool(hit)})
    extra = [_entry(e) for e in debits if e.id not in used]
    sum_stmt = r2(sum(l["interest"] for l in lines))
    sum_deb = r2(-sum(e.amount for e in debits))
    amort = r2(-sum(e.amount for e in led.entries if e.type == "loan_amortisation" and e.date.startswith(yr)))
    ck = {"year": int(yr), "statement_lines": len(lines), "lines_matched": sum(o["match"] for o in out),
          "statement_total_interest": stated_interest, "sum_of_statement_lines": sum_stmt,
          "interest_debited_in_account": sum_deb, "difference": r2(sum_deb - (stated_interest or sum_stmt)),
          "unmatched_statement_lines": [o for o in out if not o["match"]], "debits_not_on_statement": extra,
          "statement_amortisation": stated_amort, "amortisation_debited_in_account": amort}
    ok = ck["lines_matched"] == len(lines) and not extra and abs(ck["difference"]) < 0.011
    ck["all_match"] = ok
    verdict = (f"Yes: all {len(lines)} interest lines of the {yr} statement match the debits on your account, "
               f"CHF {sum_deb:.2f} in total." if ok else
               f"Not fully: the statement shows CHF {(stated_interest or sum_stmt):.2f}, your account shows interest debits of CHF {sum_deb:.2f} in {yr}.")
    return {"check": ck, "verdict": verdict,
            "_table": (f"Interest {yr}: statement vs. debits", [{"item": f"{o['value_date']} {o['tranche'] or ''}", "amount": o["statement"],
                                                                "debited": o["debited"], "match": "yes" if o["match"] else "no"} for o in out], booking_ids)}


CHECKS = {"payslip": payslip, "rental_contract": rental, "reminder": reminder, "instalment_contract": instalment,
          "renewal_offer": renewal, "interest_statement": interest}


# ------------------------------------------------------------------------------------------- tool entry
def _last_question(cid: str) -> str:
    try:
        r = store._q("SELECT m.content FROM messages m JOIN conversations c ON c.id=m.conversation_id "
                     "WHERE c.customer_id=? AND m.role='user' ORDER BY m.id DESC LIMIT 1", (cid,))
        return r[0]["content"] if r else ""
    except Exception:
        return ""


def _block(title: str, rows_: list[dict], entries: list) -> dict:
    keys = []
    for r in rows_:
        for k in r:
            if k not in keys:
                keys.append(k)
    cols = [{"key": k, "label": k.replace("_", " ").capitalize(), **({"format": "currency"} if k in ("amount", "debited", "interest_per_year") else {})}
            for k in keys]
    ids = [i for e in entries if e for i in (e.link_ids or [])]
    return {"kind": "table", "title": title, "spec": {"type": "table", "title": title, "currency": "CHF", "columns": cols,
                                                      "rows": [r for r in rows_ if any(v is not None for v in r.values())]},
            "booking_ids": ids, "pinnable": False}


def read_document(led, doc_id: str | None, question: str = "") -> tuple[dict, list[dict]]:
    cid = store._cid(led)
    doc = D.get(cid, doc_id)
    if not doc:
        return {"error": "No uploaded document found. Ask the customer to attach it with the paperclip button."}, []
    q = question or _last_question(cid)
    res = {"doc_id": doc["doc_id"], "document": doc["filename"], "type": D.LABEL.get(doc["doc_type"], "Document")}
    blocks = []
    fn = CHECKS.get(doc["doc_type"])
    if fn:
        try:
            out = fn(doc["text"], led, q)
            table = out.pop("_table", None)
            res.update({k: v for k, v in out.items() if v not in (None, [], {})})
            if table and table[1]:
                blocks.append(_block(table[0], table[1], table[2]))
        except Exception as e:  # parsing must never kill the answer: fall back to text
            res["parse_error"] = str(e)[:120]
    room = EXCERPT_MAX if not fn else 1600
    res["excerpt"] = excerpt(doc["text"], q, doc["doc_type"], room)
    if doc["chars_total"] > len(res["excerpt"]):
        res["excerpt_note"] = "Only the relevant part of the document is shown."
    return res, blocks


def run(led, name: str, args: dict) -> tuple[dict, list[dict]]:
    if name == "read_document":
        return read_document(led, (args or {}).get("doc_id"), (args or {}).get("question") or "")
    return {"error": f"unknown tool {name}"}, []
