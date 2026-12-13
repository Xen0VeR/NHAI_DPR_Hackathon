"""Synthetic DPR package for tests and demos.

Everything written here is FICTITIOUS. The project, the chainages, the spans,
the widths, the rates and the amounts are invented test fixtures and carry no
engineering meaning. The package exists so that every stage can be run and
checked without the confidential sample DPR. Errors are planted on purpose and
listed in ``truth.json`` so that the pipeline can be scored against them.
"""
from __future__ import annotations

import csv
import json
import random
from pathlib import Path

import pymupdf as fitz
import numpy as np
from openpyxl import Workbook

A4 = (595.0, 842.0)
A1L = (2384.0, 1684.0)
MARK = "SYNTHETIC TEST DATA - fictitious values - not a real project"
PROJECT = "Four Laning of NH-000 (Fictitious), Km 0+000 to Km 30+000"

LABEL = {
    "major_bridge": "Major Bridge", "minor_bridge": "Minor Bridge", "box_culvert": "Box Culvert",
    "pipe_culvert": "Pipe Culvert", "flyover": "Flyover", "rob": "ROB", "vup": "VUP", "lvup": "LVUP",
    "pup": "PUP", "cup": "CUP",
}
REPORT_LABEL = {**LABEL, "minor_bridge": "MNB", "vup": "Vehicular Underpass", "rob": "Road Over Bridge"}

# (id, chainage m, type, spans [(count, length[, height])], deck width m)
STRUCTURES = [
    (1, 850, "box_culvert", [(1, 3.0, 3.0)], 12.0),
    (2, 1620, "pipe_culvert", [(2, 1.2)], 12.0),
    (3, 2450, "minor_bridge", [(2, 25.0)], 12.5),
    (4, 3100, "vup", [(1, 12.0)], 24.0),
    (5, 3980, "box_culvert", [(1, 4.0, 3.0)], 12.0),
    (6, 4760, "pipe_culvert", [(1, 1.2)], 12.0),
    (7, 5500, "minor_bridge", [(3, 20.0)], 12.5),
    (8, 6240, "box_culvert", [(2, 3.0, 3.0)], 12.0),
    (9, 7300, "minor_bridge", [(1, 30.0), (2, 15.0)], 12.5),
    (10, 8120, "lvup", [(1, 7.0)], 24.0),
    (11, 8900, "box_culvert", [(1, 6.0, 4.0)], 12.0),
    (12, 9800, "major_bridge", [(4, 30.0)], 12.5),
    (13, 10650, "pipe_culvert", [(3, 1.2)], 12.0),
    (14, 11400, "cup", [(1, 7.0)], 24.0),
    (15, 12450, "minor_bridge", [(2, 20.0)], 12.5),
    (16, 13200, "box_culvert", [(1, 3.0, 2.5)], 12.0),
    (17, 14100, "rob", [(1, 36.0), (2, 24.0)], 12.5),
    (18, 15050, "minor_bridge", [(1, 24.0)], 12.5),
    (19, 15900, "box_culvert", [(1, 5.0, 3.5)], 12.0),
    (20, 16800, "minor_bridge", [(2, 18.0)], 12.5),
    (21, 17650, "pipe_culvert", [(2, 0.9)], 12.0),
    (22, 18500, "minor_bridge", [(3, 15.0)], 12.5),
    (23, 19300, "vup", [(1, 12.0)], 24.0),
    (24, 20150, "box_culvert", [(3, 3.0, 3.0)], 12.0),
    (25, 21000, "minor_bridge", [(1, 33.3)], 12.5),
    (26, 21900, "flyover", [(2, 30.0), (1, 40.0), (2, 30.0)], 24.0),
    (27, 22800, "lvup", [(1, 7.0)], 24.0),
    (28, 23700, "box_culvert", [(1, 4.0, 4.0)], 12.0),
    (29, 24600, "major_bridge", [(5, 25.0)], 12.5),
    (30, 25500, "pipe_culvert", [(1, 0.9)], 12.0),
    (31, 26400, "box_culvert", [(2, 4.0, 3.0)], 12.0),
    (32, 27350, "pup", [(1, 5.0)], 24.0),
    (33, 28300, "box_culvert", [(1, 3.0, 3.0)], 12.0),
    (34, 29250, "pipe_culvert", [(2, 1.2)], 12.0),
]
# Culverts printed only on the scanned schedule page (and in the report list).
SCANNED = [
    (41, 1150, "pipe_culvert", [(1, 1.2)], 12.0),
    (42, 6900, "pipe_culvert", [(2, 1.2)], 12.0),
    (43, 13750, "pipe_culvert", [(1, 0.9)], 12.0),
    (44, 19850, "pipe_culvert", [(2, 0.9)], 12.0),
]
DRAWN_TYPES = {"major_bridge", "minor_bridge", "rob", "flyover", "vup", "lvup"}

SECTIONS_SCHEDULE = [  # from, to, lanes, carriageway width
    (0, 8500, "4L", 17.5),
    (8500, 15000, "4L", 17.5),
    (14800, 22000, "4L", 17.5),     # planted: overlaps the row above by 200 m
    (22000, 26000, "6L", 26.0),
    (26500, 30000, "4L", 17.5),     # planted: 500 m gap after the row above
]
SECTIONS_REPORT = [
    (0, 8500, "Four Lane", 17.5),
    (8500, 15000, "Six Lane", 17.5),        # planted: lane conflict
    (15000, 22000, "4 lane divided", 17.5),
    (22000, 26000, "6-Lane", 25.0),         # planted: width conflict
    (26500, 30000, "4L", 17.5),
]


def km_plus(m: float) -> str:
    return f"{int(m // 1000)}+{int(round(m % 1000)):03d}"


def km_dot(m: float) -> str:
    return f"Km {m / 1000:.3f}"


def spans_text(spans, style: str = "schedule") -> str:
    parts = []
    for sp in spans:
        n, length = sp[0], sp[1]
        if len(sp) == 3:
            parts.append(f"{n} x {length:.1f} x {sp[2]:.1f}")
        elif length < 2:   # pipe diameter
            parts.append(f"{n} x {int(round(length * 1000))} mm dia")
        elif style == "report":
            parts.append(f"{n} X {length:.1f} m")
        else:
            parts.append(f"{n} x {length:.1f}")
    return " + ".join(parts)


