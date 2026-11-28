"""Tax exports: the tax dossier as a PDF and the bank accounts as an eCH-0196 «E-Steuerauszug» XML.

Mount in app.py with one line:   app.include_router(tax_export.router)

Endpoints (all take the same `context` as /api/chat, i.e. context.access_token + context.today):
  POST /api/tax/pdf       {context, year?, canton?}  -> {document_id, filename, download_url, stored_in_ebanking, ...}
  POST /api/tax/ech0196   {context, year?, format?}  -> the XML as a download (application/xml); stored in the e-banking too
                          format "json": metadata + download_url; format "pdf": E-Steuerauszug PDF with PDF417 barcodes
                          -> {download_url, document_id, official:false, note, barcodes, validation, ...}
  GET  /api/tax/pdf/{id}  (X-Token header)            -> streams the file from the bank's /documents/{id}/content
  GET  /api/tax/file/{id} same as above (any stored file, e.g. the XML)

Both files are stored in the customer's e-banking documents via POST /documents (stays inside the environment).
If the upload fails, the bytes are kept in memory under a temporary id «tmp-…» and served by the same GET route.

NO TAX IS CALCULATED: the PDF only lists bookings per tax-return item (see tax.py); the XML carries balances and
booked interest, which is what an E-Steuerauszug contains.

eCH-0196: the XML follows the official schema published at http://www.ech.ch/xmlns/eCH-0196/2/eCH-0196-2-0.xsd
(namespace http://www.ech.ch/xmlns/eCH-0196/2, root attribute minorVersion). A local copy with its imports
(eCH-0007/6, eCH-0008/3, eCH-0010/7, eCH-0097/4) is in schemas/ech0196/ and every document is validated against it.
The printed E-Steuerauszug with the PDF417 barcode pages (format "pdf") is built in ech0196_pdf.py following the
SSK «Barcode Generierung – Technische Wegleitung». The taxStatement/@id follows its §2.1 (31 characters) and the XML
declaration uses double quotes (the SSK/EWV verifier rejects single quotes). Includes accounts, liabilities and securities positions at the reference date.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import uuid
from io import BytesIO
from xml.sax.saxutils import escape

import httpx
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

from . import dossier as tax
from trustroom.banking.analytics import _c, _chf
from . import holdings as H
from .ech0196_pdf import build_ech0196_pdf, statement_id
from trustroom.banking.ledger import BANKING_API_URL, Ledger, customer_for, ledger_for

# Fonts are EMBEDDED (Bitstream Vera, shipped with reportlab): with the non-embedded base-14 Helvetica, viewers
# without Helvetica substitute a font and show apostrophes, «·» and «–» as boxes.
from reportlab.pdfbase import pdfmetrics as _pm
from reportlab.pdfbase.ttfonts import TTFont as _TTF
try:
    _pm.registerFont(_TTF("TRSans", "Vera.ttf")); _pm.registerFont(_TTF("TRSans-Bold", "VeraBd.ttf"))
    _F, _FB = "TRSans", "TRSans-Bold"
except Exception:   # never fail the export over a font
    _F, _FB = "Helvetica", "Helvetica-Bold"

router = APIRouter(prefix="/api/tax", tags=["tax-export"])

BANK_NAME = os.getenv("TRUSTROOM_BANK_NAME", "ti&m Demo Bank AG (synthetische Daten)")
HERE = os.path.dirname(os.path.abspath(__file__))
XSD_PATH = os.path.join(HERE, "schemas", "ech0196", "ech0196-2-0.xsd")
ECH_NS = "http://www.ech.ch/xmlns/eCH-0196/2"
ECH_MINOR_VERSION = int(os.getenv("ECH0196_MINOR_VERSION", "2"))  # 2.2 per our notes; schema file of major 2
EXT_NS = "urn:trustroom:ech0196-extension"   # our own attributes, allowed by the schema's anyAttribute ##other
VAT_FREE_INTEREST_CHF = 200.0               # bank interest <= CHF 200 per account and year: no Verrechnungssteuer
VST_RATE = 0.35

VERIFIED_CANTONS = {"ZH", "BE"}

ITEM_DE = {
    "commute_public_transport": "Fahrkosten öffentlicher Verkehr (Arbeitsweg)",
    "childcare_third_party": "Kinderdrittbetreuungskosten",
    "pillar_3a": "Beiträge Säule 3a",
    "medical_costs": "Krankheits- und Unfallkosten",
    "insurance_premiums": "Versicherungsprämien",
    "donations": "Gemeinnützige Zuwendungen (Spenden)",
    "debt_interest": "Schuldzinsen",
    "child_support_received": "Erhaltene Unterhaltsbeiträge (Einkommen)",
    "child_support_paid": "Bezahlte Unterhaltsbeiträge",
    "further_education": "Berufsorientierte Aus- und Weiterbildung",
}
STATUS_DE = {"likely": "wahrscheinlich", "to_confirm": "zu bestätigen", "confirmed": "bestätigt",
             "found": "gefunden", "none": "keine"}
NOTE_DE = ("Es wird keine Steuer berechnet. Dieses Dossier listet Positionen aus Ihren eigenen Buchungen für Ihre "
           "Steuererklärung auf (Position für die Steuererklärung, bitte prüfen). Höchstbeträge, Selbstbehalte und "
           "die Veranlagung sind Sache des Steueramts.")
PREVIEW_NOTE = "Vorschau / Entwurf – kein offizieller Steuerauszug der Bank"
PDF_HEADER_NOTE = "Arbeitshilfe aus Ihren Buchungen – keine Steuerberatung, keine Steuerberechnung"
NOTE_OTHER_CANTON = "Für Kantone ohne geprüfte Zeilennummern sind nur die Positionen angegeben."

# temp store for files that could not be uploaded: id -> (bytes, filename, content_type)
_TMP: dict[str, tuple[str, bytes, str, str]] = {}


class ExportRequest(BaseModel):
    context: dict
    year: int | None = None
    format: str | None = None   # ech0196 only: "json" = metadata + download_url of the XML; "pdf" = PDF with barcodes
    canton: str | None = None   # optional override (testing / customer correction); default from the address
    conversation_id: int | None = None   # the chat that produced the file: shown in the e-banking archive (Messages)


# ------------------------------------------------------------------------------------------------ helpers
def chf(x: float | int | None) -> str:
    """Swiss formatting: 1'234.50 (negative with a leading minus)."""
    v = float(x or 0)
    s = f"{abs(v):,.2f}".replace(",", "'")
    return ("-" if v < 0 else "") + s


