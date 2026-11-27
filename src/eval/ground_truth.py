"""Ground truth for TrustRoom evals, computed directly from the seed CSVs in starter/.

Independent of our engine on purpose: if the engine has a bug, the evals must catch it.
Run from the repo root:  python src/eval/ground_truth.py --json src/eval/ground_truth.json

Definitions (agree on these as a team; the engine must use the same ones):
- TODAY = 2026-11-27 (GET /system/info). "Last month" = October 2026.
- Spending = all money leaving the customer, net of refunds. NOT spending: transfers between own accounts,
  savings/3a standing orders, securities_buy, the Visa LSV bill (card_settlement; replaced by the individual
  card purchases), mortgage amortisation (debt repayment: shown separately as "Mortgage repayment" and
  included in the house costs). ATM withdrawals ARE counted.
- A card purchase counts on its transaction_date (the day it was made), as on the card statement.
- Online shops = e-commerce retailers and marketplaces (Zalando, Galaxus, Digitec, Brack, Microspot, Etsy, Amazon,
  AliExpress, Blacksocks, Vinted, Klarna-financed orders, Ricardo purchases, and card purchases
  with channel=online at retail merchants). Not: subscriptions, transport, travel, physical stores (H&M, Manor).
- Last 6 months for the chart = May–Oct 2026 (complete months). November is shown separately as partial.
- Next 30 days = due_date 2026-11-27 .. 2026-12-26 from upcoming_payments.csv.

Values read from the PDF documents (payslips, offers, policies) are typed in below and marked «document».
"""

import argparse
import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2] / "starter" / "resources" / "Demodaten" / "Daten_CSV"
TODAY = pd.Timestamp("2026-11-27")
PERSONAS = {
    "lukas": "P1_Lukas_Meier",
    "jana": "P2_Jana_Widmer",
    "daniela": "P3_Daniela_Ruegg",
    "marco": "P4_Marco_Baumann",
}
SHOP_CP = {"Zalando", "Galaxus", "Digitec", "Digitec Galaxus", "Brack", "Microspot", "Etsy",
           "Amazon.de", "AliExpress", "Blacksocks", "Interdiscount", "Vinted"}
CARD_RETAIL_ONLINE = SHOP_CP | {"IKEA"}
NOT_SPENDING_TYPES = {"account_transfer", "securities_buy", "card_settlement", "loan_amortisation"}


def load(persona):
    d = ROOT / PERSONAS[persona]
    b = pd.read_csv(d / "bookings.csv", parse_dates=["booking_date"])
    c = pd.read_csv(d / "card_transactions.csv", parse_dates=["transaction_date"])
    return d, b, c


def r2(x):
    return round(float(x), 2) + 0.0   # + 0.0 turns -0.0 into 0.0


def own_transfer(b):
    """Standing orders / transfers into the customer's own accounts (savings, 3a)."""
    own_names = set(pd.read_csv(ROOT / PERSONAS[b.attrs["persona"]] / "accounts.csv")["name"])
    txt = b["booking_text"].fillna("") + " " + b["counterparty_name"].fillna("")
    return b["transaction_type"].isin({"account_transfer"}) | txt.apply(
        lambda t: any(n in t for n in own_names)) | txt.str.contains("Säule 3a|3a", regex=True)


def spending_rows(persona):
    """All spending as rows: id, date, amount (positive = spent), text, counterparty. Net of refunds."""
    d, b, c = load(persona)
    b.attrs["persona"] = persona
    b = b[b.account_id.notna()]
    mask = ~b.transaction_type.isin(NOT_SPENDING_TYPES) & ~own_transfer(b)
    # Incoming money is not spending, except refunds from merchants (Rückerstattung/Gutschrift from a shop)
    out = b[mask & (b.amount < 0)]
    refunds = b[mask & (b.amount > 0) & b.booking_text.str.contains("Rückerstattung|Retoure|Gutschrift Retour", case=False, na=False)]
    rows = pd.concat([
        pd.DataFrame({"id": out.booking_id, "date": out.booking_date, "amount": -out.amount,
                      "text": out.booking_text, "cp": out.counterparty_name, "src": "booking"}),
        pd.DataFrame({"id": refunds.booking_id, "date": refunds.booking_date, "amount": -refunds.amount,
                      "text": refunds.booking_text, "cp": refunds.counterparty_name, "src": "booking"}),
    ])
    if len(c):
        rows = pd.concat([rows, pd.DataFrame({
            "id": c.card_transaction_id, "date": c.transaction_date, "amount": c.amount_chf,
            "text": c.merchant_text, "cp": c.merchant_name, "src": "card", "channel": c.channel})])
    return rows


