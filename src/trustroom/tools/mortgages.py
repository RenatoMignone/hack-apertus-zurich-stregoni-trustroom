"""Mortgage, house and debt tools (persona Marco Baumann, but generic: every tool works on any ledger and
says so when there is no mortgage / no house account).

All figures are computed here, in integer centimes, from the customer's own bookings (`led.entries`) and loan
data (`led.loans`); every row carries the booking IDs it is based on. The model gets a SHORT result with a
pre-computed `verdict` sentence. Rules kept in code and in the wording:
  - existing loans are explained neutrally; no renewal option or product is ever recommended;
  - no new credit is promoted;
  - no tax is calculated: the interest paid is a figure from the bookings, and only the form line is named.

Rates come from the interest booking texts («…, 0.80 % auf CHF 113'750»); when a text carries no rate, the
rate is derived as interest / balance × 4 (quarterly charge) and marked as derived.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import defaultdict
from pathlib import Path

from trustroom.banking.analytics import _c, _chf
from trustroom.banking.ledger import Entry, Ledger

# ------------------------------------------------------------------------------------------------ helpers
RATE_RE = re.compile(r"(\d+[.,]\d+)\s*%\s*auf\s*CHF\s*([\d'’]+(?:\.\d+)?)", re.I)
QUARTER_RE = re.compile(r"\bQ([1-4])\s*(\d{4})\b")
LEASE_RE = re.compile(r"leasing", re.I)
INSTALMENT_RE = re.compile(r"\bRate\s+(\d+)\s*/\s*(\d+)\b", re.I)
CONTRACT_RE = re.compile(r"(?:Vertrag|Leasingvertrag|Vertrags-?Nr\.?)\s*([A-Z0-9][A-Z0-9\-./]+)", re.I)
TARGET_RE = re.compile(r"CHF\s*([\d'’]+)")

# house costs: what counts as maintenance & repairs, insurance & municipal fees, energy
MAINT_RE = re.compile(r"haustechnik|gartenbau|gartenpflege|gärtner|malerei|maler\b|schreinerei|schreiner|sanitär|sanitaer|"
                      r"elektriker|elektro\s|dachdecker|spengler|plattenleger|kaminfeger|zimmerei|reparatur|wartung|"
                      r"renovation|fassade|boiler|heizung|wärmepumpe|hornbach|jumbo|bauhaus|do it|obi\b", re.I)
ROUTINE_RE = re.compile(r"wartung|gartenpflege|hecke", re.I)  # yearly service, not a «repair»
INSUR_FEES_RE = re.compile(r"gebäudeversicherung|gebaeudeversicherung|hausrat|werke und gebühren|wasser|abwasser|kehricht|"
                           r"grundgebühr", re.I)
ENERGY_RE = re.compile(r"elektrizitätswerk|\bekz\b|\bewz\b|strom\b|fernwärme|heizöl|erdgas|energie", re.I)
FROM_RESERVE_RE = re.compile(r"\(([^)]+)\)")  # «Übertrag auf Privatkonto (Geschirrspüler)»

MAPPING = json.loads((Path(__file__).parents[1] / "tax" / "tax_mapping.json").read_text())


def _fmt(x: float) -> str:
    """CHF 8'673.38 — Swiss grouping, always two decimals."""
    s = f"{abs(x):,.2f}".replace(",", "'")
    return ("-" if x < 0 else "") + s


def _ids(es: list[Entry]) -> list[str]:
    return list(dict.fromkeys(i for e in es for i in e.link_ids))


def _past(led: Ledger) -> list[Entry]:
    t = led.today.isoformat()
    return [e for e in led.entries if e.date <= t]


def _loan_of(led: Ledger, e: Entry) -> dict | None:
    for ln in led.loans:
        if ln.get("number") and ln["number"] in e.text:
            return ln
    return led.loans[0] if len(led.loans) == 1 else None


def _loan_label(ln: dict | None) -> str:
    if not ln:
        return "Mortgage (tranche not identified)"
    return f"{ln.get('product') or ln.get('loan_id')} {ln.get('number') or ''}".strip()


def _loan_bookings(led: Ledger, kind: str) -> list[Entry]:
    """kind = 'interest' | 'amortisation': the debits on the account (one per charge)."""
    return [e for e in _past(led) if e.type == f"loan_{kind}" and e.amount < 0]


def _rate_info(e: Entry) -> tuple[float | None, float | None, bool]:
    """(rate % p.a., balance the interest was charged on, derived?) from a quarterly interest booking."""
    m = RATE_RE.search(e.text)
    if m:
        return float(m.group(1).replace(",", ".")), float(m.group(2).replace("'", "").replace("’", "")), False
    return None, None, True


def _quarter(e: Entry) -> str:
    m = QUARTER_RE.search(e.text)
    if m:
        return f"Q{m.group(1)} {m.group(2)}"
    d = dt.date.fromisoformat(e.date)
    return f"Q{(d.month - 1) // 3 + 1} {d.year}"


def _no_loans() -> tuple[dict, list]:
    return {"verdict": "You have no mortgage or loan at our bank, so there is nothing to show here."}, []


def _canton(led: Ledger) -> str:
    try:
        from .tax import canton_of
        return canton_of(led.customer)
    except Exception:
        return "unknown"


def tranche_table(led: Ledger) -> list[dict]:
    """Every tranche from the loan data: balance, rate, maturity and interest per year at today's rate (code, never «not documented»)."""
    out = []
    for x in sorted(led.loans, key=lambda x: x.get("maturity_date") or "9999"):
        bal, rate = x.get("balance"), x.get("interest_rate")
        per_year = x.get("annual_interest_chf")
        if per_year is None and bal is not None and rate is not None:
            per_year = round(float(bal) * float(rate) / 100, 2)
        out.append({"tranche": _loan_label(x), "rate_type": "SARON" if (x.get("rate_type") or "").lower() == "saron" else "fixed",
                    "balance": bal, "rate": rate, "maturity": x.get("maturity_date"), "maturity_text": _ddmmyyyy(x.get("maturity_date")),
                    "interest_per_year": per_year})
    return out


