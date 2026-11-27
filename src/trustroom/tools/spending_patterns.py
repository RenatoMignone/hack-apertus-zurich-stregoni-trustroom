"""TrustRoom tools for the challenge's core questions (all personas) and Lukas's everyday questions.

Plugin module (see app.py, PLUGINS): TOOL_DEFS + run(led, name, args) -> (result_for_model, blocks).

Every figure is computed here in integer centimes from the ledger (banking API) and every block links to the
booking IDs behind it. The result for the model is short and carries a pre-computed `verdict` sentence with the key
figures, so the 8B model only has to phrase it. No investment advice, no provider recommendation, no tax computation.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
import statistics
from collections import Counter, defaultdict

import httpx

from trustroom.banking import analytics as A
from trustroom.banking import ledger as LG
from trustroom.banking.ledger import Entry, Ledger

_c, _chf, _ids = A._c, A._chf, A._ids

MONTHS = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
MONTHS_DE = {"januar": 1, "februar": 2, "märz": 3, "maerz": 3, "april": 4, "mai": 5, "juni": 6, "juli": 7, "august": 8,
             "september": 9, "oktober": 10, "november": 11, "dezember": 12}


def chf(x: float) -> str:
    """Swiss amount, e.g. CHF 2'800.00."""
    return "CHF " + f"{x:,.2f}".replace(",", "'")


def dmy(iso: str) -> str:
    return f"{iso[8:10]}.{iso[5:7]}.{iso[:4]}"


def mlabel(ym: str) -> str:
    return f"{MONTHS[int(ym[5:7])]} {ym[:4]}"


