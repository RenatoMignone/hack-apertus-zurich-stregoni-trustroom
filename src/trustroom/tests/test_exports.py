import csv
import datetime as dt
from io import BytesIO, StringIO
from types import SimpleNamespace as NS

from openpyxl import load_workbook
from docx import Document

from trustroom.tax import letters as L
from trustroom.tax import table_export as X


def _led():
    e = lambda i, d, a, p: NS(id=i, link_ids=[i], date=d, amount=a, text=p + " purchase", counterparty=p, own_transfer=False)
    return NS(today=dt.date(2026, 11, 27), customer={"first_name": "Jana", "last_name": "Widmer",
                                                      "address": {"street": "Moserstrasse 22", "zip": "3014", "city": "Bern"}},
              entries=[e("B1", "2026-10-03", -54.30, "Migros"), e("B2", "2026-10-12", -18.90, "Coop"), e("B3", "2026-10-20", -99.00, "Zalando")])


TABLE = {"title": "Spending October", "spec": {"subtitle": "01.10.2026 – 31.10.2026", "columns": [
    {"key": "category", "label": "Category"}, {"key": "amount", "label": "Amount", "format": "currency"}],
    "rows": [{"category": "Groceries", "amount": 73.2, "_booking_ids": ["B1", "B2"]},
             {"category": "Clothing", "amount": 99.0, "_booking_ids": ["B3", "FOREIGN-1"]}]}}
CHART = {"title": "By month", "spec": {"type": "bar", "currency": "CHF", "data": [
    {"label": "2026-09", "value": 10.5, "series": "Spending"}, {"label": "2026-10", "value": 172.2, "series": "Spending", "booking_ids": ["B1"]}]}}


def test_xlsx_numbers_equal_block_rows_and_bookings_are_own_only():
    wb = load_workbook(BytesIO(X.build_xlsx(_led(), TABLE)))
    assert wb.sheetnames == ["Data", "Bookings", "Checks", "Source"]
    ws = wb["Data"]
    assert ws["A1"].value == "Spending October" and "01.10.2026" in ws["A2"].value
    assert [c.value for c in ws[4]] == ["Category", "Amount"]
    assert [(ws.cell(r, 1).value, ws.cell(r, 2).value) for r in (5, 6)] == [("Groceries", 73.2), ("Clothing", 99.0)]
    assert ws.cell(5, 2).number_format == "#,##0.00"
    bk = list(wb["Bookings"].iter_rows(min_row=2, values_only=True))
    assert [b[1] for b in bk] == ["B1", "B2", "B3"]          # FOREIGN-1 is not the customer's booking: dropped
    assert bk[0][2].date() == dt.date(2026, 10, 3) and bk[0][3] == "Migros" and bk[0][5] == -54.30
    chk = wb["Checks"]
    assert chk.cell(2, 2).value == 172.2 and chk.cell(3, 2).value == "=SUM(Data!B5:B6)"
    assert "customer's own bank data" in wb["Source"]["A1"].value


def test_csv_bom_semicolon_same_columns():
    raw = X.build_csv(_led(), TABLE)
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw
    rows = list(csv.reader(StringIO(raw.decode("utf-8-sig")), delimiter=";"))
    assert rows == [["Category", "Amount"], ["Groceries", "73.20"], ["Clothing", "99.00"]]


def test_chart_block_exports_series_and_values():
    wb = load_workbook(BytesIO(X.build_xlsx(_led(), CHART)))
    ws = wb["Data"]
    assert [c.value for c in ws[4]] == ["Label", "Series", "Amount (CHF)"]
    assert ws.cell(6, 3).value == 172.2
    rows = list(csv.reader(StringIO(X.build_csv(_led(), CHART).decode("utf-8-sig")), delimiter=";"))
    assert rows[2] == ["2026-10", "Spending", "172.20"]


RENT = """Vertrag Nr. MV-3014-22-201
Mieterin Eigentümerschaft Moserstrasse 22, vertreten durch Immobilien Aareblick AG, Kramgasse 48, 3011 Bern Jana Widmer
Objekt Moserstrasse 22, 3014 Bern
Kündigungsfrist von 3 Monaten auf jedes Monatsende, ausgenommen Ende Dezember, gekündigt werden, erstmals auf den 31.10.2026."""


def _text(data: bytes) -> str:
    return "\n".join(p.text for p in Document(BytesIO(data)).paragraphs)


def test_termination_letter_uses_computed_date_and_landlord():
    led = _led()
    f = L.termination_facts(RENT, led)
    assert f["termination_date"] == "28.02.2027" and f["notice_must_arrive_by"] == "30.11.2026"
    t = _text(L.build_docx(led, "termination", f, "de"))
    assert "ENTWURF" in t and "28.02.2027" in t and "Kramgasse 48" in t and "3011 Bern" in t and "Jana Widmer" in t
    assert "Bern, 27. November 2026" in t and "3011 Bern Jana" not in t


def test_instalment_letter_from_qr_and_reminder():
    text = "## Zahnarztpraxis Neuwiesen\nRechnung Nr. 2026-0817 vom 18.08.2026\n| | Total zahlbar bis 30.11.2026 | 440.00 |"
    qr = {"amount": 440.0, "creditor": {"name": "Zahnarztpraxis Neuwiesen", "street": "Neuwiesenstrasse 20", "postcode": "8400", "town": "Winterthur"}}
    f = L.instalment_facts(text, qr, _led())
    t = _text(L.build_docx(_led(), "instalments", f, "en"))
    assert "DRAFT" in t and "CHF 440.00" in t and "2026-0817" in t and "8400 Winterthur" in t
    import re
    assert set(re.findall(r"CHF ([\d']+\.\d{2})", t)) <= {"440.00"}          # no other amount invented


def test_dispute_letter_from_named_booking():
    led = _led()
    e = L.find_booking(led, "write a letter to dispute the Zalando charge")
    f = L.dispute_facts(e)
    t = _text(L.build_docx(led, "dispute", f, "it"))
    assert "BOZZA" in t and "20.10.2026" in t and "CHF 99.00" in t and "Zalando" in t


def test_detect_letter_requests():
    assert L.detect("Kündigungsschreiben für meine Wohnung") == "termination"
    assert L.detect("write my termination letter for the apartment") == "termination"
    assert L.detect("write a letter to the dentist asking for instalments") == "instalments"
    assert L.detect("scrivi una lettera per contestare l'addebito Zalando") == "dispute"
    assert L.detect("How much did I spend on groceries?") is None