# ------------------------------------------------------------------------------------------------ 1 interest paid
def mortgage_interest_paid(led: Ledger, year: int | None = None) -> tuple[dict, list]:
    if not led.loans and not _loan_bookings(led, "interest"):
        return _no_loans()
    year = int(year or led.today.year - 1)
    ys = str(year)
    ints = [e for e in _loan_bookings(led, "interest") if e.date[:4] == ys]
    amos = [e for e in _loan_bookings(led, "amortisation") if e.date[:4] == ys]
    groups: dict[str, list[Entry]] = defaultdict(list)
    loan_by_key: dict[str, dict | None] = {}
    for e in ints:
        ln = _loan_of(led, e)
        k = _loan_label(ln)
        groups[k].append(e)
        loan_by_key[k] = ln
    rows = []
    for k, es in sorted(groups.items()):
        rates = [r for r, _, _ in map(_rate_info, es) if r is not None]
        rate_txt = (f"{min(rates):.2f} %" if min(rates) == max(rates) else f"{min(rates):.2f}–{max(rates):.2f} %") if rates else "n/a"
        rows.append({"tranche": k, "rate": rate_txt, "charges": len(es), "interest": _chf(-sum(_c(e.amount) for e in es)),
                     "ids": _ids(es)})
    total = _chf(sum(_c(r["interest"]) for r in rows))
    amort = _chf(-sum(_c(e.amount) for e in amos))
    canton = _canton(led)
    m = next((x for x in MAPPING["cantons"].get(canton, []) if x["item_key"] == "debt_interest"), None)
    if canton == "ZH":
        where = ("Kanton Zürich: list the interest per creditor in the Schuldenverzeichnis (Form 355); its total goes to the "
                 "Steuererklärung (Form 300) Ziffer 12 «Schuldzinsen». The bank's interest statement (Zinsausweis) is the evidence.")
    elif m:
        where = f"Canton {canton}: {m['line']}"
    else:
        where = "The form line for your canton is not known to the TrustRoom; please check the Wegleitung of your canton."
    verdict = (f"In {year} you paid CHF {_fmt(total)} mortgage interest in {len(ints)} charges, debited from your account. "
               f"This interest belongs in the {year} tax return as debt interest (Schuldzinsen"
               + (": Schuldenverzeichnis Form 355, total to Form 300 Ziffer 12" if canton == "ZH" else "") + "). "
               + (f"The amortisation of CHF {_fmt(amort)} is repayment of the mortgage, not interest. " if amos else "")
               + "No tax amount is calculated here.")
    res = {"verdict": verdict, "year": year, "total_interest_chf": total, "per_tranche": [{k: r[k] for k in ("tranche", "rate", "interest")} for r in rows],
           "amortisation_chf": amort, "where_in_tax_return": where, "tranches_today": tranche_table(led),
           "note": "State the verdict and where it goes. Do not compute a tax saving, tax amount or deduction limit."}
    blocks = [{"kind": "table", "title": f"Mortgage interest paid {year}", "pinnable": True, "booking_ids": _ids(ints + amos)[:400],
               "spec": {"type": "table", "title": f"Mortgage interest paid {year}", "currency": "CHF",
                        "subtitle": "From the interest debits on your account. For your tax return: debt interest (Schuldzinsen).",
                        "columns": [{"key": "tranche", "label": "Tranche"}, {"key": "rate", "label": "Rate"},
                                    {"key": "charges", "label": "Charges", "format": "number"},
                                    {"key": "interest", "label": "Interest paid", "format": "currency"}],
                        "rows": [{**{k: r[k] for k in ("tranche", "rate", "charges", "interest")}, "_booking_ids": r["ids"]} for r in rows],
                        "footer": {"tranche": "Total interest", "interest": total},
                        # amortisation is repayment, never interest: not a row of this table (a view of it would add it to the total)
                        "footnote": (f"Amortisation {year} (repayment, not interest): CHF {_fmt(amort)}. " if amos else "") + where + " No tax is calculated."}}]
    return res, blocks


# ------------------------------------------------------------------------------------------------ 2 SARON history
def saron_rate_history(led: Ledger, years: int = 3) -> tuple[dict, list]:
    saron = [ln for ln in led.loans if (ln.get("rate_type") or "").lower() == "saron"]
    if not led.loans:
        return _no_loans()
    if not saron:
        return {"verdict": "None of your mortgage tranches is a SARON mortgage; they all have a fixed rate."}, []
    ln = saron[0]
    since = led.today.replace(year=led.today.year - int(years or 3)).isoformat()
    es = [e for e in _loan_bookings(led, "interest") if e.date >= since and _loan_of(led, e) is ln]
    es.sort(key=lambda e: e.date)
    if not es:
        return {"verdict": f"No interest charges of the SARON mortgage {ln.get('number')} were found since {since}."}, []
    margin = ln.get("margin")
    pts, derived_any = [], False
    for e in es:
        rate, base, derived = _rate_info(e)
        if rate is None:  # derive: quarterly interest / balance × 4
            base = base or ln.get("balance")
            rate = round(-e.amount / base * 4 * 100, 2) if base else None
            derived_any = True
        pts.append({"quarter": _quarter(e), "rate": rate, "interest": _chf(-_c(e.amount)), "balance": base, "date": e.date,
                    "ids": e.link_ids, "derived": derived})
    first, last = pts[0], pts[-1]
    hi = max(pts, key=lambda p: p["rate"])
    lo = min(pts, key=lambda p: p["rate"])
    verdict = (f"The rate charged on your SARON mortgage went from {first['rate']:.2f} % in {first['quarter']} to {last['rate']:.2f} % "
               f"in {last['quarter']}; highest {hi['rate']:.2f} % ({hi['quarter']}), lowest {lo['rate']:.2f} % ({lo['quarter']}). "
               f"The quarterly interest went from CHF {_fmt(first['interest'])} to CHF {_fmt(last['interest'])}.")
    how = ("Rates as printed on each quarterly interest debit (rate charged = SARON compounded for the quarter, at least 0 %, plus the "
           f"bank margin{f' of {margin:.2f} %' if margin is not None else ''}).")
    if derived_any:
        how += " Where a debit shows no rate it was derived as interest ÷ balance × 4."
    res = {"verdict": verdict, "tranche": _loan_label(ln), "balance_today": ln.get("balance"), "margin_today_pct": margin,
           "rate_floor_pct": ln.get("rate_floor"), "how_computed": how,
           "per_quarter": [{"quarter": p["quarter"], "rate_pct": p["rate"], "interest": p["interest"]} for p in pts],
           "note": "Past rates only; never forecast SARON or recommend fixed vs SARON."}
    data = [{"label": p["quarter"], "value": p["rate"], "series": "Rate charged", "booking_ids": p["ids"]} for p in pts]
    blocks = [{"kind": "chart", "title": "SARON mortgage: rate charged per quarter", "pinnable": True,
               "booking_ids": [i for p in pts for i in p["ids"]],
               "spec": {"type": "line", "title": "SARON mortgage: rate charged per quarter", "unit": "%", "data": data,
                        "subtitle": f"{_loan_label(ln)} · {first['quarter']} – {last['quarter']}", "footnote": how}},
              {"kind": "table", "title": "SARON mortgage per quarter", "pinnable": False,
               "booking_ids": [i for p in pts for i in p["ids"]],
               "spec": {"type": "table", "title": "SARON mortgage per quarter", "currency": "CHF",
                        "columns": [{"key": "quarter", "label": "Quarter"}, {"key": "rate", "label": "Rate", "format": "percent"},
                                    {"key": "balance", "label": "On balance", "format": "currency"},
                                    {"key": "interest", "label": "Interest", "format": "currency"}],
                        "rows": [{"quarter": p["quarter"], "rate": p["rate"], "balance": p["balance"], "interest": p["interest"],
                                  "_booking_ids": p["ids"]} for p in pts]}}]
    return res, blocks


