"""Chat tool `read_document`: the customer's uploaded document (OCR text cached by uploads.py), reduced to what the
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
from contextvars import ContextVar
from dataclasses import dataclass
from textwrap import wrap

from trustroom.assistant.guardrails import brief_ids
from trustroom.banking.core import dumps
from trustroom.persistence import store

from . import ask, uploads as D

TOOL_DEFS = {
    "read_document": {
        "description": "Text of a document the customer uploaded or attached (payslip, rental contract, reminder, instalment contract, "
                       "mortgage offer or statement), with its amounts parsed and checked against the customer's bookings. "
                       "Use doc_id 'latest' only when the customer refers to their most recent upload. Quote amounts and dates exactly as given.",
        "parameters": {"type": "object", "properties": {
            "doc_id": {"type": "string", "description": "document id, or 'latest'"},
            "question": {"type": "string", "description": "the customer's question, to pick the relevant part"},
            "doc_ids": {"type": "array", "items": {"type": "string"}, "description": "exact IDs of multiple selected uploads"}},
            "required": ["doc_id"]},
    },
}

EXCERPT_MAX = 2500
MODEL_EVIDENCE_MAX = 6500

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


def _norm_text(s: str) -> str:
    """Lower case, no thousands separators, «50 %» → «50%», «250.00» → «250», «31 December 2026» → «31.12.2026»."""
    s = (s or "").replace("\u202f", " ").replace("\u00a0", " ").replace("’", "'").replace("**", "").replace("‑", "-").replace("–", "-")
    s = re.sub(r"(?<=\d)['\s,](?=\d{3}\b)", "", s)
    s = re.sub(r"(?<=\d)\.00\b", "", s)
    s = re.sub(r"(?<=\d)-(?=(?:month|monat|mese|mois))", " ", s, flags=re.I)
    for name, i in MONTHS.items():
        s = re.sub(rf"\b(\d{{1,2}})\.? {name}\.? (\d{{4}})\b", lambda x: f"{int(x[1]):02d}.{i:02d}.{x[2]}", s, flags=re.I)
    return re.sub(r"\s+%", "%", s).lower()


def mentions(text: str, key: str) -> bool:
    """Is the key (a figure, a date or a phrase) in the text, whatever thousands separator or date style the text uses?"""
    if key.startswith("^"):   # «^yes»: the answer must open with it (a yes/no check)
        return bool(re.search(r"\b" + re.escape(_norm_text(key[1:])) + r"\b", _norm_text(text)[:160]))
    return _norm_text(key) in _norm_text(text)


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
    "december": ["weisung", "dezember", "december", "frist", "deadline"], "interest": ["zins"], "debit": ["belastet", "zins"], "statement": ["zins"],
    "mortgage": ["hypothek"], "pension": ["vorsorge", "bvg"],
}
DEFAULT_KEYS = {
    "payslip": ["brutto", "netto", "abzüge", "auszahlung", "zulage", "hinweise"],
    "rental_contract": ["kündig", "mietzins", "sicherheit"],
    "reminder": ["mahnung", "total zahlbar", "ratenzahlung", "inkasso"],
    "instalment_contract": ["monatsrate", "vorzeitig", "verzug", "zahlungsplan"],
    "renewal_offer": ["variante", "weisung", "saron", "optionen"],
    "interest_statement": ["schuldzinsen", "belastete zinsen", "total"],
    "pension_certificate": ["lebenspartner", "altersguthaben", "invalid", "versicherter lohn"],
    "insurance_policy": ["ausland", "annullation", "fitness", "notfall"],
    "travel_offer": ["total", "annullation", "zahlungsbedingungen"],
    "mortgage_contract": ["amortisation", "tragbarkeit", "fälligkeit"],
}


def excerpt(text: str, question: str, dtype: str, limit: int = EXCERPT_MAX) -> str:
    if len(text) <= limit:
        return text
    blocks = []
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= limit:
            blocks.append(paragraph)
        else:
            # OCR often emits one large Markdown table or a run of lines without paragraph breaks.
            for line in paragraph.splitlines():
                if len(line) <= limit:
                    blocks.append(line)
                else:
                    blocks.extend(wrap(line, width=min(limit, 650), break_on_hyphens=False))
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
        sep = 2 if keep else 0
        if size + sep + len(b) > limit:
            continue
        keep.add(i)
        size += sep + len(b)
    return "\n\n".join(blocks[i] for i in sorted(keep))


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
    if re.search(r"\brent\b|miete|loyer|affitto", ql):   # «how much of my salary goes to rent?» (payslip + rental contract)
        rs = _rent_share(led, _doc_text(led, "rental_contract"), text)
        if rs["verdict"]:
            rs["facts"] = {**rs["facts"], "payslip_checks": checks}
            return rs
    match_q = None
    if allowances and re.search(r"child|kinder|allocation|assegn|zulage", ql):
        a = allowances[0]
        verdict = (f"Yes: the child allowance of CHF {a['amount']:.2f} is included; it is added after the deductions, "
                   f"so the payout is CHF {payout:.2f}" + (f", credited on {booking and _entry(booking)['date']}." if booking else "."))
    elif (match_q := re.search(r"match|received|credited|arrived|on my account|erhalten|gutgeschrieben|überein|angekommen|eingegangen|auf meinem konto|"
                               r"ricevut|arrivat|corrispond|reçu|arrivé|correspond", ql)) and payout is not None:
        if booking and checks.get("payout_matches_salary_booking"):
            verdict = (f"Yes: the payout of CHF {payout:.2f} on the payslip ({f['period']}) matches the salary credited to your account on "
                       f"{_entry(booking)['date']}, CHF {booking.amount:.2f}." + (" The amounts on the payslip also add up." if all_ok else ""))
        elif booking:
            verdict = (f"Not exactly: the payslip shows a payout of CHF {payout:.2f}, your account shows CHF {booking.amount:.2f} on {_entry(booking)['date']} "
                       f"(difference CHF {f['difference_booking_minus_payout']:.2f}).")
        else:
            verdict = f"The payslip shows a payout of CHF {payout:.2f}, but no salary credit was found in your account for that month yet."
        if re.search(r"prozent|percent|%|per ?cento|pour ?cent|abzüg|deduct|ded[uo]z|déduct|brutto|gross|lordo|brut", ql) and gross and total is not None and net is not None:
            # two questions in one («what share goes to deductions? and did the payout really arrive?»): both answers
            verdict = (f"Your gross salary is CHF {gross:.2f}; deductions of CHF {-total:.2f} are {f['deductions_share_of_gross_pct']} % of gross, "
                       f"leaving a net salary of CHF {net:.2f}. " + verdict)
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
            "verdict_keys": re.findall(r"\d\d\.\d\d\.\d{4}", verdict or "")[:1] if match_q else [],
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
    every, options = options, options[:5]
    f["next_possible_termination_dates"] = options
    ql = q.lower()
    yearly = re.search(r"(pro|per|im|a|par|all') ?(jahr|year|anno|an)\b|annual|jährlich|jaehrlich|annu\w*|yearly", ql)
    order = re.search(r"überweis\w*|dauerauftrag|standing order|each month|every month|jeden monat|monatlich|ogni mese|chaque mois|"
                      r"ordine permanente|ordre permanent|stimmt|match|übereinstimm\w*|überein|corrispond\w*|correspond\w*", ql)
    gross_m = f.get("gross_rent_month") or (r2((f.get("net_rent_month") or 0) + (f.get("service_charges_month") or 0)) or None)
    if (yearly or order) and gross_m:
        # «what does the flat cost per year in total, incl. the deposit insurance? does my monthly transfer match the contract?»
        prem_y = f.get("deposit_insurance_premium_year") or 0
        rent_y = r2(gross_m * 12)
        f["rent_year"] = rent_y
        f["total_year"] = r2(rent_y + prem_y)
        rent_pay = [e for e in led.entries if e.amount < 0 and led.today.isoformat() >= e.date >= (led.today - dt.timedelta(days=100)).isoformat()
                    and re.search(r"miete|mietzins|loyer|affitto|rent\b|wohnung|liegenschaft|verwaltung|immobil|wohnbau", f"{e.text} {e.counterparty}", re.I)
                    and 0.5 * gross_m <= -e.amount <= 1.5 * gross_m and not re.search(r"steuer|tax|impôt|impost", f"{e.text} {e.counterparty}", re.I)]
        exact = [e for e in rent_pay if abs(-e.amount - gross_m) < 0.011]
        rent_pay = exact or rent_pay
        parts = [f"By the contract the flat costs CHF {_chf(gross_m)} per month (rent incl. service charges), i.e. 12 × CHF {_chf(gross_m)} = CHF {_chf(rent_y)} per year"
                 + (f"; with the rent-deposit insurance premium (Kautionsversicherung) of CHF {_chf(prem_y)} per year the total is CHF {_chf(f['total_year'])} per year." if prem_y else ".")]
        keys = [f"{f['total_year']:.2f}"]
        if rent_pay:
            last = rent_pay[-1]
            f["monthly_payment_found"] = _entry(last)
            same = abs(-last.amount - gross_m) < 0.011
            parts.append((f"Your monthly payment matches the contract: CHF {_chf(-last.amount)} to {last.counterparty} on {_entry(last)['date']}"
                          + (f" (also {len(rent_pay) - 1} earlier months with the same amount)" if len(rent_pay) > 1 and all(abs(-e.amount - gross_m) < 0.011 for e in rent_pay) else "") + ".")
                         if same else
                         f"Your monthly payment does not match: CHF {_chf(-last.amount)} to {last.counterparty} on {_entry(last)['date']}, "
                         f"the contract says CHF {_chf(gross_m)} (difference CHF {_chf(r2(-last.amount - gross_m))}).")
        elif order:
            parts.append("I found no rent payment in your account in the last three months to compare with.")
        return {"facts": f, "verdict": " ".join(parts), "verdict_keys": keys, "_table": ("Rent by the contract", [
            {"item": "Gross rent per month", "amount": gross_m}, {"item": "Rent per year (12 ×)", "amount": rent_y}]
            + ([{"item": "Deposit insurance premium per year", "amount": prem_y}, {"item": "Total per year", "amount": f["total_year"]}] if prem_y else []),
            [e for e in rent_pay[-3:]])}
    if re.search(r"deposit|kaution|caution|cauzione|garantie", ql) and f.get("deposit"):
        return _deposit(text, led, f)
    if re.search(r"salary|income|earn|lohn|gehalt|einkommen|stipendio|salaire|revenu", ql):
        rs = _rent_share(led, text, _doc_text(led, "payslip"))
        if rs["verdict"]:
            return rs
    asked = next((MONTHS[w] for w in re.findall(r"[a-zäöüéû]+", re.sub(r"\bmay (?=i|we|you)\b", "", q.lower())) if w in MONTHS), None)
    verdict = None
    if asked:
        o = next((o for o in every if dt.datetime.strptime(o["termination_date"], "%d.%m.%Y").month == asked), None)
        if asked == excl_m:
            verdict = (f"No: the contract excludes the end of {calendar.month_name[asked]} as a termination date. The notice period is {months} months"
                       + (f"; the next possible termination date is {options[0]['termination_date']}, with written notice arriving by "
                          f"{options[0]['notice_must_arrive_by']}." if options else "."))
        elif o:
            verdict = (f"Yes: you can cancel for {o['termination_date']} if your written notice reaches the landlord by "
                       f"{o['notice_must_arrive_by']} at the latest. The notice period is {months} months.")
        elif options:
            verdict = (f"Not for the end of {calendar.month_name[asked]}: the notice period is {months} months; the next possible "
                       f"termination date is {options[0]['termination_date']}, with written notice arriving by {options[0]['notice_must_arrive_by']}.")
    elif options:
        o = options[0]
        verdict = (f"The notice period is {months} months; the next possible termination date is {o['termination_date']}, "
                   f"with written notice arriving by {o['notice_must_arrive_by']}.")
    keys = [f"{months} months"] + re.findall(r"\d\d\.\d\d\.\d{4}", verdict or "")[:2]
    return {"facts": f, "verdict": verdict, "verdict_keys": keys if verdict else [], "_table": ("Possible termination dates", options, [])}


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
        f["possible_cost_contribution"] = ("The bill mentions the school dental service (Schulzahnpflege): families can ask their municipality "
                                           "whether a cost contribution is possible.")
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
    extra_mention = None
    if re.search(r"\brent\b|miete|without touching|this month|diesen monat|ce mois|questo mese|afford|enough|reicht|both", q.lower()):
        try:   # «can I pay the dentist bill and the rent this month without touching my child's account?»
            mb = _month_budget(led, f)
            f["this_month"] = mb["budget"]
            verdict = mb["verdict"]
            prot = (mb["budget"].get("accounts_not_used") or [None])[0]
            if prot and mb["budget"]["left_after_this_month"] >= 0:
                extra_mention = [(prot.split()[-1], f"{prot} stays untouched: the payments due this month, CHF {_chf(mb['budget']['total_due_this_month'])} in total, "
                                                    f"are covered by your {mb['budget']['everyday_account']} alone (CHF {_chf(mb['budget']['left_after_this_month'])} left).")]
        except Exception as e:
            f["budget_error"] = str(e)[:100]
    return {"verdict": verdict, "must_mention": help_, "must_mention_more": extra_mention, "must_mention_key": "Schuldenberatung", "facts": f,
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
        if first:   # the contract's own payment plan: instalments due after today (debits can be missing or booked late)
            sched = sum(1 for i in range(n) if add_months(first, i) > led.today)
            ck["instalments_due_after_today_by_plan"] = sched
            if sched != rem:
                rem = sched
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
    keys = []
    if "remaining_to_pay_if_instalments_continue" in ck:
        verdict = (f"{ck['instalments_remaining']} of {n} instalments of CHF {rate:.2f} are still to pay"
                   + (f" (next on {ck['next_instalment_date']}, the last on {f['last_instalment']})" if ck.get("next_instalment_date") and f["last_instalment"] else "")
                   + f": CHF {ck['remaining_to_pay_if_instalments_continue']:.2f} in total. {ck['instalments_paid_found_in_account']} instalments have been debited from your account so far.")
        keys = [f"{ck['remaining_to_pay_if_instalments_continue']:.2f}"]
        if ck.get("estimated_interest_saved") is not None and re.search(
                r"save|spar|risparm|économ|pay\w* (it |this |the rest )?off|abzahl|ablös|vorzeitig|early|repay|zurückzahl|rimbors|rembours|estingu|solde|now|jetzt|subito|maintenant", q, re.I):
            verdict += (f" If you repay the rest now, the interest for the unused credit period is waived (Art. 17 KKG): instead of "
                        f"CHF {ck['remaining_to_pay_if_instalments_continue']:.2f} you would pay about CHF {ck['estimated_early_payoff_today']:.2f}, "
                        f"saving about CHF {ck['estimated_interest_saved']:.2f} (estimate from the effective annual rate of {eff:.2f} %; "
                        f"ask {f['lender'] or 'the lender'} for the exact payoff amount).")
            keys.append(f"{ck['estimated_interest_saved']:.2f}")
    return {"facts": f, "check": ck, "verdict": verdict, "verdict_keys": keys if verdict else [],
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
    risk_note = None
    if verdict and re.search(r"risk|risiko|risiken|rischi|risque", q, re.I):
        # «what are the risks?»: the neutral risk of each kind of option, from the offer (no recommendation)
        risk_note = ("Risks: " + (f"the SARON option is cheapest today, but its rate (SARON + {mg:.2f} %) is set quarterly and rises when SARON rises, so the yearly cost is not fixed"
                                  if mg is not None else "the SARON option's rate is set quarterly and rises when SARON rises, so the yearly cost is not fixed")
                     + (f" (at SARON {f['saron_sensitivity'][-1]['saron_pct']:.1f} % it would be CHF {f['saron_sensitivity'][-1]['interest_per_year']:.2f} per year)" if f.get("saron_sensitivity") else "")
                     + "; a fixed-rate option costs more today but keeps rate and cost certain for the whole term, and leaving it before maturity usually costs a prepayment penalty. "
                       "This is a neutral comparison, not a recommendation; the bank's mortgage adviser can discuss it with you.")
        verdict += " " + risk_note
    keys = []
    scen = re.search(r"saron[^\d]{0,25}?(-?\d+(?:[.,]\d+)?)\s*(?:%|prozent|percent|pour ?cent|per ?cento)", q, re.I)
    if scen and mg is not None and f["tranche_amount"] and ranked:
        s_ = float(scen[1].replace(",", "."))
        amt_ = f["tranche_amount"]
        scen_rows = []
        for v in ranked:
            if "SARON" in v["type"]:
                rate_ = round(s_ + mg, 2)
                cost = r2(amt_ * rate_ / 100)
            else:
                rate_ = pct([v["rate"]])
                cost = v["interest_per_year"]
            yrs = re.search(r"(\d+)\s*Jahre", v["option"])
            scen_rows.append({"option": v["option"], "rate_pct": rate_, "interest_per_year": cost, "years": int(yrs[1]) if yrs else None,
                              "term": v.get("term")})
        scen_rows.sort(key=lambda r: r["interest_per_year"])
        sr = next(r for r in scen_rows if "SARON" in r["option"])
        best = scen_rows[0]
        f["saron_scenario"] = {"saron_pct": s_, "margin_pct": mg, "amount": amt_, "options_sorted_by_cost_per_year": scen_rows}
        pos = scen_rows.index(sr) + 1
        three = next((r for r in scen_rows if r["years"] == 3 and "SARON" not in r["option"]), None)
        verdict = (f"If SARON is at {s_:.2f} %, the SARON mortgage costs SARON + {mg:.2f} % = {sr['rate_pct']:.2f} % on CHF {_chf(amt_)}, "
                   f"i.e. CHF {_chf(sr['interest_per_year'])} per year instead of CHF {_chf(next(v['interest_per_year'] for v in ranked if 'SARON' in v['type']))} today"
                   + (" – the most expensive option" if pos == len(scen_rows) else f" (rank {pos} of {len(scen_rows)})") + ". "
                   f"The cheapest per year would then be {best['option']} at {best['rate_pct']:.2f} % = CHF {_chf(best['interest_per_year'])} per year"
                   + (f" ({best['term']})" if best.get("term") else "") + ". "
                   + (f"Over the same 3 years (the SARON frame) the SARON mortgage would cost CHF {_chf(r2(sr['interest_per_year'] * 3))}, "
                      f"{three['option']} CHF {_chf(r2(three['interest_per_year'] * 3))}. " if three else "")
                   + "A neutral calculation with the offer's own margin, not a forecast or a recommendation.")
        keys = [f"{sr['interest_per_year']:.2f}"]
    term_q = re.search(r"(\d+)\s*(?:-\s*)?(?:jahre?s?|years?|yrs?|anni|anno|ans?)\b", q, re.I)
    if (term_q or re.search(r"laufzeit|over the (whole |full )?term|whole term|ganze[nr]? (laufzeit|dauer)|durata|durée|total\w* (interest|zins)", q, re.I)) \
            and sar and not scen:
        # «with the 5-year fixed, how much more interest over the whole term than SARON at today's rate?»: both over the same
        # years, from the offer's own yearly figures (SARON kept at today's rate: a what-if, not a forecast)
        fixed_rows = []
        for v in ranked:
            yrs = re.search(r"(\d+)\s*Jahre", v["option"])
            if yrs and "SARON" not in v["type"]:
                fixed_rows.append((int(yrs[1]), v))
        n_want = int(term_q[1]) if term_q else None
        pick = next((x for x in fixed_rows if x[0] == n_want), None) or (max(fixed_rows, key=lambda x: x[0]) if fixed_rows and not n_want else None)
        if pick:
            n, fv = pick
            tot_f, tot_s = r2(fv["interest_per_year"] * n), r2(sar["interest_per_year"] * n)
            diff = r2(tot_f - tot_s)
            f["term_comparison"] = {"years": n, "fixed_option": fv["option"], "fixed_per_year": fv["interest_per_year"], "fixed_total": tot_f,
                                    "saron_per_year_today": sar["interest_per_year"], "saron_total_at_today_rate": tot_s, "difference": diff}
            verdict = (f"Over {n} years {fv['option']} costs {n} × CHF {_chf(fv['interest_per_year'])} = CHF {_chf(tot_f)} interest. "
                       f"The SARON mortgage at today's rate costs {n} × CHF {_chf(sar['interest_per_year'])} = CHF {_chf(tot_s)}. "
                       + (f"The fixed rate would cost CHF {_chf(diff)} more over the {n} years" if diff >= 0 else f"The fixed rate would cost CHF {_chf(-diff)} less over the {n} years")
                       + (f" ((CHF {_chf(fv['interest_per_year'])} − CHF {_chf(sar['interest_per_year'])}) × {n})." if diff >= 0 else ".")
                       + " This assumes SARON stays at today's level for the whole term; nobody can predict that, and the SARON rate is reset quarterly. "
                         "A neutral calculation from the offer's own figures, not a recommendation.")
            keys = [f"{abs(diff):.2f}"]
    if re.search(r"answer|don.t|no reply|15|deadline|reagier|antwort|répond|rispond|nothing|nichts|niente|nulla|rien|do nothing|nichts machen|nichts tun", q.lower()) and f["if_no_answer"]:
        verdict = (f"{f['if_no_answer']}"
                   + (f" Today that SARON option would cost CHF {_chf(sar['interest_per_year'])} per year (SARON 0 % + margin {mg:.2f} %); "
                      f"the rate is set quarterly and rises when SARON rises." if sar and mg is not None else ""))
        keys = [f["answer_deadline"]] if f["answer_deadline"] else []
    if re.search(r"pay back|repay|zurückzahl|rimbors|rembours|teilweise|partial", q.lower()):
        rp = _repay(led, text, _doc_text(led, "mortgage_contract"))
        if rp["verdict"]:
            rp["facts"] = {**rp["facts"], "answer_deadline": f["answer_deadline"], "if_no_answer": f["if_no_answer"]}
            return rp
    return {"facts": f, "verdict": verdict, "verdict_keys": keys, **({"must_mention_more": [("risk", risk_note)]} if risk_note and verdict and risk_note in verdict else {}),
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


# ------------------------------------------------------------------------------------------- several documents
# Questions like «am I covered in Japan?» (policy + travel offer) or «how much of my salary goes to rent?»
# (payslip + contract) need two documents. Keep the selection and citations local to a single read.
@dataclass
class DocumentSelection:
    by_type: dict[str, dict]
    used: list[str]
    selected_only: bool


_selection: ContextVar[DocumentSelection | None] = ContextVar("document_selection", default=None)


def _doc_text(led, dtype: str) -> str | None:
    selection = _selection.get()
    d = selection.by_type.get(dtype) if selection else None
    if not d and (not selection or not selection.selected_only):
        try:
            D._ensure()
            r = store._q("SELECT * FROM document_texts WHERE customer_id=? AND doc_type=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                         (store._cid(led), dtype))
            d = r[0] if r and D.in_scope(r[0]["doc_id"]) else None   # an earlier chat's upload never leaks in
        except Exception:
            d = None
    if d and selection and d["filename"] not in selection.used:
        selection.used.append(d["filename"])
    return d["text"] if d else None


def _last(text: str, label_re: str, i: int = -1) -> float | None:
    r = row(text, label_re)
    m = money(r[1:]) if r else []
    return m[i] if (len(m) >= -i if i < 0 else len(m) > i) else None


def _chf(x: float | None) -> str:
    return f"{x:,.2f}".replace(",", "'") if x is not None else "?"


def _age(led) -> int | None:
    bd = (led.customer or {}).get("birth_date")
    if not bd:
        return None
    b, t = dt.date.fromisoformat(bd[:10]), led.today
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


# ------------------------------------------------------------------------------------------- pension certificate
def pension_by_age(text: str) -> list[dict]:
    """The certificate's table «Voraussichtliche Leistungen bei Pensionierung»: age, date, savings, pension per year."""
    out = []
    for r in rows(text):
        if r and re.fullmatch(r"\d{2}", r[0].strip()) and 55 <= int(r[0]) <= 70:
            m = money(r[1:])
            d = next((c for c in r[1:] if DATE_RE.fullmatch(c.strip())), None)
            if len(m) >= 2:
                out.append({"age": int(r[0]), "date": d, "savings": m[0], "pension_per_year": m[1],
                            "conversion_rate": next((c for c in r[1:] if "%" in c), None)})
    return out