def total_length(spans) -> float:
    return sum(sp[0] * sp[1] for sp in spans)


# ----------------------------------------------------------------------------- drawing helpers

def _mark(page) -> None:
    page.insert_text((36, page.rect.height - 18), MARK, fontsize=7, color=(0.45, 0.45, 0.45))


def _prose(page, y: float, paragraphs: list[str], width: float = 523) -> float:
    for para in paragraphs:
        rect = fitz.Rect(36, y, 36 + width, y + 200)
        used = page.insert_textbox(rect, para, fontsize=10, align=fitz.TEXT_ALIGN_JUSTIFY)
        y += (200 - used) + 10 if used >= 0 else 210
    return y


def _table(page, x0: float, y0: float, widths: list[float], header: list[str], rows: list[list[str]],
           caption: str | None = None, row_h: float = 17.0, header_h: float = 28.0, font: float = 8.0,
           ruled: str = "full") -> tuple[float, list[fitz.Rect]]:
    """Draw a table. Returns the y below it and the row rectangles (without the header)."""
    y = y0
    if caption:
        page.insert_text((x0, y - 6), caption, fontsize=9.5, fontname="hebo")
    xs = [x0]
    for w in widths:
        xs.append(xs[-1] + w)
    shape = page.new_shape()

    def hline(yy):
        shape.draw_line((xs[0], yy), (xs[-1], yy))
        shape.finish(width=0.6, color=(0, 0, 0))

    hline(y)
    for i, h in enumerate(header):
        page.insert_textbox(fitz.Rect(xs[i] + 2, y + 3, xs[i + 1] - 2, y + header_h), h, fontsize=font,
                            fontname="hebo", align=fitz.TEXT_ALIGN_CENTER)
    y += header_h
    hline(y)
    rects = []
    for row in rows:
        for i, cell in enumerate(row):
            if cell:
                page.insert_text((xs[i] + 4, y + row_h - 5.5), str(cell), fontsize=font)
        rects.append(fitz.Rect(xs[0], y, xs[-1], y + row_h))
        y += row_h
        if ruled == "full":
            hline(y)
    if ruled != "full":
        hline(y)
    if ruled == "full":
        for x in xs:
            shape.draw_line((x, y0), (x, y))
            shape.finish(width=0.6, color=(0, 0, 0))
    shape.commit()
    return y, rects


def _rasterise(src_doc, page_index: int, dpi: int = 110) -> fitz.Document:
    """Return a one page PDF that holds the page as a single image (a 'scan')."""
    page = src_doc[page_index]
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    out = fitz.open()
    new = out.new_page(width=page.rect.width, height=page.rect.height)
    new.insert_image(new.rect, pixmap=pix)
    return out


def _photo(rng: random.Random, w: int = 900, h: int = 600, kind: str = "photo") -> fitz.Pixmap:
    nrng = np.random.default_rng(rng.randint(0, 10 ** 6))
    if kind == "photo":
        yy, xx = np.mgrid[0:h, 0:w]
        base = 110 + 60 * np.sin(xx / 97.0) * np.cos(yy / 61.0) + 30 * (yy / h)
        img = np.stack([base + nrng.normal(0, 18, (h, w)) + s for s in (10, 0, -15)], axis=-1)
    else:  # map: pale ground with coloured line work
        img = np.full((h, w, 3), 236.0) + nrng.normal(0, 3, (h, w, 3))
        for _ in range(40):
            x, y = nrng.integers(0, w), nrng.integers(0, h)
            colour = nrng.integers(40, 200, 3)
            for _ in range(600):
                x = int(np.clip(x + nrng.integers(-2, 4), 0, w - 1))
                y = int(np.clip(y + nrng.integers(-2, 3), 0, h - 1))
                img[max(0, y - 1):y + 1, max(0, x - 1):x + 1] = colour
    arr = np.clip(img, 0, 255).astype(np.uint8)
    return fitz.Pixmap(fitz.csRGB, w, h, arr.tobytes(), False)


# ----------------------------------------------------------------------------- documents

SCHED_HEADER = ["Sl.\nNo.", "Chainage\n(Km)", "Type of Structure", "Span Arrangement\n(m)",
                "Total Length\n(m)", "Deck Width\n(m)", "Remarks"]
SCHED_WIDTHS = [32, 62, 100, 120, 62, 58, 89]
REPORT_HEADER = ["S. No.", "Location (Km)", "Type of Structure", "Span Arrangement", "Length (m)",
                 "Deck Width (mm)"]
REPORT_WIDTHS = [34, 75, 105, 170, 62, 77]


def _schedule_rows(plants: dict) -> list[list[str]]:
    rows = []
    for i, (sid, ch, typ, spans, width) in enumerate(STRUCTURES, start=1):
        row = [str(i), km_plus(ch), LABEL[typ], spans_text(spans), f"{total_length(spans):.2f}",
               f"{width:.2f}", "New construction"]
        if sid == plants["k04_empty_span"]:
            row[3] = ""
        if sid == plants["k05_bad_length"]:
            row[4] = "as per site"
        rows.append(row)
    return rows


def _report_rows(plants: dict) -> list[list[str]]:
    items = [s for s in STRUCTURES if s[0] != plants["k01_missing_in_report"]] + list(SCANNED)
    items.append((90, plants["k02_report_only_ch"], "box_culvert", [(1, 3.0, 3.0)], 12.0))
    items.sort(key=lambda s: s[1])
    rows = []
    for i, (sid, ch, typ, spans, width) in enumerate(items, start=1):
        length = total_length(spans)
        row = [str(i), km_dot(ch), REPORT_LABEL[typ], spans_text(spans, "report"), f"{length:.1f}",
               f"{int(round(width * 1000))}"]
        if sid == plants["c01_type"]:
            row[2] = "Major Bridge"
        if sid == plants["c02_span"]:
            row[3] = "2 X 30.0 m"
        if sid == plants["c03_length"]:
            row[4] = f"{length + 2.0:.1f}"
        if sid == plants["c03_width"]:
            row[5] = "12000"
        if sid == plants["c04_chainage"]:
            row[1] = km_dot(ch + 8)
        if sid == plants["rounding_ok"]:
            row[4] = "33"
        rows.append(row)
    return rows