def de_date(iso: str | dt.date) -> str:
    d = iso if isinstance(iso, dt.date) else dt.date.fromisoformat(str(iso)[:10])
    return d.strftime("%d.%m.%Y")


_QUOTED = re.compile(r"'[^']*'|\([^)]*\)")
_FORM = re.compile(r"\b(Formular|Form)\.?\s*(\d+)", re.I)
_ZIFF = re.compile(r"\bZiffer\s+(\d+(?:\.\d+)*(?:\s*/\s*\d+(?:\.\d+)*)*)", re.I)


def short_line(item: dict | None) -> str:
    """Compact form/line label from a mapping entry or dossier item (both have `form` and `line`).

    ZH pillar_3a  -> «Form. 300 · Ziffer 14.1/14.2»
    ZH commute    -> «Form. 360 · Ziffer 1.1 → Form. 300 · Ziffer 11.1/11.2»
    BE debt int.  -> «Formular 4 · Ziffer 4.3»
    No mapping    -> «»
    """
    if not item:
        return ""
    line, form = str(item.get("line") or ""), str(item.get("form") or "")
    if not line and not form:
        return ""
    # «(StA Form. 300)» lives in parentheses in `form`: read it before stripping brackets
    fm = _FORM.search(form)
    default_form = (("Formular " if fm.group(1).lower() == "formular" else "Form. ") + fm.group(2)) if fm else ""
    # cut secondary destinations («; property: …», «; political party …», «; NEW 2026: …»), keep «; C 'Abzug'»
    first_clause = re.split(r";\s*(?:property|political|party|NEW)\b", line)[0]
    parts = []
    for seg in first_clause.split("->"):
        clean = _QUOTED.sub("", seg)
        f = _FORM.search(clean)
        z = _ZIFF.search(clean)
        flab = (("Formular " if f.group(1).lower() == "formular" else "Form. ") + f.group(2)) if f else default_form
        zlab = ("Ziffer " + re.sub(r"\s*/\s*", "/", z.group(1))) if z else ""
        lab = " · ".join(x for x in (flab, zlab) if x)
        if lab and (not parts or parts[-1].split(" · ")[0] != flab):  # same form twice: keep its first Ziffer
            parts.append(lab)
    return " → ".join(parts) if parts else default_form


def token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def _upload(token: str, data: bytes, filename: str, content_type: str, description: str) -> dict | None:
    try:
        async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
            r = await http.post("/documents", files={"file": (filename, data, content_type)},
                                data={"description": description})
            r.raise_for_status()
            return r.json()
    except Exception:  # noqa: BLE001 — the caller falls back to the in-memory copy
        return None


async def _store(token: str, data: bytes, filename: str, content_type: str, description: str) -> dict:
    doc = await _upload(token, data, filename, content_type, description)
    if doc and doc.get("id"):
        return {"document_id": doc["id"], "filename": doc.get("filename", filename), "stored_in_ebanking": True,
                "size_bytes": doc.get("size_bytes"), "sha256": doc.get("sha256")}
    tid = "tmp-" + uuid.uuid4().hex[:16]
    _TMP[tid] = (token_fingerprint(token), data, filename, content_type)
    return {"document_id": tid, "filename": filename, "stored_in_ebanking": False,
            "warning": "Upload to the e-banking failed: file kept temporarily on the TrustRoom server."}


async def _ledger(ctx: dict) -> tuple[str, Ledger]:
    token = ctx.get("access_token")
    if not token:
        raise HTTPException(400, "no access_token in context")
    try:
        await customer_for(token)
        return token, await ledger_for(token, ctx.get("today"))
    except httpx.HTTPStatusError as e:
        raise HTTPException(e.response.status_code if e.response.status_code in (401, 403) else 502, "banking API error")


def _checks(led: Ledger, year: int):
    try:
        from . import store
        return store.tax_checks(store._cid(led), year)
    except Exception:  # noqa: BLE001 — store disabled or not initialised: no confirmations
        return None


def _archive(led: Ledger, stored: dict, doc_type: str, title: str, year: int, size: int, conversation_id: int | None,
             content_type: str) -> None:
    """List the stored file in the customer's e-banking archive (Messages → Documents from TrustRoom). Only the bank's
    document ID and metadata are kept; the file itself stays in the bank. A file kept in memory («tmp-…») is not listed."""
    if not stored.get("stored_in_ebanking"):
        return
    try:
        from trustroom.persistence import store
        store.add_generated_document(store._cid(led), stored["document_id"], title,
                                     {"type": doc_type, "year": year, "filename": stored.get("filename"),
                                      "size_bytes": stored.get("size_bytes") or size, "content_type": content_type},
                                     conversation_id)
    except Exception as e:  # noqa: BLE001 — the download never fails because of the archive
        print(f"archive: not recorded ({type(e).__name__})", flush=True)


