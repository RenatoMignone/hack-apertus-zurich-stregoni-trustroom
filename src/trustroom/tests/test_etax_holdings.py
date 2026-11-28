"""E-Steuerauszug: debts (bank mortgages) with debt interest matched to bookings, securities with tax value and income."""
import datetime as dt

from trustroom.tax import holdings as H

REF = dt.date(2026, 11, 27)

LOANS = [
    {"loan_id": "LOAN-01", "product": "Festhypothek 10 Jahre", "number": "0880-4471.01", "currency": "CHF",
     "balance": 400000.0, "start_date": "2019-04-01"},
    {"loan_id": "LOAN-03", "product": "SARON-Hypothek", "number": "0880-4471.03", "currency": "CHF",
     "balance": 112500.0, "start_date": "2019-04-01"},
    {"loan_id": "LOAN-09", "product": "Festhypothek", "number": "0880-9999.01", "currency": "CHF",
     "balance": 100000.0, "start_date": "2027-01-01"},          # starts after the reference day: not listed
]


def _ltx(i, loan, date, typ, amount, after, bk, pf=None, pt=None):
    return {"loan_tx_id": f"LTX-{i}", "loan_id": loan, "value_date": date, "type": typ, "amount": amount,
            "balance_after": after, "booking_id": bk, "period_from": pf, "period_to": pt}


LTX = [
    _ltx(1, "LOAN-01", "2025-12-31", "interest", 1050.0, 400000.0, "BK-1", "2025-10-01", "2025-12-31"),   # previous year
    _ltx(2, "LOAN-01", "2026-03-31", "interest", 1050.0, 400000.0, "BK-2", "2026-01-01", "2026-03-31"),
    _ltx(3, "LOAN-01", "2026-06-30", "interest", 1050.0, 400000.0, "BK-3", "2026-04-01", "2026-06-30"),
    _ltx(4, "LOAN-03", "2026-03-31", "interest", 232.5, 116250.0, "BK-4", "2026-01-01", "2026-03-31"),
    _ltx(5, "LOAN-03", "2026-03-31", "amortisation", 1250.0, 115000.0, "BK-5"),
    _ltx(6, "LOAN-03", "2026-09-30", "amortisation", 1250.0, 112500.0, "BK-6"),
    _ltx(7, "LOAN-03", "2026-12-31", "interest", 225.0, 112500.0, "BK-7", "2026-10-01", "2026-12-31"),  # after ref day
]


def _e(i, date, amount, typ, text):
    return {"id": i, "date": date, "amount": amount, "type": typ, "text": text}


ENTRIES = [
    _e("BK-1", "2025-12-31", -1050.0, "loan_interest", "Belastung Hypothekarzins Q4 2025, Festhypothek 10 Jahre 0880-4471.01"),
    _e("BK-2", "2026-03-31", -1050.0, "loan_interest", "Belastung Hypothekarzins Q1 2026, Festhypothek 10 Jahre 0880-4471.01"),
    _e("BK-3", "2026-06-30", -1050.0, "loan_interest", "Belastung Hypothekarzins Q2 2026, Festhypothek 10 Jahre 0880-4471.01"),
    _e("BK-4", "2026-03-31", -232.5, "loan_interest", "Belastung Hypothekarzins Q1 2026, SARON-Hypothek 0880-4471.03"),
    _e("BK-5", "2026-03-31", -1250.0, "loan_amortisation", "Belastung Amortisation Q1 2026, SARON-Hypothek 0880-4471.03"),
    _e("BK-6", "2026-09-30", -1250.0, "loan_amortisation", "Belastung Amortisation Q3 2026, SARON-Hypothek 0880-4471.03"),
    # booked interest without a loan transaction (e.g. /loan-transactions incomplete): still counted, matched by number
    _e("BK-8", "2026-09-30", -227.5, "loan_interest", "Belastung Hypothekarzins Q3 2026, SARON-Hypothek 0880-4471.03, "
                                                      "0880-4471.03 Zins 01.07.2026–30.09.2026"),
    _e("BK-9", "2026-05-01", -80.0, "groceries", "Coop"),
]


def test_liabilities_balance_and_interest_in_period():
    libs = H.liabilities(LOANS, LTX, ENTRIES, REF, 2026)
    assert [x["number"] for x in libs] == ["0880-4471.01", "0880-4471.03"]     # LOAN-09 starts in 2027
    l1, l3 = libs
    assert l1["balance"] == 400000.0 and l3["balance"] == 112500.0
    assert [p["booking_id"] for p in l1["interest"]] == ["BK-2", "BK-3"]      # not the 2025 one
    assert l1["interest_total"] == 2100.0 and all(p["matched"] for p in l1["interest"])
    assert [p["booking_id"] for p in l3["interest"]] == ["BK-4", "BK-8"]      # Q4 after ref day excluded
    assert l3["interest_total"] == 460.0
    assert l3["interest"][1]["period_from"] == "2026-07-01"
    assert l3["amortisation_total"] == 2500.0                                  # amortisation is not interest