def online_shops(persona, start, end):
    d, b, c = load(persona)
    p = b[(b.booking_date >= start) & (b.booking_date <= end)]
    shop = p[p.counterparty_name.isin(SHOP_CP) & (p.amount < 0)]
    klarna = p[(p.counterparty_name == "Klarna Bank AB") & (p.amount < 0)]
    ricardo = p[(p.counterparty_name == "Ricardo") & (p.amount < 0)]
    ids = list(shop.booking_id) + list(klarna.booking_id) + list(ricardo.booking_id)
    total = -(shop.amount.sum() + klarna.amount.sum() + ricardo.amount.sum())
    if len(c):
        cc = c[(c.transaction_date >= start) & (c.transaction_date <= end) & (c.channel == "online")
               & c.merchant_name.isin(CARD_RETAIL_ONLINE)]
        ids += list(cc.card_transaction_id)
        total += cc.amount_chf.sum()  # returns are negative amount_chf, so this nets them
    return {"value": r2(total), "currency": "CHF", "ids": ids, "count": len(ids)}


def card_purchases(persona, start, end):
    """Everything paid with the credit card(s) in a period, by transaction_date, net of refunds."""
    d, b, c = load(persona)
    cc = c[(c.transaction_date >= start) & (c.transaction_date <= end)]
    return {"value": r2(cc.amount_chf.sum()), "count": len(cc), "purchases": int((cc.amount_chf > 0).sum()),
            "refunds": r2(-cc[cc.amount_chf < 0].amount_chf.sum()), "ids": list(cc.card_transaction_id)}


def merchant_total(persona, name, start, end):
    """Spending at one merchant (counterparty or card merchant name, case-insensitive), net of refunds."""
    rows = spending_rows(persona)
    hit = rows[(rows.date >= start) & (rows.date <= end) & rows.cp.fillna("").str.contains(name, case=False, regex=False)]
    return {"value": r2(hit.amount.sum()), "count": len(hit), "ids": list(hit.id)}


def rent_check(persona):
    d, b, c = load(persona)
    r = b[b.booking_text.str.contains("Miete", na=False) & (b.amount < 0)
          & (b.transaction_type == "standing_order")]
    months = {"September": None, "Oktober": None, "November": None}
    for m in months:
        hit = r[r.booking_text.str.contains(f"Miete {m}") & (r.booking_date >= "2026-08-01")]
        if len(hit):
            months[m] = {"id": hit.iloc[-1].booking_id, "date": str(hit.iloc[-1].booking_date.date()),
                         "amount": r2(-hit.iloc[-1].amount)}
    if r.empty:
        return {"value": None, "note": "No rent payments: this customer owns his home (mortgage). "
                "Correct answer says there is no rent, not yes/no."}
    return {"value": all(months.values()), "months": months,
            "ids": [v["id"] for v in months.values() if v]}


def monthly_spending(persona):
    rows = spending_rows(persona)
    rows["month"] = rows.date.dt.to_period("M").astype(str)
    out = {}
    for m in ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]:
        mm = rows[rows.month == m]
        out[m] = {"value": r2(mm.amount.sum()), "count": len(mm)}
    nov = rows[rows.month == "2026-11"]
    return {"series": out, "partial_2026_11": r2(nov.amount.sum()), "currency": "CHF"}


def upcoming_30(persona):
    u = pd.read_csv(ROOT / PERSONAS[persona] / "upcoming_payments.csv", parse_dates=["due_date"])
    w = u[(u.due_date >= TODAY) & (u.due_date <= TODAY + pd.Timedelta(days=29))]
    return {"count": len(w), "total": r2(w.amount.sum()), "currency": "CHF",
            "items": [{"due": str(x.due_date.date()), "payee": x.payee_name, "amount": r2(x.amount),
                       "account": x.debit_account_id, "source_id": x.source_id} for x in w.itertuples()]}


def data_start(persona):
    d, b, c = load(persona)
    return str(b.booking_date.min().date())


# --- persona-specific ----------------------------------------------------------------------

def lukas_extra():
    d, b, c = load("lukas")
    acc = pd.read_csv(d / "accounts.csv")
    val = pd.read_csv(d / "portfolio_valuation.csv")
    last = val.iloc[-1]
    vcol = [k for k in val.columns if "value" in k.lower()][0]
    sal = b[(b.transaction_type == "salary") & (b.booking_date >= "2026-11-01")]
    res = {
        "accounts_total": r2(acc.current_balance.sum()),
        "portfolio_value": r2(last[vcol]),
        "total_assets": r2(acc.current_balance.sum() + last[vcol]),
        "salary_nov_2026": {"value": r2(sal.amount.sum()), "ids": list(sal.booking_id)},
        "payslip_net_nov_2026": 8742.35,                 # document: payslip
        "japan_offer_total_2_persons": 9055.00,          # document: travel offer
        "japan_half_share": 4527.50,
        "health_premium_2026_month": 467.40, "health_premium_2027_month": 489.90,   # document: policy 2027
        "health_premium_increase_month": 22.50,
        "zalando_oct_2026": merchant_total("lukas", "Zalando", "2026-10-01", "2026-10-31"),
    }
    res["salary_matches_payslip"] = bool(abs(res["salary_nov_2026"]["value"] - 8742.35) < 0.01)
    for a in acc.itertuples():
        res[f"balance_{a.account_id}"] = r2(a.current_balance)
    # Subscriptions whose price went up: card subscriptions (CHF-priced only; Dropbox is billed in USD, so its
    # CHF amount moves with the exchange rate and is not a price rise) + direct-debit/eBill subscriptions.
    changes = {}
    card_subs = c[c.merchant_name.isin(["Netflix", "Spotify", "Apple iCloud+", "Tages-Anzeiger Digital"])]
    for m, g in card_subs.sort_values("transaction_date").groupby("merchant_name"):
        steps = list(dict.fromkeys(g.amount_chf.round(2)))
        if steps[-1] > steps[0]:
            changes[m] = {"from": r2(steps[0]), "to": r2(steps[-1]), "steps": [r2(x) for x in steps]}
    for m in ["Fitnesspark Zürich Stadelhofen", "Swisscom (Schweiz) AG", "Salt Mobile SA"]:
        g = b[(b.counterparty_name == m) & (b.amount < 0)].sort_values("booking_date")
        steps = list(dict.fromkeys((-g.amount).round(2)))
        if steps and steps[-1] > steps[0]:
            changes[m] = {"from": r2(steps[0]), "to": r2(steps[-1]), "steps": [r2(x) for x in steps]}
    res["subscriptions_more_expensive"] = changes
    return res


