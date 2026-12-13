"""Projects of the graphical interface.

A project is one DPR package that a user uploaded: a folder under
``projects/`` with the files, a small description and its own database. The
interface creates, runs, lists and deletes projects through this module, so
that the user never needs the command line.
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

import yaml

from dprcheck.config import Config, load_config
from dprcheck.store.db import Store

ROLE_CHOICES = {
    "auto": "Detect automatically",
    "schedule": "Technical schedule",
    "report": "Report (main report, chapter, feasibility report)",
    "drawing": "Drawings",
    "boq": "BOQ or cost estimate",
    "existing": "Existing site or inventory (Schedule A)",
    "other": "Other",
}
FILE_TYPES = ["pdf", "xlsx", "xlsm", "xls", "csv"]
STAGES = [
    ("ingest", "Sorting the pages by type"),
    ("read", "Reading tables, sheets and drawing title blocks"),
    ("extract", "Turning table rows into records"),
    ("match", "Matching the same structure across tables and documents"),
    ("check", "Running the checks"),
]


def projects_dir(root: Path) -> Path:
    d = Path(root) / "projects"
    d.mkdir(exist_ok=True)
    return d


def slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip().lower()).strip("-")
    return s[:60] or "project"


def project_path(root: Path, slug: str) -> Path:
    return projects_dir(root) / slug


def read_meta(root: Path, slug: str) -> dict:
    p = project_path(root, slug) / "project.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"name": slug, "slug": slug}


def write_meta(root: Path, slug: str, meta: dict) -> None:
    (project_path(root, slug) / "project.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")


def list_projects(root: Path) -> list[dict]:
    out = []
    for d in sorted(projects_dir(root).iterdir()):
        if not d.is_dir() or not (d / "files").exists():
            continue
        meta = read_meta(root, d.name)
        meta.setdefault("slug", d.name)
        meta.setdefault("name", d.name)
        meta["files"] = sorted(f.name for f in (d / "files").iterdir()
                               if f.is_file() and f.suffix.lower().lstrip(".") in FILE_TYPES)
        meta["has_results"] = bool(meta.get("last_run")) and (d / "project.db").exists()
        out.append(meta)
    out.sort(key=lambda m: m.get("created", ""), reverse=True)
    return out


def project_cfg(root: Path, slug: str) -> Config:
    cfg = load_config(root)
    cfg.settings["paths"]["db"] = str(project_path(root, slug) / "project.db")
    return cfg


def open_store(root: Path, slug: str) -> Store:
    return Store(project_cfg(root, slug).db_path)


def create_project(root: Path, name: str, files: list[tuple[str, bytes]], roles: dict[str, str]) -> str:
    """Save the uploaded files as a new project. Returns its slug."""
    base = slugify(name)
    slug, n = base, 1
    while project_path(root, slug).exists():
        n += 1
        slug = f"{base}-{n}"
    folder = project_path(root, slug)
    (folder / "files").mkdir(parents=True)
    for filename, data in files:
        safe = Path(filename).name                  # never trust a path inside an upload name
        (folder / "files" / safe).write_bytes(data)
    chosen = {Path(f).name: r for f, r in roles.items() if r and r != "auto"}
    if chosen:
        (folder / "files" / "manifest.yaml").write_text(yaml.safe_dump({"roles": chosen}), encoding="utf-8")
    write_meta(root, slug, {"name": name.strip() or slug, "slug": slug,
                            "created": time.strftime("%Y-%m-%d %H:%M:%S"), "roles": chosen})
    return slug


def run_project(root: Path, slug: str, use_models: bool = True, progress=None) -> dict:
    """Run the whole pipeline on a project. ``progress(index, title, state, info)`` reports each stage."""
    from dprcheck import pipeline
    cfg = project_cfg(root, slug)
    store = Store(cfg.db_path)
    files = project_path(root, slug) / "files"
    steps = {
        "ingest": lambda: pipeline.stage_ingest(cfg, store, files, use_models),
        "read": lambda: pipeline.stage_read(cfg, store, use_models),
        "extract": lambda: pipeline.stage_extract(cfg, store, use_models),
        "match": lambda: pipeline.stage_match(cfg, store, use_models),
        "check": lambda: pipeline.stage_check(cfg, store, use_models),
    }
    out, t_all = {}, time.perf_counter()
    try:
        for i, (key, title) in enumerate(STAGES, start=1):
            if progress:
                progress(i, title, "running", None)
            t0 = time.perf_counter()
            out[key] = steps[key]()
            if progress:
                progress(i, title, "done", {"seconds": time.perf_counter() - t0, "result": out[key]})
    finally:
        store.close()
    meta = read_meta(root, slug)
    meta.update(last_run=time.strftime("%Y-%m-%d %H:%M:%S"), use_models=use_models,
                seconds=round(time.perf_counter() - t_all, 1),
                findings=out.get("check", {}).get("findings"))
    write_meta(root, slug, meta)
    return out


def delete_project(root: Path, slug: str) -> None:
    folder = project_path(root, slug)
    if folder.exists() and folder.parent == projects_dir(root):
        shutil.rmtree(folder)


def import_existing(root: Path) -> list[str]:
    """Show earlier command line runs (data/<name> with out/real/<name>.db) as projects."""
    root = Path(root)
    made = []
    real = root / "out" / "real"
    if not real.exists():
        return made
    for db in sorted(real.glob("*.db")):
        name = db.stem
        data = root / "data" / name
        if name.endswith("_models") or not data.is_dir() or project_path(root, name).exists():
            continue
        folder = project_path(root, name)
        (folder / "files").mkdir(parents=True)
        for f in data.iterdir():
            if f.is_file():
                target = folder / "files" / f.name
                try:
                    target.symlink_to(f.resolve())
                except OSError:
                    shutil.copy2(f, target)
        shutil.copy2(db, folder / "project.db")
        try:
            st = Store(folder / "project.db")
            run = st.scalar("SELECT run_id FROM finding ORDER BY finding_id DESC LIMIT 1")
            n_findings = st.scalar("SELECT COUNT(*) FROM finding WHERE run_id = ?", (run,)) if run else 0
            st.close()
        except Exception:
            n_findings = None
        write_meta(root, name, {"name": name, "slug": name, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "findings": n_findings,
                                "last_run": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(db.stat().st_mtime)),
                                "use_models": False, "imported": True})
        made.append(name)
    return made
