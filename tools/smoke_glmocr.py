"""Smoke test for the GLM-OCR adapter (spec sections 6.3 and 8.3).

Makes toy test images (no real DPR data), runs the adapter on them, and prints
the results, the score against the known toy values and the seconds per call.

    python tools/smoke_glmocr.py                 # table + title block
    python tools/smoke_glmocr.py --images-only   # only write the test images
    python tools/smoke_glmocr.py --backend worker --device cuda

The image maker in this file is shared: ``smoke_mirage.py`` and
``smoke_ppstructure.py`` import ``make_images`` and the ground truth from here.
All values are invented.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

DEFAULT_DIR = Path(os.environ.get(
    "DPRCHECK_SMOKE_DIR", "/tmp/claude-1000/s/006100148197/scratchpad/vision"))

# ----------------------------------------------------------------------------
# Ground truth of the toy images (invented values)
# ----------------------------------------------------------------------------
TABLE_HEADER = ["Sl. No.", "Chainage (Km)", "Type of Structure",
                "Span Arrangement (m)", "Total Length (m)", "Deck Width (m)"]
TABLE_ROWS = [
    ["1", "12+450", "Minor Bridge", "3 x 20.0", "60.0", "12.5"],
    ["2", "15+820", "Box Culvert", "1 x 4.0", "4.0", "12.0"],
    ["3", "18+275", "Major Bridge", "5 x 30.0", "150.0", "16.0"],
    ["4", "21+040", "Pipe Culvert", "2 x 1.2", "2.4", "12.0"],
    ["5", "24+615", "VUP", "1 x 12.0", "12.0", "27.5"],
    ["6", "27+930", "ROB", "1 x 36.0 + 2 x 18.0", "72.0", "16.0"],
    ["7", "31+105", "Minor Bridge", "2 x 15.0", "30.0", "12.5"],
    ["8", "34+580", "LVUP", "1 x 7.0", "7.0", "12.0"],
]
TABLE_TRUTH = [TABLE_HEADER] + TABLE_ROWS

TITLE_BLOCK = {
    "PROJECT": "FOUR LANING OF NH-XX FROM KM 0+000 TO KM 45+000",
    "TITLE": "GENERAL ARRANGEMENT OF MINOR BRIDGE AT KM 12+450",
    "DRG. NO.": "NH-XX/STR/MNB/012",
    "REV": "R1",
    "SCALE": "1:200",
    "DATE": "14.03.2025",
    "SHEET": "1 OF 3",
}
# Schema handed to OcrModel.extract (field name -> description), spec 6.3.
TITLE_SCHEMA = {
    "drawing_no": "drawing number as printed after 'DRG. NO.'",
    "title": "drawing title as printed after 'TITLE'",
    "chainage": "chainage or chainage range of the structure, e.g. 12+450",
    "structure_type": "type of structure named in the title",
    "revision": "revision mark as printed after 'REV'",
    "contractor_name": "name of the contractor (not printed on this sheet)",
}
TITLE_TRUTH = {
    "drawing_no": "NH-XX/STR/MNB/012",
    "title": "GENERAL ARRANGEMENT OF MINOR BRIDGE AT KM 12+450",
    "chainage": "12+450",
    "structure_type": "MINOR BRIDGE",
    "revision": "R1",
    "contractor_name": None,      # absent on the sheet: must come back as None
}
PAGE_LABELS = ["text", "table", "drawing", "map", "photo", "blank"]
PAGE_TRUTH = {                    # image file -> expected page type
    "table_scan_300.png": "table",
    "drawing_a1_150.png": "drawing",
    "prose_page_150.png": "text",
    "photo_like.png": "photo",
    "blank_page_150.png": "blank",
}
# Title block rectangle on the A1 sheet, in PDF points (set by _draw_drawing).
A1_W, A1_H = 2384.0, 1684.0
TB_W, TB_H = 520.0, 250.0
TB_RECT = (A1_W - 40 - TB_W, A1_H - 40 - TB_H, A1_W - 40, A1_H - 40)


# ----------------------------------------------------------------------------
# Drawing helpers
# ----------------------------------------------------------------------------
def _scan_effect(img, seed: int, angle: float = 0.4, noise: float = 5.0, quality: int = 72):
    """Make a clean render look like a scan: skew, blur, noise, JPEG artefacts."""
    import numpy as np
    from PIL import Image, ImageFilter

    img = img.convert("L").rotate(angle, resample=Image.BICUBIC, fillcolor=255)
    img = img.filter(ImageFilter.GaussianBlur(0.7))
    arr = np.asarray(img).astype("float32")
    rng = np.random.default_rng(seed)
    arr = arr * 0.94 + 8.0 + rng.normal(0.0, noise, arr.shape)
    img = Image.fromarray(arr.clip(0, 255).astype("uint8"))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    buf.seek(0)
    return Image.open(buf).convert("RGB")


def _pix_to_pil(page, dpi: int, clip=None):
    import pymupdf as fitz
    from PIL import Image

    pix = page.get_pixmap(dpi=dpi, clip=fitz.Rect(*clip) if clip else None, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def _draw_table_page(doc):
    import pymupdf as fitz

    page = doc.new_page(width=595, height=842)          # A4 portrait
    page.insert_text((60, 70), "DETAILED PROJECT REPORT - VOLUME II (TOY DATA)", fontname="hebo", fontsize=11)
    page.insert_text((60, 100), "Table 4.3: Schedule of Structures", fontname="hebo", fontsize=12)
    col_w = [42, 76, 104, 112, 74, 67]
    x0, y0, row_h = 60.0, 120.0, 30.0
    xs = [x0]
    for w in col_w:
        xs.append(xs[-1] + w)
    rows = TABLE_TRUTH
    for r in range(len(rows) + 1):
        y = y0 + r * row_h
        page.draw_line((xs[0], y), (xs[-1], y), width=1.0 if r in (0, 1, len(rows)) else 0.6)
    for x in xs:
        page.draw_line((x, y0), (x, y0 + len(rows) * row_h), width=0.8)
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            rect = fitz.Rect(xs[c] + 2, y0 + r * row_h + (3 if r == 0 else 9),
                             xs[c + 1] - 2, y0 + (r + 1) * row_h)
            page.insert_textbox(rect, cell, fontname="hebo" if r == 0 else "helv",
                                fontsize=8.5 if r == 0 else 9.5, align=fitz.TEXT_ALIGN_CENTER)
    page.insert_text((60, y0 + len(rows) * row_h + 24),
                     "Note: chainages are design chainages. All values are invented test values.",
                     fontname="helv", fontsize=8)
    return page


def _draw_title_block(page):
    import pymupdf as fitz

    x0, y0, x1, y1 = TB_RECT
    page.draw_rect(fitz.Rect(x0, y0, x1, y1), width=2.0)
    rows = [  # (height, [(label, value, width share)])
        (38, [("CLIENT", "ROADS AUTHORITY (TOY DATA)", 0.5), ("CONSULTANT", "ABC CONSULTANTS", 0.5)]),
        (44, [("PROJECT", TITLE_BLOCK["PROJECT"], 1.0)]),
        (52, [("TITLE", TITLE_BLOCK["TITLE"], 1.0)]),
        (38, [("DRG. NO.", TITLE_BLOCK["DRG. NO."], 0.62), ("REV", TITLE_BLOCK["REV"], 0.38)]),
        (38, [("SCALE", TITLE_BLOCK["SCALE"], 0.3), ("DATE", TITLE_BLOCK["DATE"], 0.35),
              ("SHEET", TITLE_BLOCK["SHEET"], 0.35)]),
        (40, [("DRAWN", "A.K.", 0.33), ("CHECKED", "S.R.", 0.33), ("APPROVED", "P.M.", 0.34)]),
    ]
    y = y0
    for h, cells in rows:
        x = x0
        for label, value, share in cells:
            w = (x1 - x0) * share
            page.draw_rect(fitz.Rect(x, y, x + w, y + h), width=0.8)
            page.insert_text((x + 5, y + 11), f"{label}:", fontname="helv", fontsize=7.5)
            size = 10.5 if label in ("TITLE", "DRG. NO.", "REV") else 9.0
            page.insert_textbox(fitz.Rect(x + 5, y + 14, x + w - 4, y + h + 6), value,
                                fontname="hebo", fontsize=size)
            x += w
        y += h


def _draw_drawing_page(doc):
    """A1 landscape sheet: border, a bridge elevation and plan, notes, title block."""
    import pymupdf as fitz

    page = doc.new_page(width=A1_W, height=A1_H)
    page.draw_rect(fitz.Rect(40, 40, A1_W - 40, A1_H - 40), width=2.5)
    # --- elevation: 3 spans of 20 m ---
    ex0, ey = 300.0, 520.0
    span = 420.0
    page.insert_text((ex0, ey - 190), "ELEVATION", fontname="hebo", fontsize=20)
    page.draw_rect(fitz.Rect(ex0, ey - 60, ex0 + 3 * span, ey - 30), width=1.5)       # deck
    page.draw_line((ex0, ey - 75), (ex0 + 3 * span, ey - 75), width=1.0)              # railing
    for i in range(0, 64):
        xr = ex0 + i * (3 * span) / 63
        page.draw_line((xr, ey - 75), (xr, ey - 60), width=0.5)
    for i in range(4):                                                               # piers/abutments
        xp = ex0 + i * span
        page.draw_rect(fitz.Rect(xp - 14, ey - 30, xp + 14, ey + 150), width=1.2)
        page.draw_rect(fitz.Rect(xp - 50, ey + 150, xp + 50, ey + 180), width=1.2)
        for k in range(5):                                                           # piles
            xk = xp - 40 + k * 20
            page.draw_line((xk, ey + 180), (xk, ey + 300), width=0.8)
    pts = [(ex0 - 200 + i * 40, ey + 110 + (18 if i % 2 else 0) + (40 if 8 < i < 30 else 0)) for i in range(45)]
    for a, b in zip(pts, pts[1:]):                                                   # ground line
        page.draw_line(a, b, width=0.9)
    for i in range(3):                                                               # dimensions
        xa, xb, yd = ex0 + i * span, ex0 + (i + 1) * span, ey - 120
        page.draw_line((xa, yd), (xb, yd), width=0.6)
        page.draw_line((xa, yd - 8), (xa, yd + 8), width=0.6)
        page.draw_line((xb, yd - 8), (xb, yd + 8), width=0.6)
        page.insert_text(((xa + xb) / 2 - 22, yd - 6), "20000", fontname="helv", fontsize=12)
    page.draw_line((ex0, ey - 150), (ex0 + 3 * span, ey - 150), width=0.6)
    page.insert_text((ex0 + 1.5 * span - 60, ey - 156), "60000 (3 x 20000)", fontname="helv", fontsize=12)
    page.insert_text((ex0 - 150, ey - 40), "A1", fontname="hebo", fontsize=12)
    page.insert_text((ex0 + 3 * span + 30, ey - 40), "A2", fontname="hebo", fontsize=12)
    page.insert_text((ex0 + span - 10, ey + 60), "P1", fontname="hebo", fontsize=12)
    page.insert_text((ex0 + 2 * span - 10, ey + 60), "P2", fontname="hebo", fontsize=12)
    page.insert_text((ex0 + 1.2 * span, ey + 210), "HFL 101.250", fontname="helv", fontsize=11)
    page.insert_text((ex0 + 1.2 * span, ey + 240), "LBL 97.600", fontname="helv", fontsize=11)
    # --- plan ---
    px0, py = 300.0, 1080.0
    page.insert_text((px0, py - 60), "PLAN", fontname="hebo", fontsize=20)
    page.draw_rect(fitz.Rect(px0, py, px0 + 3 * span, py + 190), width=1.5)
    page.draw_line((px0, py + 95), (px0 + 3 * span, py + 95), width=0.5, dashes="[12 6] 0")
    for i in range(1, 3):
        page.draw_line((px0 + i * span, py), (px0 + i * span, py + 190), width=0.8, dashes="[6 4] 0")
    for i in range(0, 40):                                                           # hatching
        xh = px0 + i * (3 * span) / 40
        page.draw_line((xh, py + 190), (xh + 25, py + 215), width=0.4)
    page.draw_line((px0 - 60, py), (px0 - 60, py + 190), width=0.6)
    page.insert_text((px0 - 130, py + 100), "12500", fontname="helv", fontsize=12)
    page.insert_text((px0 + 1.5 * span - 70, py + 80), "C/L OF CARRIAGEWAY", fontname="helv", fontsize=11)
    page.insert_text((px0 - 220, py + 250), "TO KM 0+000", fontname="helv", fontsize=11)
    page.insert_text((px0 + 3 * span + 40, py + 250), "TO KM 45+000", fontname="helv", fontsize=11)
    # --- notes ---
    nx, ny = 1800.0, 200.0
    page.insert_text((nx, ny), "NOTES:", fontname="hebo", fontsize=14)
    notes = ["1. ALL DIMENSIONS ARE IN MILLIMETRES UNLESS NOTED OTHERWISE.",
             "2. ALL LEVELS ARE IN METRES.",
             "3. THIS DRAWING IS A TOY TEST SHEET WITH INVENTED VALUES.",
             "4. DO NOT SCALE THE DRAWING.",
             "5. CONCRETE GRADE M35 FOR SUPERSTRUCTURE."]
    for i, n in enumerate(notes):
        page.insert_text((nx, ny + 28 + i * 22), n, fontname="helv", fontsize=10.5)
    _draw_title_block(page)
    return page


def _draw_prose_page(doc):
    import pymupdf as fitz

    page = doc.new_page(width=595, height=842)
    page.insert_text((70, 80), "3. PROJECT DESCRIPTION", fontname="hebo", fontsize=13)
    para = ("The project road starts at design chainage Km 0+000 and ends at Km 45+000. The existing "
            "carriageway is a two lane road with earthen shoulders and is proposed to be widened to a four "
            "lane divided carriageway with paved shoulders. The alignment generally follows the existing road "
            "except at two locations where realignment is proposed to improve the geometry. The terrain is "
            "plain to rolling and the land use along the corridor is mainly agricultural with a few built up "
            "sections. This page is a toy test page and every value on it is invented. ")
    y = 100.0
    for k in range(5):
        rect = fitz.Rect(70, y, 525, y + 128)
        page.insert_textbox(rect, para, fontname="helv", fontsize=10.5, align=fitz.TEXT_ALIGN_JUSTIFY)
        y += 134
    return page


def _photo_like(size=(1600, 1066), seed: int = 11):
    """A synthetic stand-in for a site photograph (sky, hills, a road).

    It is a drawing made by code, not a camera image: a weak test of the
    ``photo`` label. A real photograph is used instead when one is given.
    """
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    w, h = size
    rng = np.random.default_rng(seed)
    yy = np.linspace(0, 1, h)[:, None]
    sky = np.stack([110 + 90 * yy, 160 + 60 * yy, 225 - 10 * yy], -1) * np.ones((1, w, 1))
    img = Image.fromarray(sky.clip(0, 255).astype("uint8"))
    d = ImageDraw.Draw(img)
    horizon = int(h * 0.55)
    xs = np.arange(0, w + 40, 40)
    for base, amp, col in ((horizon - 60, 70, (96, 120, 110)), (horizon, 40, (70, 104, 66))):
        ys = base + amp * np.sin(xs / 190.0 + rng.uniform(0, 6)) + rng.normal(0, 8, xs.shape)
        d.polygon([(0, h)] + [(int(x), int(y)) for x, y in zip(xs, ys)] + [(w, h)], fill=col)
    d.rectangle([0, horizon + 40, w, h], fill=(92, 118, 62))
    d.polygon([(w * 0.47, horizon + 40), (w * 0.53, horizon + 40), (w * 0.95, h), (w * 0.2, h)], fill=(72, 72, 76))
    for t in np.linspace(0.05, 0.95, 9):                                 # centre line dashes
        y = horizon + 40 + (h - horizon - 40) * t
        half = 2 + 14 * t
        xc = w * 0.5 + (w * 0.075) * t
        d.polygon([(xc - half, y), (xc + half, y), (xc + half * 1.3, y + 26 * t + 4), (xc - half * 1.3, y + 26 * t + 4)],
                  fill=(225, 220, 190))
    for _ in range(40):                                                   # trees
        x, y = rng.uniform(0, w), rng.uniform(horizon + 10, horizon + 90)
        r = rng.uniform(10, 26)
        d.ellipse([x - r, y - 2 * r, x + r, y], fill=(40 + int(rng.uniform(0, 25)), 80 + int(rng.uniform(0, 30)), 40))
    img = img.filter(ImageFilter.GaussianBlur(1.6))
    arr = np.asarray(img).astype("float32") + rng.normal(0, 7, (h, w, 3))
    return Image.fromarray(arr.clip(0, 255).astype("uint8"))


def make_images(out_dir: str | Path = DEFAULT_DIR, force: bool = False) -> dict[str, Path]:
    """Write the toy test images (once) and return name -> path.

    Files are only written when missing, so their sha256 and the model cache
    keys stay stable between runs.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    names = ["table_scan_300.png", "title_block_300.png", "drawing_a1_150.png",
             "prose_page_150.png", "photo_like.png", "blank_page_150.png",
             "drawing_br_quarter_300.png"]
    paths = {n: out / n for n in names}
    if not force and all(p.exists() for p in paths.values()):
        return paths

    import pymupdf as fitz
    import numpy as np
    from PIL import Image

    doc = fitz.open()
    _draw_table_page(doc)
    _draw_drawing_page(doc)
    _draw_prose_page(doc)
    table_page, drawing_page, prose_page = doc[0], doc[1], doc[2]   # re-fetch: new_page invalidates old handles

    # (a) scanned ruled table, 300 dpi
    _scan_effect(_pix_to_pil(table_page, 300), seed=1).save(paths["table_scan_300.png"])
    # (b) title block crop, 300 dpi, with a small margin as a real crop would have
    x0, y0, x1, y1 = TB_RECT
    crop = (x0 - 12, y0 - 12, x1 + 6, y1 + 6)
    _scan_effect(_pix_to_pil(drawing_page, 300, clip=crop), seed=2, angle=0.25).save(paths["title_block_300.png"])
    # (b2) bottom right quarter of the sheet at 300 dpi: the crop used when no text boxes are known
    _pix_to_pil(drawing_page, 300, clip=(A1_W / 2, A1_H / 2, A1_W, A1_H)).save(paths["drawing_br_quarter_300.png"])
    # (c) full A1 landscape sheet, 150 dpi (what the page router and Mirage see)
    _pix_to_pil(drawing_page, 150).save(paths["drawing_a1_150.png"])
    # (d) prose page, photo-like image, blank page
    _scan_effect(_pix_to_pil(prose_page, 150), seed=3, angle=0.3, noise=4.0).save(paths["prose_page_150.png"])
    _photo_like().save(paths["photo_like.png"])
    rng = np.random.default_rng(4)
    blank = (246 + rng.normal(0, 2.5, (1754, 1240))).clip(0, 255).astype("uint8")
    Image.fromarray(blank).convert("RGB").save(paths["blank_page_150.png"])
    doc.save(str(out / "toy_pages.pdf"))
    doc.close()
    return paths