# ------------------------------------------------------------------------------------------------ PDF
def build_pdf(led: Ledger, dossier: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle)

    year, canton = dossier["year"], dossier["canton"]
    verified = canton in VERIFIED_CANTONS
    cust = led.customer
    name = f"{cust.get('first_name', '')} {cust.get('last_name', '')}".strip()
    addr = cust.get("address") or {}
    addr_s = ", ".join(x for x in (addr.get("street"), f"{addr.get('zip', '')} {addr.get('city', '')}".strip()) if x)
    now = dt.datetime.now()

    ss = getSampleStyleSheet()
    base = ParagraphStyle("b", parent=ss["Normal"], fontName=_F, fontSize=9, leading=11.5)
    small = ParagraphStyle("s", parent=base, fontSize=7.5, leading=9.5, textColor=colors.HexColor("#444444"))
    cell = ParagraphStyle("c", parent=base, fontSize=8, leading=10)
    cell_r = ParagraphStyle("cr", parent=cell, alignment=TA_RIGHT)
    head = ParagraphStyle("h", parent=cell, fontName=_FB, textColor=colors.white)
    head_r = ParagraphStyle("hr", parent=head, alignment=TA_RIGHT)
    h1 = ParagraphStyle("h1", parent=base, fontName=_FB, fontSize=16, leading=20, spaceAfter=4)
    h2 = ParagraphStyle("h2", parent=base, fontName=_FB, fontSize=11.5, leading=14, spaceBefore=10, spaceAfter=4)
    h3 = ParagraphStyle("h3", parent=base, fontName=_FB, fontSize=9.5, leading=12, spaceBefore=8, spaceAfter=3)
    P = lambda t, s=cell: Paragraph(escape(str(t)).replace("→", "&#8594;"), s)  # noqa: E731
    accent = colors.HexColor("#1f3a5f")
    grid = TableStyle([("BACKGROUND", (0, 0), (-1, 0), accent), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                       ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#b8c2cc")),
                       ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f5f8")]),
                       ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                       ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3)])

    title = f"Steuerdossier {year} – {canton if canton != 'UNKNOWN' else 'Kanton unbekannt'}"
    story = [Paragraph(escape(title), h1),
             Paragraph("<b>" + escape(PDF_HEADER_NOTE) + "</b>", ParagraphStyle("hn", parent=base, textColor=accent)),
             Spacer(1, 2 * mm)]
    meta = [["Kunde", name], ["Adresse", addr_s or "–"], ["Kanton", canton if canton != "UNKNOWN" else "unbekannt"],
            ["Steuerjahr", str(year)], ["Erstellt am", now.strftime("%d.%m.%Y %H:%M")],
            ["Datenstand", de_date(led.today)], ["Bank", BANK_NAME], ["Kundennummer", str(cust.get("customer_id", ""))]]
    mt = Table([[P(k, ParagraphStyle("k", parent=cell, fontName=_FB)), P(v)] for k, v in meta],
               colWidths=[32 * mm, 140 * mm])
    mt.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))
    story += [mt, Spacer(1, 4 * mm), Paragraph(escape(NOTE_DE), small)]
    if year == led.today.year and led.today < dt.date(year, 12, 31):
        story.append(Paragraph(escape(f"Provisorisch: das Steuerjahr {year} ist noch nicht abgeschlossen; "
                                      f"berücksichtigt sind Buchungen bis {de_date(led.today)}."), small))
    if not verified:
        story.append(Paragraph("<b>" + escape(NOTE_OTHER_CANTON) + "</b>", small))
    elif dossier.get("form_year") and dossier["form_year"] != year:
        story.append(Paragraph(escape(f"Die zitierten Formulare und Ziffern für {canton} stammen aus dem Steuerjahr "
                                      f"{dossier['form_year']} (neueste veröffentlichte Ausgabe); für {year} können "
                                      f"sich Ziffern ändern."), small))

    # ---- summary table
    items = dossier["items"]
    story.append(Paragraph("Übersicht: Positionen für die Steuererklärung (bitte prüfen)", h2))
    hdr = [P("Position für die Steuererklärung (bitte prüfen)", head)] + ([P("Formular / Ziffer", head)] if verified else []) + \
          [Paragraph("Total<br/>wahrscheinlich", head_r), Paragraph("Total<br/>zu bestätigen", head_r), P("Anzahl", head_r)]
    rows = [hdr]
    for it in items:
        lab = ITEM_DE.get(it["item_key"], it["item_key"])
        if it.get("direction") == "income":
            lab += " ¹"
        r = [P(lab)] + ([P(short_line(it) or "–")] if verified else []) + \
            [P(chf(it["total"]), cell_r), P(chf(it["total_to_confirm"]), cell_r), P(str(it["count"]), cell_r)]
        rows.append(r)
    widths = ([50 * mm, 58 * mm, 25 * mm, 25 * mm, 14 * mm] if verified else [96 * mm, 30 * mm, 30 * mm, 16 * mm])
    t = Table(rows, colWidths=widths, repeatRows=1)
    t.setStyle(grid)
    story += [t, Paragraph("Beträge in CHF. ¹ Einkommensposition. «Wahrscheinlich» enthält auch von Ihnen bestätigte "
                           "Buchungen; «zu bestätigen» muss von Ihnen geprüft werden.", small)]

    # ---- controls box
    c = dossier["controls"]
    ok = c["totals_match"] == "OK" and c["double_counting"] == "OK"
    ctl = [[Paragraph("<b>Kontrollen</b>", cell)],
           [P(f"Summe der Positionen: CHF {chf(c['sum_of_items'])} · neu berechnet aus den Einzelbuchungen: "
              f"CHF {chf(c['recomputed_from_entries'])} → {'stimmt überein' if c['totals_match'] == 'OK' else 'ABWEICHUNG'}")],
           [P("Keine Doppelzählung: jede Buchung ist höchstens einer Position zugeordnet → "
              + ("OK" if c["double_counting"] == "OK" else f"FEHLER ({len(c['entries_in_two_items'])} Buchungen)"))]]
    if c.get("matched_several_rules"):
        ctl.append([P(f"{len(c['matched_several_rules'])} Buchung(en) passten auf mehrere Regeln und wurden nur der "
                      f"ersten Position zugeordnet.")])
    cb = Table(ctl, colWidths=[172 * mm])
    cb.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#2e7d32" if ok else "#c62828")),
                            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#eef7ee" if ok else "#fdecea")),
                            ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    story += [Spacer(1, 4 * mm), KeepTogether([cb])]

    # ---- annex
    story.append(Paragraph("Anhang: Einzelbuchungen pro Position", h2))
    for it in items:
        lab = ITEM_DE.get(it["item_key"], it["item_key"])
        block = [Paragraph(escape(f"{lab} – {it['count']} Buchung(en), CHF {chf(it['total_all'])}"), h3)]
        if verified and (it.get("form") or it.get("line")):
            block.append(P(f"{it.get('form') or ''}: {it.get('line') or ''}", small))
        if not it["entries"]:
            block.append(P("Keine Buchungen gefunden.", small))
            story.append(KeepTogether(block))
            continue
        rows = [[P("Datum", head), P("Text", head), P("Betrag", head_r), P("Buchungs-ID", head), P("Status", head)]]
        for e in it["entries"]:
            txt = e.get("text") or ""
            if e.get("counterparty") and e["counterparty"].lower() not in txt.lower():
                txt = f"{e['counterparty']} – {txt}"
            bid = e["id"] + (f" ({', '.join(e['link_ids'])})" if e.get("link_ids") and e["link_ids"] != [e["id"]] else "")
            rows.append([P(de_date(e["date"])), P(txt), P(chf(e["signed_amount"]), cell_r), P(bid),
                         P(STATUS_DE.get(e["entry_status"], e["entry_status"]))])
        at = Table(rows, colWidths=[19 * mm, 75 * mm, 22 * mm, 32 * mm, 24 * mm], repeatRows=1)
        at.setStyle(grid)
        block.append(at)
        if it.get("rejected"):
            block.append(P(f"{len(it['rejected'])} Buchung(en) von Ihnen abgelehnt, nicht im Total.", small))
        story += block

    story += [Spacer(1, 6 * mm), Paragraph("<b>Hinweis</b>", base), Paragraph(escape(NOTE_DE), small)]
    if not verified:
        story.append(Paragraph(escape(NOTE_OTHER_CANTON), small))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(_F, 7)
        canvas.setFillColor(colors.HexColor("#666666"))
        canvas.drawString(18 * mm, 10 * mm, f"{title} · {name} · {PDF_HEADER_NOTE}")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Seite {doc.page}")
        canvas.restoreState()

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=18 * mm, title=title, author=BANK_NAME, subject="Steuerdossier (ohne Steuerberechnung)")
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


