"""Stage 1: page router (build spec section 6.1).

Heuristics on the text layer, images, vector paths and page size decide the
page type. A scan or an unclear page is put to the vision model when one is
loaded. The type, the method and the confidence are stored for every page.
"""
from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path

import pymupdf as fitz
import numpy as np

from dprcheck.gate.calibrate import apply_temperature
from dprcheck.ingest.pdf import PDF_EXT, display_rect, render_page

PAGE_TYPES = ["text", "table", "drawing", "map", "photo", "blank"]


def page_stats(page: "fitz.Page") -> dict:
    """Counts behind the routing decision."""
    rect = page.rect
    area = max(rect.width * rect.height, 1.0)
    words = page.get_text("words")
    if page.rotation:
        words = [(*display_rect(page, w), *w[4:]) for w in words]
    n_chars = sum(len(w[4]) for w in words)
    images = []
    try:
        for info in page.get_image_info():
            x0, y0, x1, y1 = info["bbox"]
            images.append(max(0.0, x1 - x0) * max(0.0, y1 - y0) / area)
    except Exception:
        pass
    try:
        drawings = page.get_cdrawings()
    except Exception:
        drawings = []
    n_h = n_v = 0
    spans: list[tuple[float, float]] = []       # vertical extent of every upright rule and drawn cell
    for d in drawings:
        for item in d.get("items", []):
            kind = item[0]
            if kind == "l":
                (xa, ya), (xb, yb) = item[1], item[2]
                dx, dy = abs(xb - xa), abs(yb - ya)
                if dy < 1.5 and dx > 30:
                    n_h += 1
                elif dx < 1.5 and dy > 12:
                    n_v += 1
                    spans.append((min(ya, yb), max(ya, yb)))
            elif kind == "re":
                r = item[1]
                w, h = abs(r[2] - r[0]), abs(r[3] - r[1])
                if h < 2.5 and w > 30:
                    n_h += 1
                elif w < 2.5 and h > 12:
                    n_v += 1
                    spans.append((min(r[1], r[3]), max(r[1], r[3])))
                elif w > 30 and h > 8:   # a drawn cell or frame
                    n_h += 2
                    n_v += 2
                    if h < 0.6 * rect.height:           # a cell, not a page border
                        spans.append((min(r[1], r[3]), max(r[1], r[3])))
    # share of the words that stand between upright rules: how much of the page is table
    table_share = None
    if spans and words and not page.rotation:
        spans.sort()
        merged = [list(spans[0])]
        for a, b in spans[1:]:
            if a <= merged[-1][1] + 2:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        inside = sum(1 for w in words if any(a - 1 <= (w[1] + w[3]) / 2 <= b + 1 for a, b in merged))
        table_share = round(inside / len(words), 3)
    aligned, n_lines = _aligned_lines(words)
    return {
        "width_pt": round(rect.width, 1), "height_pt": round(rect.height, 1),
        "n_chars": n_chars, "n_words": len(words), "n_images": len(images),
        "max_image_coverage": round(max(images), 3) if images else 0.0,
        "n_paths": len(drawings), "n_h_rulings": n_h, "n_v_rulings": n_v,
        "aligned_lines": aligned, "n_lines": n_lines, "table_word_share": table_share,
    }


def _aligned_lines(words: list) -> tuple[int, int]:
    """Number of text lines whose cells start at shared column positions."""
    lines: dict[tuple, list] = {}
    for w in words:
        lines.setdefault((w[5], w[6]), []).append(w)
    # merge line fragments that share a baseline (table cells are often separate blocks)
    rows: dict[int, list] = {}
    for ws in lines.values():
        y = int(round(min(w[1] for w in ws) / 4.0))
        rows.setdefault(y, []).extend(ws)
    starts_per_row = []
    for ws in rows.values():
        ws.sort(key=lambda w: w[0])
        starts = [ws[0][0]]
        for prev, cur in zip(ws, ws[1:]):
            if cur[0] - prev[2] > 14:
                starts.append(cur[0])
        starts_per_row.append([int(round(s / 6.0)) for s in starts])
    hist = Counter(s for row in starts_per_row for s in set(row))
    cols = {s for s, n in hist.items() if n >= 4}
    aligned = sum(1 for row in starts_per_row if len(row) >= 3 and sum(1 for s in row if s in cols) >= 3)
    return aligned, len(starts_per_row)