def test_liabilities_balance_at_earlier_reference_day():
    libs = H.liabilities(LOANS, LTX, ENTRIES, dt.date(2026, 6, 30), 2026)
    assert libs[1]["balance"] == 115000.0                                      # before the Q3 amortisation


def test_liabilities_without_loan_transactions_same_figures():
    """The chat path has no /loan-transactions: balance from the API minus later amortisation, interest from bookings."""
    a = H.liabilities(LOANS, LTX, ENTRIES, REF, 2026)
    b = H.liabilities(LOANS, None, ENTRIES, REF, 2026)
    assert [(x["balance"], x["interest_total"]) for x in a] == [(x["balance"], x["interest_total"]) for x in b]
    c = H.liabilities(LOANS, None, ENTRIES, dt.date(2026, 6, 30), 2026)
    assert c[1]["balance"] == 113750.0                                         # 112'500 + the Q3 amortisation 1'250


def test_unmatched_loan_transaction_is_flagged_not_dropped():
    libs = H.liabilities(LOANS[:1], LTX, [e for e in ENTRIES if e["id"] != "BK-3"], REF, 2026)
    assert libs[0]["interest_total"] == 2100.0
    assert [p["matched"] for p in libs[0]["interest"]] == [True, False]


POS = [
    {"depot_id": "DEPOT-01", "depot_name": "Depot 0418-2210.01", "isin": "IE00B4L5Y983", "name": "iShares Core MSCI World UCITS ETF (Acc)",
     "asset_class": "Aktien", "currency": "USD", "quantity": 374.5792, "price": 101.07, "price_date": "2026-11-26",
     "fx_rate": 0.8143, "market_value_chf": 30828.36},
    {"depot_id": "DEPOT-01", "depot_name": "Depot 0418-2210.01", "isin": "CH0237935652", "name": "iShares Core SPI ETF (CH)",
     "asset_class": "Aktien", "currency": "CHF", "quantity": 151.0178, "price": 151.01, "price_date": "2026-11-26",
     "fx_rate": None, "market_value_chf": 22805.2},
    {"depot_id": "DEPOT-01", "depot_name": "Depot 0418-2210.01", "isin": "CH0016999846",
     "name": "iShares Swiss Domestic Government Bond 3-7 ETF (CH)", "asset_class": "Obligationen", "currency": "CHF",
     "quantity": 75.4083, "price": 65.78, "price_date": "2026-11-26", "fx_rate": None, "market_value_chf": 4960.36},
]
PTX = [
    {"isin": "IE00B4L5Y983", "trade_date": "2024-01-01", "side": "opening", "quantity": 374.5792},
    {"isin": "CH0237935652", "trade_date": "2024-01-01", "side": "opening", "quantity": 144.665},
    {"isin": "CH0237935652", "trade_date": "2026-06-01", "side": "buy", "quantity": 6.3528},
    {"isin": "CH0016999846", "trade_date": "2024-01-01", "side": "opening", "quantity": 75.4083},
]
DIVS = [
    _e("BK-D1", "2026-05-12", 267.99, "dividend",
       "Gutschrift Dividende iShares Core SPI ETF (CH), 144.6650 Anteile à CHF 2.85, abzgl. 35 % VST"),
    _e("BK-D2", "2026-06-18", 20.59, "dividend",
       "Gutschrift Ausschüttung iShares Swiss Dom. Govt Bond 3-7, 75.4083 Anteile, abzgl. 35 % VST"),
    _e("BK-D0", "2025-05-12", 224.22, "dividend", "Gutschrift Dividende iShares Core SPI ETF (CH), 125.8938 Anteile à CHF 2.74"),
]


