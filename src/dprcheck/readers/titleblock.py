"""Title block reader for drawing pages (build spec section 6.3).

Only the title block is read, never the body of a drawing. A drawing with a
text layer is read from that layer: the labels of the vocabulary file
(DRG. NO., TITLE, REV) are located and the value next to or below each label is
taken. A drawing without a text layer goes to the OCR model in schema mode.
A title block that cannot be read leaves the page unread.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Optional

import pymupdf as fitz
from pydantic import BaseModel, ValidationError, field_validator

from dprcheck.config import norm_key
from dprcheck.extract.parsers import clean
from dprcheck.ingest.pdf import PDF_EXT, display_rect, render_page

TITLE_BLOCK_SCHEMA = {
    "drawing_no": "drawing number exactly as printed in the title block",
    "title": "drawing title exactly as printed",
    "revision": "revision mark, for example R0",
}


class TitleBlock(BaseModel):
    drawing_no: Optional[str] = None
    title: Optional[str] = None
    revision: Optional[str] = None

    @field_validator("*", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        if v is None:
            return None
        if not isinstance(v, (str, int, float)):
            raise ValueError("a title block field must be text")
        s = clean(v)
        return s or None

    def usable(self) -> bool:
        return bool(self.drawing_no or self.title)


def _lines(page, clip: fitz.Rect | None = None) -> list[dict]:
    out = []
    data = page.get_text("dict")
    for block in data.get("blocks", []):
        for line in block.get("lines", []):
            text = clean("".join(s["text"] for s in line.get("spans", [])))
            if not text:
                continue
            box = display_rect(page, line["bbox"])
            if clip is not None:
                cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                if not (clip.x0 <= cx <= clip.x1 and clip.y0 <= cy <= clip.y1):
                    continue
            out.append({"t": text, "b": box})
    out.sort(key=lambda ln: (ln["b"][1], ln["b"][0]))
    return out


def _label_of(text: str, labels: dict[str, list[str]]) -> tuple[str, str] | None:
    """Return (field, rest of the line) when the line starts with a title block label."""
    key = norm_key(text)
    best = None
    for fld, aliases in labels.items():
        for a in aliases:
            ak = norm_key(a)
            if key == ak or key.startswith(ak + " "):
                if best is None or len(ak) > len(best[2]):
                    best = (fld, a, ak)
    if not best:
        return None
    # cut the label off the original text: drop as many leading words as the alias has
    n_words = len(best[2].split())
    parts = re.split(r"[:\-]\s*", text, maxsplit=1)
    if len(parts) == 2 and len(norm_key(parts[0]).split()) <= n_words + 1:
        return best[0], clean(parts[1])
    words = text.split()
    rest = " ".join(words[n_words:]) if len(norm_key(" ".join(words[:n_words])).split()) >= n_words else ""
    return best[0], clean(rest.lstrip(":.- "))


def read_title_block_native(page, region: fitz.Rect, labels: dict[str, list[str]]) -> dict:
    """Return {field: {"t": text, "b": bbox}} read from the text layer."""
    lines = _lines(page, clip=region)
    any_label = {k: v for k, v in labels.items()}
    generic = re.compile(r"^[A-Z][A-Za-z .]{1,18}:\s*$")
    found: dict[str, dict] = {}
    for i, ln in enumerate(lines):
        hit = _label_of(ln["t"], any_label)
        if not hit or hit[0] in found:
            continue
        fld, rest = hit
        if rest:
            found[fld] = {"t": rest, "b": ln["b"]}
            continue
        # value on the line or lines below the label, in the same cell
        lx0, ly0, lx1, ly1 = ln["b"]
        height = max(ly1 - ly0, 6.0)
        texts, box, last_y = [], None, ly1
        for nxt in lines[i + 1:]:
            nx0, ny0, nx1, ny1 = nxt["b"]
            if ny0 < ly1 - 1 or abs(nx0 - lx0) > 25:
                continue
            if ny0 - last_y > 2.2 * max(height, ny1 - ny0):
                break
            if _label_of(nxt["t"], any_label) or generic.match(nxt["t"]):
                break
            texts.append(nxt["t"])
            box = nxt["b"] if box is None else [min(box[0], nx0), min(box[1], ny0), max(box[2], nx1), max(box[3], ny1)]
            last_y = ny1
            if fld != "title":
                break
        if texts:
            found[fld] = {"t": " ".join(texts), "b": box}
    return found


def locate_title_block(image_path: str, vision, default: tuple[float, float, float, float]) -> tuple:
    """Fractional crop (x0, y0, x1, y1) of the title block.

    With a vision model: the densest cluster of text boxes near the page border.
    Without one: the default bottom right crop.
    """
    if vision is None:
        return default, "default crop"
    try:
        boxes = vision.text_boxes(image_path)
        pix = fitz.Pixmap(image_path)
        w, h = float(pix.width), float(pix.height)
    except Exception as e:
        return default, f"default crop (vision failed: {type(e).__name__})"
    if len(boxes) < 3:
        return default, "default crop (too few text boxes)"
    # grid of 8 x 6 cells: count boxes per cell, keep border cells only
    gx, gy = 8, 6
    grid = [[0] * gx for _ in range(gy)]
    for b in boxes:
        cx, cy = (b["x0"] + b["x1"]) / 2 / w, (b["y0"] + b["y1"]) / 2 / h
        grid[min(gy - 1, max(0, int(cy * gy)))][min(gx - 1, max(0, int(cx * gx)))] += 1
    best, best_n = None, 0
    for j in range(gy):
        for i in range(gx):
            if not (i in (0, gx - 1) or j in (0, gy - 1)):
                continue
            n = sum(grid[jj][ii] for jj in range(max(0, j - 1), min(gy, j + 2))
                    for ii in range(max(0, i - 1), min(gx, i + 2)))
            if n > best_n:
                best, best_n = (i, j), n
    if best is None or best_n < 3:
        return default, "default crop (no border cluster)"
    i, j = best
    x0, x1 = max(0.0, (i - 1.5) / gx), min(1.0, (i + 2.5) / gx)
    y0, y1 = max(0.0, (j - 1.5) / gy), min(1.0, (j + 2.5) / gy)
    return (x0, y0, x1, y1), "vision text boxes"


def read_title_blocks(store, cfg, run_id: str, models=None) -> dict:
    """Read the title block of every drawing page. Returns counts."""
    rcfg = cfg.settings["reader"]
    labels = cfg.vocabulary.get("title_block_labels") or {}
    ocr = getattr(models, "ocr", None) if models is not None else None
    vision = getattr(models, "vision", None) if models is not None else None
    cache_dir = cfg.path("cache")
    frac = tuple(rcfg["title_block_region"])
    t0 = time.perf_counter()
    n_pages = n_read = n_ocr = 0
    for doc in store.documents():
        path = Path(doc["path"])
        if path.suffix.lower() not in PDF_EXT:
            continue
        pages = [p for p in store.pages(doc["doc_id"]) if p["page_type"] == "drawing" and p["status"] != "read"]
        if not pages:
            continue
        with fitz.open(path) as pdf:
            for p in pages:
                n_pages += 1
                page = pdf[p["page_no"] - 1]
                rect = page.rect
                fields: dict[str, dict] = {}
                reader, conf, reason = "titleblock", None, None
                if p["has_text"]:
                    region = fitz.Rect(rect.x0 + frac[0] * rect.width, rect.y0 + frac[1] * rect.height,
                                       rect.x0 + frac[2] * rect.width, rect.y0 + frac[3] * rect.height)
                    fields = read_title_block_native(page, region, labels)
                    if not ({"drawing_no", "title"} & set(fields)):   # elsewhere on the sheet: whole page
                        fields = read_title_block_native(page, rect, labels)
                    if not ({"drawing_no", "title"} & set(fields)):
                        fields = {}
                        reason = "no title block label found in the text layer"
                elif ocr is not None:
                    use = frac
                    if vision is not None:
                        overview = render_page(path, p["page_no"], cfg.settings["router"]["render_dpi"],
                                               cache_dir, sha=doc["sha256"])
                        use, _ = locate_title_block(str(overview), vision, frac)
                    clip = (rect.x0 + use[0] * rect.width, rect.y0 + use[1] * rect.height,
                            rect.x0 + use[2] * rect.width, rect.y0 + use[3] * rect.height)
                    img = render_page(path, p["page_no"], rcfg["ocr_dpi"], cache_dir, sha=doc["sha256"], clip=clip)
                    tb, err = None, None
                    schema = {k: {"description": v, "labels": list(labels.get(k) or [])}
                              for k, v in TITLE_BLOCK_SCHEMA.items()}
                    for _attempt in range(2):          # a result that fails validation is retried once
                        try:
                            raw = ocr.extract(str(img), schema)
                            tb = TitleBlock.model_validate({k: raw.get(k) for k in TITLE_BLOCK_SCHEMA})
                            if tb.usable():
                                break
                            tb, err = None, "no drawing number or title returned"
                        except (ValidationError, Exception) as e:
                            tb, err = None, f"{type(e).__name__}"
                    if tb is not None:
                        reader = ocr.name
                        conf = getattr(ocr, "last_confidence", None)
                        fields = {k: {"t": v, "b": [round(c, 1) for c in clip]}
                                  for k, v in tb.model_dump().items() if v}
                        n_ocr += 1
                    else:
                        reason = f"title block OCR failed ({err})"
                else:
                    reason = "scanned drawing and no OCR model is loaded"
                if fields:
                    ref = f"Drawing {fields['drawing_no']['t']}" if "drawing_no" in fields else f"p{p['page_no']}-titleblock"
                    store.insert("raw_table", doc_id=doc["doc_id"], first_page=p["page_no"],
                                 last_page=p["page_no"], table_ref=ref, table_class="title_block",
                                 reader=reader, cells_json=json.dumps({"fields": fields}, ensure_ascii=False),
                                 reader_conf=conf, run_id=run_id)
                    store.set_page_status(doc["doc_id"], p["page_no"], "read")
                    n_read += 1
                else:
                    store.set_page_status(doc["doc_id"], p["page_no"], "unread", reason)
    store.commit()
    store.log_stage(run_id, "read_titleblocks", time.perf_counter() - t0, pages=n_pages,
                    counts={"read": n_read, "by_ocr": n_ocr})
    return {"drawings": n_pages, "read": n_read, "by_ocr": n_ocr}