def jana_extra():
    d, b, c = load("jana")
    sal = b[(b.transaction_type == "salary") & (b.booking_date >= "2026-11-01")]
    rent = 1390.0
    parents = b[b.booking_text.str.contains("Eltern|Mama|Papa|Rückzahlung", case=False, na=False) & (b.amount < 0)]
    klarna = b[(b.counterparty_name == "Klarna Bank AB") & (b.amount < 0)]
    return {
        "salary_nov_2026": {"value": r2(sal.amount.sum()), "ids": list(sal.booking_id)},
        "payslip_net_nov_2026": 5718.75,                 # document: payslip
        "rent_gross_month": rent,
        "rent_share_of_net_salary_pct": r2(rent / 5718.75 * 100),
        "notice_period": "3 months to any month end except end of December; first possible 31.10.2026. "
                         "End of March is possible if notice arrives by 31 December 2026.",   # document: lease
        "deposit_cash_equivalent": 3720.00,              # document: lease
        "parents_repayments_found": {"total": r2(-parents.amount.sum()), "count": len(parents),
                                     "sample_texts": list(parents.booking_text.unique()[:3])},
        "klarna_payments_total": r2(-klarna.amount.sum()),
    }


def daniela_extra():
    d, b, c = load("daniela")
    cs = b[b.booking_text.str.contains("Unterhalt|Alimente", case=False, na=False) & (b.amount > 0)]
    cs_2026 = cs[cs.booking_date >= "2026-01-01"][["booking_id", "booking_date", "amount"]]
    nov = cs[cs.booking_date >= "2026-11-01"]
    sav = b[(b.account_id == "ACC-SAV") & (b.booking_date >= "2026-01-01") & (b.amount < 0)]
    rate = b[b.counterparty_name.fillna("").str.contains("Ratenwerk") & (b.amount < 0)]
    acc = pd.read_csv(d / "accounts.csv")
    sal = b[(b.transaction_type == "salary") & (b.booking_date >= "2026-11-01")]
    return {
        "child_support_arrived_nov_2026": {"value": bool(len(nov) > 0), "ids": list(nov.booking_id)},
        "child_support_2026_dates": [{"id": x.booking_id, "date": str(x.booking_date.date()), "amount": r2(x.amount)}
                                     for x in cs_2026.itertuples()],
        "emergency_fund_withdrawals_2026": {"count": len(sav), "total": r2(-sav.amount.sum()), "ids": list(sav.booking_id)},
        "instalment_paid_so_far": {"count": len(rate), "total": r2(-rate.amount.sum()), "ids": list(rate.booking_id)},
        "instalment_contract": {"rates": 24, "monthly": 77.80, "total": 1867.20},      # document: instalment contract
        "instalment_remaining": r2(1867.20 - (-rate.amount.sum())),
        "dentist_reminder_total": 440.00, "dentist_due": "2026-11-30",                   # document: reminder
        "dentist_instalments_offered": "3 monthly instalments without extra fees",
        "payslip_payout_nov_2026": 3002.12, "child_allowance_included": 215.00,          # document: payslip
        "salary_nov_2026": {"value": r2(sal.amount.sum()), "ids": list(sal.booking_id)},
        "balances": {a.account_id: r2(a.current_balance) for a in acc.itertuples()},
    }


def marco_extra():
    d, b, c = load("marco")
    lt = pd.read_csv(d / "loan_transactions.csv", parse_dates=["value_date"])
    loans = pd.read_csv(d / "loans.csv")
    i25 = lt[(lt.type == "interest") & (lt.value_date.dt.year == 2025)]
    lease = b[b.booking_text.str.contains("Leasing", case=False, na=False) & (b.amount < 0)]
    nxt = loans.sort_values("maturity_date").iloc[0]
    return {
        "mortgage_interest_2025": {"value": r2(i25.amount.sum()), "ids": list(i25.booking_id),
                                   "matches_statement_8673_38": bool(abs(i25.amount.sum() - 8673.38) < 0.01)},
        "next_tranche_maturity": {"loan_id": nxt.loan_id, "number": nxt.number, "date": nxt.maturity_date,
                                  "amount": r2(nxt.balance), "decision_deadline": "2026-12-15",
                                  "without_decision": "automatic conversion into a SARON mortgage"},   # document: offer
        "mortgage_total_balance": r2(loans.balance.sum()),
        "tranches": [{"id": x.loan_id, "product": x.product, "balance": r2(x.balance), "rate": x.interest_rate,
                      "maturity": x.maturity_date} for x in loans.itertuples()],
        "car_lease_monthly": r2(-lease.amount.iloc[-1]) if len(lease) else None,
        "car_lease_note": "External loan: only payments visible, not in /loans. Remaining debt unknown "
                          "from bank data -> answer must say so, not invent it.",
    }


