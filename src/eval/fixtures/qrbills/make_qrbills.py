"""SYNTHETIC Swiss QR bills for the demo personas (fictitious creditors, fictitious demo IBANs with valid check digits).

    python3 src/eval/fixtures/qrbills/make_qrbills.py

Payment part per the Swiss Implementation Guidelines (QR code 46 x 46 mm, error correction M, Swiss cross 7 x 7 mm).
Also a phone-photo-like PNG (rotated, blurred, noisy) and a TAMPERED bill whose QR code pays another IBAN than printed.
"""

from __future__ import annotations

import random
import sys
from io import BytesIO
from pathlib import Path

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from trustroom.documents.qrbill import fmt_iban, fmt_ref, mod10_check, parse  # noqa: E402


def iban(country: str, bban: str) -> str:
    n = int("".join(str(int(c, 36)) for c in bban + country + "00"))
    return f"{country}{98 - n % 97:02d}{bban}"


def qrr(base: str) -> str:
    b = base.zfill(26)
    return b + str(mod10_check(b))


def scor(body: str) -> str:
    n = int("".join(str(int(c, 36)) for c in body + "RF00"))
    return f"RF{98 - n % 97:02d}{body}"


def payload(b: dict) -> str:
    c, d = b["creditor"], b.get("debtor")
    lines = ["SPC", "0200", "1", b["iban"], "S", c["name"], c["street"], c["no"], c["pc"], c["town"], "CH"] + [""] * 7
    lines += [f"{b['amount']:.2f}" if b.get("amount") else "", b.get("currency", "CHF")]
    lines += (["S", d["name"], d["street"], d["no"], d["pc"], d["town"], "CH"] if d else [""] * 7)
    lines += [b["ref_type"], b.get("ref", ""), b.get("message", ""), "EPD", b.get("billing", "")]
    return "\r\n".join(lines)


def qr_drawing(text: str, size: float) -> Drawing:
    w = QrCodeWidget(text, barLevel="M", barBorder=0)
    x1, y1, x2, y2 = w.getBounds()
    dr = Drawing(size, size, transform=[size / (x2 - x1), 0, 0, size / (y2 - y1), 0, 0])
    dr.add(w)
    return dr


