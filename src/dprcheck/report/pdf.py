"""PDF version of the review report (build spec section 3.2, stretch).

Same content as the spreadsheet export, laid out for reading and printing.
All text comes from the finding templates and the extracted values.
"""
from __future__ import annotations

import html
import json
import time
from pathlib import Path

import pymupdf as fitz

from dprcheck.report.templates import SEVERITY_ORDER

CSS = """
body { font-family: sans-serif; font-size: 9pt; color: #1a1a1a; }
h1 { font-size: 17pt; margin-bottom: 2pt; }
h2 { font-size: 12pt; margin-top: 14pt; border-bottom: 1px solid #888; }
h3 { font-size: 10pt; margin-top: 10pt; margin-bottom: 2pt; }
p { margin-top: 2pt; margin-bottom: 2pt; }
.note { background-color: #eef3fb; padding: 4pt; }
.warn { background-color: #fff4d6; padding: 4pt; }
.small { font-size: 8pt; color: #444; }
table { border-collapse: collapse; width: 100%; }
td, th { border: 1px solid #999; padding: 2pt 4pt; font-size: 8.5pt; text-align: left; }
th { background-color: #e6e6e6; }
.sev { font-weight: bold; }
"""


def esc(v) -> str:
    return html.escape("" if v is None else str(v))


