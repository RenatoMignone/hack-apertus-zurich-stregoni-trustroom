"""Write the eCH-0196 XML and the barcode PDF (same bytes) for demo users, e.g.
   python src/scripts/make_ech0196_demo.py 2025 marco:marco2026 jana:jana2026 --out ~/hack-apertus/out-taxexport
Talks to the banking API (BANKING_API_URL, default http://localhost:8000/api); stores nothing in the e-banking."""
import argparse
import asyncio
import os
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from trustroom.banking.ledger import BANKING_API_URL, ledger_for  # noqa: E402
from trustroom.tax import export as tax_export  # noqa: E402
from trustroom.tax.ech0196_pdf import build_ech0196_pdf  # noqa: E402


async def one(user: str, pw: str, year: int, out: Path):
    async with httpx.AsyncClient(base_url=BANKING_API_URL, timeout=30) as h:
        r = await h.post("/auth/login", json={"username": user, "password": pw})
        r.raise_for_status()
        tok = r.json()["token"]
    led = await ledger_for(tok, None)
    xml, info = await tax_export.build_ech0196(tok, led, year)
    c = led.customer
    a = c.get("address") or {}
    pdf, binfo = build_ech0196_pdf(xml, {"customer_name": f"{c.get('first_name', '')} {c.get('last_name', '')}".strip(),
                                         "address": ", ".join(x for x in (a.get("street"), f"{a.get('zip', '')} {a.get('city', '')}".strip()) if x),
                                         "bank_name": tax_export.BANK_NAME})
    stem = f"eSteuerauszug_{year}_{user}_Vorschau_Entwurf_PDF417"
    (out / f"{stem}.xml").write_bytes(xml)
    (out / f"{stem}.pdf").write_bytes(pdf)
    print(f"{user}: {stem}.pdf  pages={binfo['pages']} barcodes={binfo['barcodes']} id={binfo['file_name']} "
          f"xml={len(xml)}B zlib={binfo['compressed_bytes']}B  {info['validation']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("year", type=int)
    ap.add_argument("users", nargs="+", help="user:password")
    ap.add_argument("--out", type=Path, default=Path(os.path.expanduser("~/hack-apertus/out-taxexport")))
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    for u in a.users:
        user, pw = u.split(":", 1)
        asyncio.run(one(user, pw, a.year, a.out))


if __name__ == "__main__":
    main()