def early_retirement(table: list[dict], q: str) -> dict | None:
    """«with 62 instead of 65, how much less per month?»: two rows of the certificate's own table, difference in code."""
    if len(table) < 2:
        return None
    ages = [int(a) for a in re.findall(r"\b(5[5-9]|6\d|70)\b", q or "")]
    by = {r["age"]: r for r in table}
    asked = [a for a in ages if a in by]
    if not asked:
        return None
    base_age = 65 if 65 in by else max(by)
    other = next((a for a in asked if a != base_age), None)
    if other is None:
        return None
    if len(asked) >= 2 and asked[1] != other and asked[1] in by:
        base_age = asked[1]
    a, b = by[other], by[base_age]
    dy = r2(b["pension_per_year"] - a["pension_per_year"])
    dm = r2(dy / 12)
    calc = {"age": other, "pension_per_year": a["pension_per_year"], "pension_per_month": r2(a["pension_per_year"] / 12),
            "compared_with_age": base_age, "compared_pension_per_year": b["pension_per_year"],
            "compared_pension_per_month": r2(b["pension_per_year"] / 12), "difference_per_year": dy, "difference_per_month": dm}
    less = dy > 0
    verdict = (f"Retiring at {other} instead of {base_age}, the certificate projects a pension of CHF {_chf(a['pension_per_year'])} per year "
               f"(CHF {_chf(calc['pension_per_month'])} per month) instead of CHF {_chf(b['pension_per_year'])} (CHF {_chf(calc['compared_pension_per_month'])} per month): "
               f"CHF {_chf(abs(dm))} {'less' if less else 'more'} per month, CHF {_chf(abs(dy))} per year"
               + (f", with savings of CHF {_chf(a['savings'])} instead of CHF {_chf(b['savings'])}" if a.get("savings") and b.get("savings") else "")
               + (f" and a conversion rate of {a['conversion_rate']} instead of {b['conversion_rate']}" if a.get("conversion_rate") and b.get("conversion_rate") else "")
               + ". This is the fund's projection at today's salary and interest, not guaranteed.")
    return {"verdict": verdict, "keys": [f"{abs(dm):.2f}"], "calc": calc}