def build_schedule(out: Path, plants: dict, rng: random.Random) -> dict:
    doc = fitz.open()
    p = doc.new_page(width=A4[0], height=A4[1])
    p.insert_text((36, 60), "SCHEDULE - B", fontsize=16, fontname="hebo")
    p.insert_text((36, 82), "DEVELOPMENT OF THE PROJECT HIGHWAY", fontsize=12, fontname="hebo")
    _prose(p, 110, [
        f"This schedule describes the development of the project highway, {PROJECT}. The work "
        "comprises widening of the existing carriageway, construction of new structures and the "
        "provision of service roads at the locations listed in the tables that follow.",
        "The structures to be built are listed in Table B-1 with their design chainage, type, span "
        "arrangement, total length and deck width. The lane configuration and the carriageway width "
        "of each road section are listed in Table B-2. Additional pipe culverts identified during "
        "the joint site inspection are listed in Table B-3, which is included as a scanned sheet.",
        "All chainages refer to the design centre line of the main carriageway. Where a value in "
        "this schedule differs from a drawing, the matter shall be referred to the Authority for a "
        "decision before construction begins. This document was generated for software testing only "
        "and every value in it is fictitious.",
    ])
    _mark(p)

    rows = _schedule_rows(plants)
    first, second = rows[:28], rows[28:]
    truth_rows = []
    for page_rows in (first, second):
        p = doc.new_page(width=A4[0], height=A4[1])
        cap = "Table B-1: Schedule of Structures" + ("" if page_rows is first else " (contd.)")
        _table(p, 36, 70, SCHED_WIDTHS, SCHED_HEADER, page_rows, caption=cap)
        _mark(p)
        for r in page_rows:
            truth_rows.append({"page": doc.page_count, "cells": r})

    p = doc.new_page(width=A4[0], height=A4[1])
    sec_rows = [[str(i), km_plus(a), km_plus(b), f"{(b - a) / 1000:.3f}", lanes, f"{w:.2f}"]
                for i, (a, b, lanes, w) in enumerate(SECTIONS_SCHEDULE, start=1)]
    _table(p, 36, 70, [35, 80, 80, 80, 130, 118],
           ["Sl. No.", "From (Km)", "To (Km)", "Length (Km)", "Lane Configuration", "Carriageway\nWidth (m)"],
           sec_rows, caption="Table B-2: Schedule of Road Sections")
    _prose(p, 220, ["The lane configuration above applies to the main carriageway. Paved shoulders "
                    "and service roads are described in the typical cross sections."])
    _mark(p)
    sections_page = doc.page_count

    # scanned sheet: a table page turned into a single image
    tmp = fitz.open()
    tp = tmp.new_page(width=A4[0], height=A4[1])
    scan_rows = [[str(i), km_plus(ch), LABEL[typ], spans_text(spans), f"{total_length(spans):.2f}",
                  f"{w:.2f}", "Additional"] for i, (sid, ch, typ, spans, w) in enumerate(SCANNED, start=1)]
    _table(tp, 36, 90, SCHED_WIDTHS, SCHED_HEADER, scan_rows, caption="Table B-3: Schedule of Additional Culverts",
           row_h=20, font=9, header_h=40)
    scan = _rasterise(tmp, 0, dpi=150)
    doc.insert_pdf(scan)
    scanned_page = doc.page_count
    doc.new_page(width=A4[0], height=A4[1])   # blank page
    path = out / "Schedule_B_Technical_Schedules.pdf"
    doc.set_metadata({"title": "Schedule B - Technical Schedules (synthetic)"})
    doc.save(path)
    return {"path": path, "rows": truth_rows, "sections_page": sections_page, "scanned_page": scanned_page,
            "blank_page": doc.page_count,
            "page_types": ["text", "table", "table", "table", "table", "blank"]}


