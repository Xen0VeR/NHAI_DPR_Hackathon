"""Stage 2c: sheet reader (build spec section 6.4).

Reads every sheet with pandas. The header row is the first row with at least
four non empty text cells. Cell values are read, not formulas. The formula
text is kept in a second field when present. The source reference of a row is
the sheet name and the row number.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pandas as pd

from dprcheck.extract.parsers import clean
from dprcheck.ingest.pdf import SHEET_EXT


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        if v != v:
            return ""
        return str(int(v)) if v == int(v) and abs(v) < 1e15 else repr(v)
    return clean(v)


def _is_text(v) -> bool:
    return isinstance(v, str) and bool(clean(v)) and not clean(v).replace(".", "").replace(",", "").isdigit()


def find_header_row(rows: list[list], min_text: int = 4) -> int | None:
    for i, row in enumerate(rows):
        if sum(1 for v in row if _is_text(v)) >= min_text:
            return i
    return None


def _formulas(path: Path) -> dict[str, dict[tuple[int, int], str]]:
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        return {}
    try:
        from openpyxl import load_workbook
        wb = load_workbook(path, data_only=False, read_only=True)
    except Exception:
        return {}
    out: dict[str, dict] = {}
    for ws in wb.worksheets:
        cells = {}
        for r, row in enumerate(ws.iter_rows(values_only=True), start=1):
            for c, v in enumerate(row):
                if isinstance(v, str) and v.startswith("="):
                    cells[(r, c)] = v
        out[ws.title] = cells
    wb.close()
    return out


def load_sheets(path: Path) -> dict[str, list[list]]:
    ext = path.suffix.lower()
    if ext == ".csv":
        df = pd.read_csv(path, header=None, dtype=object, keep_default_na=False)
        return {path.stem: df.values.tolist()}
    frames = pd.read_excel(path, sheet_name=None, header=None, dtype=object)
    return {name: df.astype(object).where(df.notna(), None).values.tolist() for name, df in frames.items()}


def read_sheets(store, cfg, run_id: str) -> dict:
    t0 = time.perf_counter()
    n_sheets = n_tables = n_rows = 0
    for doc in store.documents():
        path = Path(doc["path"])
        if path.suffix.lower() not in SHEET_EXT:
            continue
        try:
            sheets = load_sheets(path)
        except Exception as e:
            store.insert("page", doc_id=doc["doc_id"], page_no=1, page_type="table", has_text=0,
                         route_method="sheet", route_conf=1.0, status="unread",
                         unread_reason=f"workbook could not be opened ({type(e).__name__})",
                         label=path.name, run_id=run_id)
            continue
        formulas = _formulas(path)
        for idx, (name, rows) in enumerate(sheets.items(), start=1):
            n_sheets += 1
            head = find_header_row(rows)
            status, reason = ("read", None) if head is not None else ("unread", "no header row found")
            if not any(any(v is not None and _text(v) for v in row) for row in rows):
                status, reason = "read", None     # an empty sheet holds nothing to read
            store.insert("page", doc_id=doc["doc_id"], page_no=idx, page_type="table" if rows else "blank",
                         has_text=1, route_method="sheet", route_conf=1.0, status=status,
                         unread_reason=reason, label=name, run_id=run_id,
                         stats_json=json.dumps({"rows": len(rows)}))
            if head is None:
                continue
            header = [_text(v) for v in rows[head]]
            while header and not header[-1]:
                header.pop()
            n_cols = len(header)
            fcells = formulas.get(name, {})
            out_rows = []
            for r in range(head + 1, len(rows)):
                cells = []
                for c in range(n_cols):
                    v = rows[r][c] if c < len(rows[r]) else None
                    cell = {"t": _text(v), "b": None}
                    f = fcells.get((r + 1, c))
                    if f:
                        cell["f"] = f
                    cells.append(cell)
                if any(c["t"] or c.get("f") for c in cells):
                    out_rows.append({"page": idx, "row_no": r + 1, "cells": cells})   # Excel row number
            caption = " | ".join(t for t in (_text(v) for row in rows[:head] for v in row) if t) or None
            cells_json = {"header": header, "header_page": idx, "header_bbox": [None] * n_cols,
                          "rows": out_rows, "n_cols": n_cols, "method": "sheet", "sheet": name,
                          "header_row": head + 1}
            store.insert("raw_table", doc_id=doc["doc_id"], first_page=idx, last_page=idx, table_ref=name,
                         reader="sheet", cells_json=json.dumps(cells_json, ensure_ascii=False, default=str),
                         caption=caption, run_id=run_id)
            n_tables += 1
            n_rows += len(out_rows)
    store.commit()
    store.log_stage(run_id, "read_sheets", time.perf_counter() - t0, pages=n_sheets,
                    counts={"tables": n_tables, "rows": n_rows})
    return {"sheets": n_sheets, "tables": n_tables, "rows": n_rows}