def pension(text: str, led, q: str) -> dict:
    t = " ".join(text.split())
    ret = row(text, r"^65$")
    retm = money(ret[1:]) if ret else []
    entry = re.search(r"Eintritt in die (?:Pensionskasse|Vorsorgeeinrichtung)\s*(\d\d\.\d\d\.\d{4})", t)
    contrib = row(text, r"^Beitrag monatlich")
    cm = money(contrib[1:]) if contrib else []
    sav = row(text, r"^Sparbeitrag")
    f = {"age_today": _age(led), "joined_fund": entry[1] if entry else None,
         "annual_salary": _last(text, r"^Massgebender Jahreslohn"), "coordination_deduction": _last(text, r"^Koordinationsabzug"),
         "insured_salary": _last(text, r"^Versicherter Lohn"),
         "retirement_savings_today": _last(text, r"^Aktuelles Altersguthaben"),
         "projected_savings_at_65_with_interest": _last(text, r"^Hochgerechnet\w*(?: Altersguthaben)? mit Zins"),
         "retirement_date": fmt(ddate(" ".join(ret))) if ret else None,
         "projected_pension_per_year_at_65": retm[1] if len(retm) > 1 else None,
         "disability_pension_per_year": _last(text, r"^Invalidenrente"),
         "spouse_pension_per_year": _last(text, r"^Ehegatten"), "partner_pension_per_year": _last(text, r"Lebenspartnerrente"),
         "orphan_pension_per_child_per_year": _last(text, r"^Waisenrente"),
         "death_capital": _last(text, r"Todesfallkapital"),
         "your_contribution_per_month": cm[2] if len(cm) > 2 else None, "employer_contribution_per_month": cm[1] if len(cm) > 2 else None,
         "savings_contribution_pct_of_insured_salary": float(re.search(r"([\d.]+)\s*%", sav[0])[1]) if sav and re.search(r"([\d.]+)\s*%", sav[0]) else None,
         "max_voluntary_buy_in": _last(text, r"Maximal möglicher Einkauf"),
         "vested_benefit_if_you_change_job": _last(text, r"^Austrittsleistung")}
    m = re.search(r"Verzinsung[^:]*:\s*obligatorisch ([\d.]+) %, überobligatorisch ([\d.]+) %", t)
    if m:
        f["interest_on_savings_pct"] = {"mandatory": float(m[1]), "above_mandatory": float(m[2])}
    cond = next((re.sub(r"^[¹1]\s*", "", ln.strip()) for ln in text.splitlines()
                 if "lebenspartner" in ln.lower() and " nur" in ln.lower() and not ln.strip().startswith("|")), "")
    partner = {"pension_per_year": f["partner_pension_per_year"],
               "condition_written_report_during_lifetime": bool(re.search(r"schriftlich", cond)),
               "condition_text_in_document": cond[:400] or None}
    yrs = re.search(r"mindestens (\d+) Jahren", cond)
    if yrs:
        partner["condition_living_together_min_years"] = int(yrs[1])
    if re.search(r"gemeinsames Kind", cond):
        partner["or_condition"] = "a common child"
    if re.search(r"Meldung liegt uns nicht vor", t):
        partner["report_received_by_fund"] = False
    ben = row(text, r"Begünstigtenordnung")
    if ben:
        partner["beneficiary_order_on_file"] = not re.search(r"nein", " ".join(ben[1:]), re.I)
    if re.search(r"Ohne Anspruch wird das Altersguthaben", t):
        partner["without_entitlement"] = "the retirement savings are paid out as a death capital according to the order of beneficiaries"
    pname = (led.customer or {}).get("partner_name")
    if pname:
        partner["partner_in_profile"] = pname.split("(")[0].strip()
    f["partner_benefit"] = partner
    # cross-check: the employee contribution on the certificate vs the pension-fund deduction on the payslip
    ck = {}
    ps = _doc_text(led, "payslip")
    if ps and f["your_contribution_per_month"]:
        r_ = row(ps, r"Pensionskasse")
        d = [x for x in (money(r_[1:]) if r_ else []) if x < 0]
        if d:
            ck["payslip_pension_deduction"] = -d[0]
            ck["matches_certificate"] = abs(-d[0] - f["your_contribution_per_month"]) < 0.011
    explain = ["Insured salary = annual salary minus the coordination deduction; contributions and benefits are based on it.",
               "Retirement savings (Altersguthaben) are your own savings in the fund; they grow with contributions and interest and move with you to a new employer (vested benefit).",
               "The projection to 65 assumes today's salary and interest rate; it is not guaranteed.",
               "Disability, spouse/partner and orphan pensions are paid per year if you become disabled or die before retirement.",
               "Voluntary buy-in: extra payments are possible up to the amount shown; the certificate notes they are usually tax-deductible and cannot be withdrawn as a lump sum for 3 years."]
    ql = q.lower()
    table = pension_by_age(text)
    if table:
        f["projected_pension_by_retirement_age"] = table
    early = early_retirement(table, q)
    if early:
        out = {"facts": f, "verdict": early["verdict"], "verdict_keys": early["keys"], "early_retirement": early["calc"],
               "note": "Projection of the certificate (today's salary and interest, not guaranteed); the pension fund's regulations are binding. No advice.",
               "_table": ("Projected pension by retirement age", [{"item": f"Age {r['age']} ({r['date']})", "amount": r["pension_per_year"],
                                                                  "per_month": r2(r["pension_per_year"] / 12)} for r in table], [])}
        return out
    if re.search(r"partner|girlfriend|boyfriend|wife|husband|freundin|freund|ehefrau|ehemann|lebenspartner|concubin|compagn|happens to me|if i die|death|tod\b|stirb|stirbt|décès|morte", ql) and f["partner_pension_per_year"]:
        who = partner.get("partner_in_profile") or "your partner"
        verdict = (f"Not automatically: the certificate lists a partner's pension of CHF {_chf(f['partner_pension_per_year'])} per year, but {who} only gets it "
                   "if the partnership was reported to the pension fund in writing during your lifetime and the regulations' conditions are met"
                   + (f" (e.g. living together without interruption for at least {yrs[1]} years, or a common child)" if yrs else "") + ".")
        if partner.get("report_received_by_fund") is False:
            verdict += " The certificate states that the fund has not received such a report."
        keys = ["not automatically", f"{f['partner_pension_per_year']:.2f}"]
        if partner.get("without_entitlement"):
            verdict += (f" Without an entitlement, the retirement savings (CHF {_chf(f['retirement_savings_today'])} today) are paid out as a death capital "
                        "according to the order of beneficiaries" + ("; no beneficiary order is on file." if partner.get("beneficiary_order_on_file") is False else "."))
    else:
        keys = [f"{x:.2f}" for x in (f["retirement_savings_today"], f["your_contribution_per_month"]) if x is not None]
        verdict = (f"At {f['age_today']}, your pension fund (2nd pillar) savings are CHF {_chf(f['retirement_savings_today'])}"
                   + (f", since you joined on {f['joined_fund']}" if f["joined_fund"] else "") + ". "
                   f"Each month you pay CHF {_chf(f['your_contribution_per_month'])} and your employer CHF {_chf(f['employer_contribution_per_month'])}, "
                   f"on an insured salary of CHF {_chf(f['insured_salary'])} (annual salary CHF {_chf(f['annual_salary'])} minus the coordination deduction of "
                   f"CHF {_chf(-f['coordination_deduction'] if f['coordination_deduction'] else None)}). If you stay until 65 at today's salary, the fund projects "
                   f"CHF {_chf(f['projected_savings_at_65_with_interest'])} in savings and a pension of CHF {_chf(f['projected_pension_per_year_at_65'])} per year (not guaranteed).")
    if re.search(r"buy.?in|einkauf|einkaufen|riscatt|rachat", ql) and f["max_voluntary_buy_in"]:
        verdict = (f"Your certificate allows a voluntary buy-in of up to CHF {_chf(f['max_voluntary_buy_in'])} " + (f"(as of {bi[1]}). " if (bi := re.search(r"Einkauf per (\d\d\.\d\d\.\d{4})", t)) else ". ") +
                   "According to the certificate, buy-ins are usually deductible from taxable income, and benefits from them cannot be withdrawn as a lump sum "
                   "for the next three years. A buy-in raises your retirement savings (and so the projected pension), but the money is tied up until retirement; "
                   "whether it pays off for you depends on your tax situation and how much liquidity you need – the TrustRoom gives no advice on this, "
                   "the pension fund or your advisor can calculate it.")
        keys = [f"{f['max_voluntary_buy_in']:.2f}"]
    out = {"facts": f, "verdict": verdict, "verdict_keys": keys, "explanations": explain,
           "note": "Explanation of the certificate only; the pension fund's regulations are binding. No advice on buy-ins or other products.",
           "_table": ("Pension fund certificate", [
               {"item": "Insured salary", "amount": f["insured_salary"]}, {"item": "Retirement savings today", "amount": f["retirement_savings_today"]},
               {"item": "Your contribution per month", "amount": f["your_contribution_per_month"]},
               {"item": "Projected pension per year at 65", "amount": f["projected_pension_per_year_at_65"]},
               {"item": "Disability pension per year", "amount": f["disability_pension_per_year"]},
               {"item": "Partner's pension per year (conditions)", "amount": f["partner_pension_per_year"]},
               {"item": "Death capital", "amount": f["death_capital"]}], [])}
    if ck:
        out["check"] = ck
    return out


# ------------------------------------------------------------------------------------------- insurance policy
GYM_RX = re.compile(r"fitness|\bgym\b|kletter|boulder|crossfit|yoga|pilates|clever fit|holmes place|sportcenter|training", re.I)


def _cover_rows(text: str) -> dict:
    out = {}
    for r in rows(text):
        if len(r) >= 2 and not money(r[1:]) and re.search(r"%|versichert|max\.|tarif|\+41|unbegrenzt|keiner", r[-1], re.I):
            out[r[0]] = r[-1]
    return out