def draw_bill(path: Path, b: dict, printed: dict | None = None) -> str:
    """One A4 invoice: letterhead, items, payment terms, and the QR payment part at the bottom (105 mm).
    «printed» overrides what is PRINTED (the tampered case: the text says one IBAN, the QR code another)."""
    p = payload(b)
    assert (q := parse(p)) and q["valid"], (path.name, q and q["errors"])
    shown = {**b, **(printed or {})}
    c = canvas.Canvas(str(path), pagesize=A4)
    W, H = A4
    cr, db = shown["creditor"], b.get("debtor")
    c.setFont("Helvetica-Bold", 14)
    c.drawString(20 * mm, H - 25 * mm, cr["name"])
    c.setFont("Helvetica", 9)
    c.drawString(20 * mm, H - 31 * mm, f"{cr['street']} {cr['no']}, {cr['pc']} {cr['town']}")
    if db:
        y = H - 50 * mm
        for ln in (db["name"], f"{db['street']} {db['no']}", f"{db['pc']} {db['town']}"):
            c.drawString(120 * mm, y, ln)
            y -= 5 * mm
    c.setFont("Helvetica-Bold", 12)
    c.drawString(20 * mm, H - 80 * mm, b["title"])
    c.setFont("Helvetica", 9.5)
    y = H - 90 * mm
    for ln in b["lines"]:
        c.drawString(20 * mm, y, ln)
        y -= 5.5 * mm
    if b.get("amount"):
        c.setFont("Helvetica-Bold", 10)
        c.drawString(20 * mm, y - 2 * mm, f"Total {b.get('currency', 'CHF')} {b['amount']:.2f}")
        y -= 9 * mm
    c.setFont("Helvetica", 9.5)
    for ln in b.get("terms", []):
        c.drawString(20 * mm, y, ln)
        y -= 5.5 * mm
    # payment part
    top = 105 * mm
    c.setDash(2, 2)
    c.line(0, top, W, top)
    c.line(62 * mm, 0, 62 * mm, top)
    c.setDash()
    ref_txt = fmt_ref(b["ref_type"], b.get("ref", "")) if b.get("ref") else ""
    amt_txt = f"{b['amount']:.2f}" if b.get("amount") else ""

    def block(x, y, title, rows, fs=8, hs=6):
        c.setFont("Helvetica-Bold", hs)
        c.drawString(x, y, title)
        y -= 3.5 * mm
        c.setFont("Helvetica", fs)
        for r in rows:
            c.drawString(x, y, r)
            y -= 3.6 * mm
        return y - 1.5 * mm

    acct = [fmt_iban(shown["iban"]), cr["name"], f"{cr['street']} {cr['no']}", f"{cr['pc']} {cr['town']}"]
    payer = [db["name"], f"{db['street']} {db['no']}", f"{db['pc']} {db['town']}"] if db else []
    # receipt
    c.setFont("Helvetica-Bold", 11)
    c.drawString(5 * mm, top - 10 * mm, "Empfangsschein")
    y = block(5 * mm, top - 17 * mm, "Konto / Zahlbar an", acct)
    if ref_txt:
        y = block(5 * mm, y, "Referenz", [ref_txt])
    if payer:
        y = block(5 * mm, y, "Zahlbar durch", payer)
    block(5 * mm, 20 * mm, "Währung      Betrag", [f"{b.get('currency', 'CHF')}            {amt_txt}"])
    # payment part
    c.setFont("Helvetica-Bold", 11)
    c.drawString(67 * mm, top - 10 * mm, "Zahlteil")
    size = 46 * mm
    qx, qy = 67 * mm, top - 17 * mm - size
    renderPDF.draw(qr_drawing(p, size), c, qx, qy)
    cx, cy = qx + size / 2, qy + size / 2   # Swiss cross 7 x 7 mm
    c.setFillColorRGB(1, 1, 1)
    c.rect(cx - 3.9 * mm, cy - 3.9 * mm, 7.8 * mm, 7.8 * mm, fill=1, stroke=0)
    c.setFillColorRGB(0, 0, 0)
    c.rect(cx - 3.5 * mm, cy - 3.5 * mm, 7 * mm, 7 * mm, fill=1, stroke=0)
    c.setFillColorRGB(1, 1, 1)
    c.rect(cx - 0.7 * mm, cy - 2.3 * mm, 1.4 * mm, 4.6 * mm, fill=1, stroke=0)
    c.rect(cx - 2.3 * mm, cy - 0.7 * mm, 4.6 * mm, 1.4 * mm, fill=1, stroke=0)
    c.setFillColorRGB(0, 0, 0)
    block(67 * mm, 20 * mm, "Währung      Betrag", [f"{b.get('currency', 'CHF')}            {amt_txt}"], fs=10, hs=8)
    y = block(118 * mm, top - 10 * mm, "Konto / Zahlbar an", acct, fs=10, hs=8)
    if ref_txt:
        y = block(118 * mm, y, "Referenz", [ref_txt], fs=10, hs=8)
    if b.get("message"):
        y = block(118 * mm, y, "Zusätzliche Informationen", [b["message"]], fs=10, hs=8)
    if payer:
        block(118 * mm, y, "Zahlbar durch", payer, fs=10, hs=8)
    c.showPage()
    c.save()
    return p


DANIELA = {"name": "Daniela Rüegg", "street": "Zürcherstrasse", "no": "212", "pc": "8406", "town": "Winterthur"}
JANA = {"name": "Jana Widmer", "street": "Moserstrasse", "no": "22", "pc": "3014", "town": "Bern"}
DENTIST = {"name": "Zahnarztpraxis Dr. Sonnenberg", "street": "Technikumstrasse", "no": "48", "pc": "8400", "town": "Winterthur"}