def _month_end(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    return f"{ym}-{calendar.monthrange(y, m)[1]:02d}"


def _ext(led: Ledger) -> list[Entry]:
    return A.external(led)


def _row_ids(es: list[Entry], n: int = 200) -> list[str]:
    return _ids(es)[:n]


# ------------------------------------------------------------------------------------------------ card details
# The ledger keeps card purchases without country/channel/original currency; we read them once per ledger from the
# banking API (same token as the ledger, found through the ledger cache) and fall back to the booking text.
_META: dict[int, tuple[Ledger, dict]] = {}


def card_meta(led: Ledger) -> dict:
    hit = _META.get(id(led))
    if hit and hit[0] is led:
        return hit[1]
    meta: dict = {}
    token = next((t for t, (_, l) in LG._cache.items() if l is led), None)
    if token:
        try:
            with httpx.Client(base_url=LG.BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=20) as h:
                for card in h.get("/cards").json().get("items", []):
                    off = 0
                    while True:
                        page = h.get(f"/cards/{card['card_id']}/transactions", params={"limit": 500, "offset": off}).json()
                        for t in page.get("items", []):
                            meta[t["card_transaction_id"]] = {"country": t.get("country"), "channel": t.get("channel"),
                                                               "currency": t.get("original_currency") or "CHF",
                                                               "original": t.get("original_amount"), "tdate": t.get("transaction_date")}
                        off += len(page.get("items", []))
                        if not page.get("items") or off >= page.get("total", off):
                            break
        except Exception:  # card details are an enrichment: without them we use the booking text
            pass
    if len(_META) > 16:
        _META.clear()
    _META[id(led)] = (led, meta)
    return meta


def tdate(e: Entry, meta: dict) -> str:
    """Date of the purchase itself (card purchases are booked a few days later)."""
    m = meta.get(e.id)
    return (m and m.get("tdate")) or e.date


FX_RE = re.compile(r"\b(EUR|USD|GBP)\s+([\d'.,]+)")


def foreign(e: Entry, meta: dict) -> tuple[str | None, str | None]:
    """(currency, country) of a payment made abroad / in a foreign currency, else (None, None)."""
    m = meta.get(e.id)
    if m:
        if m["currency"] != "CHF" or (m["country"] not in (None, "CH") and m["channel"] == "pos"):
            return m["currency"], m["country"]
        return None, None
    f = FX_RE.search(e.text)
    if f and e.type in ("debit_card", "atm", "international", "credit_card"):
        return f.group(1), None
    return None, None


# ================================================================================================ COMMON
# ------------------------------------------------------------------------------------------------ rent
RENT_RE = re.compile(r"\bmiete\b|mietzins|\brent\b|\bloyer\b|\baffitto\b", re.I)


def _rent_month(e: Entry) -> str | None:
    """Month the rent is FOR, from the booking text («Miete Dezember»), else None."""
    t = e.text.lower()
    m = re.search(r"miete\s+(" + "|".join(MONTHS_DE) + r")(?:\s+(\d{4}))?", t)
    if not m:
        return None
    mon = MONTHS_DE[m.group(1)]
    pay = dt.date.fromisoformat(e.date)
    year = int(m.group(2)) if m.group(2) else (pay.year + 1 if mon < pay.month - 6 else pay.year)
    return f"{year}-{mon:02d}"


def rent_check(led: Ledger, months: int = 3) -> tuple[dict, list[dict]]:
    today = led.today
    rents = [e for e in _ext(led) if e.amount < 0 and RENT_RE.search(e.text + " " + e.counterparty)
             and e.category in ("Wohnen & Nebenkosten", "Sonstiges")]
    if not rents:
        mort = [e for e in _ext(led) if e.type in ("loan_interest", "loan_amortisation") and e.amount < 0]
        if mort:
            last_q = max(e.date for e in mort if e.type == "loan_interest")
            q = [e for e in mort if e.date == last_q]
            interest = [e for e in q if e.type == "loan_interest"]
            nxt = sorted(u["due_date"] for u in led.upcoming if re.search(r"hypothekarzins|zins", (u.get("description") or "").lower()))
            verdict = (f"You do not pay rent: there is no rent payment in your accounts. You own your home; the last mortgage interest was "
                       f"{chf(_chf(-sum(_c(e.amount) for e in interest)))} on {dmy(last_q)}"
                       + (f", the next is due on {dmy(nxt[0])}." if nxt else "."))
            b = {"kind": "table", "title": "Mortgage interest and amortisation", "pinnable": True, "booking_ids": _row_ids(mort[-12:]),
                 "spec": {"type": "table", "title": "Mortgage interest and amortisation", "currency": "CHF",
                          "columns": [{"key": "date", "label": "Date", "format": "date"}, {"key": "text", "label": ""},
                                      {"key": "amount", "label": "Amount", "format": "currency"}],
                          "rows": [{"date": e.date, "text": e.text[:60], "amount": -e.amount, "_booking_ids": e.link_ids} for e in mort[-12:]]}}
            return {"rent_payments_found": 0, "verdict": verdict}, [b]
        return {"rent_payments_found": 0, "verdict": "I found no rent payment in your accounts in the last 36 months."}, []
    first = today.replace(day=1)
    tagged = all(_rent_month(e) for e in rents[-6:])
    by_for = defaultdict(list)
    for e in rents:
        by_for[_rent_month(e) if tagged else e.date[:7]].append(e)
    landlord = Counter(e.counterparty for e in rents[-6:]).most_common(1)[0][0]
    if tagged:   # rent «for» the last N months including this one; next month's rent is often paid in advance
        check = [A._month_add(first, -i).strftime("%Y-%m") for i in range(months - 1, -1, -1)]
    else:        # the last N full months of payment; this month's payment if already made or scheduled
        check = [A._month_add(first, -i).strftime("%Y-%m") for i in range(months, 0, -1)]
    extra = (A._month_add(first, 1) if tagged else first).strftime("%Y-%m")

    def scheduled(k):
        for u in led.upcoming:
            if u["payee_name"] != landlord and not RENT_RE.search(u.get("description") or ""):
                continue
            fake = Entry("", [], u["due_date"], 0, u.get("description") or "", "", "", "", "", False)
            if (_rent_month(fake) if tagged else u["due_date"][:7]) == k:
                return u
        return None

    rows, missing, paid_txt, all_es = [], [], [], []
    for k in check + [extra]:
        es = by_for.get(k, [])
        if es:
            amt = _chf(-sum(_c(e.amount) for e in es))
            rows.append({"month": mlabel(k), "status": "paid", "paid_on": es[-1].date, "amount": amt, "_booking_ids": _ids(es)})
            if k != extra:
                paid_txt.append(f"{MONTHS[int(k[5:7])]} ({chf(amt)}, paid {dmy(es[-1].date)})")
            all_es += es
            continue
        u = scheduled(k)
        if u:
            rows.append({"month": mlabel(k), "status": "scheduled", "paid_on": u["due_date"], "amount": float(u.get("amount_chf") or u["amount"]), "_booking_ids": []})
        elif k != extra:
            rows.append({"month": mlabel(k), "status": "NOT FOUND", "paid_on": "", "amount": 0.0, "_booking_ids": []})
            missing.append(mlabel(k))
    sched = [r for r in rows if r["status"] == "scheduled"]
    basis = "the month the rent is for" if tagged else "the month of payment"
    if missing:
        verdict = f"No rent payment found for {', '.join(missing)}. Paid: {'; '.join(paid_txt) or 'none'}."
    else:
        verdict = f"Yes, your rent was paid for each of the last {len(check)} months: {'; '.join(paid_txt)}."
    if sched:
        verdict += f" The rent for {sched[0]['month']} ({chf(sched[0]['amount'])}) is scheduled for {dmy(sched[0]['paid_on'])}."
    b = {"kind": "table", "title": "Rent payments", "pinnable": True, "booking_ids": _ids(all_es),
         "spec": {"type": "table", "title": "Rent payments", "currency": "CHF", "subtitle": f"To {landlord}, by {basis}",
                  "columns": [{"key": "month", "label": "Rent for" if tagged else "Month"}, {"key": "status", "label": "Status"},
                              {"key": "paid_on", "label": "Date", "format": "date"}, {"key": "amount", "label": "Amount", "format": "currency"}],
                  "rows": rows}}
    return {"landlord": landlord, "verdict": verdict}, [b]


# ------------------------------------------------------------------------------------------------ monthly spending
REFUND_TEXT = re.compile(r"rückerstattung|retoure|gutschrift retour|rückvergütung|remboursement|rimborso|refund", re.I)


def monthly_spending(led: Ledger, months: int = 6, date_from: str | None = None, date_to: str | None = None) -> tuple[dict, list[dict]]:
    months = max(2, min(int(months or 6), 36))
    one = date_from[:7] if date_from and date_to and date_from[:7] == date_to[:7] else None   # «last month», «in October»
    if one:   # enough full months to include the asked month in the chart
        back = (led.today.year - int(one[:4])) * 12 + led.today.month - int(one[5:7])
        months = max(6, min(back, 36)) if back >= 1 else months   # same 6-month window as the chart (same figures)
    r = A.monthly_cashflow(led, months)
    # spending is net of refunds: a shop's credit (card refund, «Gutschrift Retour») or an expense reimbursement
    # («Spesenrückerstattung») gives back money that was spent, it is not income
    refund_c: dict[str, int] = defaultdict(int)
    for e in _ext(led):
        if e.amount > 0 and e.type not in ("salary", "account_transfer", "securities_sell") and (
                e.id.startswith("CTX") or REFUND_TEXT.search(f"{e.text} {e.counterparty}")):
            refund_c[e.date[:7]] += _c(e.amount)
    # mortgage amortisation leaves the customer (to the bank, not to an own account): counted as spending, shown as
    # «Mortgage repayment» (team definition in src/eval/ground_truth.py)
    amort_c: dict[str, int] = defaultdict(int)
    for e in led.entries:
        if e.type == "loan_amortisation" and e.amount < 0 and e.own_transfer and e.date <= led.today.isoformat():
            amort_c[e.date[:7]] += -_c(e.amount)
    rows = [dict(m, spending=_chf(_c(m["spending"]) - refund_c.get(m["month"], 0) + amort_c.get(m["month"], 0))) for m in r["months"]]
    cur = led.today.strftime("%Y-%m")
    cur_es = [e for e in _ext(led) if e.amount < 0 and e.date[:7] == cur]
    cur_c = -sum(_c(e.amount) for e in cur_es) - refund_c.get(cur, 0) + amort_c.get(cur, 0)
    total_c = sum(_c(m["spending"]) for m in rows)
    avg = _chf(total_c // len(rows))
    hi = max(rows, key=lambda m: m["spending"])
    lo = min(rows, key=lambda m: m["spending"])
    # the money-out IDs only (cashflow ids also contain income)
    out_ids = defaultdict(list)
    for e in _ext(led):
        if e.amount < 0:
            out_ids[e.date[:7]].append(e)
    data = [{"label": m["month"], "value": m["spending"], "booking_ids": _row_ids(out_ids[m["month"]])} for m in rows]
    # the biggest one-off payment of the highest month (not rent or other payments that come every month)
    regular = Counter(cp for cp in {(e.counterparty, e.date[:7]) for m in rows for e in out_ids[m["month"]]})
    seen_months = Counter(cp for cp, _ in regular)
    oneoff = [e for e in out_ids[hi["month"]] if seen_months[e.counterparty] < len(rows) - 1]
    big = min(oneoff, key=lambda e: e.amount) if oneoff else None
    big_txt = f", incl. {big.counterparty or big.text[:30]} {chf(-big.amount)}" if big and -big.amount >= 0.15 * hi["spending"] else ""
    verdict = (f"Your spending in the last {len(rows)} full months ({mlabel(rows[0]['month'])} to {mlabel(rows[-1]['month'])}) was "
               f"{chf(_chf(total_c))} in total, on average {chf(avg)} per month; highest in {mlabel(hi['month'])} ({chf(hi['spending'])}{big_txt}), "
               f"lowest in {mlabel(lo['month'])} ({chf(lo['spending'])}). {MONTHS[int(cur[5:7])]} so far (to {dmy(led.today.isoformat())}): {chf(_chf(cur_c))}.")
    asked = next((m for m in rows if m["month"] == one), None) if one else None
    if asked:   # total spending of the month asked for first (the same computation as the chart)
        verdict = (f"In {mlabel(one)} you spent {chf(asked['spending'])} in total (all money out; transfers to your own accounts, "
                   f"pillar 3a and investments are not counted). " + verdict)
    elif one and one == led.today.strftime("%Y-%m"):
        verdict = f"In {MONTHS[int(one[5:7])]} so far (to {dmy(led.today.isoformat())}) you spent {chf(_chf(cur_c))} in total. " + verdict
    b = {"kind": "chart", "title": "Monthly spending", "pinnable": True,
         "booking_ids": [i for m in rows for i in _ids(out_ids[m["month"]])][:400],
         "spec": {"type": "bar", "title": "Spending", "currency": "CHF", "x_label": "Month", "data": data,
                  "subtitle": f"Average {chf(avg)} per month",
                  "footnote": "All money out (cards, bills, rent, TWINT, cash). Transfers to your own accounts, pillar 3a and investments are not counted."}}
    return {"verdict": verdict, "months": [{"month": m["month"], "spending": m["spending"]} for m in rows],
            "average": avg, "current_month_so_far": _chf(cur_c)}, [b]


# ------------------------------------------------------------------------------------------------ online shops
ONLINE_SHOP_RE = re.compile(r"galaxus|digitec|zalando|amazon|brack|aliexpress|temu|ricardo|microspot|etsy|shein|"
                            r"blacksocks|tutti\.ch|ebay|wish\.com|interdiscount\.ch|ikea online|store online|qoqa|bonprix|"
                            r"westwing|nespresso\.com|asos|about you|mytheresa|veepee|manor\.ch|lego\.com|ochsner sport online", re.I)
NOT_SHOP_RE = re.compile(r"airbnb|booking\.com|hotel|airline|air lines|easyjet|klm|edelweiss|vueling|tap air|swiss int|alamo|hertz|"
                         r"strava|netflix|spotify|dropbox|icloud|apple\.com/bill|tamedia|ticketcorner|skipass|bergbahnen|sbb|zvv|uber|smood|"
                         r"nightjet|motel", re.I)


def is_online_shop(e: Entry, meta: dict) -> bool:
    s = e.text + " " + e.counterparty
    if NOT_SHOP_RE.search(s):
        return False
    if ONLINE_SHOP_RE.search(s):
        return True
    m = meta.get(e.id)
    return bool(m and m["channel"] == "online" and e.category in ("Shopping", "Sonstiges"))


def online_shopping(led: Ledger, date_from: str | None = None, date_to: str | None = None) -> tuple[dict, list[dict]]:
    first = led.today.replace(day=1)
    if not date_from:
        lm = A._month_add(first, -1).strftime("%Y-%m")
        date_from, date_to = f"{lm}-01", _month_end(lm)
    date_to = min(date_to or led.today.isoformat(), led.today.isoformat())
    meta = card_meta(led)
    es = [e for e in _ext(led) if date_from <= e.date <= date_to and is_online_shop(e, meta)]
    buys = [e for e in es if e.amount < 0]
    refunds = [e for e in es if e.amount > 0]
    def shop(e):
        k = e.counterparty or e.text[:30]
        if "klarna" in k.lower() and e.text.count(",") >= 1:  # pay-later: name the shop, e.g. «About You (via Klarna)»
            k = e.text.split(",")[1].strip() + " (via Klarna)"
        return k
    by = defaultdict(list)
    for e in buys:
        by[shop(e)].append(e)
    rows = sorted(({"shop": k, "count": len(v), "amount": _chf(-sum(_c(e.amount) for e in v)), "_booking_ids": _ids(v)} for k, v in by.items()),
                  key=lambda r: -r["amount"])
    tot = _chf(-sum(_c(e.amount) for e in buys))
    ref = _chf(sum(_c(e.amount) for e in refunds))
    period = f"{dmy(date_from)} to {dmy(date_to)}"
    if buys:
        top = ", ".join(f"{r['shop']} {chf(r['amount'])}" for r in rows[:4])
        verdict = (f"From {period} you spent {chf(tot)} at online shops in {len(buys)} purchases ({top}"
                   + (", …" if len(rows) > 4 else "") + ")." + (f" Refunds/returns from online shops: {chf(ref)}." if refunds else ""))
    else:
        prev = [e for e in _ext(led) if e.amount < 0 and e.date < date_from and is_online_shop(e, meta)]
        verdict = f"I found no purchases at online shops from {period}" + (
            f"; your last online-shop purchase was {shop(prev[-1])} {chf(-prev[-1].amount)} on {dmy(prev[-1].date)}." if prev else ".")
        refunds = refunds + prev[-1:]  # only to link that purchase from the block
    b = {"kind": "table", "title": f"Online shops {period}", "pinnable": True, "booking_ids": _ids(buys + refunds),
         "spec": {"type": "table", "title": f"Online shops {period}", "currency": "CHF",
                  "columns": [{"key": "shop", "label": "Shop"}, {"key": "count", "label": "Purchases", "format": "number"},
                              {"key": "amount", "label": "Amount", "format": "currency"}],
                  "rows": rows, "footer": {"shop": "Total", "count": len(buys), "amount": tot},
                  "footnote": "Online shops = online retailers and marketplaces (Galaxus, Digitec, Zalando, Amazon, Brack, Ricardo, AliExpress, Temu, …) and other online card purchases of goods. Streaming, travel, tickets, food delivery and second-hand purchases from private persons (e.g. Vinted) are not counted."}}
    return {"period": period, "verdict": verdict, "total": tot, "purchases": len(buys), "refunds": ref,
            "shops": [{k: r[k] for k in ("shop", "count", "amount")} for r in rows[:8]]}, [b]


# ================================================================================================ LUKAS
# ------------------------------------------------------------------------------------------------ going out
OUT_EXTRA_RE = re.compile(r"ramen|path[ée]|kino|cinema|konzert|concert|theat|ticketcorner|shake shack|pub\b|bar\b|club", re.I)
DELIVERY_RE = re.compile(r"uber \*?eats|smood|just eat|eat\.ch|dominos", re.I)
LUNCH_RE = re.compile(r"sv restaurant|mensa|take away|selecta|foodtruck|personalrestaurant|kantine", re.I)
TWINT_OUT_RE = re.compile(r"«\s*(znacht|z'nacht|bier|brunch|pizza|kino|konzert\w*|apéro|apero|drinks?|essen|grill|bar|club|fondue|raclette)\s*»", re.I)


def going_out_kind(e: Entry, meta: dict) -> str | None:
    if e.amount >= 0:
        return None
    if foreign(e, meta)[0]:
        return None  # holidays abroad are counted in trip_cost, not here
    s = e.text + " " + e.counterparty
    if e.type == "twint_p2p":
        return "out" if TWINT_OUT_RE.search(e.text) else None
    if DELIVERY_RE.search(s):
        return None
    if e.category == "Restaurant & Ausgang" or OUT_EXTRA_RE.search(s):
        return "lunch" if LUNCH_RE.search(s) else "out"
    return None


def going_out_compare(led: Ledger) -> tuple[dict, list[dict]]:
    meta = card_meta(led)
    t = led.today
    this_from, this_to = f"{t.year}-01-01", t.isoformat()
    ly = t.replace(year=t.year - 1)
    last_from, last_to = f"{ly.year}-01-01", ly.isoformat()
    groups = {(y, k): [] for y in ("this", "last") for k in ("out", "lunch")}
    per_month = defaultdict(list)
    for e in _ext(led):
        k = going_out_kind(e, meta)
        if not k:
            continue
        if this_from <= e.date <= this_to:
            y = "this"
        elif last_from <= e.date <= last_to:
            y = "last"
        else:
            continue
        groups[(y, k)].append(e)
        if k == "out":
            per_month[(e.date[:4], e.date[5:7])].append(e)
    s = {k: _chf(-sum(_c(e.amount) for e in v)) for k, v in groups.items()}
    diff = _chf(_c(s[("this", "out")]) - _c(s[("last", "out")]))
    pct = round(100 * diff / s[("last", "out")], 1) if s[("last", "out")] else None
    tw = [e for e in groups[("this", "out")] if e.type == "twint_p2p"]
    period = f"1 January to {t.day} {MONTHS[t.month]}"
    verdict = (f"Going out (restaurants, bars, cafés, cinema, concerts and your TWINT shares with friends), {period}: "
               f"{chf(s[('this', 'out')])} in {t.year} vs {chf(s[('last', 'out')])} in {ly.year}, "
               f"{'+' if diff >= 0 else '−'}{chf(abs(diff))}" + (f" ({'+' if pct >= 0 else ''}{pct} %)" if pct is not None else "") + ". "
               f"Workday lunches and snacks (canteen, take-away, vending) are separate: {chf(s[('this', 'lunch')])} vs {chf(s[('last', 'lunch')])}.")
    data = []
    for m in range(1, t.month + 1):
        for y in (ly.year, t.year):
            es = per_month.get((str(y), f"{m:02d}"), [])
            data.append({"label": MONTHS[m][:3], "series": str(y), "value": _chf(-sum(_c(e.amount) for e in es)), "booking_ids": _row_ids(es)})
    top = defaultdict(lambda: [0, 0, []])
    for y in ("this", "last"):
        for e in groups[(y, "out")]:
            key = "TWINT shares with friends" if e.type == "twint_p2p" else (e.counterparty or e.text[:30])
            top[key][0 if y == "this" else 1] += -_c(e.amount)
            top[key][2].append(e)
    rows = sorted(({"place": k, "this": _chf(v[0]), "last": _chf(v[1]), "_booking_ids": _row_ids(v[2], 100)} for k, v in top.items()),
                  key=lambda r: -r["this"])[:10]
    blocks = [{"kind": "chart", "title": f"Going out {ly.year} vs {t.year}", "pinnable": True,
               "booking_ids": _ids(groups[("this", "out")] + groups[("last", "out")])[:400],
               "spec": {"type": "bar", "title": "Going out", "currency": "CHF", "x_label": "Month", "data": data,
                        "subtitle": f"{period}: {chf(s[('this', 'out')])} ({t.year}) vs {chf(s[('last', 'out')])} ({ly.year})",
                        "footnote": f"{t.strftime('%B')} {t.year} until {dmy(t.isoformat())}, {ly.year} until {dmy(ly.isoformat())}. Holidays abroad, food delivery and workday lunches are not included."}},
              {"kind": "table", "title": "Where you go out", "pinnable": True, "booking_ids": [],
               "spec": {"type": "table", "title": "Where you go out", "currency": "CHF",
                        "columns": [{"key": "place", "label": ""}, {"key": "this", "label": str(t.year), "format": "currency"},
                                    {"key": "last", "label": str(ly.year), "format": "currency"}], "rows": rows}}]
    return {"verdict": verdict, "this_year": s[("this", "out")], "last_year": s[("last", "out")], "difference": diff, "change_pct": pct,
            "twint_shares_this_year": _chf(-sum(_c(e.amount) for e in tw)),
            "top_places": [{"place": r["place"], str(t.year): r["this"], str(ly.year): r["last"]} for r in rows[:3]]}, blocks


# ------------------------------------------------------------------------------------------------ price changes
SUB_RE = re.compile(r"abo|mitglied|membership|subscription|jahresabo|halbtax|netflix|spotify|disney|icloud|dropbox|strava|"
                    r"swisscom|salt|sunrise|wingo|tamedia|nzz|fitness|kletterhalle|chatgpt|youtube", re.I)
SKIP_CATS = {"Steuern & Gebühren", "Gesundheit", "Lebensmittel", "Restaurant & Ausgang", "Shopping", "Bargeld", "Spenden", "Kredite & Leasing"}


def _amount(e: Entry, meta: dict) -> tuple[float, str]:
    m = meta.get(e.id)
    if m and m["currency"] != "CHF" and m["original"]:
        return float(m["original"]), m["currency"]
    return -e.amount, "CHF"


def price_changes(led: Ledger) -> dict:
    meta = card_meta(led)
    by = defaultdict(list)
    for e in _ext(led):
        if e.amount < 0 and e.type not in ("twint_p2p", "atm", "fee", "loan_interest", "loan_amortisation") and e.category not in SKIP_CATS:
            by[e.counterparty or e.text[:30]].append(e)
    out = []
    for cp, es in by.items():
        if len(es) < 2:
            continue
        gaps = [(dt.date.fromisoformat(b.date) - dt.date.fromisoformat(a.date)).days for a, b in zip(es, es[1:])]
        g = statistics.median(gaps)
        freq = "monthly" if 20 <= g <= 40 else ("yearly" if 300 <= g <= 430 else ("quarterly" if 80 <= g <= 100 else None))
        if not freq or (freq == "monthly" and len(es) < 6):
            continue
        if freq == "yearly" and not all(300 <= x <= 430 for x in gaps):
            continue
        amts = [_amount(e, meta) for e in es]
        cur = amts[-1][1]
        runs = []  # [amount, first entry, count]
        for e, (a, _) in zip(es, amts):
            if runs and abs(runs[-1][0] - a) < 0.005:
                runs[-1][2] += 1
            else:
                runs.append([a, e, 1])
        if freq in ("monthly", "quarterly") and (len(runs) > 5 or any(r[2] < 2 for r in runs[:-1])):
            continue  # amounts vary: shopping or usage-based, not a fixed price
        if freq == "yearly" and (max(a for a, _ in amts) > 1.3 * min(a for a, _ in amts)
                                 or not (es[-1].type in A.SCHEDULED or SUB_RE.search(cp + " " + es[-1].text))):
            continue  # very different amounts each year, or a yearly shopping habit: not a fixed price
        sub = bool(SUB_RE.search(cp + " " + es[-1].text)) or es[-1].category == "Abos & Telekom"
        kind = "subscription" if sub else ("rent" if es[-1].category == "Wohnen & Nebenkosten" else
                                           ("insurance" if es[-1].category == "Versicherungen" else "other"))
        changes = [{"date": r[1].date, "from": round(p[0], 2), "to": round(r[0], 2), "id": r[1].link_ids} for p, r in zip(runs, runs[1:])]
        up = [u for u in led.upcoming if u["payee_name"] == cp and u["due_date"] >= led.today.isoformat()]
        announced = None
        if up and cur == "CHF" and abs(float(up[0].get("amount_chf") or up[0]["amount"]) - runs[-1][0]) >= 0.005:
            announced = {"date": up[0]["due_date"], "from": round(runs[-1][0], 2), "to": float(up[0].get("amount_chf") or up[0]["amount"])}
        what = es[-1].text.split(",", 1)[1] if "," in es[-1].text else ""
        what = re.sub(r"\b(20\d\d|" + "|".join(MONTHS_DE) + r")\b", "", what, flags=re.I).strip(" ,-")
        out.append({"name": cp, "kind": kind, "what": what[:40], "frequency": freq, "currency": cur, "first": round(runs[0][0], 2), "first_date": es[0].date,
                    "latest": round(runs[-1][0], 2), "last_change": changes[-1]["date"] if changes else None, "changes": changes,
                    "announced": announced, "count": len(es), "ids": _ids(es)})
    return {"items": out}


def subscription_price_changes(led: Ledger) -> tuple[dict, list[dict]]:
    items = price_changes(led)["items"]
    up = [x for x in items if x["latest"] > x["first"] + 0.004 or (x["announced"] and x["announced"]["to"] > x["announced"]["from"])]
    down = [x for x in items if x["latest"] < x["first"] - 0.004]
    same = [x for x in items if x not in up and x not in down]
    def per_month_c(x):  # increase per month, to list the biggest first
        d = _c(x["latest"]) - _c(x["first"])
        return d if x["frequency"] == "monthly" else d // 3 if x["frequency"] == "quarterly" else d // 12
    subs = sorted([x for x in up if x["kind"] == "subscription"], key=per_month_c, reverse=True)
    other = sorted([x for x in up if x["kind"] != "subscription"], key=lambda x: x["last_change"] or "", reverse=True)

    def money(x, v):
        return chf(v) if x["currency"] == "CHF" else f"{x['currency']} {v:.2f}"

    def line(x):
        steps = " → ".join([money(x, x["first"])] + [money(x, c["to"]) for c in x["changes"]])
        when = f"last change {MONTHS[int(x['last_change'][5:7])][:3]} {x['last_change'][:4]}" if x["last_change"] else ""
        ann = f"; announced {money(x, x['announced']['to'])} from {dmy(x['announced']['date'])}" if x["announced"] else ""
        per = "/month" if x["frequency"] == "monthly" else ("/year" if x["frequency"] == "yearly" else "/quarter")
        label = x["name"] + (f" ({x['what'] or x['kind']})" if x["kind"] in ("rent", "insurance") else "")
        return f"{label} {steps}{per} ({when}{ann})".replace("()", "").replace("(; ", "(")

    extra_c = sum((_c(x["latest"]) - _c(x["first"])) * (1 if x["frequency"] == "monthly" else 0) for x in subs if x["currency"] == "CHF")
    extra_c += sum((_c(x["latest"]) - _c(x["first"])) // 12 for x in subs if x["frequency"] == "yearly" and x["currency"] == "CHF")
    since = min((x["first_date"] for x in subs), default=None)
    if subs:
        verdict = (f"{len(subs)} of your subscriptions got more expensive since {dmy(since)}: " + "; ".join(line(x) for x in subs) +
                   f". Together that is about {chf(_chf(extra_c))} more per month than before.")
    else:
        verdict = "None of your subscriptions changed its price in the last 36 months."
    if other:
        verdict += " Other fixed costs that went up: " + "; ".join(line(x) for x in other[:3]) + (f" (+{len(other) - 3} more in the table)" if len(other) > 3 else "") + "."
    rows = []
    for x in subs + other:
        rows.append({"name": x["name"], "kind": x["kind"], "old": x["first"], "new": x["announced"]["to"] if x["announced"] else x["latest"],
                     "changed": (x["announced"]["date"] if x["announced"] else x["last_change"]) or "", "unit": x["currency"] + ("/month" if x["frequency"] == "monthly" else "/year" if x["frequency"] == "yearly" else "/quarter"),
                     "_booking_ids": [i for c in x["changes"] for i in c["id"]] or x["ids"][-3:]})
    b = {"kind": "table", "title": "Price increases of recurring payments", "pinnable": True,
         "booking_ids": [i for x in subs + other for i in x["ids"]][:400],
         "spec": {"type": "table", "title": "Price increases", "currency": "CHF",
                  "columns": [{"key": "name", "label": ""}, {"key": "kind", "label": "Type"}, {"key": "old", "label": "Before", "format": "number"},
                              {"key": "new", "label": "Now", "format": "number"}, {"key": "unit", "label": ""},
                              {"key": "changed", "label": "Last change", "format": "date"}],
                  "rows": rows,
                  "footnote": "Recurring payments with a fixed price over the last 36 months. Foreign-currency subscriptions are compared in their own currency (exchange-rate changes are not price changes). "
                              + (f"Unchanged: {', '.join(x['name'] for x in same[:8])}." if same else "")}}
    if same:
        verdict += f" Unchanged ({len(same)}): {', '.join(x['name'] for x in same[:8])}."
    return {"verdict": verdict, "decreased": [x["name"] for x in down],
            "note": "Name every subscription that got more expensive WITH its old → new price, exactly as in the verdict."}, [b]


# ------------------------------------------------------------------------------------------------ annual bills
BILL_SYNONYMS = [
    (r"car insurance|auto ?insurance|motor|vehicle insurance|autoversicherung|fahrzeugversicherung|motorfahrzeug|kfz", r"motorfahrzeug|autoversicherung|fahrzeugversicherung"),
    (r"household|contents|liability|hausrat|haftpflicht", r"hausrat|haftpflicht"),
    (r"radio|tv|serafe|licen[cs]e fee", r"serafe|radio/tv"),
    (r"vehicle tax|road tax|car tax|verkehrsabgabe|strassenverkehrsamt", r"verkehrsabgaben|strassenverkehrsamt"),
    (r"health insurance|krankenkasse|krankenversicherung|premium", r"krankenversicherung|krankenkasse|prämie"),
    (r"dentist|dental|zahnarzt", r"zahnarzt|dental"),
    (r"half.?fare|halbtax", r"halbtax"),
    (r"ski ?pass|season pass", r"skipass|saisonabo"),
    (r"car service|service|garage|tyre|tire|reifen|radwechsel", r"garage|jahresservice|radwechsel"),
    (r"climbing|kletter", r"kletterhalle"),
    (r"gym|fitness", r"fitness"),
    (r"card fee|annual fee|jahresgebühr|kartengebühr", r"jahresgebühr|kartengebühr|jahrespreis"),
]


def _bill_re(what: str) -> re.Pattern:
    w = (what or "").lower()
    for q, pat in BILL_SYNONYMS:
        if re.search(q, w):
            return re.compile(pat, re.I)
    words = [x for x in re.findall(r"[a-zäöüé]{4,}", w) if x not in ("insurance", "bill", "bills", "payment", "annual", "yearly", "much", "when")]
    return re.compile("|".join(map(re.escape, words)) or r"$^", re.I)


def annual_bill(led: Ledger, what: str) -> tuple[dict, list[dict]]:
    rx = _bill_re(what)
    es = [e for e in _ext(led) if e.amount < 0 and rx.search(e.text + " " + e.counterparty)]
    if not es:
        return {"verdict": f"I found no payment for «{what}» in the last 36 months."}, []
    t = led.today
    payee = Counter(e.counterparty for e in es).most_common(1)[0][0]
    es = [e for e in es if e.counterparty == payee] or es
    by_year = defaultdict(list)
    for e in es:
        by_year[e.date[:4]].append(e)
    years = sorted(by_year)
    acc = led.account(es[-1].account)
    acc_name = acc["name"] if acc else es[-1].account
    last = es[-1]
    ly = str(t.year - 1)
    ly_c = -sum(_c(e.amount) for e in by_year.get(ly, []))
    up = [u for u in led.upcoming if rx.search(u["payee_name"] + " " + (u.get("description") or "")) and u["due_date"] >= t.isoformat()]
    if up:
        nxt = {"date": up[0]["due_date"], "amount": float(up[0].get("amount_chf") or up[0]["amount"]), "scheduled": True}
        due_txt = f"The next bill is already scheduled: {chf(nxt['amount'])} on {dmy(nxt['date'])}."
    else:
        yearly = len(es) == len(years)
        if yearly:
            d = dt.date.fromisoformat(last.date)
            exp = d.replace(year=d.year + 1)
            while exp < t:
                exp = exp.replace(year=exp.year + 1)
            months_seen = sorted({MONTHS[int(e.date[5:7])] for e in es})
            nxt = {"date": exp.isoformat(), "amount": None, "scheduled": False}
            due_txt = (f"It is paid once a year in {' / '.join(months_seen)}; the next bill is expected around {dmy(exp.isoformat())} "
                       f"(not yet in your e-banking, based on the payments of {', '.join(years)}).")
        else:
            nxt = None
            due_txt = f"It was paid {len(es)} times in {len(years)} years; no next payment is scheduled yet."
    hist = "; ".join(f"{y}: {chf(_chf(-sum(_c(e.amount) for e in by_year[y])))} on {dmy(by_year[y][-1].date)}" for y in years)
    verdict = (f"{payee}: {due_txt} Last year ({ly}) you paid {chf(_chf(ly_c))}" if ly_c else f"{payee}: {due_txt} Nothing was paid in {ly}") + \
              (f"; the latest bill was {chf(-last.amount)} on {dmy(last.date)}" if last.date[:4] != ly else "") + \
              f", from {acc_name}. History: {hist}."
    b = {"kind": "table", "title": payee, "pinnable": True, "booking_ids": _ids(es),
         "spec": {"type": "table", "title": payee, "currency": "CHF",
                  "columns": [{"key": "date", "label": "Paid on", "format": "date"}, {"key": "text", "label": ""},
                              {"key": "amount", "label": "Amount", "format": "currency"}],
                  "rows": [{"date": e.date, "text": e.text.split(",", 1)[-1].strip()[:60], "amount": -e.amount, "_booking_ids": e.link_ids} for e in es]
                          + ([{"date": nxt["date"], "text": "next bill (scheduled)" if nxt["scheduled"] else "next bill (expected)",
                               "amount": nxt["amount"] if nxt["amount"] is not None else ""}] if nxt else [])}}
    return {"payee": payee, "verdict": verdict, "paid_from": acc_name, "last_year_total": _chf(ly_c),
            "latest": {"date": last.date, "amount": -last.amount}, "next": nxt}, [b]


# ------------------------------------------------------------------------------------------------ reserves account
RES_RE = re.compile(r"rücklag|reserve|jahreskosten|annual", re.I)
NOT_RES_RE = re.compile(r"steuer|tax|notgroschen|emergency|notfall", re.I)


def reserves_check(led: Ledger, account_id: str | None = None) -> tuple[dict, list[dict]]:
    t = led.today
    acc = led.account(account_id) if account_id else None
    if not acc:
        cands = [a for a in led.accounts if a["type"] == "savings" and RES_RE.search(a["name"] + " " + (a.get("purpose") or ""))
                 and not NOT_RES_RE.search(a["name"] + " " + (a.get("purpose") or "") + " " + (a.get("savings_goal") or ""))]
        acc = cands[0] if cands else None
    if not acc:
        return {"verdict": "You have no savings account for annual bills (reserves). Tell me which account you mean."}, []
    aid = acc["account_id"]
    since = (t - dt.timedelta(days=365)).isoformat()
    bills = [e for e in led.entries if e.account == aid and e.amount < 0 and not e.own_transfer and since < e.date <= t.isoformat()]
    topups = [e for e in led.entries if e.account == aid and e.amount < 0 and e.own_transfer and since < e.date <= t.isoformat()]
    so = [s for s in led.standing_orders if s.get("credit_account_id") == aid and s.get("status", "active") == "active"]
    monthly_in_c = sum(_c(float(s["amount"])) for s in so if s["frequency"] == "monthly")
    bal_c = _c(acc["current_balance_chf"])
    # next 12 months: each bill again on the same date one year later, with the amount already scheduled if known
    plan = []
    upcoming = [u for u in led.upcoming if u["debit_account_id"] == aid]
    for e in bills:
        d = dt.date.fromisoformat(e.date)
        nd = d.replace(year=d.year + 1)
        u = next((u for u in upcoming if u["payee_name"] == e.counterparty), None)
        amt_c = _c(float(u.get("amount_chf") or u["amount"])) if u else -_c(e.amount)
        plan.append({"date": u["due_date"] if u else nd.isoformat(), "payee": e.counterparty, "what": e.text.split(",", 1)[-1].strip()[:50],
                     "last_amount": -e.amount, "expected": _chf(amt_c), "source": "scheduled" if u else "same as last year", "ids": e.link_ids})
    plan.sort(key=lambda p: p["date"])
    need_c = sum(_c(p["expected"]) for p in plan)
    last_c = -sum(_c(e.amount) for e in bills)
    # balance path over the next 12 months: standing-order inflows on their day + bills
    ev = [(p["date"], -_c(p["expected"])) for p in plan]
    for s in so:
        if s["frequency"] != "monthly":
            continue
        for i in range(0, 13):
            m = A._month_add(t.replace(day=1), i)
            d = m.replace(day=min(int(s.get("day") or 26), calendar.monthrange(m.year, m.month)[1]))
            if t < d <= t + dt.timedelta(days=365):
                ev.append((d.isoformat(), _c(float(s["amount"]))))
    ev.sort(key=lambda x: (x[0], x[1]))  # bills before inflows on the same day
    bal, low, low_date = bal_c, bal_c, t.isoformat()
    for d, a in ev:
        bal += a
        if bal < low:
            low, low_date = bal, d
    covers_alone = bal_c >= need_c
    top_txt = (f" Not counted: {len(topups)} transfer(s) for other things such as holidays, {chf(_chf(-sum(_c(e.amount) for e in topups)))} in the last 12 months "
               f"({'; '.join(e.text.split(',', 1)[-1].strip()[:30] for e in topups[:3])}).") if topups else ""
    if not bills:
        verdict = f"{acc['name']} holds {chf(_chf(bal_c))}; it paid no bills in the last 12 months, so there is nothing to compare with." + top_txt
    elif covers_alone:
        verdict = (f"Yes. {acc['name']} holds {chf(_chf(bal_c))}; the annual bills it paid in the last 12 months add up to {chf(_chf(last_c))} "
                   f"({len(bills)} bills), and the same bills next year are expected at {chf(_chf(need_c))}. So the balance alone already covers them"
                   + (f"; with your standing order of {chf(_chf(monthly_in_c))} per month the account never goes below {chf(_chf(low))} during the next 12 months." if monthly_in_c else ".")
                   + top_txt)
    elif low >= 0:
        verdict = (f"Yes, with your monthly savings: {acc['name']} holds {chf(_chf(bal_c))}, less than next year's expected annual bills of {chf(_chf(need_c))}, "
                   f"but with the standing order of {chf(_chf(monthly_in_c))} per month the balance stays above zero (lowest {chf(_chf(low))} on {dmy(low_date)})." + top_txt)
    else:
        verdict = (f"No: {acc['name']} holds {chf(_chf(bal_c))}, but next year's expected annual bills are {chf(_chf(need_c))}; even with the standing order of "
                   f"{chf(_chf(monthly_in_c))} per month the balance would go below zero around {dmy(low_date)} ({chf(_chf(low))})." + top_txt)
    rows = [{"date": p["date"], "payee": f"{p['payee'][:32]} · {p['what']}", "last": p["last_amount"], "expected": p["expected"],
             "source": p["source"], "_booking_ids": p["ids"]} for p in plan]
    b = {"kind": "table", "title": f"Annual bills from {acc['name']}", "pinnable": True, "booking_ids": _ids(bills + topups),
         "spec": {"type": "table", "title": f"Annual bills from {acc['name']}", "currency": "CHF",
                  "subtitle": f"Balance today {chf(_chf(bal_c))} · standing order {chf(_chf(monthly_in_c))}/month",
                  "columns": [{"key": "date", "label": "Expected", "format": "date"}, {"key": "payee", "label": "Bill"},
                              {"key": "last", "label": "Last time", "format": "currency"}, {"key": "expected", "label": "Next", "format": "currency"},
                              {"key": "source", "label": ""}],
                  "rows": rows, "footer": {"payee": "Total", "last": _chf(last_c), "expected": _chf(need_c)},
                  "footnote": "Next year's amounts: as already scheduled in your e-banking, otherwise the same as last time. Bills can go up; this is not a forecast of prices."}}
    return {"account": acc["name"], "balance": _chf(bal_c), "verdict": verdict, "bills_last_12_months": _chf(last_c), "expected_next_12_months": _chf(need_c),
            "monthly_standing_order": _chf(monthly_in_c), "lowest_balance": _chf(low), "lowest_on": low_date,
            "bills": [{k: p[k] for k in ("date", "payee", "expected")} for p in plan][:10]}, [b]


# ------------------------------------------------------------------------------------------------ trip cost
COUNTRIES = {
    "IT": "italy|italia|italien|italie|puglia|apulien|toscana|toskana|tuscany|sicil|sizilien|sardinien|sardegna|sardinia|rome|roma|rom\\b|venice|venedig|venezia|milan|mailand|milano|napoli|neapel|ostuni|bari\\b|lecce|como",
    "GR": "greece|griechenland|grèce|grecia|kreta|crete|chania|rethymno|athens|athen",
    "ES": "spain|spanien|españa|espagne|spagna|barcelona|madrid|mallorca|valencia",
    "PT": "portugal|lissabon|lisbon|lisboa|porto",
    "US": "usa|united states|amerika|america|california|kalifornien|san francisco|los angeles|new york|las vegas|yosemite",
    "GB": "england|united kingdom|\\buk\\b|britain|grossbritannien|london|scotland",
    "NL": "netherlands|niederlande|holland|amsterdam",
    "DE": "germany|deutschland|allemagne|münchen|munich|berlin|hamburg|allgäu|bayern|bavaria|schwarzwald|oberstdorf",
    "FR": "france|frankreich|paris|bretagne|provence|nice\\b",
    "AT": "austria|österreich|wien|vienna|tirol",
    "CH": "lenzerheide|zermatt|arosa|laax|flims|engadin|davos|st\\. ?moritz|grindelwald|tessin|ticino|wallis|valais|graubünden|saas|verbier|schweiz|switzerland",
}
TRAVEL_RE = re.compile(r"airbnb|booking\.com|hotel|easyjet|swiss international|edelweiss|klm|lufthansa|vueling|tap air|ryanair|ita airways|"
                       r"british airways|alamo|hertz|europcar|sixt|ferienwohnung|ferienhaus|masseria|anzahlung|auslandzahlung|nightjet|"
                       r"trenitalia|moby|ferries|interrail|camping|hostel", re.I)
SEATS = {"booking.com": "amsterdam", "airbnb": "dublin", "easyjet": "luton"}  # company seats in card texts, not destinations
HOLIDAY_RE = re.compile(r"ferien|urlaub|holiday|vacation|reise|trip|ausgleich", re.I)


def _dest_codes(destination: str) -> set[str]:
    d = (destination or "").lower().strip()
    out = {c for c, pat in COUNTRIES.items() if re.search(pat, d)}
    if len(d) == 2 and d.upper() in COUNTRIES:
        out.add(d.upper())
    return out


def _clean(e: Entry) -> str:
    s = (e.counterparty + " " + e.text).lower()
    for k, seat in SEATS.items():
        if k in s:
            s = s.replace(seat, "")
    return s


def trips(led: Ledger) -> list[dict]:
    """Clusters of payments made abroad (card purchases with a foreign country, foreign-currency debit card/cash)."""
    meta = card_meta(led)
    pts = []
    for e in led.entries:
        if e.amount >= 0 or e.date > led.today.isoformat():
            continue
        cur, country = foreign(e, meta)
        m = meta.get(e.id)
        if m and m["channel"] != "pos":
            continue  # online purchases abroad (Dropbox, Airbnb…) are not on-site spending
        if cur or (country and country != "CH"):
            pts.append((e, cur, country))
    pts.sort(key=lambda x: tdate(x[0], meta))
    clusters, curc = [], []
    for p in pts:
        if curc and (dt.date.fromisoformat(tdate(p[0], meta)) - dt.date.fromisoformat(tdate(curc[-1][0], meta))).days > 4:
            clusters.append(curc)
            curc = []
        curc.append(p)
    if curc:
        clusters.append(curc)
    out = []
    for cl in clusters:
        if len(cl) < 3:
            continue
        countries = Counter(c for _, _, c in cl if c)
        code = countries.most_common(1)[0][0] if countries else None
        out.append({"country": code, "start": tdate(cl[0][0], meta), "end": max(tdate(e, meta) for e, _, _ in cl), "entries": [e for e, _, _ in cl],
                    "named_by": None, "currency": Counter(c for _, c, _ in cl if c).most_common(1)[0][0] if any(c for _, c, _ in cl) else None})
    # Bookings that name a destination («Ferienhaus Toskana», «Hotel London») belong to the next trip abroad that is not yet
    # explained by another booking: this gives a country to trips paid by debit card only (no card country).
    naming = []
    for e in led.entries:
        if e.amount < 0 and TRAVEL_RE.search(_clean(e)):
            c = next((c for c, pat in COUNTRIES.items() if c != "CH" and re.search(pat, _clean(e))), None)
            if c:
                naming.append((e, c))
    for e, c in naming:
        for tr in out:
            if tr["start"] > e.date and tr["named_by"] is None and (tr["country"] in (None, c)) \
                    and (dt.date.fromisoformat(tr["start"]) - dt.date.fromisoformat(e.date)).days <= 200:
                tr["country"], tr["named_by"] = c, e
                break
    for tr in out:  # still unknown: place names in the shop texts, if most payments agree
        if tr["country"] is None:
            votes = Counter(next((c for c, pat in COUNTRIES.items() if re.search(pat, _clean(e))), None) for e in tr["entries"])
            votes.pop(None, None)
            if votes and votes.most_common(1)[0][1] >= 0.3 * len(tr["entries"]):
                tr["country"] = votes.most_common(1)[0][0]
    return out


def trip_cost(led: Ledger, destination: str, year: int | None = None) -> tuple[dict, list[dict]]:
    codes = _dest_codes(destination)
    all_trips = trips(led)
    cand = [tr for tr in all_trips if tr["country"] in codes]
    if year and any(tr["start"][:4] == str(year) for tr in cand):  # a year the customer did not mean must not hide the trip
        cand = [tr for tr in cand if tr["start"][:4] == str(year)]
    # a region or town («Toskana», «Kreta»): prefer the trip whose booking or shop texts name it
    words = [w for w in re.findall(r"[a-zäöüéèà]{4,}", (destination or "").lower())]
    named = [tr for tr in cand if any(w in " ".join(_clean(e) for e in tr["entries"] + ([tr["named_by"]] if tr["named_by"] else [])) for w in words)]
    cand = named or cand
    if not cand:
        seen = ", ".join(f"{tr['country'] or '?'} {dmy(tr['start'])}" for tr in all_trips[-6:])
        return {"verdict": f"I found no trip to {destination}{f' in {year}' if year else ''} in your payments abroad."
                + (f" Trips abroad I can see: {seen}." if seen else " I see no payments abroad at all.")}, []
    tr = cand[-1]
    meta = card_meta(led)
    start, end = dt.date.fromisoformat(tr["start"]), dt.date.fromisoformat(tr["end"])
    dest_re = re.compile("|".join(COUNTRIES[c] for c in codes), re.I)
    other_re = re.compile("|".join(p for c, p in COUNTRIES.items() if c not in codes), re.I)
    dates_re = re.compile(re.escape(start.strftime("%d.%m.")) + r".{0,3}" + re.escape(end.strftime("%d.%m.")))
    onsite = list(tr["entries"])
    # bank fees for cash withdrawals abroad during the trip
    onsite += [e for e in led.entries if e.type == "fee" and tr["start"] <= e.date <= tr["end"] and re.search(r"ausland|abroad", e.text, re.I)]
    later_trips = [x for x in all_trips if x is not tr]
    other_onsite = {e.id for x in later_trips for e in x["entries"]} | {x["named_by"].id for x in later_trips if x["named_by"]}
    reimb_all = [e for e in _ext(led) if e.amount > 0 and e.type in ("twint_p2p", "incoming_transfer") and not re.search(r"miete|lohn|salär|spesen", e.text, re.I)]
    prebooked, reasons = [], {}
    for e in led.entries:
        if e.amount >= 0 or e.own_transfer or e.id in other_onsite or not ((start - dt.timedelta(days=200)).isoformat() <= e.date < tr["start"]):
            continue
        s = _clean(e)
        if not TRAVEL_RE.search(s) and e.type != "international":
            continue
        m = meta.get(e.id)
        if dest_re.search(s) or dates_re.search(e.text):
            reasons[e.id] = "names the destination or the travel dates"
        elif other_re.search(s):
            continue  # booking for another destination
        else:
            if m and m["country"] == "CH" and not re.search(r"air|jet|swiss int", s):
                continue  # hotel in Switzerland
            def travel_sum(r):  # all travel bookings in the 30 days before a pay-back («Flüge + Airbnb Hälfte»)
                lo_ = (dt.date.fromisoformat(r.date) - dt.timedelta(days=30)).isoformat()
                return -sum(x.amount for x in led.entries if x.amount < 0 and lo_ <= x.date <= r.date and TRAVEL_RE.search(_clean(x)))
            back = [r for r in reimb_all if 0 <= (dt.date.fromisoformat(r.date) - dt.date.fromisoformat(e.date)).days <= 30
                    and (0.4 <= r.amount / -e.amount <= 0.6 or 0.4 <= r.amount / max(travel_sum(r), 0.01) <= 0.6)]
            if any(other_re.search(r.text) and not dest_re.search(r.text) for r in back):
                continue  # paid back with a note naming another destination
            if any(dest_re.search(r.text) for r in back):
                reasons[e.id] = "paid back half with a note naming the destination"
            elif any(x["start"] > e.date and x["start"] < tr["start"] for x in later_trips):
                continue  # another trip abroad happened in between: probably for that one
            else:
                reasons[e.id] = "travel booking before the trip (please check)"
        prebooked.append(e)
    items = onsite + prebooked
    total_c = -sum(_c(e.amount) for e in items)
    pre_c = -sum(_c(e.amount) for e in prebooked)
    on_c = total_c - pre_c
    lo, hi = min(e.date for e in prebooked) if prebooked else tr["start"], (end + dt.timedelta(days=30)).isoformat()

    def is_payback(r):
        if not (lo <= r.date <= hi) or (other_re.search(r.text) and not dest_re.search(r.text)):
            return False
        if dest_re.search(r.text):
            return True
        if tr["start"] <= r.date and HOLIDAY_RE.search(r.text):
            return True  # «Ferien Ausgleich» after the trip
        # half of a booking linked to this trip, within 30 days («Airbnb Hälfte»)
        return any(0 <= (dt.date.fromisoformat(r.date) - dt.date.fromisoformat(e.date)).days <= 30 and 0.4 <= r.amount / -e.amount <= 0.6
                   and re.search(r"«", r.text) for e in prebooked)
    back = [r for r in reimb_all if is_payback(r)]
    back_c = sum(_c(r.amount) for r in back)
    funding = [e for e in led.entries if e.own_transfer and e.amount > 0 and lo <= e.date <= tr["end"] and dest_re.search(e.text)]
    nights = (end - start).days
    country_name = {"IT": "Italy", "GR": "Greece", "ES": "Spain", "PT": "Portugal", "US": "the USA", "GB": "the UK", "NL": "the Netherlands",
                    "DE": "Germany", "FR": "France", "AT": "Austria"}.get(tr["country"], destination)
    verdict = (f"Your trip to {country_name} from {dmy(tr['start'])} to {dmy(tr['end'])} cost {chf(_chf(total_c))} in total: "
               f"{chf(_chf(on_c))} spent there ({len(onsite)} card payments and cash withdrawals)"
               + (f" and {chf(_chf(pre_c))} booked in advance ({', '.join((e.counterparty or e.text[:25]) + ' ' + chf(-e.amount) for e in prebooked)})." if prebooked
                  else "; I found no flight or accommodation booked in advance for it.")
               + (f" {' and '.join(sorted({r.counterparty for r in back}))} paid you back {chf(_chf(back_c))} "
                  f"({', '.join('«' + r.text.split('«')[-1].rstrip('»') + '»' if '«' in r.text else r.text[:30] for r in back)}), "
                  f"so your own share was {chf(_chf(total_c - back_c))}." if back else ""))
    groups = defaultdict(list)
    for e in onsite:
        s_ = (e.counterparty + " " + e.text).lower()
        k = ("Cash withdrawals and fees" if e.type in ("atm", "fee") else "Car rental" if re.search(r"hertz|alamo|europcar|sixt|avis", s_)
             else {"Restaurant & Ausgang": "Restaurants, bars & cafés", "Lebensmittel": "Groceries", "Mobilität": "Transport & fuel"}.get(e.category, "Beach, sights & other"))
        groups[k].append(e)
    rows = [{"what": f"Booked in advance: {e.counterparty or e.text[:30]}", "date": e.date, "amount": -e.amount, "_booking_ids": e.link_ids} for e in prebooked]
    rows += sorted(({"what": k, "date": f"{v[0].date}", "amount": _chf(-sum(_c(e.amount) for e in v)), "_booking_ids": _ids(v)} for k, v in groups.items()),
                   key=lambda r: -r["amount"])
    rows += [{"what": f"Paid back: {r.counterparty} «{r.text.split('«')[-1].rstrip('»')}»" if "«" in r.text else f"Paid back: {r.counterparty}",
              "date": r.date, "amount": r.amount, "_booking_ids": r.link_ids} for r in back]
    b = {"kind": "table", "title": f"Trip to {country_name} {start.year}", "pinnable": True, "booking_ids": _ids(items + back),
         "spec": {"type": "table", "title": f"Trip to {country_name} {dmy(tr['start'])} – {dmy(tr['end'])}", "currency": "CHF",
                  "columns": [{"key": "what", "label": ""}, {"key": "date", "label": "Date", "format": "date"}, {"key": "amount", "label": "CHF", "format": "currency"}],
                  "rows": rows, "footer": {"what": "Total cost", "amount": _chf(total_c)},
                  "footnote": "Foreign-currency amounts as charged in CHF (incl. card fees). Bookings before the trip are linked when they name the destination or dates, were paid back with a note, or no other trip abroad came in between."
                              + (f" Funded with {chf(_chf(sum(_c(e.amount) for e in funding)))} from your savings ({funding[0].text[:50]})." if funding else "")}}
    return {"verdict": verdict, "from": tr["start"], "to": tr["end"], "nights": nights, "total": _chf(total_c), "spent_there": _chf(on_c),
            "booked_in_advance": [{"what": e.counterparty or e.text[:30], "amount": -e.amount, "why": reasons[e.id]} for e in prebooked],
            "paid_back": _chf(back_c), "own_share": _chf(total_c - back_c)}, [b]


# ------------------------------------------------------------------------------------------------ savings goal
def savings_goal_progress(led: Ledger, goal: str | None = None, target_date: str | None = None) -> tuple[dict, list[dict]]:
    accs = [a for a in led.accounts if a.get("savings_goal")]
    g = (goal or "").lower()
    acc = next((a for a in accs if g and any(w in a["savings_goal"].lower() for w in re.findall(r"[a-zäöü]{4,}", g))), accs[0] if accs else None)
    if not acc:
        return {"verdict": "None of your accounts has a savings goal stored. Tell me the amount and the date and I can plan it (savings_goal_plan)."}, []
    text = acc["savings_goal"]
    m = re.search(r"CHF\s*([\d'’]+(?:\.\d+)?)", text)
    target_c = _c(float(m.group(1).replace("'", "").replace("’", ""))) if m else None
    y = re.search(r"\b(20\d\d)\b", text)
    t = led.today
    if target_date:
        goal_date = dt.date.fromisoformat(target_date)
    elif y:
        goal_date = dt.date(int(y.group(1)), 1, 1)
    else:
        goal_date = None
    aid = acc["account_id"]
    keys = A.last_full_months(t, 6)
    ins = [e for e in led.entries if e.account == aid and e.date[:7] in keys and e.amount > 0 and e.type != "interest"]
    outs = [e for e in led.entries if e.account == aid and e.date[:7] in keys and e.amount < 0]
    net_c = (sum(_c(e.amount) for e in ins) + sum(_c(e.amount) for e in outs)) // 6
    so = [s for s in led.standing_orders if s.get("credit_account_id") == aid and s.get("status", "active") == "active" and s["frequency"] == "monthly"]
    so_c = sum(_c(float(s["amount"])) for s in so)
    bal_c = _c(acc["current_balance_chf"])
    name = re.split(r"[:(]", text)[0].strip()
    if target_c is None:
        return {"verdict": f"{acc['name']} has the goal «{text}» but no amount; it holds {chf(_chf(bal_c))}."}, []
    months_left = max((goal_date.year - t.year) * 12 + goal_date.month - t.month, 0) if goal_date else None
    monthly_c = so_c or max(net_c, 0)
    projected_c = bal_c + monthly_c * (months_left or 0)
    pct = round(100 * bal_c / target_c)
    purpose0 = acc.get("purpose") or ""
    general = bal_c >= 2 * target_c and not re.search(re.escape(name.split()[0]), purpose0, re.I)
    if general:
        # a general long-term account: its whole balance is not the goal fund
        verdict = (f"{acc['name']} is a general account ({purpose0 or acc.get('type')}) that also carries the goal «{name}» ({chf(_chf(target_c))}); "
                   f"its balance of {chf(_chf(bal_c))} covers the goal amount, but how much of it is set aside for «{name}» is not recorded"
                   + (f". Your standing order adds {chf(_chf(so_c))} per month." if so_c else "."))
    elif bal_c >= target_c:
        verdict = (f"Yes, you are on track for «{name}»: {acc['name']} already holds {chf(_chf(bal_c))}, which is {pct} % of the {chf(_chf(target_c))} goal"
                   + (f", and your standing order adds {chf(_chf(so_c))} per month." if so_c else "."))
    elif projected_c >= target_c:
        verdict = (f"Yes, on track for «{name}»: {acc['name']} holds {chf(_chf(bal_c))} ({pct} % of {chf(_chf(target_c))}); with {chf(_chf(monthly_c))} per month "
                   f"you reach about {chf(_chf(projected_c))} by {dmy(goal_date.isoformat())}.")
    elif months_left:
        need_c = -(-(target_c - bal_c) // months_left)
        verdict = (f"Not yet on track for «{name}»: {acc['name']} holds {chf(_chf(bal_c))} ({pct} % of {chf(_chf(target_c))}); with {chf(_chf(monthly_c))} per month you would reach "
                   f"{chf(_chf(projected_c))} by {dmy(goal_date.isoformat())}. You would need {chf(_chf(need_c))} per month.")
    else:
        months_to = -(-(target_c - bal_c) // monthly_c) if monthly_c > 0 else None
        verdict = (f"{acc['name']} holds {chf(_chf(bal_c))}, {pct} % of the {chf(_chf(target_c))} goal «{name}»"
                   + (f"; at {chf(_chf(monthly_c))} per month you reach it in about {months_to} month{'s' if months_to != 1 else ''}." if months_to else "; nothing was paid in over the last 6 months."))
    purpose = acc.get("purpose") or ""
    if bal_c > target_c and purpose and not general and not re.search(re.escape(name.split()[0]), purpose, re.I):
        verdict += f" Note: this account is also «{purpose}», so the trip would use {round(100 * target_c / bal_c)} % of it."
    b = {"kind": "kpi", "title": name, "pinnable": True, "booking_ids": _ids(ins + outs)[:200],
         "spec": {"type": "kpi", "title": name, "value": _chf(bal_c), "currency": "CHF",
                  "subtitle": f"{acc['name']} · goal {chf(_chf(target_c))}" + (f" ({y.group(1)})" if y and not target_date else f" by {dmy(goal_date.isoformat())}" if goal_date else ""),
                  "delta": _chf(bal_c - target_c), "delta_label": "vs. goal",
                  "footnote": f"Paid in per month: {chf(_chf(so_c))} by standing order; net change per month in the last 6 months {chf(_chf(net_c))}."}}
    res = {"verdict": verdict, "goal": text, "account": acc["name"], "balance": _chf(bal_c), "target": _chf(target_c),
           **({} if general else {"percent": pct}),
           "monthly_standing_order": _chf(so_c), "on_track": bool(bal_c >= target_c or projected_c >= target_c)}
    if bal_c < target_c and goal_date:
        res.update({"by": goal_date.isoformat(), "projected": _chf(projected_c)})
    return res, [b]


# ================================================================================================ plugin interface
def _p(desc: str, props: dict | None = None, required: list[str] | None = None) -> dict:
    return {"description": desc, "parameters": {"type": "object", "properties": props or {}, **({"required": required} if required else {})}}


DATE = {"type": "string", "description": "YYYY-MM-DD"}
TOOL_DEFS = {
    "rent_check": _p("«Did I pay my rent in each of the last 3 months?» Rent month by month: paid, scheduled or missing, with dates and amounts "
                     "(home owners: no rent, mortgage interest instead).",
                     {"months": {"type": "integer", "description": "number of months to check, default 3"}}),
    "monthly_spending_chart": _p("«Show me my monthly spending over the last 6 months as a chart.» One bar per MONTH (total spending), average, highest and lowest month. "
                                 "Use this, not spending_by_category, for spending per month.",
                                 {"months": {"type": "integer", "description": "number of full months, default 6"}}),
    "online_shopping": _p("«How much did I spend at online shops last month?» Galaxus, Digitec, Zalando, Amazon, Brack, Ricardo, AliExpress, Temu… per shop. "
                          "Without dates: the last full calendar month.",
                          {"date_from": DATE, "date_to": DATE}),
    "going_out_vs_last_year": _p("«What do I spend on going out compared to last year?» Restaurants, bars, cinema, concerts: this year so far vs the same period last year, chart per month."),
    "subscription_price_changes": _p("«Which of my subscriptions got more expensive?» Price increases of subscriptions and fixed costs over 36 months: old → new amount and date of the change."),
    "annual_bill": _p("«When is my car insurance due, and how much was it last year?» Any yearly bill (car insurance, household insurance, Serafe, vehicle tax, dentist, half-fare…): "
                      "amount per year and next due date. Use this, not search_bookings, for insurance bills.",
                      {"what": {"type": "string", "description": "the bill in the customer's words, e.g. 'car insurance'"}}, ["what"]),
    "reserves_check": _p("«Will my reserves account cover next year's annual bills?» Reserves savings account (Rücklagen) balance vs the annual bills it pays, bill by bill, with the monthly standing order."),
    "trip_cost": _p("«How much did our holiday in Italy cost in total?» Trip from the payments abroad, plus flights and accommodation booked in advance and what was paid back.",
                    {"destination": {"type": "string", "description": "country or place, e.g. 'Italy'"}, "year": {"type": "integer", "description": "only if the customer names a year"}}, ["destination"]),
    "savings_goal_progress": _p("«Am I on track for my Japan trip?» / «… for my savings goal?» Progress of the savings goal stored on a savings account: balance, monthly transfers, on track yes/no.",
                                {"goal": {"type": "string", "description": "keyword of the goal, e.g. 'Japan'"}}),
}


def run(led: Ledger, name: str, a: dict) -> tuple[dict, list[dict]]:
    a = a or {}
    if name == "rent_check":
        return rent_check(led, int(a.get("months") or 3))
    if name == "monthly_spending_chart":
        return monthly_spending(led, int(a.get("months") or 6), a.get("date_from"), a.get("date_to"))
    if name == "online_shopping":
        return online_shopping(led, a.get("date_from"), a.get("date_to"))
    if name == "going_out_vs_last_year":
        return going_out_compare(led)
    if name == "subscription_price_changes":
        return subscription_price_changes(led)
    if name == "annual_bill":
        return annual_bill(led, a.get("what") or "")
    if name == "reserves_check":
        return reserves_check(led, a.get("account_id"))
    if name == "trip_cost":
        y = a.get("year")
        return trip_cost(led, a.get("destination") or "", int(y) if y else None)
    if name == "savings_goal_progress":
        return savings_goal_progress(led, a.get("goal"))  # the goal's date comes from the account, never from the model
    return {"error": f"unknown tool {name}"}, []