# ----------------------------------------------------------------------------
# Scoring helpers (shared by the three smoke tools)
# ----------------------------------------------------------------------------
def _norm(s) -> str:
    return " ".join(str(s).split()).strip().lower() if s is not None else ""


def score_table(rows: list[list[str]], truth: list[list[str]] = TABLE_TRUTH) -> dict:
    """Cell by cell comparison against the toy table (whitespace and case folded)."""
    right, wrong = 0, []
    for r, trow in enumerate(truth):
        for c, tcell in enumerate(trow):
            got = rows[r][c] if r < len(rows) and c < len(rows[r]) else None
            if _norm(got) == _norm(tcell):
                right += 1
            else:
                wrong.append({"row": r, "col": c, "expected": tcell, "got": got})
    return {"cells_right": right, "cells_total": sum(len(t) for t in truth),
            "rows_got": len(rows), "rows_expected": len(truth),
            "cols_got": sorted({len(r) for r in rows}), "wrong": wrong}


def score_fields(got: dict, truth: dict = TITLE_TRUTH) -> dict:
    right, wrong = 0, []
    for key, want in truth.items():
        have = got.get(key)
        ok = (have is None) if want is None else (_norm(have) == _norm(want))
        if ok:
            right += 1
        else:
            wrong.append({"field": key, "expected": want, "got": have})
    return {"fields_right": right, "fields_total": len(truth), "wrong": wrong}