# ------------------------------------------------------------------------------------------------ 3 maturities
def _ddmmyyyy(iso: str | None) -> str:
    if not iso:
        return "open"
    d = dt.date.fromisoformat(iso)
    return f"{d.day:02d}.{d.month:02d}.{d.year}"


def mortgage_maturities(led: Ledger) -> tuple[dict, list]:
    if not led.loans:
        return _no_loans()
    loans = sorted(led.loans, key=lambda x: x.get("maturity_date") or "9999")
    upcoming = [x for x in loans if (x.get("maturity_date") or "9999") >= led.today.isoformat()]
    nxt = upcoming[0] if upcoming else None
    remark = (nxt or {}).get("remarks") or ""
    deadline = re.search(r"Entscheid bis\s*(\d{1,2}\.\d{1,2}\.\d{4})", remark)
    offer = re.search(r"Verlängerungsofferte vom\s*(\d{1,2}\.\d{1,2}\.\d{4})", remark)
    default = re.search(r"Ohne Entscheid\s+([^.]+)", remark)
    dl_txt = deadline.group(1) if deadline else None
    days_left = None
    if dl_txt:
        d, m, y = map(int, dl_txt.split("."))
        days_left = (dt.date(y, m, d) - led.today).days
    default_en = None
    if default:
        default_en = ("the tranche is converted automatically into a SARON mortgage" if "SARON" in default.group(1)
                      else default.group(1).strip())
    adv = led.customer.get("advisor") or {}
    options = [
        "Renew it as a fixed-rate mortgage for a new term (rates and terms are in the bank's renewal offer).",
        "Switch it to a SARON mortgage (the rate follows SARON plus a margin and is set every quarter).",
        "Repay all or part of it at maturity from your own money.",
        "A combination of these, where the offer allows it.",
    ]
    verdict = (f"Your next tranche to mature is the {_loan_label(nxt)} of CHF {_fmt(nxt['balance'])} at {nxt['interest_rate']:.2f} %, "
               f"on {_ddmmyyyy(nxt['maturity_date'])}." if nxt else "None of your tranches matures in the future.")
    if nxt and offer:
        verdict += f" The bank sent a renewal offer on {offer.group(1)}"
        verdict += f" and needs your decision by {dl_txt} ({days_left} days from today)." if dl_txt else "."
    elif nxt and dl_txt:
        verdict += f" Decision needed by {dl_txt} ({days_left} days from today)."
    if default_en:
        verdict += f" Without a decision, {default_en}."
    rows = [{k: r[k] for k in ("tranche", "balance", "rate", "rate_type", "maturity", "interest_per_year")} for r in tranche_table(led)]
    res = {"verdict": verdict,
           "next_tranche": {"tranche": _loan_label(nxt), "balance": nxt["balance"], "rate_pct": nxt["interest_rate"],
                            "maturity_date": nxt["maturity_date"], "interest_per_year_today": nxt.get("annual_interest_chf"),
                            "decision_deadline": dl_txt, "days_left": days_left, "if_no_decision": default_en} if nxt else None,
           "options": options,
           "tranches": [{k: r[k] for k in ("tranche", "balance", "rate", "maturity", "interest_per_year")} for r in rows],
           "advisor": {k: adv.get(k) for k in ("name", "phone")} if adv else None,
           "note": "List the options neutrally. NEVER say which option is better or cheaper overall, never forecast rates. "
                   "The decision belongs to the customer and the advisor."}
    blocks = [{"kind": "table", "title": "Your mortgage tranches by maturity", "pinnable": True, "booking_ids": [],
               "spec": {"type": "table", "title": "Your mortgage tranches by maturity", "currency": "CHF",
                        "subtitle": (f"Decision on the {nxt.get('product')} needed by {dl_txt}" if nxt and dl_txt else None),
                        "columns": [{"key": "tranche", "label": "Tranche"}, {"key": "rate_type", "label": "Type"},
                                    {"key": "balance", "label": "Balance", "format": "currency"},
                                    {"key": "rate", "label": "Rate", "format": "percent"},
                                    {"key": "maturity", "label": "Matures", "format": "date"},
                                    {"key": "interest_per_year", "label": "Interest / year today", "format": "currency"}],
                        "rows": rows,
                        "footnote": "Your options: " + " ".join(f"({i + 1}) {o}" for i, o in enumerate(options))
                                    + (f" Without a decision: {default_en}." if default_en else "")
                                    + " The TrustRoom does not recommend an option; your advisor"
                                    + (f" {adv.get('name')}" if adv.get("name") else "") + " can go through the offer with you."}}]
    return res, blocks


