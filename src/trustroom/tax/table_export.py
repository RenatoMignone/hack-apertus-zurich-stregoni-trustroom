"""Excel (.xlsx) and CSV export of a result block (table, bar/line/donut chart, bills, tax dossier items, lists).

  POST /api/export {context, block: {title, spec}, format: "xlsx"|"csv", conversation_id?}
       -> {document_id, filename, download_url, stored_in_ebanking, rows}

The file is built in code from the block's computed rows (spec.rows / spec.data, produced by the tools), never from
model text. Booking details (date, payee, amount) for the «Bookings» sheet come from the customer's own ledger loaded
with the customer's token; booking ids that are not in that ledger are dropped, so the file can only ever describe the
customer's own data. The file is stored in the bank's /documents and listed in the archive like the tax PDFs.
"""

from __future__ import annotations

import csv
import datetime as dt
import re
from io import BytesIO, StringIO

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from trustroom.banking.ledger import Ledger
from .export import _archive, _ledger, _store

router = APIRouter(prefix="/api", tags=["table-export"])

MAX_ROWS = 5000
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CT = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "csv": "text/csv; charset=utf-8"}


class TableExportRequest(BaseModel):
    context: dict
    block_id: str | None = None   # preferred: the result block is read back from this customer's conversation history
    block: dict | None = None     # fallback (dashboard cards without a stored block): the rendered spec
    format: str = "xlsx"
    conversation_id: int | None = None


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return None


def table_rows(block: dict) -> tuple[str, str, list[dict], list[dict]]:
    """(title, period, columns[{key,label,format}], rows[{key: value, _booking_ids}]) from a table or chart block."""
    spec = block.get("spec") or {}
    title = str(block.get("title") or spec.get("title") or "TrustRoom export")[:120]
    period = str(spec.get("subtitle") or spec.get("period") or "")[:200]
    if spec.get("columns") and isinstance(spec.get("rows"), list):
        cols = [{"key": str(c.get("key")), "label": str(c.get("label") or c.get("key")), "format": c.get("format") or ""}
                for c in spec["columns"] if isinstance(c, dict) and c.get("key")]
        rows = [r for r in spec["rows"] if isinstance(r, dict)][:MAX_ROWS]
        return title, period, cols, rows
    data = spec.get("data")
    if isinstance(data, list):
        data = [d for d in data if isinstance(d, dict)][:MAX_ROWS]
        has_series = any(d.get("series") for d in data)
        cols = [{"key": "label", "label": "Label", "format": "date" if all(_DATE.match(str(d.get("label", ""))) for d in data) and data else ""}]
        if has_series:
            cols.append({"key": "series", "label": "Series", "format": ""})
        cols.append({"key": "value", "label": f"Amount ({spec.get('currency') or 'CHF'})", "format": "currency"})
        rows = [{"label": d.get("label"), "series": d.get("series", ""), "value": d.get("value"),
                 "_booking_ids": d.get("booking_ids") or []} for d in data]
        return title, period, cols, rows
    raise HTTPException(400, "this block has no table or chart data to export")


def _cell(row: dict, col: dict):
    v = row.get(col["key"])
    if col["format"] in ("currency", "number", "percent"):
        n = _num(v)
        return n if n is not None else ("" if v is None else str(v))
    if col["format"] == "date" or (isinstance(v, str) and _DATE.match(v)):
        try:
            return dt.date.fromisoformat(v)
        except (TypeError, ValueError):
            pass
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return "" if v is None else str(v)


def booking_lines(led: Ledger, rows: list[dict], cols: list[dict]) -> list[tuple]:
    """(row label, booking id, date, payee, text, amount) for every booking behind a row — only the customer's own."""
    by_id: dict[str, object] = {}
    for e in led.entries:
        by_id.setdefault(e.id, e)
        for i in e.link_ids:
            by_id.setdefault(i, e)
    first = cols[0]["key"] if cols else "label"
    out = []
    for r in rows:
        lab = r.get(first)
        if r.get("series"):
            lab = f"{lab} · {r['series']}"
        for bid in (r.get("_booking_ids") or [])[:500]:
            e = by_id.get(str(bid))
            if e is None:
                continue                       # not the customer's booking: never exported
            out.append((str(lab), str(bid), dt.date.fromisoformat(e.date[:10]), e.counterparty, e.text, float(e.amount)))
    return out


def _source(led: Ledger) -> str:
    name = " ".join(x for x in (led.customer.get("first_name"), led.customer.get("last_name")) if x)
    return (f"Source: TrustRoom – computed from the customer's own bank data ({name}). "
            f"Generated {dt.date.today().strftime('%d.%m.%Y')}. Working aid, please check.")