@router.post("/pdf")
async def tax_pdf(req: ExportRequest):
    token, led = await _ledger(req.context)
    year = int(req.year or led.today.year)
    dossier = tax.tax_dossier(led, year, req.canton, _checks(led, year))
    data = build_pdf(led, dossier)
    canton = dossier["canton"]
    filename = f"Steuerdossier_{year}_{canton}_{led.customer.get('last_name', 'Kunde')}.pdf".replace(" ", "_")
    stored = await _store(token, data, filename, "application/pdf",
                          f"Steuern: Steuerdossier {year} ({canton}), erstellt von TrustRoom – keine Steuerberechnung")
    _archive(led, stored, "tax_dossier", f"Tax dossier {year} ({canton})", year, len(data), req.conversation_id, "application/pdf")
    return {**stored, "download_url": f"/api/tax/pdf/{stored['document_id']}", "year": year, "canton": canton,
            "size_bytes": stored.get("size_bytes") or len(data), "controls": dossier["controls"]["totals_match"]}


# ------------------------------------------------------------------------------------------------ eCH-0196
async def _balance_at(http: httpx.AsyncClient, acc: dict, day: dt.date) -> float | None:
    """Balance at the end of `day`: current balance minus every booking after `day` (None if not yet open)."""
    if acc.get("opening_date") and dt.date.fromisoformat(acc["opening_date"]) > day:
        return None
    bal_date = dt.date.fromisoformat(acc.get("balance_date") or day.isoformat())
    cur = _c(float(acc.get("current_balance") or 0))
    if day >= bal_date:
        return _chf(cur)
    later, offset = 0, 0
    while True:
        r = await http.get(f"/accounts/{acc['account_id']}/bookings",
                           params={"from": (day + dt.timedelta(days=1)).isoformat(), "limit": 500, "offset": offset})
        r.raise_for_status()
        page = r.json()
        batch = page.get("items", [])
        later += sum(_c(float(b["amount"])) for b in batch)
        offset += len(batch)
        if not batch or offset >= page.get("total", offset):
            return _chf(cur - later)