def gpu_memory_mib() -> str:
    import subprocess
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        return out.splitlines()[0] + " MiB"
    except Exception:
        return "n/a"


def timed(fn, *args, **kwargs):
    t0 = time.perf_counter()
    out = fn(*args, **kwargs)
    return out, time.perf_counter() - t0


# ----------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", default=str(DEFAULT_DIR), help="folder for the toy images")
    ap.add_argument("--images-only", action="store_true")
    ap.add_argument("--force-images", action="store_true")
    ap.add_argument("--backend", default=None, help="auto | inprocess | worker")
    ap.add_argument("--device", default=None, help="auto | cuda | cpu")
    ap.add_argument("--cache-dir", default=None, help="model output cache (default: a fresh temp folder)")
    args = ap.parse_args()

    paths = make_images(args.dir, force=args.force_images)
    for name, p in paths.items():
        from PIL import Image
        with Image.open(p) as im:
            print(f"image {name}: {im.size[0]}x{im.size[1]} px")
    if args.images_only:
        return 0

    import tempfile
    from dprcheck.models import cache, glmocr
    from dprcheck.models.base import ModelUnavailable, OcrModel

    cache_dir = args.cache_dir or tempfile.mkdtemp(prefix="dprcheck_glmocr_cache_")
    cache.configure(cache_dir)
    cfg = {}
    if args.backend:
        cfg["backend"] = args.backend
    if args.device:
        cfg["device"] = args.device

    print(f"gpu memory before load: {gpu_memory_mib()}")
    try:
        model, load_s = timed(glmocr.load, cfg)
    except ModelUnavailable as exc:
        print(f"GLM-OCR unavailable: {exc}")
        return 2
    print(f"loaded {model.name} version={model.version} in {load_s:.2f} s; "
          f"OcrModel protocol: {isinstance(model, OcrModel)}; info: {json.dumps(model.info())}")
    print(f"gpu memory after load: {gpu_memory_mib()}")

    table_img, title_img = str(paths["table_scan_300.png"]), str(paths["title_block_300.png"])

    rows, s = timed(model.table, table_img)
    print(f"\n== table({paths['table_scan_300.png'].name}) cold: {s:.2f} s, last_confidence={model.last_confidence}")
    for row in rows:
        print("   ", " | ".join(row))
    print("score:", json.dumps(score_table(rows)))

    rec, s = timed(model.extract, title_img, TITLE_SCHEMA)
    print(f"\n== extract({paths['title_block_300.png'].name}) cold: {s:.2f} s, last_confidence={model.last_confidence}")
    print(json.dumps(rec, indent=2, ensure_ascii=False))
    print("field details:", json.dumps(model.last_details.get("fields"), ensure_ascii=False))
    print("printed labels seen:", model.last_details.get("printed_labels"))
    print("score:", json.dumps(score_fields(rec)))

    quarter = str(paths["drawing_br_quarter_300.png"])
    rec3, s = timed(model.extract, quarter, TITLE_SCHEMA)
    print(f"\n== extract({paths['drawing_br_quarter_300.png'].name}) [bottom right quarter crop]: {s:.2f} s, "
          f"last_confidence={model.last_confidence}")
    print(json.dumps(rec3, ensure_ascii=False))
    print("score:", json.dumps(score_fields(rec3)))

    model.cfg["semantic_pass"] = True      # opt-in second try for fields without a printed label
    rec2, s = timed(model.extract, title_img, TITLE_SCHEMA)
    print(f"\n== extract with semantic_pass=True: {s:.2f} s")
    print(json.dumps(rec2, ensure_ascii=False))
    print("field details:", json.dumps(model.last_details.get("fields"), ensure_ascii=False))
    print("score:", json.dumps(score_fields(rec2)))
    model.cfg["semantic_pass"] = False

    # warm timings: same inputs, model cache bypassed with a fresh cache folder
    cache.configure(tempfile.mkdtemp(prefix="dprcheck_glmocr_cache_"))
    _, s1 = timed(model.table, table_img)
    _, s2 = timed(model.extract, title_img, TITLE_SCHEMA)
    print(f"\nwarm (model loaded, cache empty): table {s1:.2f} s, extract {s2:.2f} s")
    _, s3 = timed(model.table, table_img)
    _, s4 = timed(model.extract, title_img, TITLE_SCHEMA)
    print(f"cached (disk cache hit): table {s3:.4f} s, extract {s4:.4f} s; cache stats {cache.stats()}")
    print(f"gpu memory after calls: {gpu_memory_mib()}")
    model.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
