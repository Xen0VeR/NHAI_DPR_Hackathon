"""Stage orchestration. Each stage reads from and writes to the store, so any
stage can be rerun alone. The command line and the review screen both call
these functions."""
from __future__ import annotations

import time
from pathlib import Path

from dprcheck.config import Config
from dprcheck.models import get_models, setup_cache
from dprcheck.store.db import Store


def run_settings(cfg: Config) -> dict:
    """The settings written to the store with every run (reproducibility)."""
    return {
        "gate": cfg.settings.get("gate"),
        "calibration": cfg.settings.get("calibration"),
        "tolerances": cfg.rules.get("tolerances"),
        "matcher": cfg.rules.get("matcher"),
        "required_fields": cfg.rules.get("required_fields"),
        "severity": cfg.rules.get("severity"),
        "disabled_rules": cfg.rules.get("disabled"),
        "code_limits": len(cfg.code_limits or []),
        "seed": cfg.settings.get("seed"),
    }


def versions() -> dict:
    import importlib.metadata as md
    out = {}
    for pkg in ("dprcheck", "pymupdf", "pdfplumber", "pandas", "openpyxl", "pydantic", "rapidfuzz",
                "streamlit", "numpy", "scipy"):
        try:
            out[pkg] = md.version(pkg)
        except md.PackageNotFoundError:
            out[pkg] = "not installed"
    return out


def prepare(cfg: Config, store: Store, use_models: bool = True,
            roles=("vision", "ocr", "mapper", "judge", "matcher")):
    setup_cache(cfg, store)
    return get_models(cfg, roles=roles, enabled=use_models)


def stage_ingest(cfg: Config, store: Store, data_dir: str | Path, use_models: bool = True) -> dict:
    from dprcheck.ingest.pdf import register_documents
    from dprcheck.ingest.router import route_documents
    data = Path(data_dir)
    if not data.is_dir():
        raise FileNotFoundError(f"data folder not found: {data}")
    models = prepare(cfg, store, use_models, roles=("vision",))
    store.clear("ingest")
    run_id = store.new_run(settings=run_settings(cfg), models={"packages": versions(), **models.info()},
                           note=f"data: {data}")
    register_documents(store, cfg, data, run_id)
    summary = route_documents(store, cfg, run_id, models=models)
    return {"run_id": run_id, "pages_by_type": summary}


def stage_read(cfg: Config, store: Store, use_models: bool = True) -> dict:
    from dprcheck.readers.native import read_native
    from dprcheck.readers.ocr import read_scans
    from dprcheck.readers.sheets import read_sheets
    from dprcheck.readers.titleblock import read_title_blocks
    models = prepare(cfg, store, use_models, roles=("vision", "ocr"))
    run_id = store.current_run()
    store.clear("read")
    store.conn.execute("DELETE FROM page WHERE route_method = 'sheet'")
    out = {"native": read_native(store, cfg, run_id),
           "sheets": read_sheets(store, cfg, run_id),
           "title_blocks": read_title_blocks(store, cfg, run_id, models=models),
           "scans": read_scans(store, cfg, run_id, models=models)}
    store.set_run_info(run_id, models=models.info())
    out["pages_read"] = store.scalar("SELECT COUNT(*) FROM page WHERE status = 'read'")
    out["pages_unread"] = store.scalar("SELECT COUNT(*) FROM page WHERE status = 'unread'")
    return out


def stage_extract(cfg: Config, store: Store, use_models: bool = True) -> dict:
    from dprcheck.extract.records import extract_all
    models = prepare(cfg, store, use_models, roles=("mapper",))
    run_id = store.current_run()
    store.clear("extract")
    out = extract_all(store, cfg, run_id, models=models)
    store.set_run_info(run_id, models=models.info())
    return out


def stage_match(cfg: Config, store: Store, use_models: bool = True) -> dict:
    from dprcheck.match.matcher import match_all
    models = prepare(cfg, store, use_models, roles=("matcher", "mapper"))
    run_id = store.current_run()
    store.clear("match")
    out = match_all(store, cfg, run_id, models=models)
    store.set_run_info(run_id, models=models.info())
    return out


def stage_check(cfg: Config, store: Store, use_models: bool = True) -> dict:
    from dprcheck.gate.gate import check_all
    models = prepare(cfg, store, use_models, roles=("judge",))
    run_id = store.current_run()
    out = check_all(store, cfg, run_id, models=models)
    store.set_run_info(run_id, settings=run_settings(cfg), models=models.info())
    return out


def run_all(cfg: Config, store: Store, data_dir: str | Path, use_models: bool = True, echo=print) -> dict:
    out = {}
    for name, fn in (("ingest", lambda: stage_ingest(cfg, store, data_dir, use_models)),
                     ("read", lambda: stage_read(cfg, store, use_models)),
                     ("extract", lambda: stage_extract(cfg, store, use_models)),
                     ("match", lambda: stage_match(cfg, store, use_models)),
                     ("check", lambda: stage_check(cfg, store, use_models))):
        t0 = time.perf_counter()
        out[name] = fn()
        echo(f"[{name}] done in {time.perf_counter() - t0:.1f}s")
    return out
