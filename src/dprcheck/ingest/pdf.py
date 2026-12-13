"""Document registration and page access (stage 1, first half)."""
from __future__ import annotations

from pathlib import Path

import pymupdf as fitz
import yaml

from dprcheck.models.cache import file_sha256

PDF_EXT = {".pdf"}
SHEET_EXT = {".xlsx", ".xlsm", ".xls", ".csv"}


def list_files(data_dir: Path) -> list[Path]:
    files = [p for p in sorted(data_dir.rglob("*"))
             if p.is_file() and p.suffix.lower() in PDF_EXT | SHEET_EXT and not p.name.startswith(("~$", "."))]
    return files


def load_manifest(data_dir: Path) -> dict:
    for name in ("manifest.yaml", "manifest.yml"):
        p = data_dir / name
        if p.exists():
            return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return {}


def guess_role(path: Path, cfg, manifest: dict) -> str:
    roles = manifest.get("roles") or {}
    for key in (path.name, str(path), path.stem):
        if key in roles:
            return str(roles[key])
    name = path.name.lower().replace("_", " ").replace("-", " ")
    table = cfg.settings.get("doc_roles") or {}
    for role in ("existing", "other"):                 # the specific roles first
        if any(w in name for w in table.get(role) or []):
            return role
    if path.suffix.lower() in SHEET_EXT:
        return "boq"
    for role, words in table.items():
        if any(w in name for w in words):
            return role
    return "other"


def pdf_title(path: Path) -> str:
    try:
        with fitz.open(path) as doc:
            t = (doc.metadata or {}).get("title") or ""
    except Exception:
        t = ""
    return t.strip() or path.stem


def register_documents(store, cfg, data_dir: Path, run_id: str) -> list[int]:
    """Register every PDF and spreadsheet of the data folder. Returns the doc ids."""
    manifest = load_manifest(data_dir)
    ids = []
    for path in list_files(data_dir):
        role = guess_role(path, cfg, manifest)
        title = pdf_title(path) if path.suffix.lower() in PDF_EXT else path.stem
        ids.append(store.insert("document", path=str(path.resolve()), title=title, doc_role=role,
                                sha256=file_sha256(path), run_id=run_id))
    store.commit()
    return ids


def display_rect(page, bbox) -> list[float]:
    """A text box of PyMuPDF in the coordinates of the page as displayed.

    PyMuPDF reports text boxes of a rotated page in unrotated coordinates, while
    pdfplumber, page rendering and clips use the displayed page. Every stored
    box is in displayed coordinates.
    """
    if not page.rotation:
        return [float(v) for v in bbox[:4]]
    r = fitz.Rect(bbox[:4]) * page.rotation_matrix
    r.normalize()
    return [float(r.x0), float(r.y0), float(r.x1), float(r.y1)]


def render_page(pdf_path: str | Path, page_no: int, dpi: int, cache_dir: Path, sha: str | None = None,
                clip: tuple[float, float, float, float] | None = None) -> Path:
    """Render one page (1 based) to a PNG in the cache and return its path.

    ``clip`` is a rectangle in PDF points. Page images stay on this machine.
    """
    sha = sha or file_sha256(pdf_path)
    tag = "" if clip is None else "_" + "_".join(str(int(v)) for v in clip)
    out = cache_dir / "render" / sha[:16] / f"p{page_no:05d}_{dpi}{tag}.png"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    with fitz.open(pdf_path) as doc:
        page = doc[page_no - 1]
        pix = page.get_pixmap(dpi=dpi, clip=fitz.Rect(*clip) if clip else None, alpha=False)
        pix.save(out)
    return out