def _runs(idx) -> int:
    """Number of runs of consecutive indices."""
    if len(idx) == 0:
        return 0
    return int(1 + (np.diff(idx) > 1).sum())


def scan_guess(image_path: Path, large_page: bool, rcfg: dict) -> tuple[str, float]:
    """Cheap pixel heuristics for a page without a text layer. Low confidence by design."""
    pix = fitz.Pixmap(str(image_path))
    if pix.n >= 4 or pix.colorspace is None or pix.colorspace.n != 1:
        pix = fitz.Pixmap(fitz.csGRAY, pix)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    dark = img < 160
    ink = float(dark.mean())
    if ink < rcfg["blank_ink_fraction"]:
        return "blank", rcfg["conf_clear"]
    mid = float(((img > 60) & (img < 200)).mean())
    # ruled lines: rows that are dark over a long run, then columns dark inside that band
    row_dark = dark.mean(axis=1)
    h_idx = np.flatnonzero(row_dark > 0.40)
    h_lines = _runs(h_idx)
    v_lines = 0
    if h_lines >= 2:
        band = dark[h_idx[0]:h_idx[-1] + 1]
        v_lines = _runs(np.flatnonzero(band.mean(axis=0) > 0.60))
    if mid > 0.30:
        return "photo", rcfg["conf_unclear"]
    if large_page:
        return "drawing", rcfg["conf_unclear"]
    if h_lines >= 4 and v_lines >= 3:
        return "table", rcfg["conf_unclear"]
    return "text", rcfg["conf_unclear"]


def heuristic_route(stats: dict, rcfg: dict) -> tuple[str, float, bool, bool]:
    """Return (page_type, confidence, has_text, is_scan). Scans get a provisional type."""
    area = stats["width_pt"] * stats["height_pt"]
    large = area > rcfg["a3_area_pt2"] * rcfg["large_page_factor"]
    cov = stats["max_image_coverage"]
    # a short text layer is still a text layer (a separator page with one line), unless an image
    # covers the page and the few characters are stray marks on a scan
    has_text = stats["n_chars"] >= rcfg["min_text_chars"] or \
        (stats["n_chars"] > 0 and cov < rcfg["scan_image_coverage"])
    paths = stats["n_paths"]
    if not has_text:
        if cov >= rcfg["scan_image_coverage"]:
            return ("drawing" if large else "table"), rcfg["conf_unclear"], False, True
        if large or paths >= rcfg["drawing_min_paths"]:
            return "drawing", rcfg["conf_likely"], False, False
        if stats["n_images"] == 0 and paths < 5 and stats["n_chars"] == 0:
            return "blank", rcfg["conf_clear"], False, False
        if cov > 0.2:
            return "photo", rcfg["conf_unclear"], False, False
        return "blank", rcfg["conf_likely"], False, False
    if large:
        return "drawing", rcfg["conf_clear"], True, False
    if area >= 0.98 * rcfg["a3_area_pt2"] and paths >= rcfg.get("a3_drawing_min_paths", 1500):
        return "drawing", rcfg["conf_clear"], True, False        # an A3 sheet full of line work
    if paths >= rcfg["drawing_min_paths"] and stats["n_words"] <= paths * rcfg["drawing_max_words_per_path"]:
        return "drawing", rcfg["conf_likely"], True, False
    rulings = stats["n_h_rulings"] + stats["n_v_rulings"]
    if rulings >= rcfg["table_min_rulings"] and stats["n_h_rulings"] >= 3 and stats["n_v_rulings"] >= 2:
        share = stats.get("table_word_share")
        if share is not None and share < rcfg.get("table_min_word_share", 0.5):
            # a ruled table on the page, but most of the words are prose. Both kinds of page
            # go to the native parser, so the table is read either way.
            return "text", rcfg["conf_likely"], True, False
        return "table", rcfg["conf_clear"], True, False
    if stats["n_h_rulings"] >= 3 and stats["aligned_lines"] >= 3:
        return "table", rcfg["conf_likely"], True, False     # a short table framed by horizontal rules
    if stats["aligned_lines"] >= rcfg["table_min_aligned_lines"] and \
            stats["aligned_lines"] >= 0.4 * max(stats["n_lines"], 1):
        return "table", rcfg["conf_likely"], True, False
    if cov >= 0.5 and stats["n_words"] < 80:
        return "photo", rcfg["conf_unclear"], True, False
    if stats["n_words"] >= 30:
        return "text", rcfg["conf_clear"], True, False
    return "text", rcfg["conf_likely"], True, False