def _find(cov: dict, rx: str) -> tuple[str, str] | tuple[None, None]:
    return next(((k, v) for k, v in cov.items() if re.search(rx, k, re.I)), (None, None))


def _trip(offer: str | None) -> dict:
    if not offer:
        return {}
    t = " ".join(offer.split())
    m = re.search(r"(\d{1,2})\.\s*-\s*(\d{1,2})\.\s*([A-Za-zäöü]+)\s+(\d{4})", t)
    out = {}
    if m and m[3].lower() in MONTHS:
        mo, y = MONTHS[m[3].lower()], int(m[4])
        a, b = dt.date(y, mo, int(m[1])), dt.date(y, mo, int(m[2]))
        out = {"trip_from": fmt(a), "trip_to": fmt(b), "trip_days": (b - a).days + 1}
    dest = re.search(r"Offerte [\w-]+:\s*([A-ZÄÖÜ][\wäöü]+)", t)
    if dest:
        out["destination"] = dest[1]
    i = offer.find("Reiseabbruchversicherung")
    if i >= 0:
        p = re.search(r"\b(\d{1,3}(?:'\d{3})*\.\d{2})\b", offer[i:i + 400])
        if p:
            out["optional_cancellation_insurance_total_for_2_persons_chf"] = num(p[1])
            out["optional_cancellation_insurance_covers"] = "cancellation and trip interruption; one price for both travellers together, not per person"
    s = re.search(r"Annullationskosten pro Person:\s*(.+?)\.(?:\s|$)", t)
    if s:
        en = s[1]
        for a_, b_ in (("vor Abreise", "before departure"), ("bis ", "up to "), ("ab ", "from "), ("Tage", "days"),
                       ("des Arrangementpreises", "of the package price")):
            en = en.replace(a_, b_)
        out["cancellation_costs_per_person_without_insurance"] = en
    return out


def _travel_cover(text: str, led, q: str) -> dict:
    cov = _cover_rows(text)
    f = {}
    k, v = _find(cov, r"notfallbehandlung im ausland")
    if k:
        w = re.search(r"bis (\d+) Wochen", k)
        f["emergency_treatment_abroad"] = {"covered": v, "condition": k, **({"max_weeks": int(w[1])} if w else {})}
    k2, v2 = _find(cov, r"rettung|rücktransport")
    if k2:
        cap = re.search(r"max\. CHF ([\d']+)", v2)
        f["rescue_and_repatriation"] = {"covered": v2, **({"max_per_event": num(cap[1])} if cap else {})}
    k3, v3 = _find(cov, r"^notfall im ausland$")
    if k3:
        f["hospital_abroad_semi_private"] = v3
    k4, v4 = _find(cov, r"annullation|reiseabbruch")
    cancel_covered = None
    if k4:
        cancel_covered = not re.search(r"nicht versichert", v4, re.I)
        f["trip_cancellation_or_interruption"] = "insured: " + v4 if cancel_covered else "not insured by this policy"
    k5, v5 = _find(cov, r"notruf")
    if k5:
        f["emergency_hotline_abroad"] = v5
    k6, v6 = _find(cov, r"impfung")
    if k6:
        f["travel_vaccinations"] = v6
    trip = _trip(_doc_text(led, "travel_offer"))
    f.update(trip)
    ea = f.get("emergency_treatment_abroad", {})
    parts = []
    if ea:
        parts.append("If you fall ill abroad, emergency treatment is covered 100 %, outpatient and inpatient, worldwide and without limit"
                     + (f", for holidays of up to {ea['max_weeks']} weeks" if ea.get("max_weeks") else "")
                     + (f"; your trip {trip['trip_from']}–{trip['trip_to']} lasts {trip['trip_days']} days" if trip.get("trip_days") else "") + ".")
    if f.get("rescue_and_repatriation", {}).get("max_per_event"):
        parts.append(f"Rescue and repatriation to Switzerland: 100 %, up to CHF {_chf(f['rescue_and_repatriation']['max_per_event'])} per event.")
    if cancel_covered is False:
        parts.append("Trip cancellation and trip interruption are not insured by this policy.")
    if trip.get("optional_cancellation_insurance_total_for_2_persons_chf"):
        parts.append(f"The travel offer lists an optional cancellation and interruption insurance for CHF {_chf(trip['optional_cancellation_insurance_total_for_2_persons_chf'])} for both travellers together (not per person)"
                     + (f"; without it, cancellation costs per person are: {trip['cancellation_costs_per_person_without_insurance']}." if trip.get("cancellation_costs_per_person_without_insurance") else "."))
    keys = (["100 %"] if ea else []) + (["not insured"] if cancel_covered is False else []) \
        + ([f"{trip['optional_cancellation_insurance_total_for_2_persons_chf']:.2f}"] if trip.get("optional_cancellation_insurance_total_for_2_persons_chf") else [])
    return {"facts": f, "verdict": " ".join(parts) or None, "verdict_keys": keys,
            "note": "Facts from the policy and the travel offer only; whether to buy extra insurance is your decision (no recommendation).",
            "_table": ("Travel cover", [{"item": "Emergency treatment abroad", "cover": (ea or {}).get("covered")},
                                        {"item": "Rescue / repatriation", "cover": v2},
                                        {"item": "Trip cancellation / interruption", "cover": v4},
                                        {"item": "Optional cancellation insurance (travel offer)",
                                         "cover": f"CHF {_chf(trip['optional_cancellation_insurance_total_for_2_persons_chf'])}" if trip.get("optional_cancellation_insurance_total_for_2_persons_chf") else None}], [])}


def _premium_change(text: str, base: dict) -> dict:
    """Premium of the previous year vs the new policy year, per line and in total (per month and per year)."""
    old, new = base["monthly_premium_2026"], base["monthly_premium_2027"]
    lines = []
    for r in rows(text):
        m = money(r[1:])
        if len(m) >= 2 and not re.search(r"^total", r[0], re.I):
            lines.append({"item": r[0], "per_month_before": m[-2], "per_month_new": m[-1], "change_per_month": r2(m[-1] - m[-2])})
    diff = r2(new - old)
    f = {**base, "premium_lines": lines, "change_per_month": diff, "change_per_year": r2(diff * 12),
         "total_per_year_before": r2(old * 12), "total_per_year_new": r2(new * 12)}
    word = "more" if diff >= 0 else "less"
    verdict = (f"Your total monthly premium goes from CHF {_chf(old)} to CHF {_chf(new)}: CHF {_chf(abs(diff))} {word} per month, "
               f"that is CHF {_chf(abs(r2(diff * 12)))} {word} per year.")
    if lines:
        verdict += " By insurance: " + "; ".join(f"{x['item']} {'+' if x['change_per_month'] >= 0 else '−'}CHF {_chf(abs(x['change_per_month']))}"
                                                 for x in lines) + " per month."
    return {"facts": f, "verdict": verdict, "verdict_keys": [f"{abs(diff):.2f}"],
            "_table": ("Premium change", [{"item": x["item"], "before": x["per_month_before"], "new": x["per_month_new"],
                                           "change": x["change_per_month"]} for x in lines]
                       + [{"item": "Total per month", "before": old, "new": new, "change": diff},
                          {"item": "Total per year", "before": r2(old * 12), "new": r2(new * 12), "change": r2(diff * 12)}], [])}


def policy(text: str, led, q: str) -> dict:
    t = " ".join(text.split())
    ql = q.lower()
    insurer = (re.search(r"([A-ZÄÖÜ]\w+ Krankenversicherung AG)", t) or [None, None])[1]
    tot = row(text, r"^Total Monatspr")
    tm = money(tot[1:]) if tot else []
    base = {"insurer": insurer, "monthly_premium_2026": tm[0] if len(tm) > 1 else None, "monthly_premium_2027": tm[-1] if tm else None}
    if re.search(r"sick|\bill\b|krank|malad|abroad|ausland|travel|reise|trip|cancel|annul|storn|viaggi|voyage", ql):
        out = _travel_cover(text, led, q)
        out["facts"] = {**base, **out["facts"]}
        return out
    if re.search(r"premium|prämie|praemie|\bprime|premio|(?:cost|kost|cher|costa|more|mehr|increase|erhöh|steig|aument|augment|expensive|teurer)"
                 r".{0,40}(?:next year|nächst|anno prossimo|an prochain|insurance|versicherung|krankenkasse|assicura|assurance)", ql) \
            and not re.search(r"gym|fitness|sport|membership|mitglied|palestra|training|kletter|climb|glasses|brille|vaccin|impf", ql) \
            and base["monthly_premium_2026"] is not None and base["monthly_premium_2027"] is not None:
        return _premium_change(text, base)
    cov = _cover_rows(text)
    k, v = _find(cov, r"fitness|prävention")
    if k and re.search(r"gym|fitness|sport|abo|membership|mitglied|palestra|salle|training|kletter|climb", ql):
        p = re.search(r"(\d+)\s*%", v)
        cap = re.search(r"max\. CHF ([\d']+)", v)
        pc, cp = (int(p[1]) if p else None), (num(cap[1]) if cap else None)
        ins_name = next((ln for ln in re.findall(r"Zusatzversicherung ([\w ]+?\(Stufe \w+\))", t)), None) or "your supplementary insurance"
        year = led.today.year
        gym = [e for e in led.entries if e.amount < 0 and e.date.startswith(str(year)) and e.date <= led.today.isoformat()
               and GYM_RX.search(e.counterparty + " " + e.text)]
        by = {}
        for e in gym:
            g = by.setdefault(e.counterparty or e.text[:40], {"provider": e.counterparty or e.text[:40], "payments": 0, "total": 0.0})
            g["payments"] += 1
            g["total"] = r2(g["total"] + -e.amount)
        paid = r2(sum(-e.amount for e in gym))
        share = r2(paid * pc / 100) if pc else None
        refund = min(share, cp) if share is not None and cp else share
        refunds = [_entry(e) for e in led.entries if e.amount > 0 and insurer and insurer.split()[0].lower() in (e.counterparty + e.text).lower()
                   and e.date >= (led.today - dt.timedelta(days=365)).isoformat()]
        f = {**base, "fitness_rule": {"covered_by": ins_name, "text": f"{k}: {v}", "share_pct": pc, "max_per_calendar_year": cp},
             "gym_payments_this_year": list(by.values()), "gym_paid_this_year": paid, "share_of_that": share,
             "refund_possible_this_year": refund,
             "insurer_credits_last_12_months": refunds or None,
             "note_credits": "The booking texts of these credits do not say what they reimbursed." if refunds else None}
        verdict = (f"Yes, partly: {ins_name} pays {pc} % of the costs of recognised fitness centres and courses, at most CHF {_chf(cp)} per calendar year. "
                   f"In {year} you paid CHF {_chf(paid)} to " + ", ".join(f"{g['provider']} ({g['payments']} payment{'s' if g['payments'] != 1 else ''})" for g in by.values())
                   + (f"; {pc} % of that is CHF {_chf(share)}, so the maximum of CHF {_chf(cp)} applies." if share and cp and share > cp
                      else f"; {pc} % of that is CHF {_chf(share)}.")
                   + f" Whether a centre is recognised and how to claim is decided by {insurer or 'the insurer'}.") if by else \
            (f"{ins_name} pays {pc} % of recognised fitness costs, at most CHF {_chf(cp)} per calendar year; no gym payments were found in your account this year.")
        return {"facts": f, "verdict": verdict, "verdict_keys": [x for x in (f"{pc} %" if pc else None, f"{cp:.2f}" if cp else None) if x],
                "_table": ("Fitness contribution", [{"item": g["provider"], "amount": g["total"]} for g in by.values()]
                           + [{"item": f"{pc} % of it", "amount": share}, {"item": "Maximum per year", "amount": cp},
                              {"item": "Possible refund", "amount": refund}], gym)}
    return {"facts": {**base, "cover": cov}, "verdict": None}