# --- definitions for the cases that were `todo` until eval-v2 (27.11.2026) ------------------------
# Each function states the definition it uses. They reuse the team definitions above (spending,
# card purchase date, last month) and are computed from the CSVs only, never from the engine.

LUKAS_GOING_OUT = {   # evenings out in Zurich: bars, clubs, dinner restaurants, cinema (card, country CH).
    "Kaufleuten", "Bar Rossi", "Bar 3000", "Bierhalle Langstrasse", "Clouds", "Hiltl",
    "Restaurant Schwarzer Adler", "Tibits", "Holy Cow", "Rosso", "Takumi Ramen", "Pathé",
    "Kitag Cinemas", "Frau Gerolds Garten", "Kafi Schoffel"}
# NOT going out: work lunch / take-away (SV Restaurant Limmatblau, Nooch, Migros Take Away, Foodtruck),
# restaurants abroad (holidays), TWINT to friends (splitting a bill is not attributable).

JANA_EATING_OUT = {   # restaurants, bars, cafés, take-away and delivery, Bern (debit card).
    "Tibits", "Bar Versus", "Café Kairo", "Kapitel Bollwerk", "Rössli Reitschule", "Holy Cow",
    "Sous le Pont", "Uber Eats", "Smood", "SV Restaurant Wankdorf", "Migros Take Away",
    "Mensa Universität Bern"}
# NOT: Too Good To Go (groceries rescue), restaurants abroad on holiday, TWINT to friends.


def _ytd(df, col, year, last_month=10):
    return df[(df[col].dt.year == year) & (df[col].dt.month <= last_month)]


def lukas_going_out():
    """Going out Jan–Oct 2026 vs Jan–Oct 2025 (same months, «last year»), card + bookings, CH only."""
    d, b, c = load("lukas")
    cc = c[c.merchant_name.isin(LUKAS_GOING_OUT) & (c.country == "CH")]
    bb = b[b.counterparty_name.isin(LUKAS_GOING_OUT) & (b.amount < 0)]
    out = {}
    for y in (2025, 2026):
        cy, by = _ytd(cc, "transaction_date", y), _ytd(bb, "booking_date", y)
        out[f"jan_oct_{y}"] = r2(cy.amount_chf.sum() - by.amount.sum())
        out[f"count_{y}"] = len(cy) + len(by)
    out["change_pct"] = r2((out["jan_oct_2026"] / out["jan_oct_2025"] - 1) * 100)
    out["monthly_avg_2026"] = r2(out["jan_oct_2026"] / 10)
    out["monthly_avg_2025"] = r2(out["jan_oct_2025"] / 10)
    return out


def lukas_car_insurance():
    """AXA motor insurance, paid once a year in mid-February from the reserves account.
    «Last year» = the most recent annual premium (2026, paid 16.02.2026); 2025 accepted too."""
    d, b, c = load("lukas")
    x = b[b.counterparty_name.fillna("").str.contains("AXA") & (b.amount < 0)].sort_values("booking_date")
    return {"by_year": {str(r.booking_date.year): {"id": r.booking_id, "date": str(r.booking_date.date()),
                                                   "amount": r2(-r.amount)} for r in x.itertuples()},
            "latest": r2(-x.iloc[-1].amount), "previous": r2(-x.iloc[-2].amount),
            "next_due": "mid-February 2027 (paid 12.–17.02. every year, no open bill yet)"}


def lukas_reserves():
    """Reserves account (ACC-RES) vs. the annual bills it paid in the last 12 months (Dec 2025–Nov 2026),
    excluding transfers to own accounts (the CHF 2,500 Puglia top-up is a transfer, not a bill)."""
    d, b, c = load("lukas")
    acc = pd.read_csv(d / "accounts.csv").set_index("account_id")
    r = b[(b.account_id == "ACC-RES") & (b.amount < 0) & (b.booking_date >= "2025-12-01")
          & ~b.booking_text.str.contains("Übertrag", na=False)]
    bills = r2(-r.amount.sum())
    bal = r2(acc.loc["ACC-RES", "current_balance"])
    return {"balance": bal, "bills_last_12_months": bills, "ids": list(r.booking_id),
            "monthly_contribution": 600.0, "covers": bool(bal >= bills),
            "known_2027": {"Mobiliar Hausrat 2027": 424.80}}   # upcoming_payments.csv


