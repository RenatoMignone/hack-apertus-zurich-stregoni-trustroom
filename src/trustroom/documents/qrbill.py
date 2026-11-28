"""Swiss QR-bill: find the QR code on an uploaded invoice (PDF or photo), decode it and parse the payload.

Payload per the Swiss Implementation Guidelines for the QR-bill (Swiss Payment Standards, v2.x): «SPC» header,
IBAN / QR-IBAN, creditor, amount (may be empty), currency, debtor (optional), reference type QRR / SCOR / NON with
the reference, unstructured message, «EPD» trailer, billing information. IBAN checksum (mod 97), QR reference
(mod 10 recursive) and creditor reference (ISO 11649) are validated; anything invalid is listed in «errors».

The payload is UNTRUSTED data printed by whoever made the invoice: its text never becomes an instruction. Only the
validated IBAN, amount, currency and reference prefill the payment proposal form; nothing is ever executed.
"""

from __future__ import annotations

import re
import threading
from io import BytesIO

MAX_PAGES = 4          # a QR bill's payment part is on the first pages
DPI = (200, 300)       # rendered again at the higher resolution if nothing is found
_LOCK = threading.Lock()   # PDFium is not thread-safe: one decode at a time (uploads run it in a worker thread)
FIELD_MAX = 140        # longest field the guidelines allow (billing info); anything longer is cut


# ------------------------------------------------------------------------------------------- validators
def iban_valid(iban: str) -> bool:
    s = re.sub(r"\s+", "", iban or "").upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[0-9A-Z]{11,30}", s):
        return False
    n = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(n) % 97 == 1


def is_qr_iban(iban: str) -> bool:
    """QR-IBAN: a CH/LI IBAN whose institution ID (positions 5-9) is 30000-31999."""
    s = re.sub(r"\s+", "", iban or "").upper()
    return len(s) == 21 and s[:2] in ("CH", "LI") and 30000 <= int(s[4:9]) <= 31999 if s[4:9].isdigit() else False


_MOD10 = [0, 9, 4, 6, 8, 2, 7, 1, 3, 5]


def mod10_check(digits: str) -> int:
    carry = 0
    for ch in digits:
        carry = _MOD10[(carry + int(ch)) % 10]
    return (10 - carry) % 10


def qrr_valid(ref: str) -> bool:
    s = re.sub(r"\s+", "", ref or "")
    return bool(re.fullmatch(r"\d{27}", s)) and mod10_check(s[:26]) == int(s[26])


def scor_valid(ref: str) -> bool:
    """ISO 11649 creditor reference: RF + 2 check digits + 1-21 alphanumerics, mod 97 == 1."""
    s = re.sub(r"\s+", "", ref or "").upper()
    if not re.fullmatch(r"RF\d{2}[0-9A-Z]{1,21}", s):
        return False
    return int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


def fmt_iban(iban: str) -> str:
    s = re.sub(r"\s+", "", iban or "").upper()
    return " ".join(s[i:i + 4] for i in range(0, len(s), 4))


def fmt_ref(ref_type: str, ref: str) -> str:
    s = re.sub(r"\s+", "", ref or "")
    if ref_type == "QRR":   # 2 + groups of 5, as printed on the payment part
        return (s[:2] + " " + " ".join(s[i:i + 5] for i in range(2, len(s), 5))).strip()
    return " ".join(s[i:i + 4] for i in range(0, len(s), 4))


# ------------------------------------------------------------------------------------------- parse
def _clean(x: str) -> str:
    # untrusted text: no control characters, no markup, bounded length
    x = re.sub(r"[\x00-\x1f\x7f<>`]", " ", x or "")
    return re.sub(r"\s+", " ", x).strip()[:FIELD_MAX]


def _address(f: list[str], i: int) -> dict | None:
    typ, name, l1, l2, pc, town, ctry = (_clean(v) for v in f[i:i + 7])
    if not name:
        return None
    if typ == "K":   # combined: line 1 street, line 2 «postcode town»
        return {"name": name, "street": l1, "line2": l2, "country": ctry,
                "text": ", ".join(x for x in (name, l1, l2) if x)}
    street = " ".join(x for x in (l1, l2) if x)
    place = " ".join(x for x in (pc, town) if x)
    return {"name": name, "street": street, "postcode": pc, "town": town, "country": ctry,
            "text": ", ".join(x for x in (name, street, place) if x)}