def build_xlsx(led: Ledger, block: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    title, period, cols, rows = table_rows(block)
    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append([title]); ws["A1"].font = Font(bold=True, size=13)
    ws.append([period])
    ws.append([f"Generated {dt.date.today().strftime('%d.%m.%Y')} · TrustRoom export format 1"])
    ws.append([c["label"] for c in cols])
    for c in ws[4]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([_cell(r, c) for c in cols])
        for j, c in enumerate(cols, start=1):
            cell = ws.cell(row=ws.max_row, column=j)
            if c["format"] == "currency" and isinstance(cell.value, float):
                cell.number_format = "#,##0.00"
            elif isinstance(cell.value, dt.date):
                cell.number_format = "DD.MM.YYYY"
    for j, c in enumerate(cols, start=1):
        ws.column_dimensions[ws.cell(row=4, column=j).column_letter].width = max(12, min(45, len(c["label"]) + 6))
    bk = wb.create_sheet("Bookings")
    bk.append(["Row", "Booking ID", "Date", "Payee", "Text", "Amount (CHF)"])
    for c in bk[1]:
        c.font = Font(bold=True)
    for line in booking_lines(led, rows, cols):
        bk.append(list(line))
        bk.cell(row=bk.max_row, column=3).number_format = "DD.MM.YYYY"
        bk.cell(row=bk.max_row, column=6).number_format = "#,##0.00"
    for col, w in zip("ABCDEF", (30, 22, 12, 30, 40, 14)):
        bk.column_dimensions[col].width = w
    chk = wb.create_sheet("Checks")
    chk.append(["Column", "Total of the rows", "Rows"])
    for c in chk[1]:
        c.font = Font(bold=True)
    for j, c in enumerate(cols, start=1):
        if c["format"] == "currency":
            vals = [v for v in (_num(r.get(c["key"])) for r in rows) if v is not None]
            letter = ws.cell(row=4, column=j).column_letter
            chk.append([c["label"], round(sum(vals), 2), len(rows)])
            chk.cell(row=chk.max_row, column=2).number_format = "#,##0.00"
            chk.append([f"{c['label']} (formula on the Data sheet)", f"=SUM(Data!{letter}5:{letter}{4 + len(rows)})", ""])
            chk.cell(row=chk.max_row, column=2).number_format = "#,##0.00"
    src = wb.create_sheet("Source")
    src.append([_source(led)])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _csv_val(v) -> str:
    if isinstance(v, float):
        return f"{v:.2f}"
    if isinstance(v, dt.date):
        return v.strftime("%d.%m.%Y")
    return re.sub(r"\s*[\r\n]+\s*", " / ", str(v))


def build_csv(led: Ledger, block: dict) -> bytes:
    title, period, cols, rows = table_rows(block)
    s = StringIO()
    w = csv.writer(s, delimiter=";", lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    w.writerow([c["label"] for c in cols])
    for r in rows:
        w.writerow([_csv_val(_cell(r, c)) for c in cols])
    return ("﻿" + s.getvalue()).encode("utf-8")


def _filename(title: str, fmt: str) -> str:
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", title).strip("_")[:60] or "TrustRoom_export"
    return f"{base}_{dt.date.today().isoformat()}.{fmt}"


@router.post("/export")
async def export_block(req: TableExportRequest):
    fmt = (req.format or "xlsx").lower()
    if fmt not in CT:
        raise HTTPException(400, "format must be xlsx or csv")
    token, led = await _ledger(req.context)
    block = None
    if req.block_id:
        from trustroom.persistence import store
        block = store.result_block(store._cid(led), req.block_id)   # customer-scoped: another customer's id finds nothing
        if not block:
            raise HTTPException(404, "result not found")
    block = block or req.block
    if not isinstance(block, dict):
        raise HTTPException(400, "block_id or block required")
    data = build_xlsx(led, block) if fmt == "xlsx" else build_csv(led, block)
    title, _p, _c, rows = table_rows(block)
    filename = _filename(title, fmt)
    stored = await _store(token, data, filename, CT[fmt].split(";")[0], f"TrustRoom export: {title} ({fmt.upper()})")
    _archive(led, stored, "table_export", f"{title} ({fmt.upper()})", led.today.year, len(data), req.conversation_id,
             CT[fmt].split(";")[0])
    return {**stored, "download_url": f"/api/tax/file/{stored['document_id']}", "rows": len(rows),
            "size_bytes": stored.get("size_bytes") or len(data)}