# ------------------------------------------------------------------------------------------------ 4 SARON scenario
def saron_scenario(led: Ledger, change_pct: float = 1.0) -> tuple[dict, list]:
    if not led.loans:
        return _no_loans()
    delta = float(change_pct if change_pct is not None else 1.0)
    saron = [ln for ln in led.loans if (ln.get("rate_type") or "").lower() == "saron"]
    fixed = [ln for ln in led.loans if ln not in saron]
    rows = []
    for ln in saron:
        bal_c = _c(ln["balance"])
        rate = float(ln["interest_rate"])
        now_y = round(bal_c * rate / 100)
        new_rate = rate + delta
        if delta < 0:  # the rate cannot fall below floor + margin
            new_rate = max(new_rate, float(ln.get("rate_floor") or 0) + float(ln.get("margin") or 0))
        new_y = round(bal_c * new_rate / 100)
        rows.append({"tranche": _loan_label(ln), "balance": _chf(bal_c), "rate_now": rate, "rate_scenario": round(new_rate, 2),
                     "per_year_now": _chf(now_y), "per_year_scenario": _chf(new_y), "extra_per_year": _chf(new_y - now_y),
                     "extra_per_quarter": _chf(round((new_y - now_y) / 4)), "extra_per_month": _chf(round((new_y - now_y) / 12)),
                     "per_quarter_now": _chf(round(now_y / 4))})
    # fixed tranches maturing within 12 months: shown as information (they would only be affected if moved to SARON)
    horizon = (led.today + dt.timedelta(days=365)).isoformat()
    soon = [ln for ln in fixed if (ln.get("maturity_date") or "9999") <= horizon]
    soon_info = [{"tranche": _loan_label(ln), "balance": ln["balance"], "matures": ln["maturity_date"],
                  "extra_per_year_if_on_saron": _chf(round(_c(ln["balance"]) * abs(delta) / 100))} for ln in soon]
    # last 4 SARON interest debits actually paid (evidence)
    paid = [e for e in _loan_bookings(led, "interest") if saron and _loan_of(led, e) in saron][-4:]
    paid_sum = _chf(-sum(_c(e.amount) for e in paid))
    if not saron:
        verdict = ("You have no SARON mortgage: all your tranches have a fixed rate, so a change in SARON would not change your "
                   "interest until a tranche matures.")
    else:
        r = rows[0] if len(rows) == 1 else {k: _chf(sum(_c(x[k]) for x in rows)) for k in ("balance", "per_year_now", "per_year_scenario", "extra_per_year", "extra_per_quarter")}
        verdict = (f"Scenario, not a forecast: if SARON rose by {delta:g} percentage point{'s' if abs(delta) != 1 else ''}, the interest on your "
                   f"SARON mortgage (balance CHF {_fmt(r['balance'])}) would go from CHF {_fmt(r['per_year_now'])} to CHF {_fmt(r['per_year_scenario'])} "
                   f"per year, i.e. CHF {_fmt(r['extra_per_year'])} more per year or CHF {_fmt(r['extra_per_quarter'])} more per quarter. "
                   f"Your fixed-rate tranches would not change until they mature.")
        if soon_info:
            s = soon_info[0]
            verdict += (f" The {s['tranche']} (CHF {_fmt(s['balance'])}) matures on {_ddmmyyyy(s['matures'])}; it is affected only "
                        f"if it moves to SARON; then the same change would add CHF {_fmt(s['extra_per_year_if_on_saron'])} per year to its interest.")
    res = {"verdict": verdict, "scenario_change_pct_points": delta, "saron_tranches": [{k: x[k] for k in ("tranche", "balance", "rate_now", "rate_scenario",
           "per_year_now", "per_year_scenario", "extra_per_year", "extra_per_quarter", "extra_per_month")} for x in rows],
           "fixed_tranches_maturing_within_12_months": soon_info,
           "saron_interest_paid_last_4_quarters": paid_sum,
           "assumptions": "Today's balance and rate; amortisation (which lowers the balance) is ignored; rate = SARON (at least 0 %) + margin.",
           "note": "A what-if, not a forecast and not a recommendation for fixed or SARON.",
           "advisor": (led.customer.get("advisor") or {}).get("name")}
    blocks = []
    if rows:
        blocks.append({"kind": "table", "title": f"What if SARON rises by {delta:g} %-point", "pinnable": True,
                       "booking_ids": _ids(paid),
                       "spec": {"type": "table", "title": f"What if SARON rises by {delta:g} %-point", "currency": "CHF",
                                "subtitle": "Scenario on today's balance – not a forecast.",
                                "columns": [{"key": "label", "label": ""}, {"key": "now", "label": "Today", "format": "currency"},
                                            {"key": "scen", "label": "Scenario", "format": "currency"},
                                            {"key": "diff", "label": "Difference", "format": "currency"}],
                                "rows": [x for r in rows for x in (
                                    {"label": f"{r['tranche']}: rate", "now": f"{r['rate_now']:.2f} %", "scen": f"{r['rate_scenario']:.2f} %", "diff": f"+{delta:g} %-pt"},
                                    {"label": "Interest per year", "now": r["per_year_now"], "scen": r["per_year_scenario"], "diff": r["extra_per_year"]},
                                    {"label": "Interest per quarter", "now": r["per_quarter_now"], "scen": _chf(_c(r["per_quarter_now"]) + _c(r["extra_per_quarter"])), "diff": r["extra_per_quarter"]},
                                    {"label": "Per month", "now": _chf(round(_c(r["per_year_now"]) / 12)), "scen": _chf(round(_c(r["per_year_scenario"]) / 12)), "diff": r["extra_per_month"]})]
                                + [{"label": f"SARON interest actually paid, last {len(paid)} quarters", "now": paid_sum, "scen": "", "diff": "", "_booking_ids": _ids(paid)}],
                                "footnote": "Fixed-rate tranches are not affected until they mature. "
                                            + " ".join(f"{s['tranche']} matures {_ddmmyyyy(s['matures'])}: if it were on SARON, +CHF {_fmt(s['extra_per_year_if_on_saron'])} per year."
                                                       for s in soon_info)
                                            + " Assumption: today's balance and margin, amortisation ignored. No recommendation."}})
    return res, blocks


# ------------------------------------------------------------------------------------------------ 5 house costs
def _house_account(led: Ledger) -> dict | None:
    for a in led.accounts:
        hay = f"{a.get('name', '')} {a.get('purpose', '')}"
        if a.get("type") == "savings" and re.search(r"\bhaus\b|house|unterhalt|liegenschaft", hay, re.I):
            return a
    return None


def _house_class(e: Entry, house_id: str | None) -> str | None:
    """interest | amortisation | maintenance | insurance_fees | energy | None"""
    if e.amount >= 0:
        return None
    if e.type == "loan_interest":
        return "interest"
    if e.type == "loan_amortisation":
        return "amortisation"
    hay = f"{e.text} {e.counterparty}"
    if house_id and e.account == house_id and e.type == "account_transfer":
        return "maintenance" if FROM_RESERVE_RE.search(e.text) else None  # reserve used for a named purchase/repair
    if e.own_transfer:
        return None
    if INSUR_FEES_RE.search(hay) and not re.search(r"motorfahrzeug|kranken|helsana", hay, re.I):
        return "insurance_fees"
    if ENERGY_RE.search(hay):
        return "energy"
    if MAINT_RE.search(hay) and not re.search(r"garage|auto|skoda|fahrzeug|tankstelle|totalenergies", hay, re.I):
        return "maintenance"
    return None


COLS = ("interest", "amortisation", "maintenance", "insurance_fees", "energy")
COL_LABEL = {"interest": "Mortgage interest", "amortisation": "Amortisation", "maintenance": "Maintenance & repairs",
             "insurance_fees": "Insurance & fees", "energy": "Electricity"}