def parse(payload: str) -> dict | None:
    """The QR-bill fields of an «SPC» payload, with a list of validation errors (empty = valid). None if not a QR bill."""
    if not isinstance(payload, str) or not payload.lstrip("﻿").startswith("SPC"):
        return None
    f = payload.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    errors: list[str] = []
    if len(f) < 31:
        f += [""] * (31 - len(f))
        errors.append("payload too short")
    if len(payload) > 997:
        errors.append("payload longer than 997 characters")
    version = f[1].strip()
    if not re.fullmatch(r"02\d\d", version):
        errors.append(f"unsupported version {version[:8]!r}")
    if f[2].strip() != "1":
        errors.append("coding type is not 1")
    iban = re.sub(r"\s+", "", f[3]).upper()
    if iban[:2] not in ("CH", "LI") or len(iban) != 21:
        errors.append("IBAN is not a Swiss/Liechtenstein IBAN")
    if not iban_valid(iban):
        errors.append("IBAN check digits are wrong")
    qr_iban = is_qr_iban(iban)
    creditor = _address(f, 4)
    if not creditor:
        errors.append("creditor name missing")
    amt_raw = f[18].strip()
    amount = None
    if amt_raw:
        a_ = amt_raw.replace("'", "").replace("’", "").replace(" ", "").replace(",", ".")
        # the standard asks for «1234.50», but real bills also carry «1234.5», «1234» or «0.00» (= amount to be filled in)
        if re.fullmatch(r"\d{1,9}(\.\d{1,2})?", a_) and float(a_) <= 999_999_999.99:
            amount = round(float(a_), 2) if float(a_) >= 0.01 else None
        else:
            errors.append("amount is not valid")
    currency = f[19].strip().upper()
    if currency not in ("CHF", "EUR"):
        errors.append("currency is not CHF or EUR")
    debtor = _address(f, 20)
    ref_type = f[27].strip().upper()
    ref = re.sub(r"\s+", "", f[28])
    if ref_type == "QRR":
        if not qr_iban:
            errors.append("QR reference requires a QR-IBAN")
        if not qrr_valid(ref):
            errors.append("QR reference check digit is wrong")
    elif ref_type == "SCOR":
        if qr_iban:
            errors.append("QR-IBAN requires a QR reference")
        if not scor_valid(ref):
            errors.append("creditor reference (ISO 11649) check digits are wrong")
    elif ref_type == "NON":
        if qr_iban:
            errors.append("QR-IBAN requires a QR reference")
        if ref:
            errors.append("reference given with reference type NON")
    else:
        errors.append("unknown reference type")
    if f[30].strip() != "EPD":
        errors.append("trailer EPD missing")
    return {"iban": iban, "qr_iban": qr_iban, "creditor": creditor, "amount": amount, "currency": currency,
            "debtor": debtor, "reference_type": ref_type, "reference": ref or None, "message": _clean(f[29]) or None,
            "billing_info": _clean(f[31]) if len(f) > 31 else None, "version": version, "valid": not errors, "errors": errors}


# ------------------------------------------------------------------------------------------- decode
def _images(content: bytes, content_type: str, dpi: int):
    from PIL import Image, ImageOps
    if content_type == "application/pdf":
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(content)
        try:
            for i in range(min(len(pdf), MAX_PAGES)):
                yield pdf[i].render(scale=dpi / 72, grayscale=True).to_pil()
        finally:
            pdf.close()
    else:
        img = Image.open(BytesIO(content))
        img = ImageOps.exif_transpose(img)
        img.thumbnail((4000, 4000))
        yield img.convert("L")


def _codes(img) -> list[str]:
    import zxingcpp
    out = []
    for b in zxingcpp.read_barcodes(img, formats=zxingcpp.BarcodeFormat.QRCode, try_rotate=True, try_downscale=True):
        if b.text:
            out.append(b.text)
    return out


def decode(content: bytes, content_type: str) -> list[str]:
    """Texts of the QR codes on the document whose payload starts with «SPC» (first pages of a PDF, or the image)."""
    found: list[str] = []
    for dpi in (DPI if content_type == "application/pdf" else (0,)):
        try:
            for img in _images(content, content_type, dpi):
                found += [t for t in _codes(img) if t.lstrip("﻿").startswith("SPC")]
                if not found and content_type != "application/pdf":
                    from PIL import ImageFilter   # phone photo: sharpen once
                    found += [t for t in _codes(img.filter(ImageFilter.SHARPEN)) if t.lstrip("﻿").startswith("SPC")]
        except Exception as exc:   # an unreadable file is just «no QR bill»: the OCR text still answers
            print(f"qrbill decode error: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        if found:
            break
    return list(dict.fromkeys(found))


def read(content: bytes, content_type: str) -> dict | None:
    """The parsed QR bill of a document (the first valid one, else the first found), or None."""
    with _LOCK:
        texts = decode(content, content_type)
    parsed = [p for t in texts if (p := parse(t))]
    if not parsed:
        return None
    return next((p for p in parsed if p["valid"]), parsed[0])


# ------------------------------------------------------------------------------------------- QR vs printed text
def _fold(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _near(a: str, b: str) -> bool:
    """Same word up to one OCR error (one substitution, insertion or deletion)."""
    if abs(len(a) - len(b)) > 1 or min(len(a), len(b)) < 5:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    s, l = sorted((a, b), key=len)
    return any(l[:i] + l[i + 1:] == s for i in range(len(l)))


def mismatch(qr: dict, text: str) -> list[str]:
    """What the QR code says differently from the printed text of the same document: «iban», «creditor», «amount».
    A tampered invoice (a sticker over the QR code, an edited PDF) shows up as a different IBAN or payee."""
    from .ask import IBAN_RX
    out = []
    t = text or ""
    # only printed IBANs with valid check digits count: an OCR misread of a photo is not a different account
    printed = {x for m in IBAN_RX.finditer(t) if iban_valid(x := re.sub(r"\s+", "", m.group(0)).upper())}
    if printed and qr.get("iban") not in printed:
        out.append("iban")
    name = _fold((qr.get("creditor") or {}).get("name") or "")
    words = [w for w in name.split() if len(w) >= 4] or name.split()
    folded = set(_fold(t).split())
    # the payee is compared only when the OCR read enough of the bill (a blurred photo can yield a few words only)
    if (printed or len(t) >= 400) and words and not any(w in folded or any(_near(w, v) for v in folded) for w in words):
        out.append("creditor")
    if qr.get("amount"):
        amounts = {float(re.sub(r"[’' ]", "", a)) for a in re.findall(r"(?<![\d.])(\d{1,3}(?:[’' ]?\d{3})*\.\d{2})(?![\d])", t)}
        if amounts and qr["amount"] not in amounts:
            out.append("amount")
    return out
