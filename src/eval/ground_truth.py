"""Ground truth for TrustRoom evals, computed directly from the seed CSVs in starter/.

Independent of our engine on purpose: if the engine has a bug, the evals must catch it.
Run from the repo root:  python src/eval/ground_truth.py --json src/eval/ground_truth.json

Definitions (agree on these as a team; the engine must use the same ones):
- TODAY = 2026-11-27 (GET /system/info). "Last month" = October 2026.
- Spending = all money leaving the customer, net of refunds. NOT spending: transfers between own accounts,
  savings/3a standing orders, securities_buy, the Visa LSV bill (card_settlement; replaced by the individual
  card purchases). ATM withdrawals and mortgage amortisation ARE counted (money out; the app shows
  amortisation as its own category "Mortgage repayment").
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
NOT_SPENDING_TYPES = {"account_transfer", "securities_buy", "card_settlement"}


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