def house_costs_per_year(led: Ledger) -> tuple[dict, list]:
    house = _house_account(led)
    hid = house["account_id"] if house else None
    if not led.loans and not house:
        return {"verdict": "I found no mortgage and no house savings account, so I cannot attribute costs to a house."}, []
    past = _past(led)
    first_day = min((e.date for e in past), default=led.today.isoformat())
    per: dict[str, dict[str, list[Entry]]] = defaultdict(lambda: {c: [] for c in COLS})
    for e in past:
        k = _house_class(e, hid)
        if k:
            per[e.date[:4]][k].append(e)
    years = sorted(y for y in per if first_day <= f"{y}-01-31")  # only years covered from January
    rows = []
    for y in years:
        d = per[y]
        vals = {c: _chf(-sum(_c(e.amount) for e in d[c])) for c in COLS}
        tot = _chf(sum(_c(v) for v in vals.values()))
        partial = y == str(led.today.year)
        rows.append({"year": f"{y} (to {led.today:%d.%m.})" if partial else y, **vals, "total": tot,
                     "without_amortisation": _chf(_c(tot) - _c(vals["amortisation"])), "partial": partial,
                     "ids": _ids([e for c in COLS for e in d[c]]), "ids_by_col": {c: _ids(d[c]) for c in COLS}})
    if not rows:
        return {"verdict": "No house-related bookings found."}, []
    full = [r for r in rows if not r["partial"]]
    ref = full[-1] if full else rows[-1]
    big = max((e for y in years for e in per[y]["maintenance"]), key=lambda e: -e.amount, default=None)
    cur = next((r for r in rows if r["partial"]), None)
    verdict = (f"In {ref['year']} the house cost CHF {_fmt(ref['total'])}: mortgage interest CHF {_fmt(ref['interest'])}, amortisation "
               f"CHF {_fmt(ref['amortisation'])}, maintenance and repairs CHF {_fmt(ref['maintenance'])}, insurance and fees "
               f"CHF {_fmt(ref['insurance_fees'])}, electricity CHF {_fmt(ref['energy'])}.")
    if cur:
        verdict += f" {cur['year'][:4]} so far: CHF {_fmt(cur['total'])}, of which maintenance and repairs CHF {_fmt(cur['maintenance'])}."
    res = {"verdict": verdict,
           "per_year": [{k: r[k] for k in ("year", *COLS, "total")} for r in rows],
           "largest_single_repair_payment": {"date": big.date, "text": big.text[:80], "amount": _chf(-_c(big.amount))} if big else None,
           "notes": "Amortisation repays the mortgage (it is not a running cost). "
                    "Electricity is the whole household bill (incl. heat pump). The current year runs to today, so the "
                    "Q4 interest due 31 December is not included yet. Payments from the house savings account are included."}
    blocks = [{"kind": "table", "title": "What the house costs per year", "pinnable": True,
               "booking_ids": [i for r in rows for i in r["ids"]][:400],
               "spec": {"type": "table", "title": "What the house costs per year", "currency": "CHF",
                        "columns": [{"key": "year", "label": "Year"}] + [{"key": c, "label": COL_LABEL[c], "format": "currency"} for c in COLS]
                                   + [{"key": "total", "label": "Total", "format": "currency"}],
                        "rows": [{**{k: r[k] for k in ("year", *COLS, "total")}, "_booking_ids": r["ids"]} for r in rows],
                        "footnote": "From your private and house savings accounts. Maintenance & repairs: craftsmen (e.g. Haustechnik, "
                                    "Gartenbau, Malerei), DIY stores and purchases paid from the house reserve. Insurance & fees: building "
                                    "and household insurance, water, sewage, waste. Amortisation repays the mortgage."}},
              {"kind": "chart", "title": "House costs per year", "pinnable": True,
               "booking_ids": [i for r in rows for i in r["ids"]][:400],
               "spec": {"type": "bar", "title": "House costs per year", "currency": "CHF",
                        "data": [{"label": r["year"][:4], "value": r[c], "series": COL_LABEL[c], "booking_ids": r["ids_by_col"][c][:200]}
                                 for r in rows for c in COLS]}}]
    return res, blocks


# ------------------------------------------------------------------------------------------------ 6 total debt
def c_of(e: Entry):
    return CONTRACT_RE.search(e.text)


def _instalment_contracts(led: Ledger) -> list[dict]:
    """External instalment contracts (car lease, consumer credit) seen only as debits «Rate n/N»."""
    latest: dict[str, tuple[Entry, int, int]] = {}
    for e in _past(led):
        if e.amount >= 0:
            continue
        m = INSTALMENT_RE.search(e.text)
        if not m:
            continue
        c = CONTRACT_RE.search(e.text)
        key = (c.group(1).rstrip(",.") if c else INSTALMENT_RE.sub("", e.text).strip(" ,")[-60:])
        n, total = int(m.group(1)), int(m.group(2))
        if key not in latest or e.date > latest[key][0].date:
            latest[key] = (e, n, total)
    out = []
    for key, (e, n, total) in latest.items():
        left = max(total - n, 0)
        all_es = [x for x in _past(led) if INSTALMENT_RE.search(x.text) and key in (x.text if c_of(x) else INSTALMENT_RE.sub("", x.text))]
        if left == 0:
            continue
        label = c_of(e).group(1).rstrip(",.") if c_of(e) else (e.counterparty or key[:30])
        out.append({"contract": label, "creditor": e.counterparty, "kind": "lease" if LEASE_RE.search(e.text) else "instalment",
                    "description": e.text[:90], "instalment": _chf(-_c(e.amount)), "paid": n, "of": total, "left": left,
                    "remaining": _chf(-_c(e.amount) * left), "last_paid": e.date, "ids": _ids(all_es)})
    return out


def total_debt(led: Ledger) -> tuple[dict, list]:
    rows = []
    for ln in led.loans:
        rows.append({"debt": _loan_label(ln), "creditor": ln.get("lender") or "our bank", "amount": ln.get("balance") or 0.0,
                     "basis": f"balance on {_ddmmyyyy(ln.get('balance_date'))}", "ids": []})
    inst = _instalment_contracts(led)
    for c in inst:
        rows.append({"debt": ("Car lease " if c["kind"] == "lease" else "Instalments ") + c["contract"], "creditor": c["creditor"],
                     "amount": c["remaining"], "basis": f"{c['left']} of {c['of']} instalments of CHF {_fmt(c['instalment'])} still to pay",
                     "ids": c["ids"]})
    if not rows:
        return {"verdict": "I found no mortgage, loan, lease or instalment contract in your data."}, []
    total = _chf(sum(_c(r["amount"]) for r in rows))
    mort = _chf(sum(_c(ln.get("balance") or 0) for ln in led.loans))
    ext = _chf(sum(_c(c["remaining"]) for c in inst))
    parts = []
    if led.loans:
        parts.append(f"mortgage CHF {_fmt(mort)} in {len(led.loans)} tranche{'s' if len(led.loans) != 1 else ''}")
    for c in inst:
        parts.append(f"{'car lease' if c['kind'] == 'lease' else 'instalments'} with {c['creditor']}: {c['left']} instalments of "
                     f"CHF {_fmt(c['instalment'])} = CHF {_fmt(c['remaining'])}")
    verdict = f"In total you owe about CHF {_fmt(total)}: " + "; ".join(parts) + "."
    if any(c["kind"] == "lease" for c in inst):
        verdict += " For the lease this is the sum of the remaining instalments; a residual value or end-of-lease costs are not visible in your bookings."
    res = {"verdict": verdict, "total_chf": total, "mortgage_chf": mort, "external_contracts_chf": ext,
           "debts": [{k: r[k] for k in ("debt", "creditor", "amount", "basis")} for r in rows],
           "not_found": "No other loan, lease or instalment contract found in your data.",
           "note": "Explain neutrally. Never suggest new credit or refinancing."}
    blocks = [{"kind": "table", "title": "What you owe", "pinnable": True, "booking_ids": [i for r in rows for i in r["ids"]][:400],
               "spec": {"type": "table", "title": "What you owe", "currency": "CHF",
                        "columns": [{"key": "debt", "label": "Debt"}, {"key": "creditor", "label": "Creditor"},
                                    {"key": "amount", "label": "Amount", "format": "currency"}, {"key": "basis", "label": "Basis"}],
                        "rows": [{**{k: r[k] for k in ("debt", "creditor", "amount", "basis")}, "_booking_ids": r["ids"]} for r in rows],
                        "footer": {"debt": "Total", "amount": total},
                        "footnote": "Mortgage from the Loans section; external contracts derived from your direct debits («Rate n/N»). "
                                    "Lease: remaining instalments only, residual value not visible."}}]
    return res, blocks