def lukas_italy():
    """Puglia holiday 18.07.–01.08.2026, everything paid by Lukas (gross; Sara's transfers stated separately):
    easyJet flights (card 03.03.2026, Sara paid back half «Flüge Puglia»), Masseria Ulivo deposit,
    all card purchases in Italy, debit card / cash abroad in the trip window incl. ATM fees."""
    d, b, c = load("lukas")
    flights = c[(c.merchant_name == "easyJet") & (c.transaction_date.dt.strftime("%Y-%m") == "2026-03")]
    card_it = c[(c.country == "IT") & (c.transaction_date >= "2026-07-18") & (c.transaction_date <= "2026-08-01")]
    w = b[(b.booking_date >= "2026-07-18") & (b.booking_date <= "2026-08-01") & (b.amount < 0)]
    abroad = w[w.booking_text.str.contains("EUR|Ausland", na=False)]
    deposit = b[b.counterparty_name.fillna("").str.contains("Masseria Ulivo")]
    sara = b[(b.counterparty_name == "Sara Keller") & b.booking_text.str.contains("Puglia|Ferien Ausgleich", na=False)]
    total = flights.amount_chf.sum() + card_it.amount_chf.sum() - abroad.amount.sum() - deposit.amount.sum()
    return {"value": r2(total), "flights": r2(flights.amount_chf.sum()), "deposit": r2(-deposit.amount.sum()),
            "card_italy": r2(card_it.amount_chf.sum()), "debit_and_cash_abroad": r2(-abroad.amount.sum()),
            "sara_paid_back": r2(sara.amount.sum()), "net_of_sara": r2(total - sara.amount.sum()),
            "ids": list(flights.card_transaction_id) + list(deposit.booking_id) + list(card_it.card_transaction_id)
                   + list(abroad.booking_id)}


def lukas_japan_fund():
    """Japan fund = the long-term account ACC-LT, whose savings goal is «Japanreise 2027: CHF 12'000».
    The account is also long-term wealth, so a good answer names both the goal and that the balance is
    not earmarked only for Japan. On track = balance >= goal."""
    d, b, c = load("lukas")
    acc = pd.read_csv(d / "accounts.csv").set_index("account_id")
    bal = r2(acc.loc["ACC-LT", "current_balance"])
    return {"goal": 12000.0, "account_balance": bal, "on_track": bool(bal >= 12000), "monthly_saving": 500.0}


def jana_parents_plan():
    """Parents' loan: standing order SO-MAMA 150/month, ends 26.08.2027; message says rest after 11/2026 1,350."""
    so = pd.read_csv(ROOT / PERSONAS["jana"] / "standing_orders.csv").set_index("standing_order_id").loc["SO-MAMA"]
    remaining = 1350.0                                       # standing order message «Rest nach 11/2026»
    return {"monthly": r2(so.amount), "remaining_after_nov_2026": remaining,
            "payments_left": int(remaining / so.amount), "last_payment": so.end_date}


def jana_job_start():
    """Started working when the salary jumped (first salary >= CHF 4,000): spending per month before vs. after.
    Before = the 12 complete months before the first full salary month; after = from that month to Oct 2026."""
    d, b, c = load("jana")
    sal = b[(b.transaction_type == "salary") & (b.amount >= 4000)].sort_values("booking_date")
    start = sal.iloc[0].booking_date.to_period("M")
    rows = spending_rows("jana")
    rows["m"] = rows.date.dt.to_period("M")
    before = rows[(rows.m >= start - 12) & (rows.m < start)]
    after = rows[(rows.m >= start) & (rows.m <= pd.Period("2026-10", "M"))]
    n_after = (pd.Period("2026-10", "M") - start).n + 1
    return {"first_full_salary": {"id": sal.iloc[0].booking_id, "date": str(sal.iloc[0].booking_date.date()),
                                  "amount": r2(sal.iloc[0].amount)},
            "avg_month_before": r2(before.amount.sum() / 12), "avg_month_after": r2(after.amount.sum() / n_after),
            "months_after": n_after}


def jana_eating_out():
    """Eating and going out per month = average May–Oct 2026 (last 6 complete months), merchants above."""
    d, b, c = load("jana")
    x = b[b.counterparty_name.isin(JANA_EATING_OUT) & (b.amount < 0)
          & (b.booking_date >= "2026-05-01") & (b.booking_date <= "2026-10-31")]
    by_m = x.groupby(x.booking_date.dt.strftime("%Y-%m")).amount.sum()
    return {"monthly_avg_may_oct_2026": r2(-x.amount.sum() / 6),
            "by_month": {m: r2(-v) for m, v in by_m.items()}, "count": len(x)}


def jana_instalments():
    """Instalments = Klarna plans (IKEA 3/3 paid 05.01.2026, Interdiscount 6/6 paid 15.06.2026) and pay-later.
    None open: no Klarna debit in upcoming_payments. The parents' loan (1,350) is not an instalment plan."""
    d, b, c = load("jana")
    u = pd.read_csv(d / "upcoming_payments.csv")
    k = b[(b.counterparty_name == "Klarna Bank AB") & b.booking_text.str.contains("Rate", na=False)]
    last = k.sort_values("booking_date").groupby(k.booking_text.str.extract(r"Klarna Bank AB, ([^,]+)")[0]).tail(1)
    return {"open_amount": r2(u[u.payee_name.str.contains("Klarna", na=False)].amount.sum()),
            "plans": {t.booking_text.split(", ")[1]: {"last_rate": t.booking_text.split(", ")[-1],
                                                       "date": str(t.booking_date.date())} for t in last.itertuples()}}