def test_securities_value_and_income():
    secs = {s["isin"]: s for s in H.securities(POS, PTX, DIVS, REF, 2026)}
    assert secs["IE00B4L5Y983"]["value"] == 30828.36 and secs["IE00B4L5Y983"]["fx_rate"] == 0.8143
    assert secs["CH0237935652"]["quantity"] == 151.0178
    assert round(sum(s["value"] for s in secs.values()), 2) == 58593.92
    spi = secs["CH0237935652"]["payments"]
    assert [(p["booking_id"], p["gross"], p["vst"]) for p in spi] == [("BK-D1", 412.30, 144.31)]   # 144.665 x 2.85
    bond = secs["CH0016999846"]["payments"]
    assert [(p["booking_id"], p["gross"], p["vst"]) for p in bond] == [("BK-D2", 31.68, 11.09)]  # net / 0.65
    assert secs["CH0016999846"]["category"] == "BOND"
    assert secs["IE00B4L5Y983"]["payments"] == []                               # accumulating ETF


def test_securities_without_price_near_reference_day_get_no_value():
    secs = H.securities(POS, PTX, [], dt.date(2026, 12, 31), 2026)
    assert all(s["value"] is None and s["missing"] == "Kurs per Stichtag fehlt" for s in secs)
    assert H.securities(POS, PTX, [], dt.date(2023, 12, 31), 2023) == []          # nothing held yet


def test_fmt_qty_keeps_decimals():
    assert H.fmt_qty(374.5792) == "374.5792" and H.fmt_qty(75.0) == "75" and H.fmt_qty(0.1 + 0.2) == "0.3"


def test_etax_sentence_all_languages():
    summ = {"year": 2026, "reference_date": "2026-11-27", "loans": 3, "debt_total": 862500.0, "debt_interest": 6333.75,
            "debt_interest_bookings": [f"BK-{i}" for i in range(9)]}
    for lang in ("de", "en", "it", "fr"):
        s = H.etax_sentence(summ, lang)
        assert "862'500.00" in s and "6'333.75" in s and "27.11.2026" in s and "9" in s
    assert "Schulden" in H.etax_sentence(summ, "de") and "debts" in H.etax_sentence(summ, "xx")
    assert H.etax_sentence({**summ, "loans": 0}, "de") == ""


def test_pdf_reads_liabilities_and_securities_from_the_xml():
    import pytest
    pytest.importorskip("lxml")
    from trustroom.tax.ech0196_pdf import _parse
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<taxStatement xmlns="http://www.ech.ch/xmlns/eCH-0196/2" xmlns:tr="urn:trustroom:ech0196-extension" minorVersion="2" id="X"
  taxPeriod="2026" periodFrom="2026-01-01" periodTo="2026-11-27" totalTaxValue="1100.00" totalGrossRevenueA="10.00"
  totalGrossRevenueB="0.00" totalWithHoldingTaxClaim="3.50">
 <listOfBankAccounts totalTaxValue="1000.00" totalGrossRevenueA="0.00" totalGrossRevenueB="0.00" totalWithHoldingTaxClaim="0.00"/>
 <listOfLiabilities totalTaxValue="400000.00" totalGrossRevenueB="1050.00">
  <liabilityAccount bankAccountNumber="0880-4471.01" bankAccountName="Festhypothek 0880-4471.01" bankAccountCurrency="CHF" totalTaxValue="400000.00" totalGrossRevenueB="1050.00">
   <taxValue referenceDate="2026-11-27" balanceCurrency="CHF" balance="400000.00" value="400000.00"/>
   <payment paymentDate="2026-03-31" name="Schuldzins" amountCurrency="CHF" amount="1050.00" grossRevenueB="1050.00" tr:bookingId="BK-2"/>
  </liabilityAccount>
 </listOfLiabilities>
 <listOfSecurities totalTaxValue="100.00" totalGrossRevenueA="10.00" totalGrossRevenueB="0.00" totalWithHoldingTaxClaim="3.50">
  <depot depotNumber="D1">
   <security positionId="1" isin="CH0000000001" currency="CHF" securityName="A"><taxValue referenceDate="2026-11-27" quotationType="PIECE" quantity="2" balanceCurrency="CHF" unitPrice="50" value="100.00"/></security>
   <security positionId="2" isin="CH0000000002" currency="CHF" securityName="B"><taxValue referenceDate="2026-11-27" quotationType="PIECE" quantity="1" balanceCurrency="CHF" undefined="1" tr:note="Kurs per Stichtag fehlt"/></security>
  </depot>
 </listOfSecurities>
</taxStatement>"""
    d = _parse(xml)
    assert d["bank_total"] == 1000.0 and d["total_tax_value"] == 1100.0          # assets: bank + securities
    assert d["debt_total"] == 400000.0 and d["debt_interest"] == 1050.0          # debts separate
    assert d["liabilities"][0]["payments"][0]["booking"] == "BK-2"
    assert [s["value"] for s in d["securities"]] == [100.0, None]
    assert d["securities"][1]["note"] == "Kurs per Stichtag fehlt"