def mortgage_payments_period(led: Ledger, date_from: str | None = None, date_to: str | None = None) -> tuple[dict, list]:
    """Mortgage interest and amortisation in any period (a month, a quarter, this year): the debits already booked plus
    the ones scheduled in the e-banking (the next quarter's charges), per tranche. No contract number needed."""
    if not led.loans and not _loan_bookings(led, "interest"):
        return _no_loans()
    f = date_from or f"{led.today.year}-01-01"
    t = date_to or f"{led.today.year}-12-31"
    if t < f:
        f, t = t, f
    rows = []
    for kind in ("interest", "amortisation"):
        for e in _loan_bookings(led, kind):
            if f <= e.date <= t:
                rows.append({"date": e.date, "kind": kind, "tranche": _loan_label(_loan_of(led, e)), "amount": _chf(-_c(e.amount)),
                             "status": "paid", "ids": [e.id]})
        for u in led.upcoming:
            if u.get("type") == f"loan_{kind}" and f <= str(u.get("due_date")) <= t and u["due_date"] >= led.today.isoformat():
                ln = next((x for x in led.loans if x.get("loan_id") == u.get("source_id")), None)
                rows.append({"date": u["due_date"], "kind": kind, "tranche": _loan_label(ln) if ln else (u.get("description") or "")[:60],
                             "amount": float(u.get("amount_chf") or u.get("amount") or 0),
                             "status": "scheduled (provisional)" if u.get("provisional") else "scheduled", "ids": []})
    rows.sort(key=lambda r: (r["date"], r["kind"], r["tranche"]))
    period = f"{_ddmmyyyy(f)} to {_ddmmyyyy(t)}"
    if not rows:
        return {"verdict": f"No mortgage interest or amortisation is booked or scheduled from {period}.", "date_from": f, "date_to": t}, []
    interest = _chf(sum(_c(r["amount"]) for r in rows if r["kind"] == "interest"))
    amort = _chf(sum(_c(r["amount"]) for r in rows if r["kind"] == "amortisation"))
    def _list(kind):
        return "; ".join(f"{r['tranche']} CHF {_fmt(r['amount'])} ({r['status']}, {_ddmmyyyy(r['date'])})" for r in rows if r["kind"] == kind)
    verdict = f"From {period} your mortgage interest is CHF {_fmt(interest)}"
    verdict += (": " + _list("interest") + "." if interest else ".")
    if amort:
        verdict += f" Amortisation (repayment, not interest): CHF {_fmt(amort)}: " + _list("amortisation") + "."
    if any("provisional" in r["status"] for r in rows):
        verdict += " The SARON tranche's amount is provisional: SARON is set at the end of the quarter."
    res = {"verdict": verdict, "date_from": f, "date_to": t, "interest_chf": interest, "amortisation_chf": amort,
           "items": [{k: r[k] for k in ("date", "kind", "tranche", "amount", "status")} for r in rows]}
    blocks = [{"kind": "table", "title": f"Mortgage payments {period}", "pinnable": True,
               "booking_ids": [i for r in rows for i in r["ids"]][:400],
               "spec": {"type": "table", "title": f"Mortgage payments {period}", "currency": "CHF",
                        "columns": [{"key": "date", "label": "Date", "format": "date"}, {"key": "tranche", "label": "Tranche"},
                                    {"key": "kind", "label": ""}, {"key": "amount", "label": "Amount", "format": "currency"},
                                    {"key": "status", "label": ""}],
                        "rows": [{**{k: r[k] for k in ("date", "tranche", "kind", "amount", "status")}, "_booking_ids": r["ids"]} for r in rows],
                        "footnote": "Booked debits and the charges scheduled in your e-banking."}}]
    return res, blocks


def loans_overview(led: Ledger, lease_first: bool = False) -> dict:
    """Every loan the customer has: each mortgage tranche from /loans (amount, rate, maturity, amortisation) AND the
    external instalment contracts (car lease, consumer credit) seen in the bookings / scheduled debits (same logic as
    total_debt). Used by get_loans, so «my lease», «Leasingrate» or «explain my mortgage» never miss a contract."""
    tranches = []
    for ln in led.loans:
        rate = (f"{ln['interest_rate']:.2f} % fixed" if ln.get("rate_type") == "fixed" and ln.get("interest_rate") is not None
                else f"SARON + {ln['margin']:.2f} %" if ln.get("margin") is not None else
                (f"{ln['interest_rate']:.2f} %" if ln.get("interest_rate") is not None else "rate not stated"))
        am = float(ln.get("amortisation_amount") or 0)
        per_year = {"monthly": 12, "quarterly": 4, "semi-annual": 2, "semiannual": 2, "half-yearly": 2, "yearly": 1, "annual": 1, "annually": 1}.get(
            str(ln.get("amortisation_frequency") or "").lower())
        amort = (f", amortisation CHF {_fmt(am)} {ln.get('amortisation_frequency') or ''}".rstrip()
                 + (f" = CHF {_fmt(_chf(_c(am) * per_year))} per year" if per_year and per_year > 1 else "") if am else "")
        tranches.append({"tranche": _loan_label(ln), "amount": ln.get("balance"), "rate": rate,
                         "matures": _ddmmyyyy(ln.get("maturity_date")) if ln.get("maturity_date") else "open-ended",
                         "interest_per_year": ln.get("annual_interest_chf"), "amortisation": amort.lstrip(", ") or "none"})
    inst = _instalment_contracts(led)
    nxt = {}
    for u in led.upcoming:
        for c in inst:
            if c["contract"] in (u.get("description") or "") and (c["contract"] not in nxt or u["due_date"] < nxt[c["contract"]]["due_date"]):
                nxt[c["contract"]] = u
    contracts = []
    for c in inst:
        n = nxt.get(c["contract"])
        contracts.append({"contract": ("Car lease " if c["kind"] == "lease" else "Instalment contract ") + c["contract"], "creditor": c["creditor"],
                          "monthly_rate": c["instalment"], "paid": f"{c['paid']} of {c['of']}", "instalments_left": c["left"],
                          "remaining": c["remaining"], "next_debit": _ddmmyyyy(n["due_date"]) if n else None,
                          "description": c["description"].split(",", 1)[-1].strip()})
    parts = []
    if tranches:
        parts.append(f"Your mortgage has {len(tranches)} tranche{'s' if len(tranches) != 1 else ''}, CHF {_fmt(_chf(sum(_c(t['amount'] or 0) for t in tranches)))} in total: "
                     + "; ".join(f"{t['tranche']} CHF {_fmt(t['amount'] or 0)} at {t['rate']}, "
                                 + (f"until {t['matures']}" if t["matures"] != "open-ended" else "open-ended")
                                 + (f", {t['amortisation']}" if t["amortisation"] != "none" else "") for t in tranches) + ".")
    for c in contracts:
        parts.append(f"{c['contract']} with {c['creditor']}: CHF {_fmt(c['monthly_rate'])} per month, instalment {c['paid']} paid"
                     + (f" (next debit {c['next_debit']})" if c["next_debit"] else "")
                     + f", {c['instalments_left']} instalments = CHF {_fmt(c['remaining'])} still to pay.")
    if lease_first and contracts and tranches:   # «my car lease»: the lease first, the mortgage after
        parts = parts[1:] + parts[:1]
    verdict = " ".join(parts) if parts else "I found no mortgage, loan, lease or instalment contract in your data."
    if any(c["contract"].startswith("Car lease") for c in contracts):
        verdict += " For the lease, a residual value or end-of-lease costs are not visible in your bookings."
    return {"verdict": verdict, "mortgage_tranches": tranches, "external_contracts": contracts,
            "note": "External contracts (leasing, instalments) are derived from your direct debits «Rate n/N». Explain neutrally; never suggest new credit."}