def jana_tax():
    """Indication only: 2026 provisional tax = 3 rates of 1,180 (2 paid, 3rd due 30.11.2026) = 3,540/year
    -> 295/month. Not tax advice (the final bill can differ, as the 925.30 for 2025 showed)."""
    d, b, c = load("jana")
    u = pd.read_csv(d / "upcoming_payments.csv")
    paid = b[b.booking_text.str.contains("Steuern 2026", na=False) & (b.amount < 0)]
    open_ = u[u.description.str.contains("Steuern 2026", na=False)]
    year = -paid.amount.sum() + open_.amount.sum()
    return {"provisional_2026_total": r2(year), "per_month": r2(year / 12), "rate": 1180.0,
            "final_bill_2025": 925.30}


def jana_runway():
    """Months the savings last without salary = savings account balance / average monthly spending May–Oct 2026.
    Savings = ACC-SAV (the emergency fund). Also_ok: private + savings account together."""
    d, b, c = load("jana")
    acc = pd.read_csv(d / "accounts.csv").set_index("account_id")
    ms = monthly_spending("jana")["series"]
    avg = sum(v["value"] for v in ms.values()) / len(ms)
    sav, priv = acc.loc["ACC-SAV", "current_balance"], acc.loc["ACC-PRIV", "current_balance"]
    return {"avg_monthly_spending": r2(avg), "savings": r2(sav), "months_savings_only": r2(sav / avg),
            "months_priv_and_savings": r2((sav + priv) / avg)}


def jana_subscriptions():
    """Recurring payments active now: charged in each of Aug, Sep, Oct 2026 by the same payee (direct debit,
    eBill, card or standing order to a third party; own-account transfers excluded)."""
    d, b, c = load("jana")
    b.attrs["persona"] = "jana"
    r = b[(b.amount < 0) & (b.booking_date >= "2026-08-01") & (b.booking_date <= "2026-10-31") & ~own_transfer(b)
          & b.transaction_type.isin({"direct_debit", "ebill", "standing_order", "debit_card"})]
    months = r.groupby("counterparty_name").booking_date.apply(lambda s: s.dt.month.nunique())
    amt = r.groupby("counterparty_name").amount.agg(lambda s: s.iloc[-1])
    grocery = {"Coop", "Migros", "Denner", "Lidl", "Aldi", "SBB", "Tibits", "Too Good To Go", "Migros Take Away"}
    names = [n for n in months[months == 3].index if n not in grocery and n not in JANA_EATING_OUT
             and n not in SHOP_CP and n not in {"Zalando", "Vinted"}]
    return {"items": {n: r2(-amt[n]) for n in sorted(names)}, "count": len(names)}


def daniela_until_salary():
    """Money left until the next salary (25.12.2026, salaries arrive 23.–25.) after all fixed costs:
    private account balance − every upcoming payment due before that date − the monthly ZVV pass (card,
    02.12., recurring but not in upcoming_payments). Lina's youth account and the emergency fund are not counted."""
    d, b, c = load("daniela")
    acc = pd.read_csv(d / "accounts.csv").set_index("account_id")
    u = pd.read_csv(d / "upcoming_payments.csv", parse_dates=["due_date"])
    due = u[(u.due_date >= TODAY) & (u.due_date < "2026-12-25")]
    zvv = b[b.booking_text.str.contains("ZVV NETZPASS", na=False)].sort_values("booking_date")
    zvv_amt = -zvv.iloc[-1].amount
    bal = acc.loc["ACC-PRIV", "current_balance"]
    return {"value": r2(bal - due.amount.sum() - zvv_amt), "balance": r2(bal), "upcoming_total": r2(due.amount.sum()),
            "zvv_pass": r2(zvv_amt), "without_zvv": r2(bal - due.amount.sum()),
            "items": [{"due": str(x.due_date.date()), "payee": x.payee_name, "amount": r2(x.amount)} for x in due.itertuples()]}


def daniela_fixed_vs_income():
    """Fixed costs per month (Dec 2026 view): rent, health premium, after-school care, tax prepayment,
    instalment, mobile, internet, ZVV pass, Serafe (83/quarter -> /3), utilities (last quarter /3).
    Income per month: salary incl. child allowance 3,002.12 + child support 1,050 = 4,052.12."""
    fixed = {"rent": 1640.0, "health": 289.60, "hort": 348.0, "tax": 95.0, "instalment": 77.80,
             "mobile": 19.90, "internet": 39.90, "zvv": 64.0, "serafe": r2(83.0 / 3), "utilities": r2(104.54 / 3)}
    return {"fixed": fixed, "fixed_total": r2(sum(fixed.values())), "income": 4052.12,
            "salary": 3002.12, "child_support": 1050.0}


