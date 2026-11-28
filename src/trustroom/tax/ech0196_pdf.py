"""eCH-0196 «E-Steuerauszug» as a PDF with the machine-readable barcode pages (PDF417 Macro + CODE128C page codes).

What the cantonal tax software reads (ZHprivateTax, eTax.ticino, EasyTax AG, eTax ZG …) is the XML hidden in the
2D barcodes of the PDF. This module packs a given eCH-0196 XML exactly as prescribed by

  «Beilage zu eCH-0196 V2.2.0 – Barcode Generierung – Technische Wegleitung» (SSK, approved 2022-06-02,
  issued 2022-06-07, BEIL2_d_DEF_2022-06-07_eCH-0196_V2.0.0), declared binding by the SSK:

  * XML -> zlib (RFC 1950) at best compression (java.util.zip.Deflater BEST_COMPRESSION == zlib level 9)   §2.2
  * PDF417 «Structured Append» (= Macro PDF417, ISO/IEC 15438): every segment carries a control block with the
    segment index, a 4-codeword file id (PDFMacroFileId) and the optional field file name (PDFMacroFileName) =
    the taxStatement/@id; EC level 4; 13 data columns x 35 rows, also for the last segment                 §2.2
  * module 0.042 cm wide, row 0.08 cm high (290 x 35 px image -> 12.18 cm x 2.8 cm), 6 segments per A4 sheet,
    barcode sheets in landscape obtained by rotating the PAGE by 90°, not the images; pure black, no greyscale,
    no watermark in the quiet zone                                                                         §1.3, §2.3
  * a 16-digit CODE128C «1D-Seiten-Barcode» on EVERY page (also the barcode sheets):
      196 | 22 (version 2.2) | 5-digit organisation nr | 3-digit page nr (continuous) |
      2D-barcode sheet 0/1 | orientation 0 = landscape | reading direction 2 = left/right edge, top to bottom
    5 mm from the left edge, >= 10 mm from the top, >= 7 mm high, >= 38 mm wide, digits 3 mm high 2 mm from the
    bars, 5 mm quiet zone, sizes corrected for the 97 % print scaling                                       §2.4, Anhang G
  * the ID (§2.1): CH + organisation nr (5) + customer master nr (14) + reference date JJJJMMTT + running nr (2)

Third-party code / licences (our repo is Apache-2.0):
  * pdf417gen 0.8.1 (PyPI, MIT, (c) Ivan Habunek): used as a library for the codeword->bar-pattern tables, the
    Reed-Solomon error-correction words, row indicators and text/numeric/byte compaction.
  * OpenSteuerAuszug (github.com/vroonhof/opensteuerauszug, MIT, (c) 2025 J.G.M. Vroonhof) and its pdf417-py fork
    (github.com/vroonhof/pdf417-py, MIT): READ, not copied, to understand the format in practice: the layout of the
    Macro PDF417 control block (pad codewords BEFORE the control block, file id as 4 codewords 100..255), the
    13x35 / EC4 / ratio sizing and the 1D page-code layout «196 22 nnnnn ppp f 0 2». The Macro PDF417 encoder below
    is our own implementation of ISO/IEC 15438 §5.10 on top of pdf417gen's primitives. MIT is compatible with
    Apache-2.0; attribution kept here.

NOT an official bank statement: every human-readable page carries «Vorschau / Entwurf – kein offizieller
Steuerauszug der Bank» (title + diagonal watermark); the barcode sheets carry the same notice in the margin, outside
the barcodes' quiet zones, so the machine-readable part stays intact.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import zlib
from io import BytesIO
from xml.sax.saxutils import escape

# Fonts are EMBEDDED (Bitstream Vera, shipped with reportlab): with the non-embedded base-14 Helvetica, viewers
# without Helvetica substitute a font and show the thousands apostrophe as a box.
from reportlab.pdfbase import pdfmetrics as _pm
from reportlab.pdfbase.ttfonts import TTFont as _TTF
try:
    _pm.registerFont(_TTF("TRSans", "Vera.ttf")); _pm.registerFont(_TTF("TRSans-Bold", "VeraBd.ttf"))
    _F, _FB = "TRSans", "TRSans-Bold"
except Exception:   # never fail the export over a font
    _F, _FB = "Helvetica", "Helvetica-Bold"

ECH_NS = "http://www.ech.ch/xmlns/eCH-0196/2"
EXT_NS = "urn:trustroom:ech0196-extension"
PREVIEW_NOTE = "Vorschau / Entwurf – kein offizieller Steuerauszug der Bank"

# ---- barcode parameters from the Technische Wegleitung §2.2-2.4
PDF417_COLUMNS = 13
PDF417_ROWS = 35
PDF417_EC_LEVEL = 4                       # 2**(4+1) = 32 error-correction codewords
SEGMENTS_PER_SHEET = 6
MODULE_W_CM = 0.042
ROW_H_CM = 0.08
FORM_NR, VERSION_NR = "196", "22"         # eCH-0196 V2.2
ORIENTATION_LANDSCAPE, POS_ID_LEFT_TOP_DOWN = "0", "2"
PRINT_SCALE_CORRECTION = 1 / 0.97         # §2.3/2.4: printing assumed at 97 %
ORG_NR = os.getenv("TRUSTROOM_ORG_NR", "00000")   # no clearing nr of our own: neutral placeholder, never a real bank's

# ISO 15438 codewords
_PAD, _BYTE_LATCH, _BYTE_LATCH_6 = 900, 901, 924
_MACRO, _MACRO_OPT, _MACRO_TERM = 928, 923, 922
_FIELD_FILE_NAME, _FIELD_SEGMENT_COUNT = 0, 1


# ============================================================================================= ID (§2.1)
def statement_id(customer_number: str, reference_day: dt.date, running: int = 1, org_nr: str = ORG_NR) -> str:
    """CH + org nr (5) + customer master nr (14, alphanumeric, leading zeros) + JJJJMMTT + running nr (2) = 31 chars."""
    stamm = re.sub(r"[^A-Za-z0-9]", "", str(customer_number or "0")).upper()[-14:].rjust(14, "0")
    return f"CH{org_nr}{stamm}{reference_day.strftime('%Y%m%d')}{running:02d}"


# ============================================================================================= PDF417 Macro
def _byte_compaction(data: bytes) -> list[int]:
    from pdf417gen.compaction.byte import compact_bytes
    return [_BYTE_LATCH_6 if len(data) % 6 == 0 else _BYTE_LATCH] + list(compact_bytes(data))


def _control_block(index: int, count: int, file_id: list[int], file_name: str, last: bool) -> list[int]:
    from pdf417gen.compaction.numeric import compact_numbers
    from pdf417gen.compaction.text import compact_text
    cb = [_MACRO] + list(compact_numbers(f"{index:05d}".encode()))          # segment index, 5 digits -> 2 cw
    cb += file_id                                                            # PDFMacroFileId
    cb += [_MACRO_OPT, _FIELD_FILE_NAME] + list(compact_text(file_name.encode("ascii")))   # PDFMacroFileName
    cb += [_MACRO_OPT, _FIELD_SEGMENT_COUNT] + list(compact_numbers(f"{count:05d}".encode()))
    if last:
        cb.append(_MACRO_TERM)
    return cb


def _symbol(data_cw: list[int], control: list[int]) -> list[list[int]]:
    """One PDF417 symbol, exactly ROWS x COLUMNS: [len] + data + pad + control block + EC (pad before the control
    block so decoders that parse the control block to the end of the data region do not trip over pad words)."""
    from pdf417gen.encoding import encode_rows
    from pdf417gen.error_correction import compute_error_correction_code_words
    ec = 2 ** (PDF417_EC_LEVEL + 1)
    fill = PDF417_ROWS * PDF417_COLUMNS - ec - 1 - len(data_cw) - len(control)
    if fill < 0:
        raise ValueError("segment does not fit into 13x35")
    words = [1 + len(data_cw) + fill + len(control)] + data_cw + [_PAD] * fill + control
    words += compute_error_correction_code_words(words, PDF417_EC_LEVEL)
    rows = [tuple(words[i:i + PDF417_COLUMNS]) for i in range(0, len(words), PDF417_COLUMNS)]
    return list(encode_rows(rows, PDF417_COLUMNS, PDF417_EC_LEVEL))


def file_id_for(stmt_id: str, creation: str) -> list[int]:
    """4 codewords (100..255, like the reference generator's «4 Integer»), deterministic per statement."""
    d = hashlib.sha256(f"{stmt_id}_{creation}".encode()).digest()
    return [100 + b % 156 for b in d[:4]]


def pdf417_segments(xml_bytes: bytes, file_name: str, file_id: list[int]) -> list[list[list[int]]]:
    """zlib(level 9) of the exact XML bytes, split over as many 13x35 EC4 Macro PDF417 symbols as needed."""
    payload = zlib.compress(xml_bytes, 9)
    capacity = PDF417_ROWS * PDF417_COLUMNS - 2 ** (PDF417_EC_LEVEL + 1) - 1
    ctrl_len = len(_control_block(99999 - 1, 99999, file_id, file_name, True))   # worst case (with terminator)
    per_seg = 6 * ((capacity - ctrl_len - 1) // 5)          # whole 6-byte groups: 6 bytes -> 5 codewords + latch
    chunks = [payload[i:i + per_seg] for i in range(0, len(payload), per_seg)] or [b""]
    n = len(chunks)
    return [_symbol(_byte_compaction(c), _control_block(i, n, file_id, file_name, i == n - 1)) for i, c in enumerate(chunks)]


def _symbol_image(codes):
    """1 px per module, 1 px per row (290 x 35), pure black/white 1-bit image (§2.2: «290x35 Pixel»)."""
    from PIL import Image
    from pdf417gen.rendering import barcode_size, modules
    w, h = barcode_size(codes)
    img = Image.new("1", (w, h), 1)
    px = img.load()
    for x, y in modules(codes):
        px[x, y] = 0
    return img


# ============================================================================================= 1D page code (§2.4)
def page_code(page: int, barcode_sheet: bool, org_nr: str = ORG_NR) -> str:
    code = f"{FORM_NR}{VERSION_NR}{org_nr}{page:03d}{1 if barcode_sheet else 0}{ORIENTATION_LANDSCAPE}{POS_ID_LEFT_TOP_DOWN}"
    assert len(code) == 16 and code.isdigit(), code
    return code


def _draw_page_code(c, code: str, display_h: float):
    """CODE128C, rotated so it reads top->bottom along the left edge of the landscape page (Pos-ID 2).
    Called in DISPLAY coordinates (landscape, origin bottom-left)."""
    from reportlab.graphics.barcode import code128
    from reportlab.lib.units import mm
    k = PRINT_SCALE_CORRECTION
    bc = code128.Code128(code, barHeight=7 * mm * k, barWidth=0.33 * mm * k, humanReadable=False, quiet=False)
    assert bc.width >= 38 * mm, bc.width
    digits_gap, digits_h = 2 * mm * k, 3 * mm * k
    left, top = 5 * mm * k, 10 * mm * k
    c.saveState()
    # after rotate(-90): +x runs down the page, +y runs to the right. Digits (3 mm) sit 5 mm from the left edge,
    # bars start 2 mm further right.
    c.translate(left + digits_h + digits_gap + bc.barHeight, display_h - top)
    c.rotate(-90)
    c.setFillColorRGB(0, 0, 0)
    c.setStrokeColorRGB(0, 0, 0)
    bc.drawOn(c, 0, 0)
    c.setFont(_F, digits_h / 0.72)     # cap height of Helvetica ~ 0.72 em -> digits ~3 mm high
    c.drawCentredString(bc.width / 2, bc.barHeight + digits_gap, " ".join([code[:3], code[3:5], code[5:10], code[10:13], code[13:]]))
    c.restoreState()


# ============================================================================================= human-readable part
def _parse(xml_bytes: bytes) -> dict:
    from lxml import etree
    root = etree.fromstring(xml_bytes)
    q = lambda t: f"{{{ECH_NS}}}{t}"  # noqa: E731
    inst = root.find(q("institution"))
    client = root.find(q("client"))
    accounts = []
    for ba in root.iter(q("bankAccount")):
        tv = ba.find(q("taxValue"))
        accounts.append({
            "iban": ba.get("iban", ""), "name": ba.get("bankAccountName", ""), "currency": ba.get("bankAccountCurrency", "CHF"),
            "tax_value": float(ba.get("totalTaxValue") or 0), "balance": float(tv.get("balance")) if tv is not None else 0.0,
            "ref": tv.get("referenceDate") if tv is not None else "", "gross_a": float(ba.get("totalGrossRevenueA") or 0),
            "gross_b": float(ba.get("totalGrossRevenueB") or 0), "vst": float(ba.get("totalWithHoldingTaxClaim") or 0),
            "payments": [{"date": p.get("paymentDate"), "name": p.get("name", ""), "amount": float(p.get("amount") or 0),
                          "a": float(p.get("grossRevenueA") or 0), "b": float(p.get("grossRevenueB") or 0),
                          "vst": float(p.get("withHoldingTaxClaim") or 0)} for p in ba.findall(q("payment"))]})
    liabilities = []
    for la in root.iter(q("liabilityAccount")):
        tv = la.find(q("taxValue"))
        liabilities.append({
            "number": la.get("bankAccountNumber") or la.get("iban") or "", "name": la.get("bankAccountName", ""),
            "currency": la.get("bankAccountCurrency", "CHF"), "tax_value": float(la.get("totalTaxValue") or 0),
            "ref": tv.get("referenceDate") if tv is not None else "", "interest": float(la.get("totalGrossRevenueB") or 0),
            "payments": [{"date": p.get("paymentDate"), "name": p.get("name", ""), "amount": float(p.get("amount") or 0),
                          "booking": p.get(f"{{{EXT_NS}}}bookingId") or ""} for p in la.findall(q("payment"))]})
    lol = root.find(q("listOfLiabilities"))
    securities = []
    for dep in root.iter(q("depot")):
        for sec in dep.findall(q("security")):
            tv = sec.find(q("taxValue"))
            g = (lambda k: tv.get(k) if tv is not None else None)  # noqa: E731
            securities.append({
                "depot": dep.get("depotNumber", ""), "isin": sec.get("isin", ""), "name": sec.get("securityName", ""),
                "currency": sec.get("currency", "CHF"), "quantity": g("quantity") or "", "unit_price": g("unitPrice"),
                "fx": g("exchangeRate"), "value": float(g("value")) if g("value") is not None else None,
                "price_date": g(f"{{{EXT_NS}}}priceDate"), "note": g(f"{{{EXT_NS}}}note") or "Kurs per Stichtag fehlt",
                "payments": [{"date": p.get("paymentDate"), "name": p.get("name", ""), "amount": float(p.get("amount") or 0),
                              "a": float(p.get("grossRevenueA") or 0), "b": float(p.get("grossRevenueB") or 0),
                              "vst": float(p.get("withHoldingTaxClaim") or 0)} for p in sec.findall(q("payment"))]})
    los = root.find(q("listOfSecurities"))
    lba = root.find(q("listOfBankAccounts"))
    fl = lambda el, k: float(el.get(k) or 0) if el is not None else 0.0  # noqa: E731
    return {"liabilities": liabilities, "debt_total": fl(lol, "totalTaxValue"), "debt_interest": fl(lol, "totalGrossRevenueB"),
            "securities": securities, "sec_total": fl(los, "totalTaxValue"), "sec_a": fl(los, "totalGrossRevenueA"),
            "sec_b": fl(los, "totalGrossRevenueB"), "sec_vst": fl(los, "totalWithHoldingTaxClaim"),
            "bank_total": fl(lba, "totalTaxValue") if lba is not None else float(root.get("totalTaxValue") or 0),
            "bank_a": fl(lba, "totalGrossRevenueA"), "bank_b": fl(lba, "totalGrossRevenueB"), "bank_vst": fl(lba, "totalWithHoldingTaxClaim"),
            "id": root.get("id"), "creation": root.get("creationDate", ""), "period": root.get("taxPeriod"),
            "from": root.get("periodFrom"), "to": root.get("periodTo"), "canton": root.get("canton"),
            "total_tax_value": float(root.get("totalTaxValue") or 0), "total_a": float(root.get("totalGrossRevenueA") or 0),
            "total_b": float(root.get("totalGrossRevenueB") or 0), "total_vst": float(root.get("totalWithHoldingTaxClaim") or 0),
            "preliminary": root.get(f"{{{EXT_NS}}}preliminary") == "true",
            "institution": inst.get("name") if inst is not None else "",
            "client_nr": client.get("clientNumber") if client is not None else "",
            "client_name": " ".join(x for x in ((client.get("firstName") or "", client.get("lastName") or "") if client is not None else ()) if x),
            "accounts": accounts}


def _chf(v: float) -> str:
    s = f"{abs(v):,.2f}".replace(",", "'")
    return ("-" if v < 0 else "") + s


def _de(iso: str | None) -> str:
    try:
        return dt.date.fromisoformat(str(iso)[:10]).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return str(iso or "")


def _iban(s: str) -> str:
    s = s.replace(" ", "")
    return " ".join(s[i:i + 4] for i in range(0, len(s), 4))


# ============================================================================================= PDF
def build_ech0196_pdf(xml_bytes: bytes, meta: dict | None = None) -> tuple[bytes, dict]:
    """PDF = human-readable statement (landscape A4) + PDF417 barcode sheets per the SSK Technische Wegleitung.

    meta (all optional): customer_name, address, bank_name, org_nr, created_by.
    Returns (pdf_bytes, info) with info = {barcodes, sheets, pages, file_name, file_id, page_codes, compressed_bytes}.
    The barcodes carry `xml_bytes` byte-for-byte (after zlib inflate)."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm, mm
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import (BaseDocTemplate, Frame, NextPageTemplate, PageBreak, PageTemplate, Paragraph,
                                    Spacer, Table, TableStyle)

    meta = meta or {}
    org_nr = str(meta.get("org_nr") or ORG_NR)
    d = _parse(xml_bytes)
    file_name = d["id"]
    file_id = file_id_for(file_name, d["creation"])
    segments = pdf417_segments(xml_bytes, file_name, file_id)
    n_sheets = -(-len(segments) // SEGMENTS_PER_SHEET)

    LW, LH = landscape(A4)     # display size of every page
    PW, PH = A4                # MediaBox of the barcode sheets (rotated 90° for display)
    page_codes: list[str] = []

    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName=_F, fontSize=9, leading=11.5)
    small = ParagraphStyle("s", parent=base, fontSize=7.5, leading=9.5, textColor=colors.HexColor("#444444"))
    cell = ParagraphStyle("c", parent=base, fontSize=8, leading=10)
    cell_r = ParagraphStyle("cr", parent=cell, alignment=TA_RIGHT)
    head = ParagraphStyle("h", parent=cell, fontName=_FB, textColor=colors.white)
    head_r = ParagraphStyle("hr", parent=head, alignment=TA_RIGHT)
    bold = ParagraphStyle("k", parent=cell, fontName=_FB)
    h1 = ParagraphStyle("h1", parent=base, fontName=_FB, fontSize=15, leading=19, spaceAfter=2)
    warn = ParagraphStyle("w", parent=base, fontName=_FB, fontSize=11, leading=14,
                          textColor=colors.HexColor("#b71c1c"), spaceAfter=6)
    h2 = ParagraphStyle("h2", parent=base, fontName=_FB, fontSize=11, leading=14, spaceBefore=8, spaceAfter=4,
                        keepWithNext=1)
    P = lambda t, s=cell: Paragraph(escape(str(t)), s)  # noqa: E731
    accent = colors.HexColor("#1f3a5f")
    grid = TableStyle([("BACKGROUND", (0, 0), (-1, 0), accent), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                       ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#b8c2cc")),
                       ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f5f8")]),
                       ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)])

    ref = d["to"]
    title = f"E-Steuerauszug {d['period']}"
    bank = meta.get("bank_name") or d["institution"]
    story = [Paragraph(escape(f"{title} – {PREVIEW_NOTE}"), h1),
             Paragraph(escape(f"{PREVIEW_NOTE}. Erstellt von TrustRoom aus den Buchungen des Kunden, nicht von der Bank "
                              f"ausgestellt und nicht unterzeichnet. Strukturiert nach eCH-0196 V2.2 (E-Steuerauszug)."), warn)]
    if d["preliminary"]:
        story.append(Paragraph(escape(f"PROVISORISCH: Steuerjahr {d['period']} nicht abgeschlossen, Saldi per {_de(ref)}."), warn))
    info_rows = [["Kunde", meta.get("customer_name") or d["client_name"]], ["Adresse", meta.get("address") or "–"],
                 ["Kundennummer", d["client_nr"]], ["Bank (Datenquelle)", bank],
                 ["Steuerperiode", f"{_de(d['from'])} – {_de(d['to'])}"], ["Kanton", d["canton"] or "–"],
                 ["Erstellt am", _de(d["creation"])], ["ID des Steuerauszugs", d["id"]]]
    it = Table([[P(k, bold), P(v)] for k, v in info_rows], colWidths=[45 * mm, 150 * mm], hAlign="LEFT")
    it.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))
    story += [it, Spacer(1, 3 * mm)]

    # ---- summary (Steuerwert / Bruttoertrag A (mit VSt) / B (ohne VSt) / Verrechnungssteueranspruch / Schuldzinsen)
    # assets (bank accounts + securities) and debts are totalled SEPARATELY: never netted
    story.append(Paragraph("Zusammenfassung (Beträge in CHF)", h2))
    has_sec, has_debt = bool(d["securities"]), bool(d["liabilities"])
    sw = [65 * mm, 37.6 * mm, 37.6 * mm, 37.6 * mm, 37.6 * mm, 37.6 * mm] if has_debt else [65 * mm, 47 * mm, 47 * mm, 47 * mm, 47 * mm]
    Z = lambda v: P(_chf(v), cell_r)  # noqa: E731
    srows = [[P("", head), Paragraph(f"Steuerwert per {_de(ref)}", head_r),
              Paragraph("Bruttoertrag mit Verrechnungssteuer (A)", head_r),
              Paragraph("Bruttoertrag ohne Verrechnungssteuer (B)", head_r), Paragraph("Verrechnungs-<br/>steueranspruch", head_r)]
             + ([Paragraph(f"Schuldzinsen {d['period']}", head_r)] if has_debt else []),
             [P("Bankkonten", bold), Z(d["bank_total"]), Z(d["bank_a"]), Z(d["bank_b"]), Z(d["bank_vst"])]]
    if has_sec:
        srows.append([P("Wertschriften", bold), Z(d["sec_total"]), Z(d["sec_a"]), Z(d["sec_b"]), Z(d["sec_vst"])])
    srows.append([P("Total Vermögen" + (" (Bankkonten + Wertschriften)" if has_sec else ""), bold), Z(d["total_tax_value"]),
                  Z(d["total_a"]), Z(d["total_b"]), Z(d["total_vst"])])
    if has_debt:
        srows.append([P("Schulden (Total)", bold), Z(-d["debt_total"]), P("", cell_r), P("", cell_r), P("", cell_r), Z(d["debt_interest"])])
    if has_debt:   # the Schuldzinsen column is empty on the asset rows
        srows = [srows[0]] + [r if len(r) == 6 else r + [P("", cell_r)] for r in srows[1:]]
    st = Table(srows, colWidths=sw, hAlign="LEFT")
    st.setStyle(grid)
    tot_rows = [len(srows) - (2 if has_debt else 1)] + ([len(srows) - 1] if has_debt else [])
    for r in tot_rows:
        st.setStyle(TableStyle([("LINEABOVE", (0, r), (-1, r), 0.9, accent)]))
    notes = ["Zinsen bis CHF 200 pro Konto und Jahr unterliegen nicht der Verrechnungssteuer (Spalte B).",
             "Säule-3a-Guthaben sind kein steuerbares Vermögen und nicht aufgeführt."]
    if has_debt:
        notes.append("Vermögen und Schulden sind getrennt ausgewiesen und nicht miteinander verrechnet; Schulden mit Minuszeichen.")
    story += [st, Paragraph(" ".join(notes), small)]

    # ---- accounts
    story.append(Paragraph("Bankkonten", h2))
    rows = [[P("Datum", head), P("Bezeichnung / IBAN", head), P("Währung", head), Paragraph("Saldo / Betrag", head_r),
             Paragraph("Steuerwert CHF", head_r), Paragraph("Ertrag A (mit VSt)", head_r),
             Paragraph("Ertrag B (ohne VSt)", head_r), Paragraph("VSt-Anspruch", head_r)]]
    for a in d["accounts"]:
        rows.append([P(_de(a["ref"])), Paragraph(f"<b>{escape(a['name'])}</b><br/>{escape(_iban(a['iban']))}", cell),
                     P(a["currency"]), P(_chf(a["balance"]), cell_r), P(_chf(a["tax_value"]), cell_r),
                     P(_chf(a["gross_a"]), cell_r), P(_chf(a["gross_b"]), cell_r), P(_chf(a["vst"]), cell_r)])
        for p in a["payments"]:
            rows.append([P(_de(p["date"])), P("Zins: " + p["name"]), P("CHF"), P(_chf(p["amount"]), cell_r), P(""),
                         P(_chf(p["a"]), cell_r), P(_chf(p["b"]), cell_r), P(_chf(p["vst"]), cell_r)])
    rows.append([P(""), P("Total Bankkonten", bold), P("CHF"), P(""), P(_chf(d["bank_total"]), cell_r),
                 P(_chf(d["bank_a"]), cell_r), P(_chf(d["bank_b"]), cell_r), P(_chf(d["bank_vst"]), cell_r)])
    at = Table(rows, colWidths=[20 * mm, 68 * mm, 18 * mm, 28 * mm, 28 * mm, 28 * mm, 28 * mm, 25 * mm],
               repeatRows=1, hAlign="LEFT")
    at.setStyle(grid)
    story += [at]

    # ---- securities
    if d["securities"]:
        story.append(Paragraph("Wertschriften", h2))
        rows = [[P("Datum", head), P("Bezeichnung / ISIN / Depot", head), Paragraph("Anzahl", head_r), Paragraph("Kurs / Devisenkurs", head_r),
                 Paragraph("Steuerwert CHF", head_r), Paragraph("Ertrag A (mit VSt)", head_r),
                 Paragraph("Ertrag B (ohne VSt)", head_r), Paragraph("VSt-Anspruch", head_r)]]
        for x in d["securities"]:
            if x["value"] is not None:
                kurs = f"{x['currency']} {x['unit_price']}" + (f"<br/>FX {x['fx']}" if x.get("fx") else "") + \
                       (f"<br/><font size=6.5>Kurs vom {_de(x['price_date'])}</font>" if x.get("price_date") else "")
                val = P(_chf(x["value"]), cell_r)
            else:
                kurs, val = "–", Paragraph(f"<i>{escape(x['note'])}</i>", cell_r)
            ga = sum(p["a"] for p in x["payments"])
            gb = sum(p["b"] for p in x["payments"])
            gv = sum(p["vst"] for p in x["payments"])
            rows.append([P(_de(ref)), Paragraph(f"<b>{escape(x['name'])}</b><br/>{escape(x['isin'])} · Depot {escape(x['depot'])}", cell),
                         P(x["quantity"], cell_r), Paragraph(kurs, cell_r), val, P(_chf(ga), cell_r), P(_chf(gb), cell_r), P(_chf(gv), cell_r)])
            for p in x["payments"]:
                rows.append([P(_de(p["date"])), P("Ertrag: " + p["name"]), P(""), P(""), P(""),
                             P(_chf(p["a"]), cell_r), P(_chf(p["b"]), cell_r), P(_chf(p["vst"]), cell_r)])
        n_missing = sum(1 for x in d["securities"] if x["value"] is None)
        tot_lab = "Total Wertschriften" + (f" (ohne {n_missing} Position(en) ohne Kurs per Stichtag)" if n_missing else "")
        rows.append([P(""), P(tot_lab, bold), P(""), P(""), P(_chf(d["sec_total"]), cell_r),
                     P(_chf(d["sec_a"]), cell_r), P(_chf(d["sec_b"]), cell_r), P(_chf(d["sec_vst"]), cell_r)])
        wt = Table(rows, colWidths=[20 * mm, 68 * mm, 22 * mm, 30 * mm, 28 * mm, 28 * mm, 28 * mm, 25 * mm], repeatRows=1, hAlign="LEFT")
        wt.setStyle(grid)
        story += [wt, Paragraph("Stückzahl per Stichtag aus den Depottransaktionen; Steuerwert = letzter Schlusskurs bis zum "
                                "Stichtag × Devisenkurs der Bank. Erträge brutto aus den Gutschriften (VSt-Anspruch = abgezogene "
                                "Verrechnungssteuer). Massgebend für die Veranlagung ist die ESTV-Kursliste.", small)]

    # ---- liabilities (Schulden) with the debt interest paid in the period
    if d["liabilities"]:
        story.append(Paragraph("Schulden", h2))
        rows = [[P("Datum", head), P("Bezeichnung / Vertragsnummer", head), P("Währung", head),
                 Paragraph(f"Schuld per {_de(ref)}", head_r), Paragraph("Steuerwert CHF", head_r),
                 Paragraph(f"Schuldzinsen {d['period']}", head_r), P("Buchung", head)]]
        for x in d["liabilities"]:
            nm = x["name"].replace(x["number"], "").strip() or x["name"]
            rows.append([P(_de(x["ref"])), Paragraph(f"<b>{escape(nm)}</b><br/>Nr. {escape(x['number'])}", cell), P(x["currency"]),
                         P(_chf(x["tax_value"]), cell_r), P(_chf(-x["tax_value"]), cell_r), P(_chf(x["interest"]), cell_r), P("")])
            for p in x["payments"]:
                rows.append([P(_de(p["date"])), P(p["name"]), P("CHF"), P(""), P(""), P(_chf(p["amount"]), cell_r), P(p["booking"])])
        rows.append([P(""), P("Total Schulden / Total Schuldzinsen", bold), P("CHF"), P(_chf(d["debt_total"]), cell_r),
                     P(_chf(-d["debt_total"]), cell_r), P(_chf(d["debt_interest"]), cell_r), P("")])
        lt = Table(rows, colWidths=[20 * mm, 80 * mm, 18 * mm, 32 * mm, 32 * mm, 32 * mm, 31 * mm], repeatRows=1, hAlign="LEFT")
        lt.setStyle(grid)
        story += [lt, Paragraph("Hypotheken und Kredite bei der Bank. Schuldzinsen = im Zeitraum belastete Zinsen, jede Zahlung "
                                "mit ihrer Buchung; Amortisationen sind keine Schuldzinsen und nicht enthalten.", small)]

    story += [Spacer(1, 4 * mm),
              Paragraph(escape(f"Die letzten {n_sheets} Seite(n) enthalten den maschinenlesbaren Inhalt (XML nach eCH-0196) "
                               f"als {len(segments)} PDF417-Barcode(s). Jede Seite trägt am linken Rand einen CODE128C-"
                               f"Seitenbarcode nach der Technischen Wegleitung der SSK. Es wird keine Steuer berechnet."), small)]

    # ---- page callbacks
    def content_page(c, doc):
        code = page_code(c.getPageNumber(), False, org_nr)
        page_codes.append(code)
        _draw_page_code(c, code, LH)
        c.saveState()
        c.setFont(_F, 7)
        c.setFillColor(colors.HexColor("#666666"))
        c.drawString(32 * mm, 8 * mm, f"{title} · {d['client_name']} · ID {d['id']} · {PREVIEW_NOTE}")
        c.drawRightString(LW - 12 * mm, 8 * mm, f"Seite {c.getPageNumber()}")
        c.restoreState()

    def content_watermark(c, doc):           # drawn last, translucent, on top of the tables; never near a barcode
        c.saveState()
        c.setFillColor(colors.Color(0.85, 0.1, 0.1, alpha=0.12))      # watermark: human-readable pages only
        c.setFont(_FB, 46)
        c.translate(LW / 2, LH / 2)
        c.rotate(25)
        c.drawCentredString(0, 10, "VORSCHAU / ENTWURF")
        c.setFont(_FB, 22)
        c.drawCentredString(0, -26, "kein offizieller Steuerauszug der Bank")
        c.restoreState()

    sheet_no = {"n": 0}

    def barcode_page(c, doc):
        code = page_code(c.getPageNumber(), True, org_nr)
        page_codes.append(code)
        k = sheet_no["n"]
        sheet_no["n"] += 1
        segs = segments[k * SEGMENTS_PER_SHEET:(k + 1) * SEGMENTS_PER_SHEET]
        # images in MediaBox (portrait) coordinates, unrotated: 12.18 cm x 2.8 cm each, segment 1 on top
        bw = 290 * MODULE_W_CM * cm
        bh = PDF417_ROWS * ROW_H_CM * cm
        x0 = 45 * mm                                  # = 45 mm below the top edge once displayed
        gap = 9 * mm                                  # >= 2 modules quiet zone with plenty of margin
        top = PH - 42 * mm
        for i, codes in enumerate(segs):
            img = _symbol_image(codes)
            assert img.size == (290, PDF417_ROWS), img.size
            buf = BytesIO()
            img.save(buf, format="PNG")
            buf.seek(0)
            c.drawImage(ImageReader(buf), x0, top - (i + 1) * bh - i * gap, width=bw, height=bh)
        # texts in DISPLAY (landscape) coordinates
        c.saveState()
        c.transform(0, 1, -1, 0, PW, 0)                 # (X, Y)display -> (PW - Y, X)mediabox
        _draw_page_code(c, code, LH)
        c.setFillColor(colors.HexColor("#b71c1c"))
        c.setFont(_FB, 11)
        c.drawString(32 * mm, LH - 16 * mm, f"{title} – Barcode-Blatt {k + 1}/{n_sheets} – {PREVIEW_NOTE}")
        c.setFillColor(colors.HexColor("#444444"))
        c.setFont(_F, 8)
        c.drawString(32 * mm, LH - 22 * mm, f"{d['client_name']} · ID {d['id']} · PDF417 Structured Append, "
                                            f"Segmente {k * SEGMENTS_PER_SHEET + 1}–{k * SEGMENTS_PER_SHEET + len(segs)} von {len(segments)}"
                                            f" · Inhalt: XML eCH-0196, zlib-komprimiert")
        c.drawString(32 * mm, 8 * mm, f"Seite {c.getPageNumber()} · Maschinenlesbarer Teil – nicht beschriften, nicht falten. "
                                      f"{PREVIEW_NOTE}.")
        c.restoreState()

    buf = BytesIO()
    doc = BaseDocTemplate(buf, pagesize=(LW, LH), title=f"{title} – {PREVIEW_NOTE}", author="TrustRoom (Vorschau)",
                          subject="eCH-0196 E-Steuerauszug, Vorschau / Entwurf, kein offizielles Dokument der Bank",
                          creator="TrustRoom", leftMargin=32 * mm, rightMargin=12 * mm, topMargin=12 * mm, bottomMargin=14 * mm)
    content_frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="content")
    bc_frame = Frame(0, 0, LW, LH, id="bc", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate("content", [content_frame], onPage=content_page, onPageEnd=content_watermark,
                                       pagesize=(LW, LH)),
                          PageTemplate("barcode", [bc_frame], onPage=barcode_page, pagesize=(LW, LH))])
    # §2.3: rotate the PAGE (/Rotate 90), not the images. reportlab writes MediaBox = swapped pagesize when Rotate is
    # 90, so the landscape pagesize above yields a PORTRAIT MediaBox [0 0 595 842] shown in landscape; we draw the
    # barcode images unrotated in that portrait MediaBox space.
    doc.pageTemplates[1].rotation = 90
    story.append(NextPageTemplate("barcode"))
    for s in range(n_sheets):
        story += [PageBreak(), Spacer(1, 1)]
    doc.build(story)
    pdf = buf.getvalue()
    return pdf, {"barcodes": len(segments), "sheets": n_sheets, "pages": len(page_codes), "file_name": file_name,
                 "file_id": file_id, "page_codes": page_codes, "compressed_bytes": len(zlib.compress(xml_bytes, 9)),
                 "xml_sha256": hashlib.sha256(xml_bytes).hexdigest(), "org_nr": org_nr}


__all__ = ["build_ech0196_pdf", "statement_id", "page_code", "pdf417_segments", "file_id_for", "PREVIEW_NOTE"]