def route_documents(store, cfg, run_id: str, models=None, limit_docs: list[int] | None = None) -> dict:
    """Write one page row per page. Returns {doc name: {type: count}}."""
    rcfg = cfg.settings["router"]
    vision = getattr(models, "vision", None) if models is not None else None
    labels = list((cfg.questions.get("page_type") or {}).get("options") or PAGE_TYPES)
    temp = cfg.temperature("page_type")
    cache_dir = cfg.path("cache")
    summary: dict[str, dict] = {}
    t0 = time.perf_counter()
    n_pages = 0
    for doc in store.documents():
        if limit_docs is not None and doc["doc_id"] not in limit_docs:
            continue
        path = Path(doc["path"])
        counts: Counter = Counter()
        if path.suffix.lower() not in PDF_EXT:
            summary[path.name] = {"sheet": "pages are created by the sheet reader"}
            continue
        with fitz.open(path) as pdf:
            for idx in range(pdf.page_count):
                page = pdf[idx]
                stats = page_stats(page)
                ptype, conf, has_text, is_scan = heuristic_route(stats, rcfg)
                method = "heuristic"
                stats["is_scan"] = is_scan
                large = stats["width_pt"] * stats["height_pt"] > rcfg["a3_area_pt2"] * rcfg["large_page_factor"]
                if is_scan and large:
                    ptype, conf = "drawing", rcfg["conf_likely"]      # the size rule decides
                elif is_scan or conf < rcfg["unclear_below"]:
                    img = render_page(path, idx + 1, rcfg["render_dpi"], cache_dir, sha=doc["sha256"])
                    if is_scan:
                        ptype, conf = scan_guess(img, large, rcfg)
                    stats["heuristic_guess"] = ptype
                    if vision is not None:
                        try:
                            d = vision.classify(str(img), labels)
                            stats["vision_decision"] = d.to_dict()
                            vconf = float(apply_temperature(d.probs, temp).get(d.answer, d.confidence))
                            # the vision answer replaces the heuristic guess only when it is confident
                            if not d.abstain and d.answer in labels and vconf >= rcfg.get("vision_min_conf", 0.8):
                                ptype, conf, method = d.answer, vconf, vision.name
                        except Exception as e:  # keep the heuristic and record why
                            stats["vision_error"] = f"{type(e).__name__}: {e}"
                store.insert("page", doc_id=doc["doc_id"], page_no=idx + 1, page_type=ptype,
                             has_text=int(has_text), route_method=method, route_conf=round(float(conf), 4),
                             status=None, stats_json=json.dumps(stats), run_id=run_id)
                counts[ptype] += 1
                n_pages += 1
        summary[path.name] = dict(counts)
    store.commit()
    store.log_stage(run_id, "route", time.perf_counter() - t0, pages=n_pages, counts=summary)
    return summary
