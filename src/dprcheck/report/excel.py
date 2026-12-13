"""Spreadsheet export (build spec section 11.4).

Sheet 1: one row per finding with all fields of section 11.1 and the officer decision.
Sheet 2: unread pages.
Sheet 3: run settings and model versions.
Sheet 4: mismatches that the judge dropped, so that nothing is filtered out of sight.
"""
from __future__ import annotations

import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from dprcheck.report.templates import SEVERITY_ORDER

FILLS = {"Critical": "F8CBAD", "Major": "FFE699", "Minor": "DDEBF7", "Advisory": "EDEDED"}
HEAD_FILL = PatternFill("solid", fgColor="1F3864")

FINDING_COLUMNS = [
    ("Finding No.", 10), ("Rule ID", 8), ("Rule name", 26), ("Severity", 10), ("Entity", 30),
    ("Value A", 26), ("Document A", 30), ("Page A", 8), ("Reference A", 20),
    ("Value B", 26), ("Document B", 30), ("Page B", 8), ("Reference B", 20),
    ("Requirement relied upon", 44), ("Observation", 70), ("Suggested compliance action", 50),
    ("Route", 9), ("Lowest model confidence", 12), ("Route reason", 40), ("Calibration", 13),
    ("Status", 34), ("Officer decision", 14), ("Officer note", 30),
]


def finding_rows(store, cfg, run_id: str) -> list[list]:
    rows = store.q("SELECT f.*, e.label AS entity_label FROM finding f LEFT JOIN entity e USING(entity_id) "
                   "WHERE f.run_id = ?", (run_id,))
    rows = sorted(rows, key=lambda r: (SEVERITY_ORDER.get(r["severity"], 9), r["rule_id"], r["finding_id"]))
    label = cfg.templates.get("fixed_label", "Machine generated. Pending officer review.")
    out = []
    for r in rows:
        detail = json.loads(r["detail_json"] or "{}")
        ev = detail.get("evidence") or []
        a = ev[0] if ev else {}
        b = ev[1] if len(ev) > 1 else {}
        fields = detail.get("fields") or {}
        steps = json.loads(r["probs_json"] or "[]")
        has_model = any(s.get("is_model", True) for s in steps)
        cal = "no model step" if not has_model else ("calibrated" if detail.get("calibrated") else "uncalibrated")
        out.append([
            r["finding_id"], r["rule_id"], cfg.rule_name(r["rule_id"]) if not r["rule_id"].startswith("L")
            else detail.get("rule_name", r["rule_id"]), r["severity"], r["entity_label"] or "",
            a.get("value", ""), a.get("doc", ""), a.get("page", ""), a.get("ref", ""),
            b.get("value", "") if b else "", b.get("doc", fields.get("doc_b", "")) if b else fields.get("doc_b", ""),
            b.get("page", "") if b else "", b.get("ref", "") if b else fields.get("ref_b", ""),
            r["requirement"] or "", r["message"], r["action"], r["route"],
            "" if r["min_conf"] is None else round(r["min_conf"], 3), r["route_reason"] or "", cal,
            label, r["officer_decision"] or "", r["officer_note"] or "",
        ])
    return out


def _style_header(ws, widths: list[int]) -> None:
    for i, w in enumerate(widths, start=1):
        c = ws.cell(row=1, column=i)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEAD_FILL
        c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def _flatten(prefix: str, value, out: list) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten(f"{prefix}.{k}" if prefix else str(k), v, out)
    else:
        out.append([prefix, json.dumps(value) if isinstance(value, (list, tuple)) else value])


def export_xlsx(store, cfg, out_path: str | Path, run_id: str | None = None) -> Path:
    run_id = run_id or store.scalar("SELECT run_id FROM finding ORDER BY finding_id DESC LIMIT 1") \
        or store.current_run()
    out_path = Path(out_path)
    if not out_path.is_absolute():
        out_path = cfg.root / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()

    ws = wb.active
    ws.title = "Findings"
    ws.append([c[0] for c in FINDING_COLUMNS])
    for row in finding_rows(store, cfg, run_id):
        ws.append(row)
        fill = PatternFill("solid", fgColor=FILLS.get(row[3], "FFFFFF"))
        for col in range(1, len(row) + 1):
            cell = ws.cell(row=ws.max_row, column=col)
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if col == 4:
                cell.fill = fill
    _style_header(ws, [c[1] for c in FINDING_COLUMNS])

    ws2 = wb.create_sheet("Unread pages")
    ws2.append(["Document", "Page", "Page type", "Route method", "Route confidence", "Reason"])
    for p in store.q("SELECT p.*, d.path FROM page p JOIN document d USING(doc_id) WHERE p.status = 'unread' "
                     "ORDER BY p.doc_id, p.page_no"):
        ws2.append([Path(p["path"]).name, p["page_no"], p["page_type"], p["route_method"], p["route_conf"],
                    p["unread_reason"]])
    _style_header(ws2, [44, 8, 12, 14, 12, 70])

    ws3 = wb.create_sheet("Run settings")
    ws3.append(["Setting", "Value"])
    run = store.one("SELECT * FROM run WHERE run_id = ?", (run_id,))
    rows: list[list] = [["run_id", run_id]]
    if run:
        rows.append(["started", run["started"]])
        rows.append(["note", run["note"]])
        rows.append(["calibration", "calibrated" if cfg.calibrated else
                     "UNCALIBRATED: temperatures are 1.0, no labelled data was fitted"])
        _flatten("models", json.loads(run["models_json"] or "{}"), rows)
        _flatten("settings", json.loads(run["settings_json"] or "{}"), rows)
    counts = store.q("SELECT status, COUNT(*) n FROM page GROUP BY status")
    for c in counts:
        rows.append([f"pages.{c['status']}", c["n"]])
    for d in store.documents():
        rows.append([f"document.{Path(d['path']).name}", f"role={d['doc_role']} sha256={d['sha256']}"])
    for r in rows:
        ws3.append(r)
    _style_header(ws3, [46, 90])

    ws4 = wb.create_sheet("Dropped mismatches")
    ws4.append(["Rule ID", "Entity", "Attribute", "Value A as printed", "Value B as printed", "Class",
                "Decided by", "Judge confidence"])
    for d in store.q("SELECT m.*, e.label FROM dropped_mismatch m LEFT JOIN entity e USING(entity_id) "
                     "WHERE m.run_id = ?", (run_id,)):
        det = json.loads(d["detail_json"] or "{}")
        raw = det.get("raw") or ["", ""]
        step = det.get("step") or {}
        ws4.append([d["rule_id"], d["label"] or "", det.get("attribute", ""), raw[0], raw[1], d["judge_class"],
                    d["judge_method"], step.get("conf", "")])
    _style_header(ws4, [8, 34, 20, 28, 28, 16, 14, 12])

    wb.save(out_path)
    return out_path