def build_report(out: Path, plants: dict, rng: random.Random) -> dict:
    doc = fitz.open()
    p = doc.new_page(width=A4[0], height=A4[1])
    p.insert_text((36, 60), "CHAPTER 5", fontsize=14, fontname="hebo")
    p.insert_text((36, 82), "STRUCTURES AND CROSS DRAINAGE WORKS", fontsize=12, fontname="hebo")
    _prose(p, 110, [
        f"This chapter of the Detailed Project Report for {PROJECT} presents the inventory and the "
        "improvement proposals for bridges, grade separated structures and cross drainage works "
        "along the project road. The proposals follow the condition survey and the hydraulic study "
        "reported in the earlier chapters.",
        "The existing structures were inspected for their structural condition and for the adequacy "
        "of the waterway. Structures in poor condition or with an inadequate waterway are proposed "
        "for reconstruction. The remaining structures are proposed to be widened to match the "
        "cross section of the improved road.",
        "A summary of the proposed structures by type is given in Table 5.1. The complete list with "
        "location, span arrangement and deck width is given in Table 5.2. The lane configuration "
        "adopted for each road section is given in Table 5.3. Every value in this document is "
        "fictitious and was generated for software testing only.",
    ])
    _mark(p)

    # summary page
    p = doc.new_page(width=A4[0], height=A4[1])
    p.insert_text((36, 60), "5.2 Summary of Proposed Structures", fontsize=11, fontname="hebo")
    y = _prose(p, 76, ["The number of structures proposed along the project road is summarised below."])
    counts: dict[str, int] = {}
    for s in list(STRUCTURES) + list(SCANNED):
        counts[s[2]] = counts.get(s[2], 0) + 1
    stated = dict(counts)
    stated["minor_bridge"] += 1                       # planted: summary count is one too high
    order = ["major_bridge", "minor_bridge", "flyover", "rob", "vup", "lvup", "pup", "cup",
             "box_culvert", "pipe_culvert"]
    srows = [[str(i), LABEL[t], str(stated[t])] for i, t in enumerate(order, start=1)]
    srows.append(["", "Total", str(sum(stated.values()))])
    _table(p, 120, y + 30, [45, 200, 90], ["S. No.", "Type of Structure", "Nos."], srows,
           caption="Table 5.1: Summary of Structures")
    _mark(p)
    summary_page = doc.page_count

    rows = _report_rows(plants)
    truth_rows = []
    chunks = [rows[:34], rows[34:]]
    for k, page_rows in enumerate(chunks):
        if not page_rows:
            continue
        p = doc.new_page(width=A4[0], height=A4[1])
        cap = "Table 5.2: List of Proposed Structures" + ("" if k == 0 else " (contd.)")
        _table(p, 36, 70, REPORT_WIDTHS, REPORT_HEADER, page_rows, caption=cap, header_h=20, ruled="horizontal")
        _mark(p)
        for r in page_rows:
            truth_rows.append({"page": doc.page_count, "cells": r})

    p = doc.new_page(width=A4[0], height=A4[1])
    sec_rows = [[str(i), f"{km_plus(a)} to {km_plus(b)}", lanes, f"{w:.1f}"]
                for i, (a, b, lanes, w) in enumerate(SECTIONS_REPORT, start=1)]
    _table(p, 60, 70, [45, 170, 140, 120], ["S. No.", "Chainage (Km)", "Lane Configuration",
                                             "Carriageway Width (m)"],
           sec_rows, caption="Table 5.3: Lane Configuration of Project Road", header_h=20)
    _mark(p)
    sections_page = doc.page_count

    p = doc.new_page(width=A4[0], height=A4[1])
    p.insert_image(fitz.Rect(40, 60, 555, 640), pixmap=_photo(rng, kind="photo"), keep_proportion=False)
    p.insert_text((40, 660), "Photo 5.1: View of the existing crossing (synthetic image)", fontsize=9)
    _mark(p)
    p = doc.new_page(width=A4[0], height=A4[1])
    p.insert_image(fitz.Rect(40, 60, 555, 640), pixmap=_photo(rng, kind="map"), keep_proportion=False)
    p.insert_text((40, 660), "Figure 5.2: Alignment plan of the project road (synthetic image)", fontsize=9)
    _mark(p)
    path = out / "Main_Report_Chapter_5_Structures.pdf"
    doc.set_metadata({"title": "Main Report - Chapter 5 Structures (synthetic)"})
    doc.save(path)
    types = ["text", "table"] + ["table"] * sum(1 for c in chunks if c) + ["table", "photo", "map"]
    return {"path": path, "rows": truth_rows, "summary_page": summary_page, "stated": stated,
            "sections_page": sections_page, "page_types": types}


def _drawing_page(doc, rng: random.Random, title: str, drg_no: str, rev: str) -> None:
    w, h = A1L
    p = doc.new_page(width=w, height=h)
    shape = p.new_shape()
    shape.draw_rect(fitz.Rect(40, 40, w - 40, h - 40))
    shape.finish(width=2, color=(0, 0, 0))
    # fictitious line work: an elevation with piers, a deck and hatching
    base_y = 700 + rng.randint(-60, 60)
    n_spans = rng.randint(2, 5)
    span_w = (w - 700) / n_spans
    for i in range(n_spans + 1):
        x = 200 + i * span_w
        shape.draw_rect(fitz.Rect(x - 14, base_y, x + 14, base_y + 260))
        shape.finish(width=1, color=(0, 0, 0))
        for k in range(12):
            shape.draw_line((x - 14, base_y + 20 * k), (x + 14, base_y + 20 * k + 14))
            shape.finish(width=0.4, color=(0, 0, 0))
    shape.draw_rect(fitz.Rect(180, base_y - 46, 220 + n_spans * span_w, base_y))
    shape.finish(width=1.2, color=(0, 0, 0))
    for _ in range(420):
        x, y = rng.uniform(80, w - 760), rng.uniform(80, h - 120)
        dx, dy = rng.uniform(-60, 60), rng.uniform(-30, 30)
        shape.draw_line((x, y), (x + dx, y + dy))
        shape.finish(width=0.3, color=(0, 0, 0))
    shape.commit()
    for i in range(n_spans):
        p.insert_text((200 + i * span_w + span_w / 2 - 20, base_y - 60), "SPAN", fontsize=9)
    p.insert_text((200, base_y + 300), "ELEVATION", fontsize=14, fontname="hebo")
    p.insert_text((200, 140), "NOTES: 1. ALL DIMENSIONS ARE IN MILLIMETRES UNLESS NOTED.", fontsize=9)

    # title block, bottom right
    bx0, by0, bx1, by1 = w - 700, h - 300, w - 40, h - 40
    tb = p.new_shape()
    tb.draw_rect(fitz.Rect(bx0, by0, bx1, by1))
    tb.finish(width=1.5, color=(0, 0, 0))
    ys = [by0 + 52, by0 + 134, by0 + 186]
    for yy in ys:
        tb.draw_line((bx0, yy), (bx1, yy))
        tb.finish(width=0.8, color=(0, 0, 0))
    tb.draw_line((bx0 + 330, ys[1]), (bx0 + 330, by1))
    tb.finish(width=0.8, color=(0, 0, 0))
    tb.commit()
    p.insert_text((bx0 + 10, by0 + 20), "PROJECT:", fontsize=9, fontname="hebo")
    p.insert_text((bx0 + 10, by0 + 40), PROJECT.upper(), fontsize=10)
    p.insert_text((bx0 + 10, ys[0] + 20), "TITLE:", fontsize=9, fontname="hebo")
    p.insert_textbox(fitz.Rect(bx0 + 10, ys[0] + 26, bx1 - 10, ys[1] - 4), title, fontsize=13, fontname="hebo")
    p.insert_text((bx0 + 10, ys[1] + 20), "DRG. NO.:", fontsize=9, fontname="hebo")
    p.insert_text((bx0 + 10, ys[1] + 42), drg_no, fontsize=12)
    p.insert_text((bx0 + 340, ys[1] + 20), "SCALE:", fontsize=9, fontname="hebo")
    p.insert_text((bx0 + 340, ys[1] + 42), "1:200", fontsize=12)
    p.insert_text((bx0 + 10, ys[2] + 20), "REV:", fontsize=9, fontname="hebo")
    p.insert_text((bx0 + 10, ys[2] + 42), rev, fontsize=12)
    p.insert_text((bx0 + 340, ys[2] + 20), "DATE:", fontsize=9, fontname="hebo")
    p.insert_text((bx0 + 340, ys[2] + 42), "DEC 2026", fontsize=12)
    p.insert_text((60, h - 50), MARK, fontsize=8, color=(0.45, 0.45, 0.45))