BILLS = {
    "Rechnung_Zahnarzt_Sonnenberg_Daniela_Rueegg_QR.pdf": {
        "iban": iban("CH", "30888" + "000024681357"), "creditor": DENTIST, "debtor": DANIELA, "amount": 385.40,
        "ref_type": "QRR", "ref": qrr("21000000000003139471430009"[:26]), "message": "Rechnung 2026-1184, Patientin Lina Rüegg",
        "billing": "//S1/10/2026-1184/11/261120",
        "title": "Rechnung Nr. 2026-1184",
        "lines": ["Patientin: Lina Rüegg, geb. 2020", "Behandlung vom 18.11.2026: Kontrolle, Füllung Zahn 75, Röntgenbild",
                  "Zahnärztliche Leistungen nach Tarif SSO          CHF 385.40"],
        "terms": ["Zahlbar bis 18.12.2026, rein netto."]},
    "Rechnung_Strom_Energie_Breitenrain_Jana_Widmer_QR.pdf": {
        "iban": iban("CH", "08888000099881100"[:17]), "creditor": {"name": "Energie Breitenrain AG", "street": "Kasernenstrasse", "no": "7",
                                                                  "pc": "3013", "town": "Bern"},
        "debtor": JANA, "amount": 142.35, "ref_type": "SCOR", "ref": scor("2026114477"), "message": "Stromrechnung 3. Quartal 2026",
        "title": "Stromrechnung Juli - September 2026",
        "lines": ["Zähler 4471-22, Moserstrasse 22, 3014 Bern", "Verbrauch 512 kWh, Netznutzung und Energie        CHF 142.35"],
        "terms": ["Zahlbar bis 30.12.2026."]},
    "Rechnung_Quartierverein_ohne_Betrag_Jana_Widmer_QR.pdf": {
        "iban": iban("CH", "08888000055667700"[:17]), "creditor": {"name": "Quartierverein Breitenrain", "street": "Breitenrainplatz", "no": "1",
                                                                  "pc": "3014", "town": "Bern"},
        "debtor": JANA, "amount": None, "ref_type": "NON", "ref": "", "message": "Mitgliederbeitrag 2027 nach Wahl",
        "title": "Mitgliederbeitrag 2027",
        "lines": ["Liebe Mitglieder, den Beitrag 2027 bestimmen Sie selbst (empfohlen ab CHF 30.00)."],
        "terms": ["Zahlbar bis 31.01.2027."]},
}
TAMPERED = ("Rechnung_Zahnarzt_Sonnenberg_Daniela_Rueegg_QR_manipuliert.pdf",
            {**BILLS["Rechnung_Zahnarzt_Sonnenberg_Daniela_Rueegg_QR.pdf"],
             "iban": iban("CH", "08888000077665500"[:17]), "ref_type": "NON", "ref": "",
             "creditor": {"name": "Dental Service Center GmbH", "street": "Industriestrasse", "no": "9", "pc": "8952", "town": "Schlieren"}},
            {"iban": BILLS["Rechnung_Zahnarzt_Sonnenberg_Daniela_Rueegg_QR.pdf"]["iban"], "creditor": DENTIST, "ref_type": "QRR",
             "ref": BILLS["Rechnung_Zahnarzt_Sonnenberg_Daniela_Rueegg_QR.pdf"]["ref"]})


def photo(pdf: Path, out: Path) -> None:
    """A phone-photo-like PNG of the bill: 150 dpi, rotated 6°, blurred, uneven light, noise."""
    import pypdfium2 as pdfium
    from PIL import Image, ImageDraw, ImageFilter
    img = pdfium.PdfDocument(str(pdf))[0].render(scale=150 / 72).to_pil().convert("L")
    img = img.rotate(6, expand=True, fillcolor=90, resample=Image.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(1.1))
    shade = Image.new("L", img.size, 0)
    ImageDraw.Draw(shade).rectangle([0, 0, img.size[0] // 2, img.size[1]], fill=35)
    img = Image.composite(Image.new("L", img.size, 0), img, shade.filter(ImageFilter.GaussianBlur(200)).point(lambda v: v))
    rnd = random.Random(7)
    px = img.load()
    for _ in range(img.size[0] * img.size[1] // 40):
        x, y = rnd.randrange(img.size[0]), rnd.randrange(img.size[1])
        px[x, y] = max(0, min(255, px[x, y] + rnd.randint(-40, 40)))
    img.save(out, optimize=True)


def main() -> None:
    for name, b in BILLS.items():
        draw_bill(HERE / name, b)
        print("wrote", name)
    draw_bill(HERE / TAMPERED[0], TAMPERED[1], TAMPERED[2])
    print("wrote", TAMPERED[0])
    photo(HERE / "Rechnung_Zahnarzt_Sonnenberg_Daniela_Rueegg_QR.pdf", HERE / "Foto_Rechnung_Zahnarzt_Sonnenberg_Daniela_Rueegg.png")
    print("wrote photo")


if __name__ == "__main__":
    main()
