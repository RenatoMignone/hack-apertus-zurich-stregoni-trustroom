"""Independent check of an eCH-0196 E-Steuerauszug PDF: render -> decode -> reassemble -> compare -> XSD.

Does NOT use any of our generator code. Pipeline, as a scan centre / tax software would do it
(SSK «Barcode Generierung – Technische Wegleitung» §2.5):
  1. render every page at 300 dpi with poppler's pdftoppm (honours /Rotate)
  2. decode every barcode with zxing-cpp (CODE128 page codes + PDF417 segments, payload bytes, Macro FileId/FileName)
  3. decode the PDF417 symbols a second time with pdf417decoder (PyPI, MIT, a separate C#->Python port) to obtain the
     error-corrected codewords, and parse the Macro PDF417 control block (ISO/IEC 15438 §5.10) ourselves to get the
     segment index / segment count / file id / file name
  4. order the segments by Macro segment index, concatenate, zlib-inflate, compare with the source XML (byte for
     byte and as canonical XML C14N), validate against the XSD(s)

Dev-only dependencies: zxing-cpp, pdf417decoder (+ opencv it pulls in), Pillow, lxml; poppler (pdftoppm, pdfinfo).
usage: python src/scripts/verify_ech0196_pdf.py statement.pdf source.xml [--xsd path.xsd ...] [--json]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
DEFAULT_XSD = HERE.parent / "trustroom" / "tax" / "schemas" / "ech0196" / "ech0196-2-0.xsd"


# ------------------------------------------------------------------ Macro PDF417 control block (ISO 15438 §5.10)
def _numeric(cws: list[int]) -> str:
    v = 0
    for c in cws:
        v = v * 900 + c
    return str(v)[1:]                       # numeric compaction prefixes a leading '1'


_ALPHA = "ABCDEFGHIJKLMNOPQRSTUVWXYZ "
_LOWER = "abcdefghijklmnopqrstuvwxyz "
_MIXED = "0123456789&\r\t,:#-.$/+%*=^"


def _text(cws: list[int]) -> str:
    """Text compaction (Alpha / Lower / Mixed sub-modes) - enough for IDs made of letters and digits."""
    vals = [x for c in cws for x in (c // 30, c % 30)]
    out, mode = [], "A"
    for v in vals:
        if mode == "A":
            if v < 27: out.append(_ALPHA[v])
            elif v == 27: mode = "L"
            elif v == 28: mode = "M"
        elif mode == "L":
            if v < 27: out.append(_LOWER[v])
            elif v == 28: mode = "M"
        elif mode == "M":
            if v < 26: out.append(_MIXED[v])
            elif v == 27: mode = "L"
            elif v == 28: mode = "A"
    return "".join(out)


def _bytes(cws: list[int], six: bool) -> bytes:
    out = bytearray()
    i = 0
    while i < len(cws):
        grp = cws[i:i + 5]
        if len(grp) == 5 and (six or i + 5 < len(cws)):
            v = 0
            for c in grp:
                v = v * 900 + c
            out += v.to_bytes(6, "big")
            i += 5
        else:
            out += bytes(grp)
            i += len(grp)
    return bytes(out)


def parse_symbol(codewords: list[int]) -> dict:
    """codewords = [length descriptor, data..., (EC words ignored)]. Returns payload + macro fields."""
    n = codewords[0]
    data = codewords[1:n]
    if 928 not in data:
        raise ValueError("no Macro PDF417 control block (928)")
    m = data.index(928)
    body, ctrl = data[:m], data[m + 1:]
    while body and body[-1] == 900:          # pad codewords before the control block
        body.pop()
    payload = b""
    if body:
        latch, words = body[0], body[1:]
        if latch not in (901, 924):
            raise ValueError(f"payload not in byte compaction (latch {latch})")
        payload = _bytes(words, latch == 924)
    seg_index = int(_numeric(ctrl[:2]))
    rest = ctrl[2:]
    k = 0
    while k < len(rest) and rest[k] not in (922, 923):
        k += 1
    file_id, rest = rest[:k], rest[k:]
    fields, last = {}, False
    i = 0
    while i < len(rest):
        if rest[i] == 922:
            last = True
            i += 1
        elif rest[i] == 923:
            fid = rest[i + 1]
            j = i + 2
            while j < len(rest) and rest[j] not in (922, 923):
                j += 1
            val = rest[i + 2:j]
            fields[fid] = _text(val) if fid in (0, 3, 4) else int(_numeric(val))
            i = j
        else:
            raise ValueError(f"unexpected codeword {rest[i]} in control block")
    return {"payload": payload, "segment_index": seg_index, "file_id": file_id, "file_name": fields.get(0),
            "segment_count": fields.get(1), "last": last}


def pdf417decoder_symbols(img: Image.Image) -> list[dict]:
    """Second, independent decoder: grab the error-corrected codewords of every PDF417 symbol."""
    from pdf417decoder import PDF417Decoder

    class _Grab(PDF417Decoder):
        def codewords_to_data(self):                 # noqa: D401 — stop before its own (non-macro) data parser
            self.barcode_binary_data = bytearray()
            self._grabbed.append({"codewords": list(self.codewords), "rows": self.data_rows, "cols": self.data_columns,
                                  "ec_words": self.error_correction_length})
            return True

    out = []
    for angle in (90, 0, 270, 180):                 # the decoder only looks for horizontal symbols
        d = _Grab(img.rotate(angle, expand=True))
        d._grabbed = []
        d.decode()
        if d._grabbed:
            for g in d._grabbed:
                g.update(parse_symbol(g["codewords"]))
            out = d._grabbed
            break
    return out


# ------------------------------------------------------------------ main
def verify(pdf: Path, source_xml: Path, xsds: list[Path]) -> dict:
    import zxingcpp
    from lxml import etree

    info = subprocess.run(["pdfinfo", "-f", "1", "-l", "999", str(pdf)], capture_output=True, text=True).stdout
    rot = {int(p): int(r) for p, r in re.findall(r"Page\s+(\d+) rot:\s+(\d+)", info)}
    report = {"pdf": str(pdf), "pages": [], "ok": True}
    segments = []
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(["pdftoppm", "-r", "300", "-png", str(pdf), f"{td}/p"], check=True)
        pngs = sorted(Path(td).glob("p-*.png"), key=lambda p: int(p.stem.split("-")[1]))
        for n, png in enumerate(pngs, 1):
            img = Image.open(png).convert("L")
            zx = zxingcpp.read_barcodes(img, formats=zxingcpp.BarcodeFormat.PDF417 | zxingcpp.BarcodeFormat.Code128)
            codes = [b.text for b in zx if b.format == zxingcpp.BarcodeFormat.Code128]
            zx417 = [b for b in zx if b.format == zxingcpp.BarcodeFormat.PDF417]
            alt = pdf417decoder_symbols(img) if zx417 else []
            page = {"page": n, "rotate": rot.get(n), "image_px": list(img.size), "code128": codes,
                    "pdf417_zxing": len(zx417), "pdf417_pdf417decoder": len(alt), "problems": []}
            if len(codes) != 1 or not re.fullmatch(r"\d{16}", codes[0]):
                page["problems"].append(f"expected exactly one 16-digit CODE128, got {codes}")
            else:
                c = codes[0]
                page["code128_fields"] = {"form": c[:3], "version": c[3:5], "org": c[5:10], "page": int(c[10:13]),
                                          "barcode_sheet": c[13], "orientation": c[14], "pos_id": c[15]}
                if c[:3] != "196" or int(c[10:13]) != n or c[13] != ("1" if zx417 else "0"):
                    page["problems"].append(f"page code {c} inconsistent with page {n} / barcode sheet {bool(zx417)}")
            zx_payloads = sorted(bytes(b.bytes) for b in zx417)
            alt_payloads = sorted(a["payload"] for a in alt)
            if zx417 and zx_payloads != alt_payloads:
                page["problems"].append("zxing-cpp and pdf417decoder disagree on the segment payloads")
            for a in alt:
                if (a["rows"], a["cols"], a["ec_words"]) != (35, 13, 32):
                    page["problems"].append(f"symbol size {a['rows']}x{a['cols']} EC{a['ec_words']} != 35x13 EC32 (level 4)")
                segments.append({**{k: a[k] for k in ("segment_index", "segment_count", "file_id", "file_name", "last")},
                                 "payload": a["payload"], "page": n})
            page["segments"] = [{"index": a["segment_index"], "of": a["segment_count"], "bytes": len(a["payload"]),
                                 "last": a["last"]} for a in alt]
            page["zxing_macro"] = [b.extra for b in zx417][:1]
            report["ok"] &= not page["problems"]
            report["pages"].append(page)

    segments.sort(key=lambda s: s["segment_index"])
    idx = [s["segment_index"] for s in segments]
    count = {s["segment_count"] for s in segments}
    ids = {(tuple(s["file_id"]), s["file_name"]) for s in segments}
    asm = {"segments_found": len(segments), "indices": idx, "declared_count": sorted(count),
           "file_id/name": [list(x) for x in ids], "last_flag_on": [s["segment_index"] for s in segments if s["last"]]}
    good = (idx == list(range(len(idx))) and count == {len(idx)} and len(ids) == 1
            and asm["last_flag_on"] == [len(idx) - 1])
    src = source_xml.read_bytes()
    try:
        xml = zlib.decompress(b"".join(s["payload"] for s in segments))
        asm["inflated_bytes"] = len(xml)
        asm["byte_identical"] = xml == src
        c14n = lambda b: etree.tostring(etree.fromstring(b), method="c14n")  # noqa: E731
        asm["c14n_identical"] = c14n(xml) == c14n(src)
        asm["xsd"] = {}
        for x in xsds:
            schema = etree.XMLSchema(etree.parse(str(x)))
            ok = schema.validate(etree.fromstring(xml))
            asm["xsd"][x.name] = "valid" if ok else "INVALID: " + "; ".join(e.message for e in list(schema.error_log)[:3])
            good &= ok
        good &= asm["byte_identical"]
        asm["file_name_equals_taxStatement_id"] = etree.fromstring(xml).get("id") == next(iter(ids))[1]
        good &= asm["file_name_equals_taxStatement_id"]
    except zlib.error as e:
        asm["inflate_error"] = str(e)
        good = False
    report["assembly"] = asm
    report["ok"] = bool(report["ok"] and good)
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf", type=Path)
    ap.add_argument("source_xml", type=Path)
    ap.add_argument("--xsd", type=Path, action="append")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = verify(a.pdf, a.source_xml, a.xsd or [DEFAULT_XSD])
    if a.json:
        print(json.dumps(r, indent=1, default=str))
    else:
        for p in r["pages"]:
            print(f"page {p['page']} rot={p['rotate']} code128={p['code128']} pdf417: zxing={p['pdf417_zxing']} "
                  f"pdf417decoder={p['pdf417_pdf417decoder']} segments={p['segments']} problems={p['problems'] or 'none'}")
        print("assembly:", json.dumps(r["assembly"], default=str))
        print("RESULT:", "OK" if r["ok"] else "FAILED")
    sys.exit(0 if r["ok"] else 1)


if __name__ == "__main__":
    main()