def build_drawings(out: Path, plants: dict, rng: random.Random) -> dict:
    drawn = [s for s in STRUCTURES if s[2] in DRAWN_TYPES and s[0] != plants["k01_missing_in_report"]]
    entries = []
    for n, (sid, ch, typ, spans, width) in enumerate(drawn, start=1):
        label = LABEL[typ]
        if sid == plants["drawing_type_conflict"]:
            label = "LVUP" if typ == "vup" else "VUP"
        entries.append({"sid": sid, "drg_no": f"NH000/STR/GAD/{n:03d}", "rev": "R0" if n % 3 else "R1",
                        "title": f"GENERAL ARRANGEMENT DRAWING OF {label.upper()} AT KM {km_plus(ch)}",
                        "chainage_m": ch, "type_printed": label})
    n = len(entries) + 1
    entries.append({"sid": 91, "drg_no": f"NH000/STR/GAD/{n:03d}", "rev": "R0",
                    "title": f"GENERAL ARRANGEMENT DRAWING OF PUP AT KM {km_plus(plants['k02_drawing_only_ch'])}",
                    "chainage_m": plants["k02_drawing_only_ch"], "type_printed": "PUP"})
    doc = fitz.open()
    p = doc.new_page(width=A4[0], height=A4[1])
    lrows = [[str(i), e["drg_no"], e["title"].title().replace(" Km ", " Km ").replace(" At ", " at ")
              .replace(" Of ", " of "), e["rev"]] for i, e in enumerate(entries, start=1)]
    _table(p, 36, 70, [35, 120, 320, 48], ["Sl. No.", "Drawing No.", "Title of Drawing", "Rev."], lrows,
           caption="List of Drawings - Volume IX: Structures", header_h=20, font=7.5)
    _mark(p)
    vector = fitz.open()
    for e in entries:
        _drawing_page(vector, rng, e["title"], e["drg_no"], e["rev"])
    n_scan = 2
    for i, e in enumerate(entries):
        if i >= len(entries) - n_scan:      # the last sheets are scans without a text layer
            doc.insert_pdf(_rasterise(vector, i, dpi=110))
            e["scanned"] = True
        else:
            doc.insert_pdf(vector, from_page=i, to_page=i)
            e["scanned"] = False
        e["page"] = doc.page_count
    path = out / "Drawings_Volume_IX_Structures.pdf"
    doc.set_metadata({"title": "Drawings Volume IX - Structures (synthetic)"})
    doc.save(path, deflate=True)
    return {"path": path, "entries": entries, "page_types": ["table"] + ["drawing"] * len(entries)}


def build_boq(out: Path, plants: dict) -> dict:
    n_type = {}
    for s in STRUCTURES:
        n_type[s[2]] = n_type.get(s[2], 0) + 1
    wb = Workbook()
    ws = wb.active
    ws.title = "Bill 1 Structures"
    ws.append(["BILL OF QUANTITIES (SYNTHETIC TEST DATA)"])
    ws.append([PROJECT])
    ws.append(["Bill No. 1: Structures"])
    ws.append([])
    ws.append(["Item No.", "Description", "Unit", "Quantity", "Rate (Rs.)", "Amount (Rs.)"])
    truth = []
    items1 = [
        ("1.01", "Construction of Major Bridge complete as per drawings", "Nos", n_type["major_bridge"], 185000000.0),
        ("1.02", "Construction of Minor Bridge complete as per drawings", "Nos", n_type["minor_bridge"] + 1, 42500000.0),
        ("1.03", "Construction of Box Culvert complete as per drawings", "Nos", n_type["box_culvert"], 3850000.0),
        ("1.04", "Construction of Pipe Culvert complete as per drawings", "Nos", n_type["pipe_culvert"], 1250000.0),
        ("1.05", "Reinforced cement concrete M35 in superstructure", "Cum", 12450.5, 9850.0),
        ("1.06", "High yield strength deformed bars in superstructure", "MT", 1865.25, 78500.0),
        ("1.07", "Reinforced cement concrete M35 in superstructure", "Cum", 830.0, 9850.0),
        ("1.08", "Elastomeric bearings", "Nos", 240, 18500.0),
    ]
    amounts = []
    for item_no, desc, unit, qty, rate in items1:
        amount = round(qty * rate, 2)
        if item_no == plants["a01_item"]:
            amount = round(amount + 250000.0, 2)          # planted: amount differs from qty x rate
        ws.append([item_no, desc, unit, qty, rate, amount])
        amounts.append(amount)
        truth.append({"sheet": ws.title, "row": ws.max_row, "item_no": item_no, "amount": amount})
    ws.append(["", "Sub Total of Bill No. 1", "", "", "", round(sum(amounts), 2)])
    sub1_row = ws.max_row

    ws2 = wb.create_sheet("Bill 2 Road Works")
    ws2.append(["BILL OF QUANTITIES (SYNTHETIC TEST DATA)"])
    ws2.append(["Bill No. 2: Road Works"])
    ws2.append([])
    ws2.append(["Item No.", "Description of Item", "Unit", "Qty", "Rate (Rs.)", "Amount (Rs.)"])
    items2 = [
        ("2.01", "Earthwork in excavation for roadway", "Cum", 485000.0, 145.0),
        ("2.02", "Granular sub base", "Cum", 126500.0, 2350.0),
        ("2.03", "Wet mix macadam", "Cum", 98400.0, 2680.0),
        ("2.04", "Dense bituminous macadam", "Cum", 41250.0, 9450.0),
        ("2.05", "Bituminous concrete", "Cum", 16800.0, 10850.0),
    ]
    amounts2 = []
    for item_no, desc, unit, qty, rate in items2:
        amount = round(qty * rate, 2)
        ws2.append([item_no, desc, unit, qty, rate, amount])
        amounts2.append(amount)
    ws2.append(["", "Sub Total of Bill No. 2", "", "", "", round(sum(amounts2) + 5000000.0, 2)])  # planted
    sub2_row = ws2.max_row
    path = out / "BOQ_Cost_Estimate.xlsx"
    wb.save(path)
    return {"path": path, "items": truth, "sub1_row": sub1_row, "sub2_row": sub2_row,
            "minor_bridge_boq": n_type["minor_bridge"] + 1, "minor_bridge_schedule": n_type["minor_bridge"]}


