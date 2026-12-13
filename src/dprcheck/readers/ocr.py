"""Stage 2b: OCR of scanned table pages (build spec section 6.3).

A scanned page is rendered at 300 dpi and read by the OCR model in table mode.
The result is validated with Pydantic. A result that fails validation is
retried once and then the page is stored as unread. Unread pages are never
dropped in silence: rule K05 reports them.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from pydantic import BaseModel, ValidationError, field_validator

from dprcheck.extract.parsers import clean
from dprcheck.ingest.pdf import PDF_EXT, render_page


class OcrTable(BaseModel):
    rows: list[list[str]]

    @field_validator("rows")
    @classmethod
    def _shape(cls, rows):
        rows = [[clean(c) for c in r] for r in rows]
        rows = [r for r in rows if any(r)]
        if len(rows) < 2:
            raise ValueError("fewer than two rows")
        n = max(len(r) for r in rows)
        if n < 2:
            raise ValueError("fewer than two columns")
        ragged = sum(1 for r in rows if len(r) != n)
        if ragged > len(rows) // 2:
            raise ValueError("rows have different column counts")
        return [r + [""] * (n - len(r)) for r in rows]


def read_scans(store, cfg, run_id: str, models=None) -> dict:
    """Read scanned text and table pages, and settle the status of every other page."""
    rcfg = cfg.settings["reader"]
    unclear = cfg.settings["router"]["unclear_below"]
    ocr = getattr(models, "ocr", None) if models is not None else None
    cache_dir = cfg.path("cache")
    t0 = time.perf_counter()
    n_scan = n_read = 0
    for doc in store.documents():
        path = Path(doc["path"])
        if path.suffix.lower() not in PDF_EXT:
            continue
        for p in store.pages(doc["doc_id"]):
            if p["status"] is not None:
                continue
            ptype = p["page_type"]
            if ptype in ("text", "table") and not p["has_text"]:
                n_scan += 1
                if ocr is None:
                    store.set_page_status(doc["doc_id"], p["page_no"], "unread",
                                          "scanned page and no OCR model is loaded")
                    continue
                img = render_page(path, p["page_no"], rcfg["ocr_dpi"], cache_dir, sha=doc["sha256"])
                table, err = None, None
                for _attempt in range(2):
                    try:
                        table = OcrTable(rows=ocr.table(str(img)))
                        break
                    except (ValidationError, Exception) as e:
                        table, err = None, f"{type(e).__name__}"
                if table is None:
                    store.set_page_status(doc["doc_id"], p["page_no"], "unread", f"OCR gave no valid table ({err})")
                    continue
                header, body = table.rows[0], table.rows[1:]
                rows = [{"page": p["page_no"], "row_no": i, "cells": [{"t": c, "b": None} for c in r]}
                        for i, r in enumerate(body, start=1)]
                cells_json = {"header": header, "header_page": p["page_no"], "header_bbox": [None] * len(header),
                              "rows": rows, "n_cols": len(header), "method": "ocr"}
                store.insert("raw_table", doc_id=doc["doc_id"], first_page=p["page_no"], last_page=p["page_no"],
                             table_ref=f"p{p['page_no']}-t1", reader=ocr.name,
                             cells_json=json.dumps(cells_json, ensure_ascii=False),
                             reader_conf=getattr(ocr, "last_confidence", None), run_id=run_id)
                store.set_page_status(doc["doc_id"], p["page_no"], "read")
                n_read += 1
            elif ptype in ("map", "photo", "blank"):
                # nothing to extract; an uncertain type is reported so that no table hides here
                if p["route_method"] == "heuristic" and (p["route_conf"] or 0) < unclear:
                    store.set_page_status(doc["doc_id"], p["page_no"], "unread",
                                          f"page type '{ptype}' is uncertain and was not confirmed by a vision model")
                else:
                    store.set_page_status(doc["doc_id"], p["page_no"], "read")
            else:
                store.set_page_status(doc["doc_id"], p["page_no"], "unread", "no reader handled this page")
    store.commit()
    store.log_stage(run_id, "read_scans", time.perf_counter() - t0, pages=n_scan, counts={"read": n_read})
    return {"scanned_pages": n_scan, "read": n_read}