def build_html(store, cfg, run_id: str) -> str:
    rows = store.q("SELECT f.*, e.label AS entity_label FROM finding f LEFT JOIN entity e USING(entity_id) "
                   "WHERE f.run_id = ?", (run_id,))
    rows = sorted(rows, key=lambda r: (SEVERITY_ORDER.get(r["severity"], 9), r["rule_id"], r["finding_id"]))
    run = store.one("SELECT * FROM run WHERE run_id = ?", (run_id,))
    label = cfg.templates.get("fixed_label", "Machine generated. Pending officer review.")
    cal = cfg.settings.get("calibration") or {}
    out = ["<h1>DPR Validation Assistant: review report</h1>",
           f"<p class='small'>Run {esc(run_id)}, started {esc(run['started'] if run else '')}. "
           f"Report written {time.strftime('%Y-%m-%d %H:%M')}. {esc(run['note'] if run else '')}</p>",
           f"<p class='note'><b>{esc(label)}</b> This report assists the reviewing officer. It states only what "
           "the source documents support and gives the document, page and table or drawing reference for "
           "every value. It does not replace the officer's review.</p>"]
    if cal.get("calibrated"):
        out.append(f"<p class='small'>Model confidences are calibrated: {esc(cal.get('note', ''))} "
                   f"(labels: {esc(cal.get('labels', ''))}).</p>")
    else:
        out.append("<p class='warn'>Model confidences in this report are UNCALIBRATED: no temperature was "
                   "fitted on labelled data.</p>")

    out.append("<h2>Summary</h2><table><tr><th>Severity</th><th>Findings</th><th>Routed to review</th>"
               "<th>Accepted</th><th>Rejected</th></tr>")
    for sev in ("Critical", "Major", "Minor", "Advisory"):
        sub = [r for r in rows if r["severity"] == sev]
        out.append(f"<tr><td class='sev'>{sev}</td><td>{len(sub)}</td>"
                   f"<td>{sum(1 for r in sub if r['route'] == 'review')}</td>"
                   f"<td>{sum(1 for r in sub if r['officer_decision'] == 'accepted')}</td>"
                   f"<td>{sum(1 for r in sub if r['officer_decision'] == 'rejected')}</td></tr>")
    out.append("</table>")
    by_rule: dict[str, int] = {}
    for r in rows:
        by_rule[r["rule_id"]] = by_rule.get(r["rule_id"], 0) + 1
    out.append("<h3>Findings by rule</h3><table><tr><th>Rule</th><th>Name</th><th>Findings</th></tr>")
    for rid in sorted(by_rule):
        out.append(f"<tr><td>{esc(rid)}</td><td>{esc(cfg.rule_name(rid))}</td><td>{by_rule[rid]}</td></tr>")
    out.append("</table>")
    pages = store.q("SELECT d.path, SUM(p.status = 'read') r, SUM(p.status = 'unread') u, COUNT(*) n "
                    "FROM page p JOIN document d USING(doc_id) GROUP BY d.doc_id ORDER BY d.doc_id")
    out.append("<h3>Pages read and unread</h3><table><tr><th>Document</th><th>Pages</th><th>Read</th>"
               "<th>Unread</th></tr>")
    for p in pages:
        out.append(f"<tr><td>{esc(Path(p['path']).name)}</td><td>{p['n']}</td><td>{p['r']}</td><td>{p['u']}</td></tr>")
    out.append("</table>")

    out.append("<h2>Findings</h2>")
    for r in rows:
        d = json.loads(r["detail_json"] or "{}")
        ev = d.get("evidence") or []
        name = d.get("rule_name") or cfg.rule_name(r["rule_id"])
        conf = "no model step" if r["min_conf"] is None else f"{r['min_conf']:.2f}"
        out.append(f"<h3>#{r['finding_id']} &nbsp; {esc(r['rule_id'])} {esc(name)} &nbsp; [{esc(r['severity'])}]</h3>")
        if r["entity_label"]:
            out.append(f"<p><b>Entity:</b> {esc(r['entity_label'])}</p>")
        out.append(f"<p><b>Observation:</b> {esc(r['message'])}</p>")
        if ev:
            out.append("<table><tr><th></th><th>Document</th><th>Page</th><th>Reference</th><th>Row</th>"
                       "<th>Extracted value</th></tr>")
            for tag, e in zip("ABCDEF", ev):
                out.append(f"<tr><td>{tag}</td><td>{esc(e.get('doc'))}</td><td>{esc(e.get('page'))}</td>"
                           f"<td>{esc(e.get('ref'))}</td><td>{esc(e.get('row_no'))}</td>"
                           f"<td>{esc(e.get('value'))}</td></tr>")
            out.append("</table>")
        if r["requirement"]:
            out.append(f"<p><b>Requirement relied upon:</b> {esc(r['requirement'])}</p>")
        out.append(f"<p><b>Suggested compliance action:</b> {esc(r['action'])}</p>")
        decision = r["officer_decision"] or "pending"
        note = f" Note: {esc(r['officer_note'])}" if r["officer_note"] else ""
        out.append(f"<p class='small'>Route: {esc(r['route'])} ({esc(r['route_reason'])}). Lowest model "
                   f"confidence: {conf}. Officer decision: {esc(decision)}.{note} {esc(label)}</p>")

    unread = store.q("SELECT d.path, p.page_no, p.page_type, p.unread_reason FROM page p JOIN document d "
                     "USING(doc_id) WHERE p.status = 'unread' ORDER BY p.doc_id, p.page_no")
    out.append("<h2>Unread pages</h2>")
    if unread:
        out.append("<p>The content of these pages is not covered by any check.</p>"
                   "<table><tr><th>Document</th><th>Page</th><th>Type</th><th>Reason</th></tr>")
        for u in unread:
            out.append(f"<tr><td>{esc(Path(u['path']).name)}</td><td>{u['page_no']}</td>"
                       f"<td>{esc(u['page_type'])}</td><td>{esc(u['unread_reason'])}</td></tr>")
        out.append("</table>")
    else:
        out.append("<p>Every page was read.</p>")

    out.append("<h2>Run settings and models</h2><table><tr><th>Role</th><th>Model</th><th>Version or fallback</th></tr>")
    info = json.loads(run["models_json"] or "{}") if run else {}
    for role in ("vision", "ocr", "mapper", "judge", "matcher"):
        m = info.get(role) or {}
        if m.get("model"):
            out.append(f"<tr><td>{role}</td><td>{esc(m['model'])}</td><td>{esc(m.get('version'))}</td></tr>")
        else:
            out.append(f"<tr><td>{role}</td><td>none</td><td>fallback: {esc(m.get('fallback', ''))}</td></tr>")
    out.append("</table>")
    settings = json.loads(run["settings_json"] or "{}") if run else {}
    out.append("<h3>Tolerances and thresholds</h3><table><tr><th>Setting</th><th>Value</th></tr>")
    for group in ("tolerances", "gate", "matcher"):
        for k, v in (settings.get(group) or {}).items():
            out.append(f"<tr><td>{group}.{esc(k)}</td><td>{esc(v)}</td></tr>")
    out.append("</table>")
    return "".join(out)


def export_pdf(store, cfg, out_path: str | Path, run_id: str | None = None) -> Path:
    run_id = run_id or store.scalar("SELECT run_id FROM finding ORDER BY finding_id DESC LIMIT 1") \
        or store.current_run()
    out_path = Path(out_path)
    if not out_path.is_absolute():
        out_path = cfg.root / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    story = fitz.Story(html=build_html(store, cfg, run_id), user_css=CSS)
    writer = fitz.DocumentWriter(str(out_path))
    mediabox = fitz.paper_rect("a4")
    where = mediabox + (40, 40, -40, -44)
    more = True
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    return out_path