def _dec(x: float) -> str:
    return f"{x:.2f}"


async def build_ech0196(token: str, led: Ledger, year: int) -> tuple[bytes, dict]:
    from lxml import etree

    today = led.today
    if year > today.year:
        raise HTTPException(400, "tax year is in the future")
    preliminary = year == today.year and today < dt.date(year, 12, 31)
    ref_day = today if preliminary else dt.date(year, 12, 31)
    canton = tax.canton_of(led.customer)
    cust = led.customer

    accounts = [a for a in led.accounts if a.get("type") != "pillar3a" and a.get("iban")]
    excluded = [a["account_id"] for a in led.accounts if a.get("type") == "pillar3a"]
    rows = []
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
        for a in accounts:
            bal = await _balance_at(http, a, ref_day)
            if bal is None:
                continue
            ints = [e for e in led.entries if e.account == a["account_id"] and e.type == "interest"
                    and e.date[:4] == str(year) and e.amount > 0]
            rows.append((a, bal, ints))

    # liabilities (mortgages, loans) and securities: read from the banking API, balances reconstructed at ref_day
    async with httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
        loans = (await http.get("/loans")).json().get("items", [])
        ltx = (await http.get("/loan-transactions", params={"limit": 500})).json().get("items", []) if loans else []
        positions = (await http.get("/portfolio/positions")).json().get("items", [])
        ptx = (await http.get("/portfolio/transactions", params={"limit": 2000})).json().get("items", []) if positions else []

    E = lambda tag, **at: etree.Element(f"{{{ECH_NS}}}{tag}", **{k: str(v) for k, v in at.items()})  # noqa: E731
    nsmap = {None: ECH_NS, "tr": EXT_NS}
    tot_val = tot_a = tot_b = tot_claim = 0
    acc_nodes = []
    for a, bal, ints in rows:
        gross = sum(_c(e.amount) for e in ints)
        subject_vst = gross > VAT_FREE_INTEREST_CHF * 100
        node = E("bankAccount", iban=a["iban"].replace(" ", ""), bankAccountName=(a.get("name") or "Konto")[:40],
                 bankAccountCountry="CH", bankAccountCurrency=a.get("currency") or "CHF",
                 totalTaxValue=_dec(bal if (a.get("currency") or "CHF") == "CHF" else 0))
        if a.get("opening_date"):
            node.set("openingDate", a["opening_date"])
        acc_a = acc_b = acc_claim = 0
        tv = etree.SubElement(node, f"{{{ECH_NS}}}taxValue", referenceDate=ref_day.isoformat(),
                              name=("Saldo per " + de_date(ref_day) + (" (provisorisch)" if preliminary else "")),
                              balanceCurrency=a.get("currency") or "CHF", balance=_dec(bal), value=_dec(bal))
        if preliminary:
            tv.set(f"{{{EXT_NS}}}preliminary", "true")
        for e in ints:
            ga, gb = (_c(e.amount), 0) if subject_vst else (0, _c(e.amount))
            claim = round(ga * VST_RATE)
            acc_a, acc_b, acc_claim = acc_a + ga, acc_b + gb, acc_claim + claim
            p = etree.SubElement(node, f"{{{ECH_NS}}}payment", paymentDate=e.date, name=e.text[:200],
                                 amountCurrency="CHF", amount=_dec(e.amount), grossRevenueA=_dec(_chf(ga)),
                                 grossRevenueB=_dec(_chf(gb)), withHoldingTaxClaim=_dec(_chf(claim)))
            p.set(f"{{{EXT_NS}}}bookingId", e.id)
        node.set("totalGrossRevenueA", _dec(_chf(acc_a)))
        node.set("totalGrossRevenueB", _dec(_chf(acc_b)))
        node.set("totalWithHoldingTaxClaim", _dec(_chf(acc_claim)))
        tot_val += _c(bal)
        tot_a, tot_b, tot_claim = tot_a + acc_a, tot_b + acc_b, tot_claim + acc_claim
        acc_nodes.append(node)

    # ---- liabilities (the bank's own mortgages/loans): balance at ref_day, debt interest paid in the period, each
    # payment matched to the customer's booking (holdings.liabilities). Listed separately: never netted with assets.
    liab_nodes, l_val, l_int = [], 0, 0
    libs = H.liabilities(loans, ltx, led.entries, ref_day, year)
    for lb in libs:
        cur = lb["currency"]
        node = E("liabilityAccount", bankAccountNumber=str(lb["number"])[:32], bankAccountName=lb["name"][:40],
                 bankAccountCountry="CH", bankAccountCurrency=cur,
                 totalTaxValue=_dec(lb["balance"]), totalGrossRevenueB=_dec(lb["interest_total"]))
        if lb.get("start_date"):
            node.set("openingDate", lb["start_date"])
        tv = etree.SubElement(node, f"{{{ECH_NS}}}taxValue", referenceDate=ref_day.isoformat(),
                              name="Schuld per " + de_date(ref_day) + (" (provisorisch)" if preliminary else ""),
                              balanceCurrency=cur, balance=_dec(lb["balance"]), value=_dec(lb["balance"]))
        if preliminary:
            tv.set(f"{{{EXT_NS}}}preliminary", "true")
        if lb["amortisation_total"]:
            node.set(f"{{{EXT_NS}}}amortisationInPeriod", _dec(lb["amortisation_total"]))
        for t in lb["interest"]:
            per = (f" {de_date(t['period_from'])} – {de_date(t['period_to'])}" if t.get("period_from") and t.get("period_to") else "")
            p = etree.SubElement(node, f"{{{ECH_NS}}}payment", paymentDate=t["date"], name=f"Schuldzins{per}"[:200],
                                 amountCurrency=cur, amount=_dec(t["amount"]), grossRevenueB=_dec(t["amount"]))
            if t.get("booking_id"):
                p.set(f"{{{EXT_NS}}}bookingId", t["booking_id"])
            if not t.get("matched"):
                p.set(f"{{{EXT_NS}}}bookingMatched", "false")
        l_val, l_int = l_val + _c(lb["balance"]), l_int + _c(lb["interest_total"])
        liab_nodes.append(node)

    # ---- securities: quantity at ref_day from the depot transactions; tax value = last close <= ref_day x FX of the
    # API (value of the API itself when the quantity is the same); no close near ref_day -> undefined="1", no value.
    # Income: dividends/distributions from the bookings (gross from the booking text, VSt = gross - net credited).
    secs = H.securities(positions, ptx, led.entries, ref_day, year)
    depots: dict = {}
    for sx in secs:
        depots.setdefault(sx["depot"] or sx["depot_id"] or "Depot", []).append(sx)
    sec_nodes, n_sec, s_val, s_a, s_claim, s_missing = [], 0, 0, 0, 0, 0
    for dep_name, items in depots.items():
        dep = E("depot", depotNumber=str(dep_name)[:32])
        for i, sx in enumerate(items, 1):
            sec = etree.SubElement(dep, f"{{{ECH_NS}}}security", positionId=str(i), isin=sx["isin"], country=sx["isin"][:2],
                                   currency=sx["currency"], quotationType="PIECE", securityCategory=sx["category"],
                                   securityName=sx["name"][:60])
            tv = etree.SubElement(sec, f"{{{ECH_NS}}}taxValue", referenceDate=ref_day.isoformat(), quotationType="PIECE",
                                  quantity=H.fmt_qty(sx["quantity"]), balanceCurrency=sx["currency"])
            if sx["value"] is not None:
                tv.set("unitPrice", f"{sx['unit_price']:.4f}".rstrip("0").rstrip("."))
                if sx["fx_rate"]:
                    tv.set("exchangeRate", f"{sx['fx_rate']:.6f}".rstrip("0").rstrip("."))
                tv.set("value", _dec(sx["value"]))
                tv.set(f"{{{EXT_NS}}}priceDate", str(sx["price_date"])[:10])
                s_val += _c(sx["value"])
            else:
                tv.set("undefined", "1")
                tv.set(f"{{{EXT_NS}}}note", sx["missing"])
                s_missing += 1
            for d in sx["payments"]:
                pe = etree.SubElement(sec, f"{{{ECH_NS}}}payment", paymentDate=d["date"], name=d["text"][:200],
                                      quotationType="PIECE", quantity=H.fmt_qty(d["quantity"] or sx["quantity"]),
                                      amountCurrency="CHF", amount=_dec(d["gross"]), grossRevenueA=_dec(d["gross"]),
                                      grossRevenueB="0.00", withHoldingTaxClaim=_dec(d["vst"]))
                if d.get("per_unit"):
                    pe.set("amountPerUnit", f"{d['per_unit']:.4f}".rstrip("0").rstrip("."))
                pe.set(f"{{{EXT_NS}}}bookingId", d["booking_id"])
                pe.set(f"{{{EXT_NS}}}netCredited", _dec(d["net"]))
            s_a, s_claim = s_a + _c(sx["gross_a"]), s_claim + _c(sx["vst"])
            n_sec += 1
        sec_nodes.append(dep)

    now = dt.datetime.now().replace(microsecond=0)
    sid = statement_id(cust.get("customer_id", "X"), ref_day)   # SSK Wegleitung §2.1: CH+org(5)+customer(14)+date+01
    root = etree.Element(f"{{{ECH_NS}}}taxStatement", nsmap=nsmap)
    root.set("minorVersion", str(ECH_MINOR_VERSION))
    totals = {"totalTaxValue": _dec(_chf(tot_val)), "totalGrossRevenueA": _dec(_chf(tot_a)),
              "totalGrossRevenueB": _dec(_chf(tot_b)), "totalWithHoldingTaxClaim": _dec(_chf(tot_claim))}
    # taxStatement totals = assets: bank accounts + securities (eCH-0196); debts stay in listOfLiabilities, not netted
    root_totals = {"totalTaxValue": _dec(_chf(tot_val + s_val)), "totalGrossRevenueA": _dec(_chf(tot_a + s_a)),
                   "totalGrossRevenueB": totals["totalGrossRevenueB"], "totalWithHoldingTaxClaim": _dec(_chf(tot_claim + s_claim))}
    for k, v in {"id": sid, "creationDate": now.isoformat(), "taxPeriod": str(year),
                 "periodFrom": f"{year}-01-01", "periodTo": ref_day.isoformat(), "country": "CH",
                 "canton": canton if canton in _CANTONS else "ZH", **root_totals}.items():
        root.set(k, v)
    if preliminary:
        root.set(f"{{{EXT_NS}}}preliminary", "true")
        root.set(f"{{{EXT_NS}}}balanceAsOf", ref_day.isoformat())
        root.append(etree.Comment(f" PROVISORISCH: Steuerjahr {year} nicht abgeschlossen. Saldi per {ref_day.isoformat()}, "
                                  f"nicht per 31.12.{year}; Zinsen werden erst per Jahresende gutgeschrieben. "))
    root.set(f"{{{EXT_NS}}}official", "false")
    root.set(f"{{{EXT_NS}}}documentTitle", f"E-Steuerauszug {year} – {PREVIEW_NOTE}")
    root.insert(0, etree.Comment(f" {PREVIEW_NOTE}. Erstellt von TrustRoom aus den Buchungen des Kunden; "
                                 "nicht von der Bank ausgestellt. "))
    root.append(etree.Comment(" Synthetische Testdaten (Hackathon). Säule-3a-Konten sind nicht steuerbares Vermögen und "
                              "daher nicht aufgeführt. Keine Steuerberechnung. "))
    root.append(E("institution", name=BANK_NAME[:60]))
    root.append(E("client", clientNumber=str(cust.get("customer_id", ""))[:40], firstName=cust.get("first_name", ""),
                  lastName=cust.get("last_name", "")))
    lba = E("listOfBankAccounts", **totals)
    for n in acc_nodes:
        lba.append(n)
    root.append(lba)
    if liab_nodes:
        lol = E("listOfLiabilities", totalTaxValue=_dec(_chf(l_val)), totalGrossRevenueB=_dec(_chf(l_int)))
        for n in liab_nodes:
            lol.append(n)
        root.append(lol)
    if sec_nodes:
        z = "0.00"
        los = E("listOfSecurities", totalTaxValue=_dec(_chf(s_val)), totalGrossRevenueA=_dec(_chf(s_a)), totalGrossRevenueB=z,
                totalWithHoldingTaxClaim=_dec(_chf(s_claim)), totalLumpSumTaxCredit=z, totalNonRecoverableTax=z,
                totalAdditionalWithHoldingTaxUSA=z, totalGrossRevenueIUP=z, totalGrossRevenueConversion=z)
        los.append(etree.Comment(" Stückzahlen per Stichtag aus den Depottransaktionen; Steuerwert = letzter Schlusskurs bis zum "
                                 "Stichtag x Devisenkurs aus der Banking-API (tr:priceDate). Ohne Kurs nahe am Stichtag: "
                                 "undefined=1, kein Wert. Erträge aus den Buchungen (brutto, VSt = brutto - netto gutgeschrieben). "
                                 "Massgebend ist die ESTV-Kursliste. "))
        for n in sec_nodes:
            los.append(n)
        root.append(los)
    # declaration written by hand: lxml emits single quotes, which the SSK/EWV verifier does not accept
    data = b'<?xml version="1.0" encoding="UTF-8"?>\n' + etree.tostring(root, encoding="UTF-8", pretty_print=True)
    info = {"tax_period": year, "canton": canton, "preliminary": preliminary, "reference_date": ref_day.isoformat(),
            "accounts": len(acc_nodes), "liabilities": len(liab_nodes), "debt_total": _chf(l_val),
            "debt_interest": _chf(l_int), "debt_interest_bookings": [t["booking_id"] for lb in libs for t in lb["interest"]],
            "securities": n_sec, "securities_value": _chf(s_val), "securities_without_price": s_missing,
            "securities_income_a": _chf(s_a), "bank_accounts_value": _chf(tot_val), "excluded_pillar3a": excluded, "total_tax_value": float(root_totals["totalTaxValue"]),
            "interest_booked": _chf(tot_a + tot_b), "schema": f"eCH-0196 v2 (minorVersion {ECH_MINOR_VERSION})",
            "validation": validate_ech0196(data), "official": False, "note": PREVIEW_NOTE,
            "title": f"E-Steuerauszug {year} – {PREVIEW_NOTE}"}
    return data, info