def net_worth(led: Ledger) -> tuple[dict, list]:
    """Net worth computed in code: all accounts + securities depot − mortgages/loans − remaining lease and instalments."""
    acc_rows = [{"item": a.get("name") or a.get("account_id"), "kind": "Account", "amount": float(a.get("current_balance_chf") or a.get("current_balance") or 0), "ids": []}
                for a in led.accounts]
    pf = led.portfolio or {}
    dep = float(pf.get("total_value_chf") or 0)
    debt, _ = total_debt(led)
    debts = debt.get("debts") or []
    acc_c = sum(_c(r["amount"]) for r in acc_rows)
    dep_c = _c(dep)
    debt_c = sum(_c(d["amount"]) for d in debts)
    net = _chf(acc_c + dep_c - debt_c)
    rows = acc_rows + ([{"item": "Securities depot" + (f" (as of {_ddmmyyyy(pf.get('as_of'))})" if pf.get("as_of") else ""), "kind": "Depot", "amount": dep, "ids": []}] if dep else [])
    rows += [{"item": d["debt"], "kind": "Debt", "amount": -float(d["amount"]), "ids": []} for d in debts]
    parts = [f"accounts CHF {_fmt(_chf(acc_c))}"] + ([f"securities depot CHF {_fmt(dep)}"] if dep else [])
    minus = [f"{d['debt']} CHF {_fmt(d['amount'])}" for d in debts]
    verdict = (f"Your net worth is CHF {_fmt(net)}: " + " + ".join(parts)
               + (" minus " + ", ".join(minus) + f" (debts in total CHF {_fmt(_chf(debt_c))})" if debts else " (no mortgage, loan or lease found)") + "."
               + (" The house itself is not included: its market value is not in your banking data." if led.loans else ""))
    res = {"verdict": verdict, "net_worth_chf": net, "accounts_chf": _chf(acc_c), "depot_chf": dep, "debts_chf": _chf(debt_c),
           "debts": [{k: d[k] for k in ("debt", "amount")} for d in debts],
           "note": "State the net worth and how it is made up. Never add the value of a house or anything not listed."}
    blocks = [{"kind": "table", "title": "Net worth", "pinnable": True, "booking_ids": [],
               "spec": {"type": "table", "title": "Net worth", "currency": "CHF",
                        "columns": [{"key": "item", "label": ""}, {"key": "kind", "label": "Type"}, {"key": "amount", "label": "Amount", "format": "currency"}],
                        "rows": [{k: r[k] for k in ("item", "kind", "amount")} for r in rows],
                        "footer": {"item": "Net worth", "amount": net},
                        "footnote": "Accounts and depot today minus mortgages, loans and remaining lease/instalments. Property value not included."}}]
    return res, blocks