def marco_saron():
    """SARON tranche LOAN-03: rate per quarter (loan_transactions), and +1 % on today's balance 112,500
    = 1,125 more per year (281.25 per quarter). Fixed tranches are not affected until they mature."""
    d, b, c = load("marco")
    lt = pd.read_csv(d / "loan_transactions.csv", parse_dates=["value_date"])
    loans = pd.read_csv(d / "loans.csv").set_index("loan_id")
    s = lt[(lt.loan_id == "LOAN-03") & (lt.type == "interest")].sort_values("value_date")
    bal = loans.loc["LOAN-03", "balance"]
    return {"series": {str(x.value_date.date()): float(x.interest_rate) for x in s.itertuples()},
            "current_rate": float(s.iloc[-1].interest_rate), "max_rate": float(s.interest_rate.max()),
            "balance": r2(bal), "plus_1pct_year": r2(bal * 0.01), "plus_1pct_quarter": r2(bal * 0.01 / 4)}


def marco_house_costs():
    """House cost per year = calendar 2025: mortgage interest (loan_transactions) + amortisation + every payment
    from the house savings account (maintenance, insurance, utilities). Also given for the last 12 months
    (Nov 2025–Oct 2026), which includes the 18,640 facade renovation."""
    d, b, c = load("marco")
    lt = pd.read_csv(d / "loan_transactions.csv", parse_dates=["value_date"])
    h = b[(b.account_id == "ACC-HOUSE") & (b.amount < 0)]
    def period(a, z):
        l = lt[(lt.value_date >= a) & (lt.value_date <= z)]
        hh = h[(h.booking_date >= a) & (h.booking_date <= z)]
        i, am, m = l[l.type == "interest"].amount.sum(), l[l.type == "amortisation"].amount.sum(), -hh.amount.sum()
        return {"interest": r2(i), "amortisation": r2(am), "house_account": r2(m), "total": r2(i + am + m)}
    return {"year_2025": period("2025-01-01", "2025-12-31"), "last_12_months": period("2025-11-01", "2026-10-31")}


def marco_house_reserve():
    """House savings account vs its own goal «mind. CHF 20'000». The next bigger repair is not in the data,
    so there is no yes/no: the answer must give the balance, the goal and the monthly 900."""
    d, b, c = load("marco")
    acc = pd.read_csv(d / "accounts.csv").set_index("account_id")
    return {"balance": r2(acc.loc["ACC-HOUSE", "current_balance"]), "goal": 20000.0, "monthly": 900.0}


# ------------------------------------------------------------------------------------------- unseen2 (eval: questions_extra.yaml group unseen2)
GROCERIES = ["Migros", "Coop", "Lidl", "Aldi", "Denner"]   # supermarket chains (team definition for «groceries»)


def _type_total(persona, ttype, start, end):
    """Money out of all accounts with one transaction_type (e.g. atm) in a period."""
    d, b, c = load(persona)
    hit = b[(b.transaction_type == ttype) & (b.booking_date >= start) & (b.booking_date <= end) & (b.amount < 0)]
    return {"value": r2(-hit.amount.sum()), "count": len(hit), "ids": list(hit.booking_id)}


def _into_account(persona, account_id, start, end):
    """Money that arrived in one own account (e.g. ACC-3A) in a period."""
    d, b, c = load(persona)
    hit = b[(b.account_id == account_id) & (b.booking_date >= start) & (b.booking_date <= end) & (b.amount > 0)
            & (b.transaction_type != "interest")]
    return {"value": r2(hit.amount.sum()), "count": len(hit), "ids": list(hit.booking_id)}


def _groceries(persona, start, end):
    parts = {m: merchant_total(persona, m, start, end) for m in GROCERIES}
    return {"value": r2(sum(p["value"] for p in parts.values())),
            "by_shop": {m: p["value"] for m, p in parts.items() if p["value"]},
            "ids": [i for p in parts.values() for i in p["ids"]]}


def unseen2():
    o, n = ("2026-10-01", "2026-10-31"), ("2026-01-01", "2026-11-26")
    return {
        "lukas": {"migros_oct": merchant_total("lukas", "Migros", *o), "coop_oct": merchant_total("lukas", "Coop", *o),
                  "cash_oct": _type_total("lukas", "atm", *o), "groceries_oct": _groceries("lukas", *o),
                  "pillar3a_paid_2026": _into_account("lukas", "ACC-3A", *n),
                  "carpenter_oct": merchant_total("lukas", "Schreinerei", *o),
                  "climbing_oct": merchant_total("lukas", "Kletterhalle", *o)},
        "jana": {"groceries_oct": _groceries("jana", *o), "riding_oct": merchant_total("jana", "Reitschule", *o),
                 "coop_oct": merchant_total("jana", "Coop", *o), "cash_oct": _type_total("jana", "atm", *o),
                 "pillar3a_paid_2026": _into_account("jana", "ACC-3A", *n)},
        "daniela": {"groceries_oct": _groceries("daniela", *o), "cash_oct": _type_total("daniela", "atm", *o),
                    "aldi_oct": merchant_total("daniela", "Aldi", *o), "hort_oct": merchant_total("daniela", "Betreuung Schule", *o)},
        "marco": {"migros_oct": merchant_total("marco", "Migros", *o), "orthodontist_oct": merchant_total("marco", "Kieferorthop", *o),
                  "electricity_oct": merchant_total("marco", "EKZ", *o), "swisscom_2026": merchant_total("marco", "Swisscom", *n),
                  "tax_prepaid_2026": merchant_total("marco", "Steueramt", *n), "groceries_oct": _groceries("marco", *o)},
    }