_CANTONS = {"AG", "AI", "AR", "BE", "BL", "BS", "FR", "GE", "GL", "GR", "JU", "LU", "NE", "NW", "OW", "SG", "SH",
            "SO", "SZ", "TG", "TI", "UR", "VD", "VS", "ZG", "ZH"}
_SCHEMA = None


def validate_ech0196(data: bytes) -> str:
    """'valid against eCH-0196-2-0.xsd' / 'INVALID: …' / 'unvalidated: …'."""
    global _SCHEMA
    try:
        from lxml import etree
        if _SCHEMA is None:
            _SCHEMA = etree.XMLSchema(etree.parse(XSD_PATH))
        doc = etree.fromstring(data)
        if _SCHEMA.validate(doc):
            return "valid against official eCH-0196-2-0.xsd (local copy, schemas/ech0196)"
        return "INVALID: " + "; ".join(f"line {e.line}: {e.message}" for e in list(_SCHEMA.error_log)[:5])
    except Exception as e:  # noqa: BLE001
        return f"unvalidated: {type(e).__name__}: {e}"


@router.post("/ech0196")
async def tax_ech0196(req: ExportRequest):
    token, led = await _ledger(req.context)
    year = int(req.year or led.today.year)
    data, info = await build_ech0196(token, led, year)
    fmt = (req.format or "").lower()
    if fmt == "pdf":   # only the PDF is stored (it carries the XML in its barcodes)
        return await _ech0196_pdf(token, led, year, data, info, req.conversation_id)
    filename = (f"eSteuerauszug_{year}_{led.customer.get('last_name', 'Kunde')}_Vorschau_Entwurf_kein_offizieller_Steuerauszug_der_Bank"
                f"{'_provisorisch' if info['preliminary'] else ''}.xml")
    stored = await _store(token, data, filename, "application/xml",
                          f"Steuern: E-Steuerauszug eCH-0196 {year} – {PREVIEW_NOTE}" + (" (provisorisch)" if info["preliminary"] else ""))
    _archive(led, stored, "ech0196_xml", f"E-tax statement {year} (eCH-0196 XML, preview)", year, len(data),
             req.conversation_id, "application/xml")
    if fmt == "json":
        return {**info, **stored, "download_url": f"/api/tax/file/{stored['document_id']}"}
    headers = {"Content-Disposition": f'attachment; filename="{filename}"', "X-Document-Id": stored["document_id"],
               "X-Download-Url": f"/api/tax/file/{stored['document_id']}", "X-Stored-In-Ebanking": str(stored["stored_in_ebanking"]).lower(),
               "X-Official": "false", "X-Note": "Vorschau / Entwurf - kein offizieller Steuerauszug der Bank",
               "X-Preliminary": str(info["preliminary"]).lower(), "X-Balance-As-Of": info["reference_date"],
               "X-Schema-Validation": info["validation"][:200].encode("ascii", "replace").decode()}
    return Response(content=data, media_type="application/xml", headers=headers)


