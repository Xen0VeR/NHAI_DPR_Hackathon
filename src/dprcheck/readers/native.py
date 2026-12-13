"""Stage 2a: native parser (build spec section 6.2).

Reads pages of type text or table that have a text layer. pdfplumber finds
tables with line based settings first and text based settings second. A table
that continues on the next page is joined. Every row keeps its page number and
every cell keeps its bounding box in PDF points.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber
import pymupdf as fitz

from dprcheck.extract.parsers import clean
from dprcheck.ingest.pdf import PDF_EXT, display_rect

LINE_SETTINGS = {"vertical_strategy": "lines", "horizontal_strategy": "lines",
                 "snap_tolerance": 3, "join_tolerance": 3, "intersection_tolerance": 3}
CAPTION_RE = re.compile(r"^\s*(table|annexure|annex|schedule|appendix|statement|list of|bill)\b", re.I)
HEADING_RE = re.compile(r"^\d{1,2}(?:\.\d{1,2}){1,3}\.?\s+[A-Za-z(]")
HEADING_REF = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){1,3})\.?\s")
REF_RE = re.compile(r"^\s*(Table|Annexure|Annex|Schedule|Appendix|Statement)\s*[-:.]?\s*(?:No\.?\s*)?"
                    r"([A-Za-z]{0,3}[-.]?\d+(?:[.\-]\d+)*(?:\.?[A-Za-z]\b)?|[A-Z](?:[-.]\d+)*)", re.I)


@dataclass
class TablePart:
    page_no: int
    bbox: tuple[float, float, float, float]
    rows: list[list[dict]]            # each cell: {"t": text, "b": [x0, y0, x1, y1] or None}
    caption: str | None = None
    method: str = "lines"
    col_x: list[float] = field(default_factory=list)


def cell_text(t) -> str:
    return clean(t) if t is not None else ""


# ----------------------------------------------------------------------------- lattice tables

def lattice_tables(pl_page) -> list[TablePart]:
    parts = []
    try:
        tables = pl_page.find_tables(table_settings=LINE_SETTINGS)
    except Exception:
        return parts
    for tb in tables:
        try:
            texts = tb.extract(x_tolerance=2, y_tolerance=3)
        except Exception:
            continue
        rows = []
        for r_obj, r_txt in zip(tb.rows, texts):
            cells = []
            for bbox, txt in zip(r_obj.cells, r_txt):
                cells.append({"t": cell_text(txt), "b": None if bbox is None else [float(v) for v in bbox],
                              "m": bbox is None})
            rows.append(cells)
        if not rows:
            continue
        _carry_merged_cells(rows)
        rows = _compact_columns(rows)
        rows = _merge_split_rows(rows)
        rows = _merge_x_columns(rows)
        n_cols = max(len(r) for r in rows)
        if n_cols < 2 or len(rows) < 2:
            continue
        if sum(1 for r in rows for c in r if c["t"]) < 3:
            continue            # a page number box or an empty frame, not a table
        col_x = sorted({round(c["b"][0], 1) for r in rows for c in r if c["b"]})
        parts.append(TablePart(page_no=pl_page.page_number, bbox=tuple(float(v) for v in tb.bbox),
                               rows=rows, method="lines", col_x=col_x))
    return parts


def _carry_merged_cells(rows: list[list[dict]]) -> None:
    """A cell that is merged over several rows belongs to each of them.

    pdfplumber reports the merged cell in its first row only and nothing in the
    rows below. When the cell above reaches down to the bottom of a row, its
    text is carried into that row, with the box of the merged cell, and marked
    "v" (value of a vertically merged cell).
    """
    for i, row in enumerate(rows):
        boxes = [c["b"] for c in row if c["b"]]
        if not boxes or i == 0:
            continue
        row_bottom = max(b[3] for b in boxes)
        for j, cell in enumerate(row):
            if cell["b"] is not None:
                continue
            for k in range(i - 1, -1, -1):
                above = rows[k][j] if j < len(rows[k]) else None
                if above is None or above["b"] is None:
                    continue
                if above["b"][3] >= row_bottom - 2.0:
                    cell.update(t=above["t"], b=above["b"], v=True, m=False)
                break


def _merge_split_rows(rows: list[list[dict]]) -> list[list[dict]]:
    """Join a row that the grid splits into sub-rows.

    When one cell of a row holds several lines with rules between them (a long
    description, or "BILL#" above "01"), pdfplumber returns one row per line
    and the other cells of the row are the same merged cells each time. Such a
    sub-row is joined to the row above: it has at most two cells of its own and
    all its other cells are carried from that row.
    """
    out: list[list[dict]] = []
    for row in rows:
        prev = out[-1] if out else None
        if prev is not None and len(prev) == len(row):
            filled = [j for j, c in enumerate(row) if c["t"]]
            carried = [j for j in filled if row[j].get("v") and row[j]["b"] == prev[j]["b"] and row[j]["t"] == prev[j]["t"]]
            own = [j for j in filled if j not in carried]
            if filled and len(carried) >= 2 and len(own) <= 2 and len(carried) >= 0.6 * len(filled):
                for j in own:
                    if row[j]["t"] != prev[j]["t"]:
                        prev[j]["t"] = (prev[j]["t"] + " " + row[j]["t"]).strip()
                    if row[j]["b"] and prev[j]["b"]:
                        prev[j]["b"] = [min(prev[j]["b"][0], row[j]["b"][0]), min(prev[j]["b"][1], row[j]["b"][1]),
                                        max(prev[j]["b"][2], row[j]["b"][2]), max(prev[j]["b"][3], row[j]["b"][3])]
                continue
        out.append(row)
    return out


_X = ("x", "X", "\u00d7")


def _merge_x_columns(rows: list[list[dict]]) -> list[list[dict]]:
    """Join a span that is printed over three columns: "2" | "x" | "7.0" becomes "2 x 7.0".

    A column whose cells are nearly all a lone "x" is a separator between a
    count column and a length column.
    """
    n = max(len(r) for r in rows)
    for j in range(n - 2, 0, -1):
        cells = [r[j]["t"].strip() for r in rows if j < len(r) and r[j]["t"].strip()]
        if len(cells) < 2 or sum(1 for c in cells if c in _X) < 0.8 * len(cells):
            continue
        out = []
        for r in rows:
            if len(r) <= j + 1:
                out.append(r)
                continue
            left, mid, right = r[j - 1], r[j], r[j + 1]
            if mid["t"].strip() in _X and left["t"] and right["t"]:
                text = f"{left['t']} x {right['t']}"
            else:
                parts = []
                for c in (left, mid, right):
                    if c["t"] and c["t"] not in parts:
                        parts.append(c["t"])
                text = " ".join(parts)
            boxes = [c["b"] for c in (left, mid, right) if c["b"]]
            box = [min(b[0] for b in boxes), min(b[1] for b in boxes),
                   max(b[2] for b in boxes), max(b[3] for b in boxes)] if boxes else None
            cell = {"t": text, "b": box}
            if left.get("v") and (mid.get("v") or not mid["t"]) and (right.get("v") or not right["t"]):
                cell["v"] = True
            out.append(r[:j - 1] + [cell] + r[j + 2:])
        rows = out
    return rows


def _is_title_row(row: list[dict]) -> bool:
    """A row above the header that holds one text over the whole table (a title)."""
    texts = [re.sub(r"\W+", "", c["t"].lower()) for c in row if c["t"]]
    if not texts:
        return True
    if len(texts) == 1:
        return True
    shortest = min(texts, key=len)
    return len(shortest) >= 8 and all(t.startswith(shortest) for t in texts)


def _compact_columns(rows: list[list[dict]], thin_pt: float = 9.0) -> list[list[dict]]:
    """Rebuild the columns of a grid that has thin spacer columns around every cell.

    Some PDF writers draw a column of a few points on each side of a real
    column. A header cell then sits in the middle column while a data cell is
    one wide cell over all three, so the grid columns of pdfplumber do not line
    up between rows. The real columns are found from the cell boxes of all rows,
    narrowest first, and every cell is placed by the position of its box. A cell
    that covers several real columns (a merged header) stays in the first of
    them and marks the others as merged.
    """
    boxes = [c["b"] for r in rows for c in r if c["b"]]
    if not any(b[2] - b[0] < thin_pt for b in boxes):
        return rows                                   # an ordinary grid: nothing to do
    wide = sorted({(round(b[0], 1), round(b[2], 1)) for b in boxes if b[2] - b[0] >= thin_pt},
                  key=lambda iv: (iv[1] - iv[0], iv[0]))
    cols: list[list[float]] = []
    for x0, x1 in wide:
        covered = [k for k, (a, b) in enumerate(cols) if min(b, x1) - max(a, x0) > 0.5 * (b - a)]
        if len(covered) == 1:
            k = covered[0]
            cols[k] = [min(cols[k][0], x0), max(cols[k][1], x1)]      # the same column, drawn a little wider
        elif not covered and not any(min(b, x1) - max(a, x0) > 0.5 * (x1 - x0) for a, b in cols):
            cols.append([x0, x1])
        # an interval over two or more columns is a merged cell, not a column
    cols.sort()
    if len(cols) < 2:
        return rows

    def place(box) -> list[int]:
        over = [k for k, (a, b) in enumerate(cols) if min(b, box[2]) - max(a, box[0]) > 0.5 * (b - a)]
        if over:
            return over
        cx = (box[0] + box[2]) / 2.0
        return [min(range(len(cols)), key=lambda k: 0.0 if cols[k][0] <= cx <= cols[k][1]
                    else min(abs(cx - cols[k][0]), abs(cx - cols[k][1])))]

    out = []
    for r in rows:
        new = [{"t": "", "b": None} for _ in cols]
        for c in r:
            if not c["b"]:
                continue
            ks = place(c["b"])
            m = new[ks[0]]
            if c["t"] and c["t"] != m["t"]:
                m["t"] = (m["t"] + " " + c["t"]).strip()
            m["b"] = list(c["b"]) if m["b"] is None else [min(m["b"][0], c["b"][0]), min(m["b"][1], c["b"][1]),
                                                          max(m["b"][2], c["b"][2]), max(m["b"][3], c["b"][3])]
            if c.get("v"):
                m["v"] = True
            for k in ks[1:]:
                if not new[k]["t"] and new[k]["b"] is None:
                    new[k]["m"] = True
        out.append(new)
    return out


# ----------------------------------------------------------------------------- text tables

def _h_rules(pl_page, min_width: float = 120.0) -> list[tuple[float, float, float]]:
    """Long horizontal rules as (y, x0, x1)."""
    out = []
    for ln in pl_page.lines:
        if abs(ln["top"] - ln["bottom"]) < 1.5 and (ln["x1"] - ln["x0"]) >= min_width:
            out.append((float(ln["top"]), float(ln["x0"]), float(ln["x1"])))
    for rc in pl_page.rects:
        if (rc["bottom"] - rc["top"]) < 2.5 and (rc["x1"] - rc["x0"]) >= min_width:
            out.append((float(rc["top"]), float(rc["x0"]), float(rc["x1"])))
    return sorted(out)


def _lines_of_words(words: list[dict], y_tol: float = 3.0) -> list[list[dict]]:
    words = sorted(words, key=lambda w: (w["top"], w["x0"]))
    lines: list[list[dict]] = []
    for w in words:
        if lines and abs(lines[-1][0]["top"] - w["top"]) <= y_tol:
            lines[-1].append(w)
        else:
            lines.append([w])
    for ln in lines:
        ln.sort(key=lambda w: w["x0"])
    return lines


def _column_bounds(lines: list[list[dict]], x0: float, x1: float, min_gap: float = 7.0) -> list[float]:
    """Column separators: x positions that are free of words on almost every line."""
    if not lines:
        return []
    res = 1.0
    n = int((x1 - x0) / res) + 2
    cover = [0] * n
    for ln in lines:
        seen = set()
        for w in ln:
            a = max(0, int((w["x0"] - x0) / res))
            b = min(n - 1, int((w["x1"] - x0) / res))
            seen.update(range(a, b + 1))
        for i in seen:
            cover[i] += 1
    def separators(allowed: int) -> list[float]:
        seps, start = [], None
        for i, c in enumerate(cover):
            if c <= allowed:
                if start is None:
                    start = i
            else:
                if start is not None and (i - start) * res >= min_gap and start > 0:
                    seps.append(x0 + (start + i) / 2.0 * res)
                start = None
        return seps

    # strict first: a gap must be free on every line. Relax only when that finds no column,
    # which happens when a title or a wrapped line runs across the table.
    seps = separators(0)
    if not seps:
        seps = separators(max(1, int(0.08 * len(lines))))
    return seps


def text_table(pl_page, region: tuple[float, float, float, float], method: str) -> TablePart | None:
    """Table without vertical rules: rows from text lines, columns from white gaps."""
    x0, top, x1, bottom = region
    try:
        crop = pl_page.crop((max(x0, 0), max(top, 0), min(x1, pl_page.width), min(bottom, pl_page.height)))
        words = crop.extract_words(x_tolerance=2, y_tolerance=2, keep_blank_chars=False)
    except Exception:
        return None
    if len(words) < 6:
        return None
    lines = _lines_of_words(words)
    seps = _column_bounds(lines, x0, x1)
    if len(seps) < 1:
        return None
    bounds = [x0] + seps + [x1]
    n_cols = len(bounds) - 1
    rows: list[list[dict]] = []
    for ln in lines:
        cells = [{"t": "", "b": None} for _ in range(n_cols)]
        for w in ln:
            mid = (w["x0"] + w["x1"]) / 2.0
            k = next((i for i in range(n_cols) if bounds[i] <= mid < bounds[i + 1]), n_cols - 1)
            c = cells[k]
            c["t"] = (c["t"] + " " + w["text"]).strip()
            wb = [float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"])]
            c["b"] = wb if c["b"] is None else [min(c["b"][0], wb[0]), min(c["b"][1], wb[1]),
                                                max(c["b"][2], wb[2]), max(c["b"][3], wb[3])]
        filled = sum(1 for c in cells if c["t"])
        # a wrapped line continues the row above: few cells, and the first column is empty
        if rows and not cells[0]["t"] and filled <= max(1, n_cols // 2) and len(rows) > 1:
            for k, c in enumerate(cells):
                if c["t"]:
                    prev = rows[-1][k]
                    prev["t"] = (prev["t"] + " " + c["t"]).strip()
                    if prev["b"] and c["b"]:
                        prev["b"] = [min(prev["b"][0], c["b"][0]), prev["b"][1],
                                     max(prev["b"][2], c["b"][2]), c["b"][3]]
                    elif c["b"]:
                        prev["b"] = c["b"]
            continue
        rows.append(cells)
    if len(rows) < 2 or n_cols < 2:
        return None
    return TablePart(page_no=pl_page.page_number, bbox=(x0, top, x1, bottom), rows=rows, method=method,
                     col_x=[round(b, 1) for b in bounds[:-1]])


def ruled_text_tables(pl_page, taken: list[tuple]) -> list[TablePart]:
    """Tables framed by horizontal rules only (no vertical rules)."""
    rules = _h_rules(pl_page)
    groups: list[list[tuple]] = []
    for r in rules:
        for g in groups:
            if abs(g[0][1] - r[1]) < 6 and abs(g[0][2] - r[2]) < 6:
                g.append(r)
                break
        else:
            groups.append([r])
    parts = []
    for g in groups:
        if len(g) < 2:
            continue
        top, bottom = g[0][0], g[-1][0]
        region = (g[0][1], top, g[0][2], bottom)
        if bottom - top < 20:
            continue
        # a ruled table found by its grid lies in this band: the band is not one table
        if any(_overlap(region, t) > 0.3 or _overlap(t, region) > 0.5 for t in taken) or \
                sum(_overlap(region, t) for t in taken) > 0.3:
            continue
        part = text_table(pl_page, region, "text-ruled")
        if part:
            parts.append(part)
    return parts


def _overlap(a: tuple, b: tuple) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    area = max((a[2] - a[0]) * (a[3] - a[1]), 1.0)
    return ix * iy / area


# ----------------------------------------------------------------------------- captions and joins

def find_caption(pl_page, bbox: tuple, search_pt: float, floor: float = 0.0, is_title=None) -> str | None:
    """The caption printed above a table: the nearest line that starts like a caption.

    Only a line such as "Table 6.9a: ..." or "Annexure 3 ..." counts. A running
    page header above a table that continues from the page before is not a
    caption. ``floor`` is the bottom of the table above, so that its caption is
    not taken twice.
    """
    x0, top, x1, _ = bbox
    upper = max(0.0, floor, top - search_pt)
    if top - upper < 4:
        return None
    try:
        crop = pl_page.crop((0, upper, pl_page.width, max(upper + 1, top + 0.5)))
        text = crop.extract_text(x_tolerance=2, y_tolerance=3) or ""
    except Exception:
        return None
    lines = [clean(ln) for ln in text.splitlines() if clean(ln)]
    for i in range(len(lines) - 1, -1, -1):
        if CAPTION_RE.match(lines[i]):
            cap = lines[i]
            # a caption wrapped over two lines
            if i + 1 < len(lines) and len(cap) > 60 and not CAPTION_RE.match(lines[i + 1]) and len(lines[i + 1]) < 80:
                cap = f"{cap} {lines[i + 1]}"
            return cap
    # schedules number their clauses instead of their tables: "2.9.2 Vehicle Underpasses (VUP)"
    # printed in the last lines above the table is its title
    for ln in reversed(lines[-3:]):
        if HEADING_RE.match(ln) and len(ln) <= 110:
            return ln
    # a short title line directly above the table that names structures: "B. Minor Bridges (Main Carriageway)"
    if is_title is not None and lines:
        last = lines[-1]
        if len(last) <= 90 and not last.endswith((".", ":", ",", ";")) and is_title(last):
            return last
    return None


def table_ref(caption: str | None, page_no: int, index: int) -> str:
    if caption:
        m = REF_RE.match(caption)
        if m:
            return f"{m.group(1).title()} {m.group(2)}"
        m = HEADING_REF.match(caption)
        if m:
            return f"Clause {m.group(1)}"
        return caption[:60]
    return f"p{page_no}-t{index}"


def _norm_row(row: list[dict]) -> list[str]:
    return [re.sub(r"\W+", "", c["t"].lower()) for c in row]


def _is_number_row(row: list[dict]) -> bool:
    texts = [c["t"] for c in row if c["t"]]
    return len(texts) >= 2 and all(re.fullmatch(r"\(?\d{1,2}\)?", t) for t in texts)


def _spread_header_rows(rows: list[list[dict]], limit: int = 6) -> int:
    """Number of leading rows that together form one header.

    Some schedules print each header cell over several lines, and the grid has a
    row for every line: "Design" in one row and "Chainage" in the next, with
    empty cells beside them. Such rows hold no number and leave cells empty.
    Returns 0 when the first row is an ordinary header.
    """
    def digits(row) -> int:
        return sum(1 for c in row if any(ch.isdigit() for ch in c["t"]))

    def empty(row) -> int:
        return sum(1 for c in row if not c["t"])

    if len(rows) < 3 or not rows[0] or empty(rows[0]) == 0:
        return 0
    n = 0
    for r in rows[:limit]:
        if digits(r) > 0 or empty(r) == 0:
            break
        n += 1
    if n < 2 or n >= len(rows):
        return 0
    filled_cols = sum(1 for j in range(len(rows[0])) if any(j < len(r) and r[j]["t"] for r in rows[:n]))
    return n if filled_cols >= 0.6 * len(rows[0]) else 0


def _split_header_core(rows: list[list[dict]]) -> tuple[list[str], list[list[dict]], int]:
    """Return (header texts, data rows, number of header rows).

    A merged first row is combined with the second row. A row of column numbers
    under the header is skipped.
    """
    if not rows:
        return [], [], 0
    n_cols = max(len(r) for r in rows)
    skip = 0
    while n_cols >= 3 and len(rows) - skip > 2 and _is_title_row(rows[skip]):
        skip += 1                       # title rows printed inside the grid, above the header
    if skip:
        texts, data, used = _split_header_core(rows[skip:])
        return texts, data, used + skip
    spread = _spread_header_rows(rows)
    if spread >= 2:
        texts = []
        for j in range(n_cols):
            parts = []
            for r in rows[:spread]:
                t = r[j]["t"] if j < len(r) else ""
                if t and t not in parts:
                    parts.append(t)
            texts.append(" ".join(parts))
        used = spread
        if len(rows) > used and _is_number_row(rows[used]):
            used += 1
        return texts, rows[used:], used
    head = rows[0] + [{"t": "", "b": None}] * (n_cols - len(rows[0]))
    used = 1
    texts = [c["t"] for c in head]
    merged = any(c.get("m") for c in head)
    second = (rows[1] + [{"t": "", "b": None}] * (n_cols - len(rows[1]))) if len(rows) > 2 else None
    # a header of two rows in which some cells are merged over both rows ("S.No" beside
    # "Structure" above "Type"): the second row repeats the merged cells and holds no number
    stacked = second is not None and any(c.get("v") and c["t"] == h["t"] and c["t"] for c, h in zip(second, head)) \
        and not any(ch.isdigit() for c in second if not c.get("v") for ch in c["t"])
    if (merged or stacked) and second is not None:
        numeric = sum(1 for c in second if re.fullmatch(r"[\d.,+\-/ ]+", c["t"] or "x"))
        if numeric <= len(second) // 3:
            carried, last = [], ""
            for c in head:
                if c["t"]:
                    last = c["t"]
                carried.append(last if (c["t"] or c.get("m")) else "")
            texts = [(a + " " + b["t"]).strip() if b["t"] and a != b["t"] else (a or b["t"])
                     for a, b in zip(carried, second)]
            used = 2
    if len(rows) > used and _is_number_row(rows[used]):
        used += 1
    return texts, rows[used:], used


def split_header(rows: list[list[dict]]) -> tuple[list[str], list[list[dict]], int]:
    """Return (header texts, data rows, number of header rows).

    A merged first row is combined with the second row, a header printed over
    several grid rows is joined, and a row of column numbers under the header is
    skipped. Rows directly under the header that hold units or sub-headings
    ("(km)", "MCW", "SR") belong to the header: they have no digit and an empty
    first cell.
    """
    texts, data, used = _split_header_core(rows)
    texts = list(texts)
    extra = 0
    while extra < 3 and len(data) > extra + 1:
        row = data[extra]
        filled = [c for c in row if c["t"]]
        if not filled or (row and row[0]["t"]) or any(ch.isdigit() for c in filled for ch in c["t"]) \
                or any(len(c["t"]) > 40 for c in filled):
            break
        for j, c in enumerate(row):
            if c["t"] and j < len(texts) and c["t"] not in texts[j] and not c.get("v"):
                texts[j] = (texts[j] + " " + c["t"]).strip()
        extra += 1
    return texts, data[extra:], used + extra


def _is_header_repeat(row: list[dict], head_keys: list[str], head_words: set[str]) -> bool:
    """A row that prints the column headers again (on a continuation page)."""
    filled = [(j, re.sub(r"\W+", "", c["t"].lower())) for j, c in enumerate(row) if c["t"]]
    if len(filled) < 2:
        return False
    same = sum(1 for j, t in filled
               if t in head_words or (j < len(head_keys) and head_keys[j] and (t in head_keys[j] or head_keys[j] in t)))
    return same >= max(2, 0.6 * len(filled))


def join_parts(parts: list[TablePart], tol: float) -> list[list[TablePart]]:
    """Group table parts that continue over consecutive pages."""
    groups: list[list[TablePart]] = []
    by_page: dict[int, list[TablePart]] = {}
    for p in parts:
        by_page.setdefault(p.page_no, []).append(p)
    for page_no in sorted(by_page):
        page_parts = sorted(by_page[page_no], key=lambda p: p.bbox[1])
        for i, part in enumerate(page_parts):
            joined = False
            if i == 0 and groups:
                prev = groups[-1][-1]
                last_on_prev = prev.page_no == page_no - 1 and prev is sorted(
                    by_page.get(page_no - 1, []), key=lambda p: p.bbox[1])[-1]
                same_cols = len(part.col_x) == len(prev.col_x) and all(
                    abs(a - b) <= tol for a, b in zip(part.col_x, prev.col_x))
                n_prev = max(len(r) for r in prev.rows)
                n_cur = max(len(r) for r in part.rows)
                first = groups[-1][0]
                header_repeats = _norm_row(part.rows[0]) == _norm_row(first.rows[0])
                contd = bool(part.caption and re.search(r"cont(?:d|inued)", part.caption, re.I))
                same_caption = bool(part.caption and first.caption and
                                    table_ref(part.caption, 0, 0) == table_ref(first.caption, 0, 0))
                new_caption = bool(part.caption) and not contd and not same_caption
                if last_on_prev and n_prev == n_cur and (header_repeats or same_cols) and not new_caption:
                    groups[-1].append(part)
                    joined = True
            if not joined:
                groups.append([part])
    return groups


# ----------------------------------------------------------------------------- stage entry

def read_native(store, cfg, run_id: str) -> dict:
    """Read every text or table page with a text layer. Returns counts."""
    rcfg = cfg.settings["reader"]
    t0 = time.perf_counter()
    n_pages = n_tables = n_rows = 0
    for doc in store.documents():
        path = Path(doc["path"])
        if path.suffix.lower() not in PDF_EXT:
            continue
        a3 = cfg.settings["router"]["a3_area_pt2"] * cfg.settings["router"]["large_page_factor"]

        def normal_size(p) -> bool:
            st = json.loads(p["stats_json"] or "{}")
            return st.get("width_pt", 0) * st.get("height_pt", 0) <= a3

        # text and table pages, and any normal sized page with a text layer that was routed as a
        # drawing: a densely ruled table can look like line work to the router
        from dprcheck.extract.tables import caption_names_structures

        def is_title(line: str) -> bool:
            return caption_names_structures(line, cfg)

        max_paths = int(rcfg.get("max_paths_for_tables", 2500))

        def light(p) -> bool:      # a sheet with thousands of drawn lines is line work, and very slow to search
            return json.loads(p["stats_json"] or "{}").get("n_paths", 0) <= max_paths

        pages = [p for p in store.pages(doc["doc_id"]) if p["has_text"] and
                 ((p["page_type"] in ("text", "table") and (light(p) or normal_size(p) and p["page_type"] == "text"))
                  or (p["page_type"] == "drawing" and normal_size(p) and light(p)))]
        if not pages:
            continue
        parts: list[TablePart] = []
        try:
            with pdfplumber.open(path) as pl, fitz.open(path) as mu:
                prev_tail, prev_page_no = [], None
                for p in pages:
                    try:
                        pl_page = pl.pages[p["page_no"] - 1]
                        found = lattice_tables(pl_page)
                        found += ruled_text_tables(pl_page, [f.bbox for f in found])
                        if not found and p["page_type"] == "table":
                            body = (20.0, 30.0, float(pl_page.width) - 20.0, float(pl_page.height) - 40.0)
                            tt = text_table(pl_page, body, "text")
                            if tt:
                                found.append(tt)
                        found.sort(key=lambda f: f.bbox[1])
                        floor = 0.0
                        for f in found:
                            f.caption = find_caption(pl_page, f.bbox, rcfg["caption_search_pt"], floor, is_title)
                            floor = f.bbox[3]
                        if found and found[0].caption is None and prev_page_no == p["page_no"] - 1:
                            # a heading printed as the last line of the page before, above its footer
                            for ln in reversed(prev_tail):
                                if CAPTION_RE.match(ln) or (HEADING_RE.match(ln) and len(ln) <= 110):
                                    found[0].caption = ln
                                    break
                        try:
                            # only the text below the last table of this page can head a table on the next
                            top = max((f.bbox[3] for f in found), default=0.0)
                            area = pl_page.crop((0, min(top, float(pl_page.height) - 1), pl_page.width, pl_page.height))
                            tail = [clean(x) for x in (area.extract_text() or "").splitlines() if clean(x)]
                        except Exception:
                            tail = []
                        prev_tail, prev_page_no = tail[-5:], p["page_no"]
                    except Exception as e:
                        # a page that the PDF library cannot parse is reported, never dropped in silence
                        store.set_page_status(doc["doc_id"], p["page_no"], "unread",
                                              f"the page could not be parsed ({type(e).__name__})")
                        n_pages += 1
                        continue
                    parts.extend(found)
                    mu_page = mu[p["page_no"] - 1]
                    for b in mu_page.get_text("blocks"):
                        if b[6] == 0 and clean(b[4]):
                            store.insert("text_block", doc_id=doc["doc_id"], page_no=p["page_no"],
                                         bbox_json=json.dumps([round(v, 1) for v in display_rect(mu_page, b)]),
                                         text=clean(b[4]))
                    if p["page_type"] != "drawing" or found:
                        store.set_page_status(doc["doc_id"], p["page_no"], "read")
                    n_pages += 1
        except Exception as e:
            # the PDF library cannot open this file or one of its pages: say so for every page not read yet
            for p in pages:
                if store.page_status(doc["doc_id"], p["page_no"]) is None:
                    store.set_page_status(doc["doc_id"], p["page_no"], "unread",
                                          f"the file could not be parsed for tables ({type(e).__name__})")
        index_on_page: dict[int, int] = {}
        for group in join_parts(parts, rcfg["join_x_tolerance_pt"]):
            first = group[0]
            header, data, n_head = split_header(first.rows)
            rows_out = []
            header_cells = first.rows[0]
            head_keys = [re.sub(r"\W+", "", h.lower()) for h in header]
            head_words = {re.sub(r"\W+", "", c["t"].lower()) for r in first.rows[:n_head] for c in r if c["t"]}
            for part in group:
                body = data if part is first else part.rows
                if part is not first:
                    # the header is printed again on a continuation page, sometimes over two rows
                    while body and _is_header_repeat(body[0], head_keys, head_words):
                        body = body[1:]
                first_of_part = True
                for cells in body:
                    cells = [dict(c) for c in cells]
                    for j, c in enumerate(cells):
                        # a merged cell that only repeats the column header carries no value
                        if c.get("v") and j < len(head_keys) and re.sub(r"\W+", "", c["t"].lower()) in (head_keys[j], *head_words):
                            c.update(t="", v=False)
                    if not any(c["t"] for c in cells):
                        continue
                    if part is not first and first_of_part and rows_out:
                        # a cell merged over several rows continues across the page break
                        prev = rows_out[-1]["cells"]
                        for j, c in enumerate(cells):
                            if not c["t"] and j < len(prev) and prev[j].get("v") and prev[j]["t"]:
                                c.update(t=prev[j]["t"], v=True)
                    first_of_part = False
                    rows_out.append({"page": part.page_no, "row_no": len(rows_out) + 1,
                                     "cells": [{"t": c["t"], "b": c["b"], **({"v": True} if c.get("v") else {})}
                                               for c in cells]})
            if not rows_out:
                continue
            index_on_page[first.page_no] = index_on_page.get(first.page_no, 0) + 1
            ref = table_ref(first.caption, first.page_no, index_on_page[first.page_no])
            cells_json = {"header": header, "header_page": first.page_no,
                          "header_bbox": [c["b"] for c in header_cells],
                          "rows": rows_out, "n_cols": len(header), "method": first.method,
                          "bbox": list(first.bbox)}
            store.insert("raw_table", doc_id=doc["doc_id"], first_page=first.page_no,
                         last_page=group[-1].page_no, table_ref=ref, reader="native",
                         cells_json=json.dumps(cells_json, ensure_ascii=False), caption=first.caption,
                         run_id=run_id)
            n_tables += 1
            n_rows += len(rows_out)
    store.commit()
    store.log_stage(run_id, "read_native", time.perf_counter() - t0, pages=n_pages,
                    counts={"tables": n_tables, "rows": n_rows})
    return {"pages": n_pages, "tables": n_tables, "rows": n_rows}