# ------------------------------------------------------------------------------------------------ 7 house reserve
def house_reserve_check(led: Ledger) -> tuple[dict, list]:
    house = _house_account(led)
    if not house:
        return {"verdict": "I found no savings account for the house (e.g. «Sparkonto Haus»)."}, []
    hid = house["account_id"]
    bal = float(house.get("current_balance_chf", house.get("current_balance", 0)))
    goal_txt = house.get("savings_goal") or ""
    m = TARGET_RE.search(goal_txt)
    target = float(m.group(1).replace("'", "").replace("’", "")) if m else None
    past = _past(led)
    # money that went into the account per month (standing order)
    so = [s for s in led.standing_orders if s.get("credit_account_id") == hid and s.get("status", "active") == "active"]
    monthly_in = _chf(sum(_c(s["amount"]) for s in so if s.get("frequency") == "monthly"))
    # repairs / replacements in the past: non-routine maintenance (all accounts), grouped by counterparty + year
    groups: dict[tuple[str, str], list[Entry]] = defaultdict(list)
    for e in past:
        if _house_class(e, hid) == "maintenance" and not ROUTINE_RE.search(e.text):
            name = e.counterparty or (FROM_RESERVE_RE.search(e.text).group(1) if FROM_RESERVE_RE.search(e.text) else e.text[:40])
            groups[(name, e.date[:4])].append(e)
    repairs = []
    for (name, y), es in groups.items():
        amt = _chf(-sum(_c(e.amount) for e in es))
        what = FROM_RESERVE_RE.search(es[0].text)
        if es[0].type == "account_transfer" and what:
            label = f"{what.group(1)} (paid from the house account)"
        else:
            rest = re.sub(r"^(Zahlung QR-Rechnung|eBill-Zahlung|Kartenzahlung Debit Mastercard [\d.]+)\s*", "", es[0].text)
            if es[0].counterparty and rest.startswith(es[0].counterparty):
                rest = rest[len(es[0].counterparty):].lstrip(", ")
            first = re.split(r",|\(", rest)[0].strip()
            label = f"{first} ({es[0].counterparty})" if first and es[0].counterparty else (first or rest)[:60]
        repairs.append({"what": label, "year": y, "amount": amt, "ids": _ids(es)})
    repairs.sort(key=lambda r: -r["amount"])
    big = [r for r in repairs if r["amount"] >= 1000]
    # regular yearly costs paid from the house account (last 12 months, without the repairs above)
    since = (led.today - dt.timedelta(days=365)).isoformat()
    repair_ids = {i for r in repairs for i in r["ids"]}
    regular = [e for e in past if e.account == hid and e.amount < 0 and e.date >= since and not e.own_transfer
               and e.id not in repair_ids]
    regular_sum = _chf(-sum(_c(e.amount) for e in regular))
    gap = _chf(_c(bal) - _c(target)) if target is not None else None
    verdict = f"Your {house['name']} holds CHF {_fmt(bal)}"
    if target is not None:
        verdict += (f", CHF {_fmt(abs(gap))} below" if gap < 0 else f", CHF {_fmt(gap)} above") + f" the minimum reserve of CHF {_fmt(target)} you set for this account."
    else:
        verdict += "."
    if big:
        largest = big[0]
        smaller = [r for r in big[1:] if r["amount"] <= bal][:2]
        if smaller:
            verdict += " It would cover repairs the size of " + " or ".join(f"the {r['what']} in {r['year']} (CHF {_fmt(r['amount'])})" for r in smaller) + "."
        left = _chf(_c(bal) - _c(largest["amount"]))
        if left >= 0:
            verdict += (f" A project the size of the {largest['what']} in {largest['year']} "
                        f"(CHF {_fmt(largest['amount'])}) would almost empty it (CHF {_fmt(left)} left), while the account also pays "
                        f"regular house bills of CHF {_fmt(regular_sum)} in the last 12 months.")
        else:
            verdict += (f" A project the size of the {largest['what']} in {largest['year']} (CHF {_fmt(largest['amount'])}) would not be covered "
                        f"(CHF {_fmt(-left)} missing).")
    if monthly_in:
        verdict += f" Your standing order adds CHF {_fmt(monthly_in)} per month."
    res = {"verdict": verdict, "account": house["name"], "balance": bal, "reserve_target_text": goal_txt, "reserve_target": target,
           "difference_to_target": gap, "standing_order_per_month": monthly_in,
           "regular_bills_from_account_last_12_months": regular_sum,
           "past_bigger_repairs": [{k: r[k] for k in ("what", "year", "amount")} for r in big[:5]],
           "instruction": "Answer with the verdict only and stop. The next repair is unknown. Do NOT suggest increasing the standing order, saving more, other savings options, products or loans: the customer asked whether it is enough, not what to do."}
    blocks = [{"kind": "kpi", "title": house["name"], "pinnable": True, "booking_ids": [],
               "spec": {"type": "kpi", "title": house["name"], "value": bal, "currency": "CHF",
                        **({"delta": gap, "delta_label": "vs. reserve target"} if gap is not None else {}),
                        "subtitle": goal_txt or None,
                        "footnote": f"Standing order CHF {_fmt(monthly_in)} per month · regular house bills from this account in the last "
                                    f"12 months CHF {_fmt(regular_sum)}."}},
              {"kind": "table", "title": "Bigger repairs in the past", "pinnable": True,
               "booking_ids": [i for r in big for i in r["ids"]],
               "spec": {"type": "table", "title": "Bigger repairs in the past", "currency": "CHF",
                        "columns": [{"key": "year", "label": "Year"}, {"key": "what", "label": "What"},
                                    {"key": "amount", "label": "Amount", "format": "currency"},
                                    {"key": "covered", "label": f"Covered by today's CHF {_fmt(bal)}?"}],
                        "rows": [{"year": r["year"], "what": r["what"], "amount": r["amount"],
                                  "covered": "yes" if r["amount"] <= bal else "no", "_booking_ids": r["ids"]} for r in big],
                        "footnote": "Repairs and replacements from your bookings (yearly services like heat-pump maintenance and "
                                    "garden care are counted as regular bills)."}}]
    return res, blocks


# ------------------------------------------------------------------------------------------------ plugin interface
def _p(desc: str, props: dict | None = None) -> dict:
    return {"description": desc, "parameters": {"type": "object", "properties": props or {}}}


TOOL_DEFS = {
    "mortgage_interest_paid": _p(
        "Mortgage interest actually paid in a year, per tranche, from the interest debits, and where it goes in the tax return "
        "(debt interest). Use for «how much mortgage interest did we pay», «Hypothekarzins für die Steuererklärung», «can I deduct it». "
        "Never computes tax.",
        {"year": {"type": "integer", "description": "calendar year, default last year"}}),
    "saron_rate_history": _p(
        "Interest rate charged on the SARON mortgage per quarter over the last years, as a line chart. Use for «SARON rate history», "
        "«how did my SARON interest change».",
        {"years": {"type": "integer", "description": "look-back in years, default 3"}}),
    "mortgage_maturities": _p(
        "All mortgage tranches with maturity date, the next one to mature, the renewal deadline and what happens without a decision, "
        "plus a neutral list of options. Use for «when does my mortgage mature», «what do I have to decide», «renewal offer». Never recommends an option.",
        {}),
    "saron_scenario": _p(
        "What-if: how the interest cost changes if SARON goes up (or down) by N percentage points, per year, quarter and month, "
        "on today's SARON balance. Use for «what if rates/SARON rise by 1 %».",
        {"change_pct": {"type": "number", "description": "change in percentage points, e.g. 1 or -0.5; default 1"}}),
    "house_costs_per_year": _p(
        "What the house costs per year: mortgage interest, amortisation, maintenance and repairs (craftsmen, garden, painter…), "
        "building insurance and municipal fees, electricity; table and chart per year. Use for «what does the house cost us per year».",
        {}),
    "total_debt": _p(
        "Everything the customer owes: mortgage tranches at our bank plus external leases and instalment contracts found in the debits "
        "(remaining instalments). Use for «how much do we owe in total», «including the car lease».",
        {}),
    "mortgage_payments_period": _p(
        "Mortgage interest and amortisation in a period (a month, a quarter, this year), booked and scheduled, per tranche. "
        "Use for «what do I pay in December for mortgage interest», «Hypozins Q4», «ammortamento quest'anno». No contract number needed.",
        {"date_from": {"type": "string", "description": "YYYY-MM-DD"}, "date_to": {"type": "string", "description": "YYYY-MM-DD"}}),
    "net_worth": _p(
        "Net worth: all accounts + securities depot minus mortgages, loans and remaining lease/instalments. Use for «net worth», «Nettovermögen», "
        "«patrimonio netto», «patrimoine net», «total wealth after deducting the mortgage».",
        {}),
    "house_reserve_check": _p(
        "Is the house savings account enough? Balance vs. its reserve target, past bigger repairs from the bookings, regular house "
        "bills and the monthly standing order. Use for «is our house savings account enough for the next repair».",
        {}),
}

_FUN = {"mortgage_interest_paid": lambda led, a: mortgage_interest_paid(led, a.get("year")),
        "saron_rate_history": lambda led, a: saron_rate_history(led, a.get("years") or 3),
        "mortgage_maturities": lambda led, a: mortgage_maturities(led),
        "saron_scenario": lambda led, a: saron_scenario(led, a.get("change_pct", 1.0)),
        "house_costs_per_year": lambda led, a: house_costs_per_year(led),
        "total_debt": lambda led, a: total_debt(led),
        "net_worth": lambda led, a: net_worth(led),
        "house_reserve_check": lambda led, a: house_reserve_check(led),
        "mortgage_payments_period": lambda led, a: mortgage_payments_period(led, a.get("date_from"), a.get("date_to"))}


def run(led: Ledger, name: str, args: dict) -> tuple[dict, list[dict]]:
    return _FUN[name](led, args or {})
