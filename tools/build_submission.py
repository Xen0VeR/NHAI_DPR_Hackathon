"""Build the submission folder: concept note and technical documentation as PDF,
the findings spreadsheet of the sample package, and a README.

    python tools/build_submission.py <submission folder> [<database of the sample run>]

The PDFs are rendered from the Markdown files in docs/ with PyMuPDF.
"""
from __future__ import annotations

import re
import shutil
import sys
import time
from pathlib import Path

import pymupdf as fitz
from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"

CSS = """
body { font-family: serif; font-size: 10pt; line-height: 1.35; color: #111; }
h1 { font-family: sans-serif; font-size: 19pt; margin-top: 0; margin-bottom: 4pt; color: #1F3864; }
h2 { font-family: sans-serif; font-size: 13pt; margin-top: 13pt; margin-bottom: 3pt; color: #1F3864; }
h3 { font-family: sans-serif; font-size: 11pt; margin-top: 9pt; margin-bottom: 2pt; }
p { margin-top: 3pt; margin-bottom: 5pt; text-align: justify; }
li { margin-bottom: 2pt; }
table { border-collapse: collapse; width: 100%; margin-top: 4pt; margin-bottom: 6pt; }
td, th { border: 0.5pt solid #777; padding: 2pt 4pt; font-family: sans-serif; font-size: 8pt; text-align: left; }
th { background-color: #DDE6F3; }
code { font-family: monospace; font-size: 8.5pt; }
pre { font-family: monospace; font-size: 7.5pt; background-color: #F3F3F3; padding: 4pt; }
.part { font-family: sans-serif; font-size: 24pt; color: #1F3864; margin-top: 120pt; }
.sub { font-family: sans-serif; font-size: 11pt; color: #444; }
.caption { font-family: sans-serif; font-size: 8pt; color: #444; text-align: center; }
"""


def md_to_html(text: str) -> str:
    md = MarkdownIt("commonmark").enable("table")
    html = md.render(text)
    # an image on its own line becomes a full-width figure with its caption
    html = re.sub(r'<p><img src="([^"]+)" alt="([^"]*)"\s*/?></p>',
                  r'<p><img src="\1" style="width: 100%"></p><p class="caption">\2</p>', html)
    return html


def render(html: str, out: Path, footer: str) -> int:
    story = fitz.Story(html=html, user_css=CSS, archive=fitz.Archive(str(DOCS)))
    writer = fitz.DocumentWriter(str(out))
    box = fitz.paper_rect("a4")
    where = box + (54, 50, -54, -56)
    more = True
    while more:
        dev = writer.begin_page(box)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    doc = fitz.open(out)
    n = doc.page_count
    for i, page in enumerate(doc, start=1):
        page.insert_text((54, box.height - 30), footer, fontsize=7.5, color=(0.35, 0.35, 0.35))
        page.insert_text((box.width - 100, box.height - 30), f"Page {i} of {n}", fontsize=7.5, color=(0.35, 0.35, 0.35))
    tmp = out.with_suffix(".tmp.pdf")
    doc.save(tmp, garbage=3, deflate=True)
    doc.close()
    tmp.replace(out)
    return n


def build(sub: Path, db: Path | None) -> None:
    sub.mkdir(parents=True, exist_ok=True)
    (sub / "03_Sample_Outputs" / "screenshots").mkdir(parents=True, exist_ok=True)
    n1 = render(md_to_html((DOCS / "concept_note.md").read_text(encoding="utf-8")),
                sub / "01_Concept_Note.pdf", "DPR Validation Assistant: Concept Note")
    parts = [("Architecture", "architecture.md"), ("Validation logic", "validation_logic.md"),
             ("Accuracy", "accuracy.md"), ("Limitations and further development", "limitations.md")]
    html = ['<p class="part">DPR Validation Assistant</p>'
            '<p class="sub">Technical Documentation. NHAI Innovation Hackathon 8.0.</p>'
            f'<p class="sub">{time.strftime("%d %B %Y")}</p><p class="sub">Contents</p><ol>']
    html += [f"<li>{title}</li>" for title, _ in parts]
    html.append("</ol>")
    for i, (title, name) in enumerate(parts, start=1):
        text = (DOCS / name).read_text(encoding="utf-8")
        text = re.sub(r"^# .*$", f"# {i}. {title}", text, count=1, flags=re.M)      # one numbered title per part
        text = re.sub(r"^# (Part [AB]\w*:.*)$", r"## \1", text, flags=re.M)          # inner parts one level down
        html.append('<div style="page-break-before: always"></div>' + md_to_html(text))
    n2 = render("".join(html), sub / "02_Technical_Documentation.pdf",
                "DPR Validation Assistant: Technical Documentation")
    if db is not None:
        sys.path.insert(0, str(ROOT / "src"))
        from dprcheck.config import load_config
        from dprcheck.report.excel import export_xlsx
        from dprcheck.store.db import Store
        cfg = load_config(ROOT)
        store = Store(db)
        export_xlsx(store, cfg, sub / "03_Sample_Outputs" / "findings.xlsx")
        store.close()
    print(f"concept note: {n1} pages; technical documentation: {n2} pages; folder: {sub}")


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None)