# ----------------------------------------------------------------------------- package

PLANTS = {
    "c01_type": 3,                 # report prints Major Bridge for a minor bridge
    "c02_span": 7,                 # report prints 2 X 30.0 m against 3 x 20.0
    "c03_length": 9,               # report total length is 2 m longer
    "c03_width": 12,               # report deck width 12000 mm against 12.50 m
    "c04_chainage": 15,            # report chainage is 8 m off
    "k01_missing_in_report": 18,   # in the schedule only
    "k02_report_only_ch": 4400,    # box culvert printed in the report only
    "k02_drawing_only_ch": 21300,  # PUP drawing without a schedule row
    "k04_empty_span": 20,          # empty span cell in the schedule
    "k05_bad_length": 22,          # unparsable length cell in the schedule
    "rounding_ok": 25,             # 33.30 against 33: rounding, must not be reported
    "drawing_type_conflict": 23,   # drawing title prints LVUP for a VUP
    "a01_item": "1.05",
}


def build(out_dir: str | Path, seed: int = 20261212) -> dict:
    """Write the synthetic package and its truth file. Returns the truth dict."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    sched = build_schedule(out, PLANTS, rng)
    report = build_report(out, PLANTS, rng)
    drawings = build_drawings(out, PLANTS, rng)
    boq = build_boq(out, PLANTS)
    (out / "manifest.yaml").write_text(
        "# Document roles for the synthetic package\nroles:\n"
        f"  {sched['path'].name}: schedule\n  {report['path'].name}: report\n"
        f"  {drawings['path'].name}: drawing\n  {boq['path'].name}: boq\n", encoding="utf-8")
    by_id = {s[0]: s for s in STRUCTURES}

    def ch(sid):
        return by_id[sid][1]

    expected = [
        {"plant": "c01_type", "rules": ["C01"], "chainage_m": ch(3), "note": "Minor Bridge vs Major Bridge",
         "fallback_rules": ["C01", "K01", "K02"]},
        {"plant": "c02_span", "rules": ["C02"], "chainage_m": ch(7)},
        {"plant": "c03_length", "rules": ["C03"], "chainage_m": ch(9), "attribute": "total_length_m"},
        {"plant": "c03_width", "rules": ["C03"], "chainage_m": ch(12), "attribute": "deck_width_m"},
        {"plant": "c04_chainage", "rules": ["C04"], "chainage_m": ch(15)},
        {"plant": "c05_lane", "rules": ["C05"], "chainage_m": 8500, "attribute": "lane_configuration"},
        {"plant": "c05_width", "rules": ["C05"], "chainage_m": 22000, "attribute": "carriageway_width_m"},
        {"plant": "k01_missing_in_report", "rules": ["K01"], "chainage_m": ch(18)},
        {"plant": "k02_report_only", "rules": ["K02"], "chainage_m": PLANTS["k02_report_only_ch"]},
        {"plant": "k02_drawing_only", "rules": ["K02"], "chainage_m": PLANTS["k02_drawing_only_ch"]},
        {"plant": "k03_summary", "rules": ["K03"], "structure_type": "minor_bridge"},
        {"plant": "k04_empty_span", "rules": ["K04"], "chainage_m": ch(20)},
        {"plant": "k05_bad_length", "rules": ["K05"], "chainage_m": ch(22)},
        {"plant": "k05_unread_scan", "rules": ["K05"], "doc": sched["path"].name, "page": sched["scanned_page"],
         "only_without": "ocr"},
        {"plant": "k06_overlap", "rules": ["K06"], "chainage_m": 14800},
        {"plant": "k06_gap", "rules": ["K06"], "chainage_m": 26000},
        {"plant": "drawing_type_conflict", "rules": ["C01"], "chainage_m": ch(23),
         "fallback_rules": ["C01", "K02"]},
        {"plant": "a01_amount", "rules": ["A01"], "item_no": "1.05"},
        {"plant": "a02_subtotal", "rules": ["A02"], "sheet": "Bill 2 Road Works"},
        {"plant": "a03_duplicate", "rules": ["A03"], "item_no": "1.05"},
        {"plant": "a04_count", "rules": ["A04"], "structure_type": "minor_bridge"},
    ]
    must_not = [
        {"plant": "rounding_ok", "rules": ["C03"], "chainage_m": ch(25),
         "note": "33.30 m against 33: a rounding difference that must be dropped"},
    ]
    truth = {
        "note": "Synthetic package. Every value is fictitious.",
        "seed": seed,
        "documents": {
            "schedule": sched["path"].name, "report": report["path"].name,
            "drawing": drawings["path"].name, "boq": boq["path"].name,
        },
        "page_types": {
            sched["path"].name: sched["page_types"], report["path"].name: report["page_types"],
            drawings["path"].name: drawings["page_types"],
        },
        "schedule_rows": sched["rows"], "report_rows": report["rows"],
        "schedule_header": [h.replace("\n", " ") for h in SCHED_HEADER], "report_header": REPORT_HEADER,
        "drawings": drawings["entries"],
        "scanned_page": sched["scanned_page"],
        "expected": expected, "must_not": must_not,
        "scan_consequence": {"rule": "K02", "chainages_m": [s[1] for s in SCANNED],
                             "note": "reported only while the scanned schedule page is unread"},
    }
    (out / "truth.json").write_text(json.dumps(truth, indent=1, default=str), encoding="utf-8")
    return truth


def write_labels(truth: dict, labels_dir: str | Path) -> dict:
    """Label files for the synthetic package, in the formats of spec section 12."""
    labels = Path(labels_dir)
    labels.mkdir(parents=True, exist_ok=True)
    sched, report = truth["documents"]["schedule"], truth["documents"]["report"]
    fields_s = [None, "chainage_m", "structure_type", "span_arrangement", "total_length_m", "deck_width_m", "remarks"]
    fields_r = [None, "chainage_m", "structure_type", "span_arrangement", "total_length_m", "deck_width_m"]
    n = 0
    with open(labels / "rows.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["doc", "page", "table_ref", "row_no", "attribute", "value"])
        for doc, ref, rows, fields in ((sched, "Table B-1", truth["schedule_rows"], fields_s),
                                       (report, "Table 5.2", truth["report_rows"], fields_r)):
            for i, row in enumerate(rows[:25], start=1):
                for fld, cell in zip(fields, row["cells"]):
                    if fld and cell:
                        w.writerow([doc, row["page"], ref, i, fld, cell])
                        n += 1
    with open(labels / "pages.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["doc", "page", "page_type"])
        for doc, types in truth["page_types"].items():
            for i, t in enumerate(types, start=1):
                w.writerow([doc, i, t])
    with open(labels / "titleblocks.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["doc", "page", "drawing_no"])
        for e in truth["drawings"]:
            w.writerow([truth["documents"]["drawing"], e["page"], e["drg_no"]])
    return {"rows.csv": n}


# ----------------------------------------------------------------------------- decision labels

COLUMN_ITEMS = [
    # kind, header, three sample cells, field
    ("structure", "Proposed Span Configuration", ["3 x 20.0", "1 x 6.0 x 4.0", "2 x 25.0"], "span_arrangement"),
    ("structure", "Str. Location (Km)", ["12+450", "3+100", "21+900"], "chainage_m"),
    ("structure", "Category of Structure", ["Minor Bridge", "Box Culvert", "VUP"], "structure_type"),
    ("structure", "Overall Length of Bridge (m)", ["60.00", "120.00", "24.00"], "total_length_m"),
    ("structure", "Width of Deck Slab (m)", ["12.50", "24.00", "12.00"], "deck_width_m"),
    ("structure", "Proposed Chainage of Centre", ["Km 5.500", "Km 9.800", "Km 14.100"], "chainage_m"),
    ("structure", "Nos. and Length of Spans", ["2 x 18.0", "1 x 30.0 + 2 x 15.0", "4 x 30.0"], "span_arrangement"),
    ("structure", "Kind of Crossing Structure", ["ROB", "Flyover", "Major Bridge"], "structure_type"),
    ("structure", "Bridge Length (m)", ["50.0", "84.0", "36.0"], "total_length_m"),
    ("structure", "Deck Slab Width (mm)", ["12500", "24000", "12000"], "deck_width_m"),
    ("structure", "Improvement Proposal / Remarks", ["New construction", "Widening", "Reconstruction"], "remarks"),
    ("structure", "Village", ["Rampur", "Sitapur", "Lakhanpur"], "none"),
    ("structure", "Side", ["LHS", "RHS", "Both"], "none"),
    ("structure", "District", ["North", "North", "East"], "none"),
    ("section", "Start of Section (Km)", ["0+000", "8+500", "22+000"], "from_chainage_m"),
    ("section", "End of Section (Km)", ["8+500", "15+000", "26+000"], "to_chainage_m"),
    ("section", "Number of Traffic Lanes", ["4L", "Six Lane", "4 lane divided"], "lane_configuration"),
    ("section", "Paved Carriageway Width (m)", ["17.5", "26.0", "17.5"], "carriageway_width_m"),
    ("section", "Stretch (Km to Km)", ["0+000 to 8+500", "8+500 to 15+000", "15+000 to 22+000"], "chainage_range"),
    ("section", "Section Length (Km)", ["8.500", "6.500", "7.000"], "section_length_m"),
    ("section", "Terrain", ["Plain", "Rolling", "Plain"], "none"),
    ("section", "Pavement Type", ["Flexible", "Rigid", "Flexible"], "none"),
    ("boq_item", "Particulars of Work", ["Granular sub base", "Wet mix macadam", "Elastomeric bearings"], "description"),
    ("boq_item", "Estimated Qty.", ["126500", "98400", "240"], "quantity"),
    ("boq_item", "Unit Price (Rs.)", ["2350.00", "2680.00", "18500.00"], "rate"),
    ("boq_item", "Total Value (Rs.)", ["297275000", "263712000", "4440000"], "amount"),
    ("boq_item", "Unit of Measurement", ["Cum", "MT", "Nos"], "unit"),
    ("boq_item", "Bill Item Ref.", ["2.02", "2.03", "1.08"], "item_no"),
    ("boq_item", "Clause of Technical Specification", ["401", "406", "2005"], "none"),
    ("summary_count", "Kind of Structure", ["Major Bridge", "Minor Bridge", "Box Culvert"], "structure_type"),
    ("summary_count", "Proposed Numbers", ["2", "8", "10"], "count"),
    ("drawing", "Drg. Reference", ["NH000/STR/GAD/001", "NH000/STR/GAD/002", "NH000/STR/GAD/003"], "drawing_no"),
    ("drawing", "Name of the Drawing", ["General Arrangement of Minor Bridge", "GAD of VUP", "GAD of ROB"], "title"),
    ("drawing", "Rev. Mark", ["R0", "R1", "R0"], "revision"),
]


def write_decision_labels(labels_dir: str | Path, seed: int = 20261212) -> dict:
    """Constructed items for the three decision questions.

    These are built by rule from fictitious values, not typed from a DPR. They
    let the calibration and the decision evaluation run before the team has
    hand labelled the sample DPR. Numbers measured on them say how a model
    handles constructed cases, not how it performs on the real sample.
    """
    labels = Path(labels_dir)
    labels.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    bridges = [s for s in STRUCTURES if s[2] in ("minor_bridge", "major_bridge", "rob", "flyover")]
    others = [s for s in STRUCTURES if s[2] not in ("minor_bridge", "major_bridge", "rob", "flyover")]

    def rec_schedule(ch, typ, spans, width):
        return {"document": "schedule", "chainage": f"Km {km_plus(ch)}", "structure_type": LABEL[typ],
                "span_arrangement": spans_text(spans), "total_length_m": round(total_length(spans), 2),
                "deck_width_m": width}

    def rec_report(ch, typ, spans, width):
        return {"document": "report", "chainage": f"Km {km_plus(ch)}", "structure_type": REPORT_LABEL[typ],
                "span_arrangement": spans_text(spans, "report"), "total_length_m": round(total_length(spans), 1),
                "deck_width_m": width}

    def rec_drawing(ch, typ):
        return {"document": "drawing", "chainage": f"Km {km_plus(ch)}", "structure_type": LABEL[typ],
                "drawing_title": f"GENERAL ARRANGEMENT DRAWING OF {LABEL[typ].upper()} AT KM {km_plus(ch)}"}

    pairs = []
    pool = list(STRUCTURES)
    for i in range(52):                                   # the same structure, printed two ways
        sid, ch, typ, spans, width = pool[i % len(pool)]
        off = rng.choice([0, 0, 0, 2, 4, 6, 8, 9])
        kind = i % 4
        if kind == 0:
            b = rec_report(ch + off, typ, spans, width)
        elif kind == 1 and typ in DRAWN_TYPES:
            b = rec_drawing(ch + off, typ)
        elif kind == 2:                                   # a little further apart, identical details
            b = rec_report(ch + rng.choice([15, 25, 40]), typ, spans, width)
        else:                                             # type misprinted, everything else identical
            wrong = rng.choice([t for t in ("minor_bridge", "major_bridge") if t != typ]) if s_is_bridge(typ) \
                else rng.choice([t for t in ("box_culvert", "pipe_culvert", "vup", "lvup") if t != typ])
            b = rec_report(ch + off, wrong, spans, width)
        pairs.append({"record_a": rec_schedule(ch, typ, spans, width), "record_b": b, "label": "yes"})
    for i in range(52):                                   # two different structures close to each other
        sid, ch, typ, spans, width = pool[(i * 7) % len(pool)]
        gap = rng.choice([35, 50, 65, 80, 95])
        kind = i % 3
        if kind == 0:                                     # another type and another size
            o = rng.choice(others if s_is_bridge(typ) else bridges)
            b = rec_report(ch + gap, o[2], o[3], o[4])
        elif kind == 1:                                   # same type, another opening
            o = rng.choice([s for s in pool if s[2] == typ and s[3] != spans] or others)
            b = rec_report(ch + gap, o[2], o[3], o[4])
        else:
            o = rng.choice([s for s in pool if s[2] != typ and s[2] in DRAWN_TYPES])
            b = rec_drawing(ch + gap, o[2])
        pairs.append({"record_a": rec_schedule(ch, typ, spans, width), "record_b": b, "label": "no"})
    rng.shuffle(pairs)
    with open(labels / "pairs_states.jsonl", "w", encoding="utf-8") as fh:
        for p in pairs:
            fh.write(json.dumps(p) + "\n")

    mism = []
    for i in range(14):
        n, length = rng.choice([2, 3, 4]), rng.choice([15.0, 20.0, 25.0, 30.0])
        w = rng.choice([8.5, 12.0, 12.5, 24.0])
        ch = rng.randrange(1000, 29000, 50)
        fmt = [("span_arrangement", f"{n} x {length:.0f} m", f"{n}X{length:.1f}"),
               ("deck_width_m", f"{w:.1f} m", f"{int(w * 1000)} mm"),
               ("chainage_m", f"Km {ch / 1000:.3f}", km_plus(ch)),
               ("lane_configuration", "4L", "Four Lane"),
               ("structure_type", "MNB", "Minor Bridge"),
               ("total_length_m", f"{n * length:.2f}", f"{n * length:.1f} m"),
               ("span_arrangement", f"{n} x {length:.1f}", f"{n} Nos. x {length:.1f} m")][i % 7]
        mism.append((*fmt, "format_variant"))
        v = rng.choice([33.34, 45.56, 60.44, 24.75, 12.48, 119.96])
        rnd = [("total_length_m", f"{v:.2f}", f"{v:.1f}"), ("total_length_m", f"{v:.2f}", f"{round(v):d}"),
               ("deck_width_m", f"{w + 0.04:.2f}", f"{w:.1f}"),
               ("carriageway_width_m", f"{w + 0.004:.3f}", f"{w:.2f}")][i % 4]
        mism.append((*rnd, "rounding"))
        real = [("span_arrangement", f"{n} x {length:.1f}", f"{n + 1} x {length:.1f}"),
                ("span_arrangement", "3 x 20.0", "2 x 30.0"),
                ("deck_width_m", f"{w:.2f}", f"{w + 1.5:.2f}"),
                ("total_length_m", f"{n * length:.2f}", f"{n * length + 5:.2f}"),
                ("structure_type", "Minor Bridge", "Major Bridge"),
                ("structure_type", "Box Culvert", "Pipe Culvert"),
                ("lane_configuration", "4L", "Six Lane"),
                ("chainage_m", km_plus(ch), km_plus(ch + 40))][i % 8]
        mism.append((*real, "real_conflict"))
        err = [("span_arrangement", f"{n} x {length:.1f}", f"{n} x {str(length)[:1]}"),
               ("total_length_m", f"{n * length:.2f}", f"{n * length:.2f}"[:-3].replace("0", "O", 1) + " ."),
               ("chainage_m", km_plus(ch), km_plus(ch)[:-1]),
               ("structure_type", "Minor Bridge", "Minor Bri"),
               ("deck_width_m", f"{w:.2f}", f"{w:.2f}".replace(".", " ")),
               ("span_arrangement", f"{n} x {length:.1f}", f"{n} x {length:.1f} New constr"),
               ("lane_configuration", "4 lane divided", "4 lane div")][i % 7]
        mism.append((*err, "extraction_error"))
    rng.shuffle(mism)
    with open(labels / "mismatches.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["attribute", "raw_a", "raw_b", "label"])
        w.writerows(mism)
    with open(labels / "columns.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["kind", "header", "sample_1", "sample_2", "sample_3", "field"])
        for kind, header, samples, fld in COLUMN_ITEMS:
            w.writerow([kind, header, *samples, fld])
    return {"pairs_states.jsonl": len(pairs), "mismatches.csv": len(mism), "columns.csv": len(COLUMN_ITEMS)}


def s_is_bridge(typ: str) -> bool:
    return typ in ("minor_bridge", "major_bridge", "rob", "flyover")