# ------------------------------------------------------------------------------------------- travel offer
def travel(text: str, led, q: str) -> dict:
    ql = q.lower()
    if re.search(r"sick|\bill\b|krank|malad|covered|versichert|cancel|annul|storn", ql) and _doc_text(led, "insurance_policy"):
        return _travel_cover(_doc_text(led, "insurance_policy"), led, q)
    t = " ".join(text.split())
    trip = _trip(text)
    total = _last(text, r"^Total Arrangement")
    persons = re.search(r"Total Arrangement für (\d+) Personen", t)
    extra = _last(text, r"^Verpflegung")
    dep = re.search(r"Anzahlung (\d+) % \(CHF ([\d'.]+)\)", t)
    rest = re.search(r"Restzahlung \(CHF ([\d'.]+)\) bis spätestens (\d\d\.\d\d\.\d{4})", t)
    valid = re.search(r"Gültigkeit dieser Offerte: bis (\d\d\.\d\d\.\d{4})", t)
    fx = re.search(r"Kursänderung von mehr als\s*-?\s*(\d+) %", t)
    share = 0.5 if re.search(r"half|hälfte|halb|metà|moitié|50 ?%|split|teilen", ql) else 1.0
    savs = [a for a in led.accounts if a.get("type") == "savings"]
    def _named(a):   # «nur vom Sparkonto Rücklagen»: the account the customer names wins
        ws = [w for w in re.findall(r"[a-zäöüéè]{4,}", (a.get("name") or "").lower()) if w not in ("sparkonto", "konto", "account", "savings", "conto", "compte")]
        return bool(ws) and all(w in ql for w in ws)
    acc = next((a for a in led.accounts if _named(a)), None) or next((a for a in savs if re.search(r"reise|travel|trip|ferien|urlaub|holiday|vacanz|vacances|viaggio|voyage", str(a.get("savings_goal") or ""), re.I)), None) \
        or next((a for a in savs if re.search(r"langfrist|long", a["name"], re.I)), None) or (max(savs, key=lambda a: a["current_balance_chf"]) if savs else None)
    f = {**trip, "package_total": total, "persons": int(persons[1]) if persons else None, "not_included_estimate": extra,
         "deposit": {"pct": int(dep[1]), "amount": num(dep[2]), "when": "within 10 days after booking confirmation"} if dep else None,
         "balance_payment": {"amount": num(rest[1]), "due": rest[2]} if rest else None, "offer_valid_until": valid[1] if valid else None,
         "price_may_change_if_exchange_rate_moves_more_than_pct": int(fx[1]) if fx else None}
    if total:
        f["your_share_pct"] = int(share * 100)
        f["your_share_package"] = r2(total * share)
        if extra:
            f["your_share_incl_estimated_extras"] = r2((total + extra) * share)
    verdict = None
    if acc and total:
        need = f.get("your_share_incl_estimated_extras") or f["your_share_package"]
        bal = acc["current_balance_chf"]
        f["savings_account"] = {"name": acc["name"], "balance": bal, "goal": acc.get("savings_goal")}
        so = next((s for s in led.standing_orders if s.get("credit_account_id") == acc["account_id"]), None)
        if so:
            f["savings_account"]["monthly_standing_order"] = so["amount"]
        f["remaining_after_your_share"] = r2(bal - need)
        # the other person's name only if the customer said it («if <name> pays half»), never a name from the data
        nm = re.search(r"\b([A-ZÄÖÜ][a-zäöüéè]+)\s+(?:pays|zahlt|paga|paie)\b", q or "")
        other = nm.group(1) if nm else "the other person"
        who = (f"if {other} pays half" if nm else "if the cost is split in half") if share < 1 else ""
        verdict = ((f"Yes, by the numbers: {who + ', ' if who else ''}your share is CHF {_chf(f['your_share_package'])} of the CHF {_chf(total)} package"
                    + (f" for {f['persons']} persons" if f["persons"] else "")
                    + (f", or CHF {_chf(need)} including {'half of ' if share < 1 else ''}the estimated CHF {_chf(extra)} for meals, entrance fees and local transport" if extra else "")
                    + f". Your account «{acc['name']}» holds CHF {_chf(bal)}, so CHF {_chf(f['remaining_after_your_share'])} would remain.")
                   if bal >= need else
                   f"Not fully: your share is CHF {_chf(need)}, your account «{acc['name']}» holds CHF {_chf(bal)}; CHF {_chf(r2(need - bal))} are missing.")
        if share >= 1 and f["deposit"] and f["balance_payment"]:
            verdict += (f" Payment schedule: deposit CHF {_chf(f['deposit']['amount'])} ({f['deposit']['pct']} %) within 10 days of booking, "
                        f"the rest CHF {_chf(f['balance_payment']['amount'])} by {f['balance_payment']['due']}.")
        if share < 1 and f["deposit"] and f["balance_payment"]:
            verdict += (f" If you pay the whole package first and {other} pays you back: deposit CHF {_chf(f['deposit']['amount'])} within 10 days of booking, "
                        f"the rest CHF {_chf(f['balance_payment']['amount'])} by {f['balance_payment']['due']}.")
    keys = []
    if verdict and acc and total:
        keys = ["^yes" if verdict.startswith("Yes") else "^not", f"{f['your_share_package']:.2f}"]
    return {"facts": f, "verdict": verdict, "verdict_keys": keys,
            "note": "The other person's share is not visible in your account; the not-included costs are the agency's estimate.",
            "_table": ("Trip cost and savings", [{"item": "Package total", "amount": total}, {"item": "Your share of the package", "amount": f.get("your_share_package")},
                                                 {"item": "Your share incl. estimated extras", "amount": f.get("your_share_incl_estimated_extras")},
                                                 {"item": (acc or {}).get("name", "Savings"), "amount": (acc or {}).get("current_balance_chf")},
                                                 {"item": "Remaining after your share", "amount": f.get("remaining_after_your_share")}], [])}


# ------------------------------------------------------------------------------------------- rent vs salary, deposit
def _rent_share(led, rent_text: str | None, pay_text: str | None) -> dict:
    gross_rent = amt(rent_text, r"Bruttomietzins") if rent_text else None
    net_rent = amt(rent_text, r"Nettomietzins") if rent_text else None
    charges = amt(rent_text, r"Akontozahlung|Nebenkosten") if rent_text else None
    rent_bk = [e for e in __import__("trustroom.assistant.resolver", fromlist=["x"]).rent_bookings(led)   # the recurring rent, never a one-off invoice
               if e.date >= (led.today - dt.timedelta(days=100)).isoformat() and (not gross_rent or abs(-e.amount - gross_rent) < 0.011)]
    if gross_rent is None and rent_bk:
        gross_rent = -rent_bk[-1].amount
    gross = net = payout = None
    n_sal = 12
    if pay_text:
        gross, net, payout = amt(pay_text, r"^Bruttolohn"), amt(pay_text, r"^Nettolohn"), amt(pay_text, r"^Auszahlung$")
        m = re.search(r"(\d+) Auszahlungen", pay_text)
        n_sal = int(m[1]) if m else 12
    sal = [e for e in led.entries if e.type == "salary" and e.amount > 0 and e.date <= led.today.isoformat()]
    if net is None and sal:
        net = sal[-1].amount
    f = {"gross_rent_per_month": gross_rent, "net_rent": net_rent, "service_charges": charges, "net_salary_per_month": net,
         "gross_salary_per_month": gross, "salaries_per_year": n_sal,
         "rent_payments_last_3_months": [_entry(e) for e in rent_bk[-3:]] or None,
         "salary_credit": _entry(sal[-1]) if sal else None}
    if gross_rent and net:
        f["rent_share_of_net_salary_pct"] = round(gross_rent / net * 100, 1)
        f["yearly_rent"] = r2(gross_rent * 12)
        f["yearly_net_salary_13x"] = r2(net * n_sal)
        f["rent_share_of_yearly_net_pct"] = round(gross_rent * 12 / (net * n_sal) * 100, 1)
    if gross_rent and gross:
        f["rent_share_of_gross_salary_pct"] = round(gross_rent / gross * 100, 1)
    verdict = None
    if "rent_share_of_net_salary_pct" in f:
        verdict = (f"Your rent of CHF {_chf(gross_rent)} per month"
                   + (f" (net rent CHF {_chf(net_rent)} + CHF {_chf(charges)} service charges)" if net_rent and charges else "")
                   + f" is {f['rent_share_of_net_salary_pct']} % of your net salary of CHF {_chf(net)}"
                   + (f" ({f['rent_share_of_gross_salary_pct']} % of your gross salary of CHF {_chf(gross)})" if gross else "") + "."
                   + (f" Over the year, with {n_sal} salaries, it is {f['rent_share_of_yearly_net_pct']} % (CHF {_chf(f['yearly_rent'])} of CHF {_chf(f['yearly_net_salary_13x'])})." if n_sal != 12 else ""))
    return {"facts": f, "verdict": verdict, "note": "Neutral figures only: no judgement whether the rent is too high and no budget advice.",
            "_table": ("Rent and salary", [{"item": "Gross rent per month", "amount": gross_rent}, {"item": "Net salary per month", "amount": net},
                                           {"item": "Share of net salary", "pct": f.get("rent_share_of_net_salary_pct")},
                                           {"item": "Share of gross salary", "pct": f.get("rent_share_of_gross_salary_pct")}],
                       rent_bk[-3:] + sal[-1:])}