async def _ech0196_pdf(token: str, led: Ledger, year: int, xml: bytes, info: dict, conversation_id: int | None = None) -> dict:
    cust = led.customer
    addr = cust.get("address") or {}
    meta = {"customer_name": f"{cust.get('first_name', '')} {cust.get('last_name', '')}".strip(),
            "address": ", ".join(x for x in (addr.get("street"), f"{addr.get('zip', '')} {addr.get('city', '')}".strip()) if x),
            "bank_name": BANK_NAME}
    pdf, binfo = build_ech0196_pdf(xml, meta)
    filename = (f"eSteuerauszug_{year}_{cust.get('last_name', 'Kunde')}_Vorschau_Entwurf_kein_offizieller_Steuerauszug_der_Bank"
                f"{'_provisorisch' if info['preliminary'] else ''}.pdf").replace(" ", "_")
    stored = await _store(token, pdf, filename, "application/pdf",
                          f"Steuern: E-Steuerauszug eCH-0196 {year} (PDF mit Barcodes) – {PREVIEW_NOTE}"
                          + (" (provisorisch)" if info["preliminary"] else ""))
    _archive(led, stored, "ech0196_pdf", f"E-tax statement {year} (eCH-0196 PDF, preview)", year, len(pdf),
             conversation_id, "application/pdf")
    return {**info, **stored, "download_url": f"/api/tax/pdf/{stored['document_id']}", "official": False,
            "note": PREVIEW_NOTE, "barcodes": binfo["barcodes"], "barcode_sheets": binfo["sheets"],
            "pages": binfo["pages"], "statement_id": binfo["file_name"], "validation": info["validation"],
            "size_bytes": stored.get("size_bytes") or len(pdf),
            "barcode_format": "PDF417 Structured Append (Macro), zlib level 9, 13x35, EC4; CODE128C page codes"}


