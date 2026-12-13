"""Sign-off sheet for the values that only a highway engineer can confirm.

Every tolerance, severity and required field of config/rules.yaml is a
placeholder. The structure types of config/vocabulary.yaml were collected from
sample reports. The code limits file is empty. This workbook lists them with
columns for the confirmed value, the name and the date.
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEAD = PatternFill("solid", fgColor="1F3864")
FILL = PatternFill("solid", fgColor="FFF2CC")

TOLERANCE_USE = {
    "chainage_block_m": ("matcher", "two rows further apart than this are never compared", "spec 9.2"),
    "chainage_match_m": ("matcher", "same type inside this gap is the same structure", "spec 9.2"),
    "chainage_report_m": ("C04", "chainage of one structure differs by more than this", "spec 9.2"),
    "length_m": ("C03", "total length differs by more than this", "spec 9.2"),
    "width_m": ("C03, C05", "deck or carriageway width differs by more than this", "spec 9.2"),
    "amount_relative": ("A01, A02, C06, A06", "relative difference of two amounts", "spec 9.2"),
    "project_length_m": ("K06", "end of the project; empty switches the check off", "spec 9.2, to be filled"),
    "section_gap_m": ("K06", "a gap between two road sections larger than this", "added during the build"),
    "section_min_overlap_m": ("C05, K06", "an overlap of two road sections shorter than this is ignored",
                              "added during the build"),
    "section_length_m": ("A05", "printed section length against end minus start chainage",
                         "added during the build"),
}


def _sheet(wb, title: str, header: list[str], rows: list[list], widths: list[int], fill_from: int):
    ws = wb.create_sheet(title)
    ws.append(header)
    for r in rows:
        ws.append(r)
    for i, w in enumerate(widths, start=1):
        c = ws.cell(row=1, column=i)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), HEAD
        c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(i)].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
            if c.column >= fill_from:
                c.fill = FILL                    # the cells to be filled in
    ws.freeze_panes = "A2"
    return ws


def export_signoff(cfg, out_path: str | Path) -> Path:
    out_path = Path(out_path)
    if not out_path.is_absolute():
        out_path = cfg.root / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Read me"
    for line in [
        "DPR Validation Assistant: values to be confirmed by a highway engineer",
        "",
        "Every value in this workbook is a placeholder that the tool uses today.",
        "Yellow cells are for the engineer: the confirmed value, the name and the date.",
        "Write the confirmed values back into config/rules.yaml, config/vocabulary.yaml and config/code_limits.yaml.",
        "Code limits: the tool holds no limit from any code. Each row of the last sheet must be written and",
        "checked against the current edition of the code by the engineer. An empty sheet keeps the L rules off.",
    ]:
        ws.append([line])
    ws.column_dimensions["A"].width = 110
    ws["A1"].font = Font(bold=True, size=13)

    tol = cfg.rules.get("tolerances") or {}
    rows = []
    for name, value in tol.items():
        used, meaning, source = TOLERANCE_USE.get(name, ("", "", ""))
        rows.append([name, "" if value is None else value, used, meaning, source, "", "", ""])
    for name, value in (cfg.rules.get("matcher") or {}).items():
        rows.append([f"matcher.{name}", value, "matcher (fallback)", "RapidFuzz score that merges two rows when the "
                     "matcher model is absent", "added during the build", "", "", ""])
    for name, value in (cfg.settings.get("gate") or {}).items():
        rows.append([f"gate.{name}", value, "gate", "confidence threshold of the review queue", "spec 10.2", "", "", ""])
    _sheet(wb, "Tolerances", ["Name", "Value in use", "Used by", "Meaning", "Source", "Confirmed value",
                              "Confirmed by", "Date"], rows, [26, 12, 18, 60, 24, 16, 20, 12], 6)

    added = {"C06", "A05", "A06"}
    rows = [[rid, cfg.rule_name(rid), sev, "added during the build" if rid in added else "spec table 2", "", "", ""]
            for rid, sev in (cfg.rules.get("severity") or {}).items()]
    _sheet(wb, "Severities", ["Rule", "Check", "Severity in use", "Source", "Confirmed severity", "Confirmed by",
                              "Date"], rows, [8, 46, 14, 24, 18, 20, 12], 5)

    rows = [[kind, ", ".join(fields or []), "", "", ""] for kind, fields in (cfg.rules.get("required_fields") or {}).items()]
    _sheet(wb, "Required fields", ["Record", "Fields that must be filled (rule K04)", "Confirmed list",
                                   "Confirmed by", "Date"], rows, [14, 60, 50, 20, 12], 3)

    rows = [[canon, spec.get("label", canon), ", ".join(spec.get("aliases") or []), "", ""]
            for canon, spec in (cfg.vocabulary.get("structure_types") or {}).items()]
    _sheet(wb, "Structure types", ["Type", "Label", "Wordings that map to it", "Keep / change / remove",
                                   "Missing wordings"], rows, [20, 22, 80, 22, 40], 4)

    limits = [[e.get("rule_id"), e.get("attribute"), str(e.get("applies_when") or ""), e.get("operator"),
               str(e.get("limit")), e.get("unit"), e.get("code"), e.get("clause"), e.get("severity"), e.get("action"),
               "", ""] for e in (cfg.code_limits or [])]
    limits += [[f"L{n:02d}", "", "", "", "", "", "", "", "", "", "", ""] for n in range(len(limits) + 1, len(limits) + 13)]
    _sheet(wb, "Code limits", ["Rule id", "Attribute (schema field)", "Applies when", "Operator (>=, <=, ==, in)",
                               "Limit", "Unit", "Code and year", "Clause", "Severity", "Suggested action",
                               "Written by", "Checked by"], limits, [8, 24, 26, 14, 12, 8, 22, 12, 12, 40, 18, 18], 2)
    wb.save(out_path)
    return out_path
