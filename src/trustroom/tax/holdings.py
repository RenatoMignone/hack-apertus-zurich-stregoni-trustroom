"""Debts (the bank's own mortgages/loans) and securities for the E-Steuerauszug, from the banking API and the bookings.

Pure functions (no HTTP), shared by the eCH-0196 export (export.py) and the chat answer (tools/execution.py):

  liabilities(loans, loan_tx, entries, ref_day, year)  -> one dict per loan: balance at ref_day, debt interest paid in
      the period (each payment matched to the customer's booking), amortisation in the period.
  securities(positions, depot_tx, entries, ref_day, year) -> one dict per position held at ref_day: quantity, tax value
      (last close <= ref_day x FX of the API, or None = «Kurs per Stichtag fehlt»), dividends/distributions booked.
  etax_sentence(summary, lang) -> one short sentence for the chat answer (de/en/it/fr), figures CHF with two decimals.

Nothing is estimated: a value the data does not give stays None. No tax is calculated.
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import ROUND_HALF_UP, Decimal

MAX_PRICE_AGE_DAYS = 4      # last close at most 4 days before the reference day (weekend + a holiday), else no value
VST_RATE = Decimal("0.35")


def _r2(x) -> float:
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _g(e, k, default=None):
    """Entry attribute for both ledger Entry objects and plain dicts (tests)."""
    return getattr(e, k, None) if not isinstance(e, dict) else e.get(k, default)


def _entries_by_id(entries) -> dict:
    return {_g(e, "id"): e for e in entries or []}


# ------------------------------------------------------------------------------------------------ liabilities
def liabilities(loans: list[dict], loan_tx: list[dict] | None, entries, ref_day: dt.date, year: int) -> list[dict]:
    """Every loan of the bank that is open at ref_day.

    Balance: `balance_after` of the last loan transaction up to ref_day; without loan transactions, the API balance
    plus the amortisation booked after ref_day. Interest: the loan's interest transactions in [year-01-01, ref_day],
    each matched to its booking (`booking_id`): date and amount come from the booking. Bookings of type
    `loan_interest` naming the loan's contract number that have no loan transaction are added too (so the figure is
    the same with or without /loan-transactions)."""
    ref, y0 = ref_day.isoformat(), f"{year}-01-01"
    by_id = _entries_by_id(entries)
    out = []
    for ln in loans or []:
        if ln.get("start_date") and ln["start_date"] > ref:
            continue
        num = str(ln.get("number") or "")
        txs = sorted((t for t in loan_tx or [] if t.get("loan_id") == ln.get("loan_id")),
                     key=lambda t: (t["value_date"], t.get("type") == "amortisation"))
        upto = [t for t in txs if t["value_date"] <= ref]
        own = [e for e in entries or [] if num and num in (_g(e, "text") or "")]
        if upto:
            bal = float(upto[-1]["balance_after"])
        else:
            later_tx = sum(float(t["amount"]) for t in txs if t.get("type") == "amortisation" and t["value_date"] > ref)
            later_bk = sum(-float(_g(e, "amount")) for e in own if _g(e, "type") == "loan_amortisation" and _g(e, "date") > ref)
            bal = float(ln.get("balance") or 0) + (later_tx if txs else later_bk)
        payments, used = [], set()
        for t in txs:
            if t.get("type") != "interest" or not (y0 <= t["value_date"] <= ref):
                continue
            b = by_id.get(t.get("booking_id"))
            if b is not None:
                used.add(_g(b, "id"))
                payments.append({"date": _g(b, "date"), "amount": _r2(abs(float(_g(b, "amount")))), "booking_id": _g(b, "id"),
                                 "period_from": t.get("period_from"), "period_to": t.get("period_to"), "matched": True})
            else:
                payments.append({"date": t["value_date"], "amount": _r2(float(t["amount"])), "booking_id": t.get("booking_id") or "",
                                 "period_from": t.get("period_from"), "period_to": t.get("period_to"), "matched": False})
        for e in own:
            if _g(e, "type") == "loan_interest" and _g(e, "id") not in used and y0 <= _g(e, "date") <= ref:
                m = re.search(r"(\d{2}\.\d{2}\.\d{4})\s*[–-]\s*(\d{2}\.\d{2}\.\d{4})", _g(e, "text") or "")
                iso = lambda s: dt.datetime.strptime(s, "%d.%m.%Y").date().isoformat()  # noqa: E731
                payments.append({"date": _g(e, "date"), "amount": _r2(abs(float(_g(e, "amount")))), "booking_id": _g(e, "id"),
                                 "period_from": iso(m.group(1)) if m else None, "period_to": iso(m.group(2)) if m else None,
                                 "matched": True})
        payments.sort(key=lambda p: (p["date"], p["booking_id"]))
        amort = [e for e in own if _g(e, "type") == "loan_amortisation" and y0 <= _g(e, "date") <= ref]
        out.append({"loan_id": ln.get("loan_id"), "number": num or ln.get("loan_id"), "product": ln.get("product") or "Kredit",
                    "name": f"{ln.get('product') or 'Kredit'} {num}".strip(), "currency": ln.get("currency") or "CHF",
                    "start_date": ln.get("start_date"), "balance": _r2(bal), "interest": payments,
                    "interest_total": _r2(sum(Decimal(str(p["amount"])) for p in payments)),
                    "amortisation_total": _r2(sum(Decimal(str(-float(_g(e, "amount")))) for e in amort)),
                    "amortisation_ids": [_g(e, "id") for e in amort]})
    return out


# ------------------------------------------------------------------------------------------------ securities
_QTY = re.compile(r"(\d+(?:\.\d+)?)\s*Anteile")
_PER_UNIT = re.compile(r"à\s*CHF\s*(\d+(?:\.\d+)?)")
_STOP = {"ishares", "core", "etf", "ucits", "acc", "dist", "the", "und", "and"}


def _qty_at(isin: str, depot_tx: list[dict], day: str) -> float:
    return sum(float(t["quantity"]) * (-1 if t.get("side") in ("sell", "transfer_out") else 1)
               for t in depot_tx or [] if t.get("isin") == isin and t.get("trade_date", "") <= day)


def _name_score(name: str, text: str) -> int:
    words = [w for w in re.findall(r"[a-zà-ü0-9]+", name.lower()) if w not in _STOP and len(w) >= 2]
    tw = re.findall(r"[a-zà-ü0-9]+", text.lower())
    return sum(1 for w in words if any(t == w or (len(t) >= 3 and w.startswith(t)) for t in tw))


def securities(positions: list[dict], depot_tx: list[dict] | None, entries, ref_day: dt.date, year: int) -> list[dict]:
    ref, y0 = ref_day.isoformat(), f"{year}-01-01"
    held = []
    for pos in positions or []:
        q = round(_qty_at(pos["isin"], depot_tx, ref), 4) if depot_tx else round(float(pos.get("quantity") or 0), 4)
        if q > 0:
            held.append((pos, q))
    # dividends / distributions booked in the period, matched to a position by the quantity named in the booking
    # («144.6650 Anteile» = the quantity held on the payment date), else by the security name
    divs = {p["isin"]: [] for p, _ in held}
    for e in entries or []:
        if _g(e, "type") != "dividend" or not (y0 <= (_g(e, "date") or "") <= ref):
            continue
        text = _g(e, "text") or ""
        mq = _QTY.search(text)
        pick = None
        if mq and depot_tx:
            n = float(mq.group(1))
            hits = [p for p, _ in held if abs(_qty_at(p["isin"], depot_tx, _g(e, "date")) - n) < 0.001]
            pick = hits[0] if len(hits) == 1 else None
        if pick is None:
            scored = sorted(((_name_score(p["name"], text), p) for p, _ in held), key=lambda x: -x[0])
            if scored and scored[0][0] > 0 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
                pick = scored[0][1]
        if pick is None:
            continue
        net = Decimal(str(_g(e, "amount")))
        mu = _PER_UNIT.search(text)
        if mq and mu:
            gross = (Decimal(mq.group(1)) * Decimal(mu.group(1))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        elif "VST" in text or "Verrechnungssteuer" in text:
            gross = (net / (1 - VST_RATE)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            gross = net
        divs[pick["isin"]].append({"date": _g(e, "date"), "booking_id": _g(e, "id"), "net": float(net), "gross": float(gross),
                                   "vst": float(gross - net), "quantity": float(mq.group(1)) if mq else None,
                                   "per_unit": float(mu.group(1)) if mu else None, "text": text})
    out = []
    for pos, q in held:
        price, pdate, fx = pos.get("price"), pos.get("price_date"), pos.get("fx_rate")
        cur = pos.get("currency") or "CHF"
        value, missing = None, None
        try:
            age = (ref_day - dt.date.fromisoformat(str(pdate)[:10])).days if pdate else None
        except ValueError:
            age = None
        if price is None or age is None or age < 0 or age > MAX_PRICE_AGE_DAYS:
            missing = "Kurs per Stichtag fehlt"
        elif cur != "CHF" and not fx:
            missing = "Devisenkurs per Stichtag fehlt"
        else:
            rate = float(fx) if cur != "CHF" else 1.0
            if pos.get("market_value_chf") is not None and abs(float(pos.get("quantity") or 0) - q) < 0.0001:
                value = _r2(pos["market_value_chf"])          # the API's own valuation of the same quantity
            else:
                value = _r2(Decimal(str(q)) * Decimal(str(price)) * Decimal(str(rate)))
        d = divs.get(pos["isin"], [])
        out.append({"depot_id": pos.get("depot_id"), "depot": (pos.get("depot_name") or pos.get("depot_id") or "").replace("Depot ", ""),
                    "isin": pos["isin"], "name": pos["name"], "currency": cur,
                    "category": "BOND" if "oblig" in (pos.get("asset_class") or "").lower() else "FUND",
                    "quantity": q, "unit_price": float(price) if price is not None and not missing else None,
                    "price_date": pdate if not missing else None, "fx_rate": (float(fx) if fx else None) if cur != "CHF" else None,
                    "value": value, "missing": missing, "payments": d,
                    "gross_a": _r2(sum(Decimal(str(x["gross"])) for x in d)), "vst": _r2(sum(Decimal(str(x["vst"])) for x in d))})
    return out


def fmt_qty(q: float) -> str:
    """Quantity without float noise and without losing decimals (never %g, which keeps 6 significant digits)."""
    s = f"{q:.4f}".rstrip("0").rstrip(".")
    return s or "0"


# ------------------------------------------------------------------------------------------------ chat sentence
def chf(x) -> str:
    v = float(x or 0)
    return ("-" if v < 0 else "") + f"{abs(v):,.2f}".replace(",", "'")


def _de_date(iso: str) -> str:
    return dt.date.fromisoformat(iso).strftime("%d.%m.%Y")


SENTENCE = {
    "de": "Im E-Steuerauszug stehen auch Ihre Schulden bei der Bank: CHF {debt} per {day} ({n} {loans}) und Schuldzinsen {year} von CHF {interest} ({k} Buchungen).",
    "en": "The e-tax statement also lists your debts with the bank: CHF {debt} as of {day} ({n} {loans}) and {year} debt interest of CHF {interest} ({k} bookings).",
    "it": "L'estratto fiscale elettronico riporta anche i suoi debiti presso la banca: CHF {debt} al {day} ({n} {loans}) e interessi passivi {year} di CHF {interest} ({k} registrazioni).",
    "fr": "Le relevé fiscal électronique indique aussi vos dettes auprès de la banque : CHF {debt} au {day} ({n} {loans}) et des intérêts passifs {year} de CHF {interest} ({k} écritures).",
}
LOANS = {"de": ("Kredit", "Kredite"), "en": ("loan", "loans"), "it": ("prestito", "prestiti"), "fr": ("prêt", "prêts")}



def etax_summary(led, year: int) -> dict:
    """Debts and securities as the E-Steuerauszug will show them, from the ledger (no extra API call).

    Interest comes from the `loan_interest` bookings naming each loan's contract number, balances from the API balance
    minus the amortisation booked after the reference day: the same figures as the export (which also reads
    /loan-transactions)."""
    today = led.today
    ref_day = today if (year == today.year and today < dt.date(year, 12, 31)) else dt.date(year, 12, 31)
    libs = liabilities(led.loans or [], None, led.entries, ref_day, year) if year <= today.year else []
    out = {"year": year, "reference_date": ref_day.isoformat(), "loans": len(libs),
           "debt_total": _r2(sum(Decimal(str(x["balance"])) for x in libs)),
           "debt_interest": _r2(sum(Decimal(str(x["interest_total"])) for x in libs)),
           "debt_interest_bookings": [p["booking_id"] for x in libs for p in x["interest"] if p.get("booking_id")],
           "debts": [{"name": x["name"], "balance": x["balance"], "interest_paid": x["interest_total"],
                      "booking_ids": [p["booking_id"] for p in x["interest"] if p.get("booking_id")]} for x in libs]}
    return out


def etax_sentence(summary: dict, lang: str = "en") -> str:
    """One short sentence for the chat answer; empty when the customer has no debts with the bank."""
    lang = lang if lang in SENTENCE else "en"
    if not summary or not summary.get("loans"):
        return ""
    day = _de_date(summary["reference_date"])
    n = int(summary["loans"])
    return SENTENCE[lang].format(debt=chf(summary["debt_total"]), day=day, n=n, loans=LOANS[lang][0 if n == 1 else 1],
                              year=summary["year"], interest=chf(summary["debt_interest"]),
                              k=len(summary.get("debt_interest_bookings") or []))


__all__ = ["liabilities", "securities", "fmt_qty", "etax_summary", "etax_sentence"]