# ------------------------------------------------------------------------------------------------ download
async def _stream(document_id: str, token: str | None):
    if not token:
        raise HTTPException(401, "Bank session required.")
    if document_id in _TMP:
        owner, data, fn, ct = _TMP[document_id]
        if token_fingerprint(token) != owner:
            raise HTTPException(404, "Document unavailable.")
        try:
            await customer_for(token)
        except httpx.HTTPError as exc:
            raise HTTPException(401, "Bank session required.") from exc
        return Response(content=data, media_type=ct, headers={"Content-Disposition": f'attachment; filename="{fn}"'})
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", document_id):
        raise HTTPException(400, "bad document id")
    http = httpx.AsyncClient(base_url=BANKING_API_URL, headers={"Authorization": f"Bearer {token}"}, timeout=60)
    try:
        meta = await http.get(f"/documents/{document_id}")
        if meta.status_code != 200:
            await http.aclose()
            raise HTTPException(meta.status_code if meta.status_code in (401, 403, 404) else 502, "document not available")
        m = meta.json()
        req = http.build_request("GET", f"/documents/{document_id}/content")
        resp = await http.send(req, stream=True)
        if resp.status_code != 200:
            await resp.aclose()
            await http.aclose()
            raise HTTPException(502, "document content not available")
    except httpx.HTTPError:
        await http.aclose()
        raise HTTPException(502, "banking API not reachable")

    async def body():
        try:
            async for chunk in resp.aiter_bytes():
                yield chunk
        finally:
            await resp.aclose()
            await http.aclose()

    fn = m.get("filename", f"{document_id}")
    return StreamingResponse(body(), media_type=m.get("content_type") or "application/octet-stream",
                             headers={"Content-Disposition": f'attachment; filename="{fn}"'})


@router.get("/pdf/{document_id}")
async def get_pdf(document_id: str, x_token: str | None = Header(default=None)):
    return await _stream(document_id, x_token)


@router.get("/file/{document_id}")
async def get_file(document_id: str, x_token: str | None = Header(default=None)):
    return await _stream(document_id, x_token)


__all__ = ["router", "short_line", "build_pdf", "build_ech0196", "build_ech0196_pdf", "validate_ech0196", "chf", "ITEM_DE"]