def _deposit(text: str, led, f: dict) -> dict:
    t = " ".join(text.split())
    dep, prem = f.get("deposit"), f.get("deposit_insurance_premium_year")
    ins = (re.search(r"Mietkautionsversicherung \(([^,]+),", t) or [None, None])[1]
    key = (ins or "kaution").split()[0].lower()
    paid = [e for e in led.entries if e.amount < 0 and key in (e.counterparty + " " + e.text).lower() and e.date <= led.today.isoformat()]
    g = {"deposit_amount": dep, "deposit_insurer": ins, "premium_per_year": prem, "premium_refundable": not re.search(r"nicht rückerstattbar", t),
         "premiums_found_in_account": [_entry(e) for e in paid] or None, "premiums_paid_so_far": r2(sum(-e.amount for e in paid)),
         "if_landlord_has_claims": "the insurer pays the landlord and then claims the amount back from you" if re.search(r"fordert die Beträge anschliessend", t) else None,
         "normal_deposit": "paid once into a blocked rent-deposit account in your name; the money stays yours and is returned at the end of the tenancy unless the landlord has claims"}
    if dep and prem:
        k = -(-dep // prem)
        g["years_until_premiums_exceed_deposit"] = int(k)
        g["premiums_after_that_many_years"] = r2(k * prem)
    verdict = None
    if dep and prem:
        verdict = (f"The rent deposit insurance costs you CHF {_chf(prem)} per year and the premium is not refunded; your account shows {len(paid)} premium payment"
                   f"{'s' if len(paid) != 1 else ''} to {ins or 'the insurer'}, CHF {_chf(g['premiums_paid_so_far'])} in total. A normal deposit would be CHF {_chf(dep)} "
                   f"(3 net monthly rents), paid once into a blocked account in your name and returned at the end of the tenancy. "
                   f"After {g['years_until_premiums_exceed_deposit']} years the premiums paid (CHF {_chf(g['premiums_after_that_many_years'])}) would be more than the deposit amount.")
    return {"facts": g, "verdict": verdict, "note": "Neutral comparison; which option suits you is your decision.",
            "_table": ("Deposit insurance vs. deposit", [{"item": "Normal deposit (once, returned)", "amount": dep},
                                                         {"item": "Insurance premium per year", "amount": prem},
                                                         {"item": "Premiums paid so far", "amount": g["premiums_paid_so_far"]}], paid)}


# ------------------------------------------------------------------------------------------- reminder: can I pay this month?
def _month_budget(led, f: dict) -> dict:
    from trustroom.banking import analytics as A
    main = led.main_account()
    bal = main.get("current_balance_chf", main.get("balance"))
    aid, today = main["account_id"], led.today
    mend = month_end(today.year, today.month)
    def due(u):
        return dt.date.fromisoformat(u["due_date"])
    up = [u for u in led.upcoming if u["debit_account_id"] == aid]
    now = [u for u in up if today <= due(u) <= mend]
    if f.get("total_due") and not any(abs(float(u.get("amount_chf") or u["amount"]) - f["total_due"]) < 0.011 for u in now):
        now.append({"due_date": (ddate(f.get("due_date")) or mend).isoformat(), "payee_name": f.get("creditor") or "Reminder", "amount": f["total_due"]})
    sal = [e for e in led.entries if e.type == "salary" and e.account == aid and e.amount > 0]
    nxt = add_months(dt.date.fromisoformat(sal[-1].date), 1) if sal else add_months(today, 1)
    later = [u for u in up if mend < due(u) < nxt]
    amt_ = lambda u: float(u.get("amount_chf") or u["amount"])
    s_now, s_later = r2(sum(amt_(u) for u in now)), r2(sum(amt_(u) for u in later))
    left = r2(bal - s_now)
    protected = [a["name"] for a in led.accounts if re.search(r"jugend|junior|kind|youth|child|enfant|bambin", a["name"], re.I)]
    b = {"everyday_account": main["name"], "balance_today": bal, "due_this_month": [{"date": fmt(due(u)), "to": u["payee_name"], "amount": amt_(u)} for u in now],
         "total_due_this_month": s_now, "left_after_this_month": left, "next_salary_expected_around": fmt(nxt),
         "further_scheduled_until_next_salary": s_later, "left_before_everyday_spending_until_salary": r2(left - s_later),
         "accounts_not_used": protected or None, "emergency_fund": next((a["current_balance_chf"] for a in led.accounts if re.search(r"notgroschen|emergency|reserve", a["name"], re.I)), None)}
    miss = A.missing_income(led)
    if miss:
        b["income_not_arrived_this_month"] = [{"from": m["source"], "usual_amount": m["usual_amount"], "last_received": m["last_received"]} for m in miss]
        txt = " ".join(e.text for e in led.entries if e.id in set(miss[0].get("ids") or [])).lower()
        if re.search(r"unterhalt|alimente|child support|kinderalimente", txt):
            b["income_not_arrived_this_month"][0]["what"] = "child support"
    try:
        fc = A.liquidity_forecast(led, max(1, (nxt - today).days))
        b["average_daily_spending_90d"] = fc["daily_spending_average_90d"]
        if fc.get("first_negative"):
            b["could_get_tight_around"] = fmt(dt.date.fromisoformat(fc["first_negative"]["date"]))
    except Exception:
        pass
    excl = f" — without touching {protected[0]}" if protected else ""
    if left >= 0:
        v = (f"Yes: your {main['name']} has CHF {_chf(bal)}. The payments due this month, "
             + ", ".join(f"{u['payee_name'].split(',')[0]} CHF {_chf(amt_(u))} ({fmt(due(u))})" for u in now)
             + f", come to CHF {_chf(s_now)} and leave CHF {_chf(left)}{excl}.")
    else:
        v = f"Not fully: the payments due this month come to CHF {_chf(s_now)}, your {main['name']} has CHF {_chf(bal)}; CHF {_chf(-left)} are missing{excl}."
    v += (f" Until your next salary (expected around {fmt(nxt)}) further scheduled payments of CHF {_chf(s_later)} are due, "
          f"which would leave CHF {_chf(b['left_before_everyday_spending_until_salary'])} for everyday costs.")
    if miss:
        what = b["income_not_arrived_this_month"][0].get("what")
        v += (f" The {what} from {miss[0]['source']}" if what else f" The regular payment from {miss[0]['source']}") + \
            f" (usually CHF {_chf(miss[0]['usual_amount'])}) has not arrived yet this month and is not counted."
    if b.get("could_get_tight_around"):
        v += f" With your usual everyday spending of about CHF {_chf(b['average_daily_spending_90d'])} a day, it could get tight around {b['could_get_tight_around']}."
    io = f.get("instalments_offered_by_creditor")
    if io:
        v += (f" The practice also offers {io['count']} monthly instalments of CHF {_chf(io['per_instalment'])}"
              + (" without extra fees" if io["without_extra_fees"] else "") + (f" if you contact them by {f['due_date']}." if f.get("due_date") else "."))
    return {"budget": b, "verdict": v}


# ------------------------------------------------------------------------------------------- mortgage framework agreement
def _quarter_end(d: dt.date) -> dt.date:
    m = ((d.month - 1) // 3 + 1) * 3
    return month_end(d.year, m)


def _repay(led, offer: str | None, contract: str | None) -> dict:
    f, src = {}, (offer or "") + "\n" + (contract or "")
    t = " ".join(src.split())
    head = re.search(r"Tranche ([\d.-]+) · Festhypothek[^·]*· CHF ([\d']+) · ([\d.]+) % · fällig am (\d\d\.\d\d\.\d{4})", t)
    if head:
        f.update({"tranche": head[1], "amount": num(head[2]), "rate_pct": float(head[3]), "maturity": head[4]})
    f["at_maturity"] = ("Full or partial repayment without costs." if re.search(r"ganz oder teilweise ohne Kosten zurück", t) else None)
    if re.search(r"Vorfälligkeitsentschädigung", t):
        f["before_maturity"] = "Prepayment penalty: the bank's interest loss for the remaining term (difference between contract rate and reinvestment rate), framework agreement section 6."
    sp = re.search(r"Aufteilung auf mehrere Laufzeiten ist ab CHF ([\d']+) pro Tranche", t)
    if sp:
        f["split_min_per_tranche"] = num(sp[1])
    dl = re.search(r"Entscheid bis spätestens (\d{1,2})\. (\w+) (\d{4})", t) or re.search(r"bis zum (\d\d\.\d\d\.\d{4}) keine Rückmeldung", t)
    if dl:
        f["tell_the_bank_by"] = dl[1] if dl.lastindex == 1 else fmt(dt.date(int(dl[3]), MONTHS.get(dl[2].lower(), 12), int(dl[1])))
    if re.search(r"Liquiditätsreserve", t):
        f["bank_points_out"] = "keep a liquidity reserve; a lower mortgage also lowers the debt-interest tax deduction"
    vol = re.search(r"Freiwillige Teilrückzahlungen der SARON-Hypothek sind auf jedes Quartalsende ohne Kosten möglich \(mind\. CHF ([\d']+), Ankündigung (\d+) Tage", t)
    if vol:
        f["saron_tranche_voluntary_repayment"] = {"when": "any quarter end, no costs", "min": num(vol[1]), "notice_days": int(vol[2])}
    per = []
    for r in rows(offer or ""):
        if re.search(r"hypothek", r[0], re.I) and money(r[1:]) and not re.match(r"^\d{4}-", r[0]):
            rc = next((c for c in r[1:] if "%" in c), "")
            p = pct([rc]) if "saron" not in rc.lower() else None
            if "saron" in rc.lower():
                mg = re.search(r"\+ ([\d.]+)", rc)
                p = float(mg[1]) if mg else None
            if p is not None:
                per.append({"option": r[0], "interest_saved_per_year_per_10000": r2(10000 * p / 100)})
    if per:
        f["interest_saved_per_10000_repaid"] = per
    lo, hi = (min(x["interest_saved_per_year_per_10000"] for x in per), max(x["interest_saved_per_year_per_10000"] for x in per)) if per else (None, None)
    v = None
    if f.get("at_maturity") and f.get("maturity"):
        v = (f"Yes: when tranche {f['tranche']} matures on {f['maturity']}, you can pay back all or part of the CHF {_chf(f['amount'])} without costs"
             + (f"; tell the bank by {f['tell_the_bank_by']}" if f.get("tell_the_bank_by") else "") + ".")
        if f.get("before_maturity"):
            v += " Paying back before maturity would cost a prepayment penalty equal to the bank's interest loss for the remaining term."
        if per:
            v += f" Every CHF 10'000.00 paid back lowers the interest by CHF {_chf(lo)} to CHF {_chf(hi)} per year, depending on the option you choose for the rest."
        if f.get("split_min_per_tranche"):
            v += f" If you split the rest over several terms, each tranche must be at least CHF {_chf(f['split_min_per_tranche'])}."
    return {"facts": f, "verdict": v,
            "note": "Facts from the offer and the framework agreement; whether to repay is your decision with your mortgage adviser.",
            "_table": ("Interest saved per CHF 10'000 repaid", [{"item": x["option"], "amount": x["interest_saved_per_year_per_10000"]} for x in per], [])}


def mortgage(text: str, led, q: str) -> dict:
    t = " ".join(text.split())
    ql = q.lower()
    if re.search(r"part|teil|matur|fällig|scaden|échéan", ql) and re.search(r"pay back|repay|zurück|rimbors|rembours", ql):
        return _repay(led, _doc_text(led, "renewal_offer"), text)
    tranches = [{"tranche": r[0], "product": r[1], "amount": money(r[2:])[0] if money(r[2:]) else None, "maturity": (r[4] if len(r) > 4 else None), "rate": r[-1]}
                for r in rows(text) if re.fullmatch(r"\d{4}-\d{4}\.\d{2}", r[0])]
    lv = re.search(r"Belehnungswert CHF ([\d']+)", t)
    lending = num(lv[1]) if lv else None
    loans = [x for x in (led.loans or []) if x.get("loan_type") == "mortgage"]
    now = r2(sum(float(x["balance"]) for x in loans)) if loans else (sum(x["amount"] or 0 for x in tranches) or None)
    orig = r2(sum(float(x["original_amount"]) for x in loans)) if loans else None
    am = [e for e in led.entries if e.type == "loan_amortisation" and e.date <= led.today.isoformat()]
    if re.search(r"afford|tragbar|rules|regeln|regole|règles|sostenib|supportab|leisten", ql):
        ir = re.search(r"kalkulatorischen Zinssatz von ([\d.]+) %", t)
        nk = re.search(r"Nebenkosten von ([\d.]+) % des Belehnungswerts", t)
        a_y = re.search(r"\(CHF ([\d']+) pro Jahr\)", t)
        y2019 = re.search(r"betrug die Tragbarkeit ([\d.]+) % \(Haushaltseinkommen CHF ([\d']+)\)", t)
        c = led.customer or {}
        own = float(c.get("gross_salary_chf") or 0) or None
        pm = re.search(r"CHF ([\d']+) brutto", str(c.get("partner_name") or ""))
        partner = num(pm[1]) if pm else None
        house = r2((own or 0) + (partner or 0)) or None
        f = {"rule_in_contract": "imputed interest + running costs of the lending value + agreed amortisation must not exceed one third of the household's sustainable gross income (section 7)",
             "imputed_rate_pct": float(ir[1]) if ir else None, "running_costs_pct_of_lending_value": float(nk[1]) if nk else None,
             "mortgage_today": now, "lending_value": lending, "amortisation_per_year": num(a_y[1]) if a_y else None}
        if f["imputed_rate_pct"] and now:
            f["imputed_interest"] = r2(now * f["imputed_rate_pct"] / 100)
        if f["running_costs_pct_of_lending_value"] and lending:
            f["running_costs"] = r2(lending * f["running_costs_pct_of_lending_value"] / 100)
        f["imputed_costs_per_year"] = r2((f.get("imputed_interest") or 0) + (f.get("running_costs") or 0) + (f["amortisation_per_year"] or 0))
        f["gross_income_used"] = {"you": own, "partner_approx": partner, "household": house, "source": "gross salaries in your customer profile"}
        sal12 = [e for e in led.entries if e.type == "salary" and e.amount > 0 and e.date > (led.today - dt.timedelta(days=365)).isoformat()]
        f["your_salary_credits_last_12_months_net"] = r2(sum(e.amount for e in sal12))
        f["note_income"] = "Your account shows net salary credits (after deductions, incl. child allowances); the rule uses gross income."
        if y2019:
            f["at_signing_2019"] = {"ratio_pct": float(y2019[1]), "household_income": num(y2019[2])}
        if re.search(r"keine neue Tragbarkeitsprüfung nötig", _doc_text(led, "renewal_offer") or ""):
            f["renewal_offer_says"] = "If amount and securities stay the same, usually no new affordability check is needed for the renewal; the bank reserves the right to check."
        v = None
        if house and f["imputed_costs_per_year"]:
            f["ratio_pct"] = round(f["imputed_costs_per_year"] / house * 100, 1)
            f["one_third_limit"] = r2(house / 3)
            ok = f["imputed_costs_per_year"] <= f["one_third_limit"]
            v = (f"By the rule in section 7 of your framework agreement, {'yes' if ok else 'no'}: the imputed costs are CHF {_chf(f['imputed_costs_per_year'])} per year "
                 f"({f['imputed_rate_pct']} % imputed interest on CHF {_chf(now)} = CHF {_chf(f.get('imputed_interest'))}, running costs {f['running_costs_pct_of_lending_value']} % "
                 f"of CHF {_chf(lending)} = CHF {_chf(f.get('running_costs'))}, amortisation CHF {_chf(f['amortisation_per_year'])}). That is {f['ratio_pct']} % of a gross household "
                 f"income of CHF {_chf(house)} (your CHF {_chf(own)}" + (f" + approx. CHF {_chf(partner)} for your partner" if partner else "") + ", from your customer profile), "
                 f"{'below' if ok else 'above'} the one-third limit of CHF {_chf(f['one_third_limit'])}. This is a calculation by the contract's rule, not a credit decision of the bank.")
        keys = [f"{f['imputed_costs_per_year']:.2f}", f"{f['ratio_pct']} %"] if v and f.get("imputed_costs_per_year") is not None else []
        return {"facts": f, "verdict": v, "verdict_keys": keys,
                "_table": ("Affordability by the contract's rule", [{"item": "Imputed interest", "amount": f.get("imputed_interest")},
                                                                     {"item": "Running costs", "amount": f.get("running_costs")},
                                                                     {"item": "Amortisation", "amount": f["amortisation_per_year"]},
                                                                     {"item": "Total per year", "amount": f["imputed_costs_per_year"]},
                                                                     {"item": "One third of household income", "amount": f.get("one_third_limit")}], sal12)}
    # amortisation: how much, by when
    sec = re.search(r"2\. Hypothek, CHF ([\d']+)\) ist innert (\d+) Jahren, spätestens bis (\d\d\.\d\d\.\d{4})", t)
    q_ = re.search(r"mit CHF ([\d']+) pro Quartal \(CHF ([\d']+) pro Jahr\)", t)
    tr = re.search(r"direkt auf der Tranche ([\d.-]+)", t)
    f = {"must_repay": "the 2nd mortgage: the part above two thirds of the lending value", "second_mortgage": num(sec[1]) if sec else None,
         "within_years": int(sec[2]) if sec else None, "deadline": sec[3] if sec else None, "lending_value": lending,
         "amortisation_per_quarter": num(q_[1]) if q_ else None, "amortisation_per_year": num(q_[2]) if q_ else None,
         "on_tranche": tr[1] if tr else None, "tranches": tranches, "mortgage_today": now, "original_mortgage": orig,
         "amortisation_debits_found": len(am), "amortised_in_bookings": r2(sum(-e.amount for e in am)),
         "first_amortisation_in_bookings": fmt(dt.date.fromisoformat(am[0].date)) if am else None,
         "last_amortisation_in_bookings": _entry(am[-1]) if am else None}
    vol = re.search(r"Freiwillige Teilrückzahlungen[^.]*\(mind\. CHF ([\d']+), Ankündigung (\d+) Tage", t)
    if vol:
        f["voluntary_extra_repayment_saron"] = {"when": "any quarter end, without costs", "min": num(vol[1]), "notice_days": int(vol[2])}
    v = None
    if f["second_mortgage"] and f["deadline"]:
        v = (f"You have to pay back the 2nd mortgage of CHF {_chf(f['second_mortgage'])} (the part above two thirds of the lending value of CHF {_chf(lending)}) "
             f"by {f['deadline']} at the latest. It is paid with CHF {_chf(f['amortisation_per_quarter'])} per quarter (CHF {_chf(f['amortisation_per_year'])} per year)"
             + (f" directly on tranche {f['on_tranche']}" if f["on_tranche"] else "") + "; "
             f"your account shows {len(am)} amortisation debits since {f['first_amortisation_in_bookings']}, CHF {_chf(f['amortised_in_bookings'])} in total.")
        if now and orig:
            f["repaid_since_start"] = r2(orig - now)
            f["second_mortgage_still_open"] = r2(max(f["second_mortgage"] - f["repaid_since_start"], 0))
            if f["amortisation_per_quarter"] and f["second_mortgage_still_open"]:
                nq = -(-f["second_mortgage_still_open"] // f["amortisation_per_quarter"])
                d = _quarter_end(led.today)
                for _ in range(int(nq) - 1):
                    d = _quarter_end(d + dt.timedelta(days=1))
                f["second_mortgage_repaid_at_this_pace_by"] = fmt(d)
            v += (f" The mortgage is now CHF {_chf(now)}, CHF {_chf(f['repaid_since_start'])} less than the original CHF {_chf(orig)}, so CHF {_chf(f['second_mortgage_still_open'])} "
                  f"of the 2nd mortgage remain" + (f"; at this pace that is reached by {f['second_mortgage_repaid_at_this_pace_by']}." if f.get("second_mortgage_repaid_at_this_pace_by") else "."))
    return {"facts": f, "verdict": v,
            "_table": ("Amortisation", [{"item": "2nd mortgage to repay", "amount": f["second_mortgage"]}, {"item": "Repaid since start", "amount": f.get("repaid_since_start")},
                                        {"item": "Still open", "amount": f.get("second_mortgage_still_open")},
                                        {"item": "Per year", "amount": f["amortisation_per_year"]}], am)}


CHECKS = {"payslip": payslip, "rental_contract": rental, "reminder": reminder, "instalment_contract": instalment,
          "renewal_offer": renewal, "interest_statement": interest, "pension_certificate": pension,
          "insurance_policy": policy, "travel_offer": travel, "mortgage_contract": mortgage}
# when several documents are attached: which one answers the question (it reads the others itself).
# Each document type has the words that name the document itself (weight 3) and the topics it answers (weight 1–2);
# the attached document with the highest score is checked, ties keep the order of PREFER below, then the last upload.
TOPICS = {
    "payslip": [(3, r"pay ?slip|lohnabrechnung|lohnausweis|fiche de (salaire|paie)|busta paga|cedolino"),
                (2, r"child(ren)?'?s? allowance|kinderzulage|familienzulage|allocations? familiale|assegn\w* (famil|per i figli)|net salary|gross salary|"
                    r"nettolohn|bruttolohn|salaire (net|brut)|stipendio (netto|lordo)|deduction|abzug|retenue|trattenut"),
                (1, r"salary|lohn|gehalt|salaire|stipendio|\bnet\b|\bgross\b|brutto|netto")],
    "rental_contract": [(3, r"rental contract|lease|mietvertrag|contrat de bail|contratto d'affitto|tenancy"),
                        (2, r"\bflat\b|apartment|wohnung|appartement|appartamento|notice period|kündigungsfrist|délai de (résiliation|congé)|"
                            r"preavviso|deposit|kaution|landlord|vermieter|bailleur|locatore|\brent\b|miete|loyer|affitto")],
    "pension_certificate": [(3, r"pension (fund )?certificate|vorsorgeausweis|certificat de prévoyance|certificato (di )?previdenza|"
                                r"pension fund|pensionskasse|caisse de pension|cassa pensione"),
                            (2, r"pension|pensionskasse|2nd pillar|second pillar|2\. säule|bvg|lpp|retirement|rente|caisse de pension|cassa pensione")],
    "insurance_policy": [(3, r"insurance policy|\bpolicy\b|versicherungspolice|\bpolice\b|polizza"),
                         (2, r"\bgym\b|fitness|sick|\bill\b|krank|malad|covered|versichert|coverage|deckung|couvert|copert|"
                             r"cancell?ation|annullierung|annulation|annullamento|money back|refund|rückerstattung|rembours|rimbors|premium|prämie|prime|premio"),
                         (1, r"insurance|versicherung|assurance|assicurazion|cancel|annul|storn")],
    "reminder": [(3, r"reminder|mahnung|rappel|sollecito|richiamo"),
                 (2, r"dentist|zahnarzt|dentiste|dentista|overdue|überfällig|unpaid|unbezahlt|debt collection|inkasso|\bbill\b|rechnung|facture|fattura")],
    "instalment_contract": [(3, r"instal?ment (contract|plan|agreement)|ratenvertrag|contrat de crédit|contratto rateale|consumer credit|konsumkredit"),
                            (2, r"washing machine|waschmaschine|machine à laver|lavatrice|pay (it )?off early|vorzeitig|anticipé|anticipat|instal?ments? (left|remain)"),
                            (1, r"instal?ment|\braten?\b|mensualit|\brate\b")],
    "renewal_offer": [(3, r"renewal|verlängerung|renouvel|rinnovo|\boffer\b|offerte|angebot|\boffre\b|offerta"),
                      (2, r"cheapest|günstigst|moins cher|più conveniente|which option|welche variante|quelle option|quale opzione|"
                          r"\b\d{1,2}\.? ?(dec|dez|déc|dic|jan|feb|fév|mar|mär|apr|avr|mai|may|mag|jun|juin|giu|jul|juil|lug|aug|ago|août|sep|set|oct|okt|ott|nov)\w*|deadline|frist|by when|bis wann|entro quando|délai|don.t answer|no reply|pay back|repay|zurückzahl|rimbors|rembours|matur|fällig|"
                          r"fixed or saron|fest oder saron")],
    "mortgage_contract": [(3, r"mortgage contract|hypothekarvertrag|contrat hypothécaire|contratto ipotecario|loan agreement"),
                          (2, r"bank'?s rules|regeln der bank|règles de la banque|regole della banca|afford the house|tragbar|affordab|amorti[sz]ation|amortisation")],
    "interest_statement": [(3, r"interest statement|zinsausweis|statement|attestation d'intérêts|attestato (degli )?interessi|certificate of interest"),
                           (2, r"debits?\b|belastung|débit|addebit|interest .{0,30}(match|stimm|correspond)")],
    "travel_offer": [(3, r"travel offer|trip offer|reiseofferte|reiseangebot|offre de voyage|offerta di viaggio|package"),
                     (2, r"\btrip\b|travel|reise|voyage|viaggio|flight|flug|hotel|holiday|ferien|vacances|vacanz|afford|leisten|half|hälfte|metà|moitié")],
}


def pick_document(docs: list[dict], q: str) -> dict:
    """The attached document the question is about (several attached: payslip + contract + certificate …)."""
    order = [t for _, t in PREFER]
    best, best_key = docs[-1], (0, -1, len(docs) - 1)
    for i, d in enumerate(docs):
        score = sum(w for w, rx in TOPICS.get(d["doc_type"], []) if re.search(rx, q or "", re.I))
        if not score:
            continue
        rank = -order.index(d["doc_type"]) if d["doc_type"] in order else -len(order)
        key = (score, rank, i)
        if key > best_key:
            best, best_key = d, key
    return best


PREFER = [(r"sick|\bill\b|krank|malad|covered|versichert|cancel|annul|storn", "insurance_policy"),
          (r"afford|savings|erspar|leisten|half|hälfte|metà|moitié", "travel_offer"),
          (r"\brent\b|miete|loyer|affitto", "rental_contract"),
          (r"pay back|repay|zurückzahl|rimbors|rembours|matur|fällig", "renewal_offer"),
          (r"afford|tragbar|rules|regeln", "mortgage_contract")]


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


def read_document(led, doc_id: str | None, question: str = "", doc_ids: list | None = None,
                  context_question: str = "") -> tuple[dict, list[dict]]:
    cid = store._cid(led)
    docs = []
    for i in (doc_ids or [doc_id])[:D.MAX_ATTACHMENTS]:
        d = D.get(cid, i, exact=bool(doc_ids))
        if doc_ids and not d:
            return {"error": "A selected document is unavailable. Ask the customer to attach it again."}, []
        if d and d["doc_id"] not in [x["doc_id"] for x in docs]:
            docs.append(d)
    if not docs:
        return {"error": "No uploaded document found. Ask the customer to attach it with the paperclip button."}, []
    q = question or _last_question(cid)
    doc = docs[-1]
    if len(docs) > 1:   # several attachments: the document whose check answers the question; it reads the others
        doc = pick_document(docs, q)
    res = {"doc_id": doc["doc_id"], "document": doc["filename"], "type": D.LABEL.get(doc["doc_type"], "Document")}
    blocks = []
    fn = CHECKS.get(doc["doc_type"])
    # «ask the document»: a document made out to someone else is never compared with the account, and a question the
    # fixed check does not compute is answered from the document's own passages (documents/ask.py)
    who = ask.owner(doc["text"], led)
    if not who["own"] or not ask.is_template_question(doc["doc_type"], q):
        fn = None
        res["ask"] = True
        res["note"] = ask.ASK_NOTE
        if not who["own"]:
            sentence = ask.not_owner_sentence(who["named"])
            res.update({"owner_check": sentence, "verdict": sentence, "verdict_keys": [who["named"].split()[-1]],
                        "must_mention": sentence, "must_mention_key": who["named"].split()[-1]})
        ps = ask.passages(doc["text"], q, k=6)
        if ps:
            res["passages"] = ask.render(ps)
            res["best_passage"] = ask.render([max(ps, key=lambda p: p["score"])])
            res["source_section"] = next((p["section"] for p in sorted(ps, key=lambda p: -p["score"]) if p["section"]), None)
            facts = ([f] if (f := ask.cancellation_fact(doc["text"], q)) else []) + ask.percent_facts(doc["text"], ps)
            rv = ask.rent_vs_contract(doc["text"], led, q) if doc["doc_type"] == "rental_contract" and who["own"] else None
            if rv:
                res["verdict"] = rv   # computed in code: shown first and used if the answer is not verified
            if facts:
                res["computed_from_document"] = facts   # percentages of the document's total, computed in code
        if who["own"] and (ca := computed_answer(doc["doc_type"], doc["text"], q, context_question)):
            # arithmetic on the document's own table rows (offer difference × term, tranche interest, payslip share):
            # computed in code, it is the answer and never waits on the document model
            res["verdict"], res["code_answer"] = ca, True
            res["computed_from_document"] = [*(res.get("computed_from_document") or []), ca]
    selection = DocumentSelection({d["doc_type"]: d for d in docs}, [doc["filename"]], bool(doc_ids))
    if fn:
        token = _selection.set(selection)
        try:
            out = fn(doc["text"], led, q)
            table = out.pop("_table", None)
            res.update({k: v for k, v in out.items() if v not in (None, [], {})})
            if table and table[1]:
                blocks.append(_block(table[0], table[1], table[2]))
        except Exception:  # parsing must never kill the answer: fall back to text
            res["parse_error"] = "This document could not be checked against the banking data."
        finally:
            _selection.reset(token)
    if len(selection.used) > 1 or len(docs) > 1:
        res["documents_used"] = list(dict.fromkeys(selection.used + [d["filename"] for d in docs]))
    room = EXCERPT_MAX if len(docs) == 1 else 1600
    res["excerpt"] = res.pop("passages", None) or excerpt(doc["text"], q, doc["doc_type"], room)
    for d in docs:
        if d is not doc:
            res.setdefault("other_excerpts", []).append({"doc_id": d["doc_id"], "document": d["filename"],
                                                        "excerpt": excerpt(d["text"], q, d["doc_type"], 600)})
    if doc["chars_total"] > len(res["excerpt"]):
        res["excerpt_note"] = "Only the relevant part of the document is shown."
    return res, blocks


def model_evidence(result: dict) -> str:
    """Fit selected OCR excerpts and available banking checks into the model's context."""
    safe = brief_ids(result)
    evidence = {key: safe[key] for key in ("doc_id", "document", "type", "excerpt", "other_excerpts", "excerpt_note")
                if key in safe}
    if safe.get("verdict"):
        evidence["verdict"] = safe["verdict"][:1000]
    excerpt_sources = [evidence, *evidence.get("other_excerpts", [])]
    for source in excerpt_sources:
        if "document" in source:
            source["document"] = source["document"][:180]
    # Escaped quotes and controls can make the serialized JSON longer than the extracted text.
    while len(dumps(evidence)) > MODEL_EVIDENCE_MAX:
        source = max(excerpt_sources, key=lambda item: len(item.get("excerpt", "")))
        source["excerpt"] = source["excerpt"][:len(source["excerpt"]) // 2]
        evidence["excerpt_note"] = "Only the relevant part of the document is shown."
    if safe.get("documents_used"):
        safe["documents_used"] = [name[:180] for name in safe["documents_used"]]
    for key in ("computed_from_document", "passages", "source_section", "owner_check", "documents_used", "facts", "check", "checks", "all_checks_ok", "notes", "note", "budget", "error", "parse_error"):
        if key in safe:
            candidate = {**evidence, key: safe[key]}
            if len(dumps(candidate)) <= MODEL_EVIDENCE_MAX:
                evidence = candidate
    return dumps(evidence)


def run(led, name: str, args: dict) -> tuple[dict, list[dict]]:
    if name == "read_document":
        a = args or {}
        return read_document(led, a.get("doc_id"), a.get("question") or "", a.get("doc_ids"), a.get("context_question") or "")
    return {"error": f"unknown tool {name}"}, []


# ------------------------------------------------------------------------------------------- computed answers (ask path)
# Free questions on a document whose answer is plain arithmetic on the parsed table rows: computed in code, so the answer
# never depends on the document model finishing in time. Each returns one English sentence (or None when unsure).
_N_YEARS = r"(\d{1,2})\s*(?:-\s*)?(?:j(?:ä|ae)hrig\w*|jahre?n?|years?|-?year|anni|annuale|ans?)\b"
_MORE = re.compile(r"\bmehr\b|\bmore\b|\bpiù\b|\bpiu\b|\bplus\b|teurer|differenz|difference|differenza|différence|zusätzlich|extra", re.I)
_TERM = re.compile(r"ganze[nr]?|gesamt|insgesamt|total|whole|entire|over the (?:full |whole )?term|in tutto|complessiv|intera?|sur toute|"
                   r"laufzeit|durata|durée|über (?:die )?\d+ jahre|over \d+ years|in \d+ (?:jahren|years|anni|ans)", re.I)
_PER_YEAR = re.compile(r"pro jahr|jährlich|per year|a year|yearly|annual|all'anno|annu|par an|l'anno", re.I)


def _offer_rows(text: str) -> list[dict]:
    out = []
    for r in rows(text):
        if not re.search(r"hypothek", r[0], re.I) or re.match(r"^\d{4}-", r[0]):
            continue
        m = money(r[1:])
        yrs = re.search(r"(\d+)\s*Jahre", r[0])
        if len(m) >= 2 and yrs and "saron" not in r[0].lower():
            out.append({"option": r[0], "years": int(yrs[1]), "rate": next((c for c in r[1:] if "%" in c), ""),
                        "per_year": m[0], "diff": m[1], "term": next((c for c in r[1:] if re.search(r"\bbis\b", c)), None)})
    return out


def _renewal_answer(text: str, q: str, ctx: str) -> str | None:
    both = f"{ctx} {q}"
    opts = _offer_rows(text)
    if not opts:
        return None
    n = re.search(_N_YEARS, q, re.I) or re.search(_N_YEARS, ctx, re.I)
    if not n:
        return None
    o = next((x for x in opts if x["years"] == int(n[1])), None)
    if not o or not _MORE.search(both):
        return None
    t = " ".join(text.split())
    cur = re.search(r"Heutiger Zins:\s*([\d.]+)\s*%\s*=\s*CHF\s*([\d'.]+)", t)
    today = f" (today {cur[1]} % = CHF {_chf(num(cur[2]))} per year)" if cur else ""
    per = (f"The {o['option']} in the offer costs {o['rate']} = CHF {_chf(o['per_year'])} interest per year{today}, "
           f"i.e. CHF {_chf(o['diff'])} {'more' if o['diff'] >= 0 else 'less'} per year than today")
    if _TERM.search(q) and not _PER_YEAR.search(q):
        tot = r2(o["diff"] * o["years"])
        return (f"Over the whole {o['years']}-year term{(' (' + o['term'] + ')') if o['term'] else ''} that is {o['years']} × CHF {_chf(abs(o['diff']))} = "
                f"CHF {_chf(abs(tot))} {'more' if tot >= 0 else 'less'} interest than at today's rate "
                f"(in total CHF {_chf(r2(o['per_year'] * o['years']))} interest). {per}. Figures from the offer; the rates are indicative and become binding only when signed.")
    return (f"{per}. Over the whole {o['years']}-year term that adds up to CHF {_chf(abs(r2(o['diff'] * o['years'])))}. "
            "Figures from the offer; the rates are indicative and become binding only when signed.")


def _contract_answer(text: str, q: str, ctx: str) -> str | None:
    if not re.search(r"zins|interest|interess|intérêt", q, re.I):
        return None
    fixed_only = re.search(r"fest|fixed|fiss|fixe", q, re.I)
    tr = []
    for r in rows(text):
        if not re.match(r"^\d{4}-\d{4}\.\d+", r[0]):
            continue
        m = money(r[1:])
        rate = pct(r[1:])
        dates = [c for c in r[1:] if re.fullmatch(r"\d\d\.\d\d\.\d{4}", c)]
        prod = next((c for c in r[1:] if re.search(r"hypothek", c, re.I)), "")
        if not m or not dates:
            return None
        is_fixed = rate is not None and "saron" not in prod.lower()
        tr.append({"id": r[0], "product": prod, "amount": m[0], "rate": rate, "maturity": dates[-1], "fixed": is_fixed})
    sel = [x for x in tr if x["fixed"]] if fixed_only else tr
    if not sel or any(x["rate"] is None for x in sel):
        return None
    parts, tot = [], 0.0
    for x in sel:
        y = r2(x["amount"] * x["rate"] / 100)
        tot += y
        parts.append(f"{x['product']} ({x['id']}): CHF {_chf(x['amount'])} × {x['rate']:.2f} % = CHF {_chf(y)} per year, maturity {x['maturity']}")
    return (f"Together the {len(sel)} {'fixed-rate mortgages' if fixed_only else 'tranches'} cost CHF {_chf(r2(tot))} interest per year. " + "; ".join(parts) + "."
            + " Figures from the contract's tranche table.")


def _payslip_answer(text: str, q: str, ctx: str) -> str | None:
    gross, total, net = amt(text, r"^Bruttolohn"), amt(text, r"^Total Abz"), amt(text, r"^Nettolohn")
    if not gross or total is None or not net:
        return None
    out = []
    if re.search(r"%|percent|prozent|percentual|pourcent|pour cent|anteil|quota", q, re.I):
        out.append(f"Deductions are CHF {_chf(abs(total))} of a gross salary of CHF {_chf(gross)}, i.e. {abs(total) / gross * 100:.1f} %; "
                   f"net pay CHF {_chf(net)}.")
    if re.search(r"13|dreizehn|tredicesim|thirteenth|treizième", q, re.I) and re.search(r"13\.\s*Monatslohn|13 Auszahlungen|13th", text, re.I):
        rated, fixed = 0.0, 0.0
        for r in rows(text):
            if re.match(r"^\d{4}\s", r[0]):
                neg = [x for x in money(r[1:]) if x < 0]
                if neg:
                    if pct(r[1:]) is not None:
                        rated += abs(neg[0])
                    else:
                        fixed += abs(neg[0])
        dec_gross = r2(2 * gross)
        est = r2(dec_gross - 2 * rated - fixed)
        out.append(f"In December the 13th salary is paid with the December salary: gross about CHF {_chf(dec_gross)} (2 × CHF {_chf(gross)}). "
                   f"With the same percentage deductions (CHF {_chf(r2(2 * rated))}) and the pension fund contribution once (CHF {_chf(fixed)}, paid in 12 instalments), "
                   f"net would be about CHF {_chf(est)}; if every deduction doubled it would be CHF {_chf(r2(2 * net))}. An estimate from this payslip, not the December payslip.")
    return " ".join(out) or None


DOC_ANSWERS = {"renewal_offer": _renewal_answer, "mortgage_contract": _contract_answer, "payslip": _payslip_answer}


def computed_answer(dtype: str, text: str, q: str, ctx: str = "") -> str | None:
    fn = DOC_ANSWERS.get(dtype)
    if not fn:
        return None
    try:
        return fn(text, q or "", ctx or "")
    except Exception:
        return None