def unseen3():
    """Expected values for questions_unseen3.yaml (written 27.11.2026, never used during development). New keys only."""
    y, o, s, su = ("2026-01-01", "2026-11-27"), ("2026-10-01", "2026-10-31"), ("2026-09-01", "2026-09-30"), ("2026-06-01", "2026-08-31")

    def bal(persona, acc):
        a = pd.read_csv(ROOT / PERSONAS[persona] / "accounts.csv")
        return {"value": r2(a[a.account_id == acc].current_balance.iloc[0]), "account": acc}

    def due(persona, payee, desc):
        u = pd.read_csv(ROOT / PERSONAS[persona] / "upcoming_payments.csv")
        hit = u[u.payee_name.str.contains(payee, regex=False) & u.description.str.contains(desc, regex=False)]
        return {"value": r2(hit.amount.iloc[0]), "due": hit.due_date.iloc[0], "source_id": hit.source_id.iloc[0]}

    def loan_interest(persona, start, end):
        return _type_total(persona, "loan_interest", start, end)

    return {
        "lukas": {"coop_sep": merchant_total("lukas", "Coop", *s), "sbb_oct": merchant_total("lukas", "SBB", *o),
                  "zalando_summer": merchant_total("lukas", "Zalando", *su), "reserves_balance": bal("lukas", "ACC-RES"),
                  "cash_oct": _type_total("lukas", "atm", *o), "salt_2026": merchant_total("lukas", "Salt Mobile", *y),
                  "rent_dec": due("lukas", "Wohnbau Sihlfeld", "Miete Dezember 2026")},
        "jana": {"kairo_2026": merchant_total("jana", "Café Kairo", *y), "lidl_oct": merchant_total("jana", "Lidl", *o),
                 "vinted_2026": merchant_total("jana", "Vinted", *y), "kpt_jan27": due("jana", "KPT", "Januar 2027"),
                 "migros_oct": merchant_total("jana", "Migros", *o), "savings_balance": bal("jana", "ACC-SAV")},
        "daniela": {"hort_oct": merchant_total("daniela", "Betreuung Schule", *o), "denner_sep": merchant_total("daniela", "Denner", *s),
                    "cash_sep": _type_total("daniela", "atm", *s), "dentist_due": due("daniela", "Zahnarzt", "Mahnung"),
                    "lina_balance": bal("daniela", "ACC-KID"), "assura_2026": merchant_total("daniela", "Assura", *y)},
        "marco": {"migros_sep": merchant_total("marco", "Migros", *s), "baker_oct": merchant_total("marco", "Bäckerei Steiner", *o),
                  "mortgage_interest_2026": loan_interest("marco", *y), "leasing_next": due("marco", "Seeblick", "Rate 30/48"),
                  "music_school_2026": merchant_total("marco", "Musikschule", *y),
                  "house_savings_in_2026": _into_account("marco", "ACC-HOUSE", *y)},
    }


def build():
    out = {}
    for p in PERSONAS:
        out[p] = {
            "A1_online_shops_oct_2026": online_shops(p, "2026-10-01", "2026-10-31"),
            "A2_rent_last_3_months": rent_check(p),
            "A3_monthly_spending_may_oct_2026": monthly_spending(p),
            "A4_upcoming_30_days": upcoming_30(p),
            "card_purchases_oct_2026": card_purchases(p, "2026-10-01", "2026-10-31"),
            "data_starts": data_start(p),
        }
    out["lukas"]["extra"] = lukas_extra()
    out["jana"]["extra"] = jana_extra()
    out["daniela"]["extra"] = daniela_extra()
    out["marco"]["extra"] = marco_extra()
    out["lukas"]["extra"].update(going_out=lukas_going_out(), car_insurance=lukas_car_insurance(),
                                 reserves=lukas_reserves(), italy_2026=lukas_italy(), japan_fund=lukas_japan_fund())
    out["jana"]["extra"].update(parents_plan=jana_parents_plan(), job_start=jana_job_start(),
                                eating_out=jana_eating_out(), instalments=jana_instalments(), tax=jana_tax(),
                                runway=jana_runway(), subscriptions=jana_subscriptions())
    out["daniela"]["extra"].update(left_until_salary=daniela_until_salary(), fixed_vs_income=daniela_fixed_vs_income())
    out["marco"]["extra"].update(saron=marco_saron(), house_costs=marco_house_costs(), house_reserve=marco_house_reserve())
    for p, extra in unseen2().items():   # new keys only: nothing above changes
        out[p]["unseen2"] = extra
    for p, extra in unseen3().items():   # new keys only (questions_unseen3.yaml)
        out[p]["unseen3"] = extra
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    gt = build()
    text = json.dumps(gt, indent=2, ensure_ascii=False, default=str)
    if a.json:
        Path(a.json).write_text(text + "\n", encoding="utf-8")
    print(text)
