"""Command line entry point (build spec section 13.1)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

import typer

from dprcheck.config import load_config
from dprcheck.store.db import Store

app = typer.Typer(add_completion=False, no_args_is_help=True,
                  help="DPR Validation Assistant: technical schedule validation and cross-document checks.")
eval_app = typer.Typer(no_args_is_help=True, help="Evaluation harness (build spec section 12).")
app.add_typer(eval_app, name="eval")

STATE: dict = {"root": None, "db": None, "models": True}


@app.callback()
def main(root: Optional[Path] = typer.Option(None, help="Repository root (default: found from the working folder)."),
         db: Optional[Path] = typer.Option(None, help="Database file (default: paths.db in settings.yaml)."),
         no_models: bool = typer.Option(False, "--no-models", help="Use the fallbacks only."),
         online: bool = typer.Option(False, "--online", help="Allow model weights to be downloaded.")):
    STATE.update(root=root, db=db, models=not no_models)
    os.environ.setdefault("USE_HUB_KERNELS", "NO")      # transformers must not fetch compiled kernels
    if not online:
        try:
            if (load_config(root).settings.get("models") or {}).get("offline", True):
                os.environ.setdefault("HF_HUB_OFFLINE", "1")
                os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        except FileNotFoundError:
            pass


def ctx():
    cfg = load_config(STATE["root"])
    if STATE["db"]:
        cfg.settings["paths"]["db"] = str(Path(STATE["db"]).resolve())
    elif os.environ.get("DPRCHECK_DB"):
        cfg.settings["paths"]["db"] = os.environ["DPRCHECK_DB"]
    if os.environ.get("DPRCHECK_CACHE"):
        cfg.settings["paths"]["cache"] = os.environ["DPRCHECK_CACHE"]
    return cfg, Store(cfg.db_path)


def _print_pages(summary: dict) -> None:
    for doc, counts in summary.items():
        typer.echo(f"  {doc}")
        for k, v in sorted(counts.items()):
            typer.echo(f"      {k:<8} {v}")


def _print_models(store) -> None:
    run = store.one("SELECT models_json FROM run ORDER BY started DESC, rowid DESC LIMIT 1")
    if not run:
        return
    info = json.loads(run["models_json"] or "{}")
    for role in ("vision", "ocr", "mapper", "judge", "matcher"):
        m = info.get(role)
        if not m:
            continue
        if m.get("model"):
            typer.echo(f"  {role:<8} {m['model']} ({m.get('version')})")
        else:
            typer.echo(f"  {role:<8} FALLBACK: {m.get('fallback')}  [{m.get('reason')}]")


@app.command()
def init():
    """Create the database file and print the configuration that was loaded."""
    cfg, store = ctx()
    typer.echo(f"root      {cfg.root}")
    typer.echo(f"database  {store.path} (created)" if store.path.exists() else "database missing")
    names = [r["name"] for r in store.q("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    typer.echo(f"tables    {', '.join(names)}")
    typer.echo(f"rules     {len(cfg.rules.get('severity') or {})} severities, {len(cfg.code_limits)} code limits")
    store.close()


@app.command()
def ingest(data: Path = typer.Argument(..., help="Folder with the PDF and spreadsheet files of one DPR.")):
    """Register documents and route pages."""
    from dprcheck.pipeline import stage_ingest
    cfg, store = ctx()
    out = stage_ingest(cfg, store, data, STATE["models"])
    typer.echo(f"run {out['run_id']}: page counts by type")
    _print_pages(out["pages_by_type"])
    store.close()


@app.command()
def read():
    """Run the readers: native parser, sheet reader, title blocks and OCR."""
    from dprcheck.pipeline import stage_read
    cfg, store = ctx()
    out = stage_read(cfg, store, STATE["models"])
    for k, v in out.items():
        typer.echo(f"  {k:<13} {v}")
    store.close()


@app.command()
def extract():
    """Classify tables, map columns and write records and facts."""
    from dprcheck.pipeline import stage_extract
    cfg, store = ctx()
    out = stage_extract(cfg, store, STATE["models"])
    for k, v in out.items():
        typer.echo(f"  {k:<13} {v}")
    store.close()


@app.command()
def match():
    """Group records of the same real object into entities."""
    from dprcheck.pipeline import stage_match
    cfg, store = ctx()
    out = stage_match(cfg, store, STATE["models"])
    for k, v in out.items():
        typer.echo(f"  {k:<13} {v}")
    store.close()


@app.command()
def check(show: int = typer.Option(40, help="Number of findings to print.")):
    """Run the rules, the mismatch judge and the confidence gate."""
    from dprcheck.pipeline import stage_check
    from dprcheck.report.templates import print_findings
    cfg, store = ctx()
    out = stage_check(cfg, store, STATE["models"])
    print_findings(store, cfg, out["run_id"], limit=show, echo=typer.echo)
    typer.echo("")
    for k, v in out.items():
        if k != "results":
            typer.echo(f"  {k:<13} {v}")
    store.close()


@app.command()
def export(out: Path = typer.Argument(Path("out/findings.xlsx")),
           pdf: bool = typer.Option(False, "--pdf", help="Also write a PDF version of the review report.")):
    """Write the findings spreadsheet (and optionally the PDF report)."""
    from dprcheck.report.excel import export_xlsx
    cfg, store = ctx()
    path = export_xlsx(store, cfg, out)
    typer.echo(f"wrote {path}")
    if pdf:
        from dprcheck.report.pdf import export_pdf
        typer.echo(f"wrote {export_pdf(store, cfg, Path(out).with_suffix('.pdf'))}")
    store.close()


@app.command()
def run(data: Path = typer.Argument(...),
        out: Path = typer.Option(Path("out/findings.xlsx"), help="Spreadsheet export."),
        show: int = typer.Option(25, help="Number of findings to print.")):
    """All of the above: ingest, read, extract, match, check, export."""
    from dprcheck.pipeline import run_all
    from dprcheck.report.excel import export_xlsx
    from dprcheck.report.templates import print_findings
    cfg, store = ctx()
    res = run_all(cfg, store, data, STATE["models"], echo=typer.echo)
    typer.echo("\nPage counts by type")
    _print_pages(res["ingest"]["pages_by_type"])
    typer.echo("\nModels")
    _print_models(store)
    typer.echo("")
    print_findings(store, cfg, res["check"]["run_id"], limit=show, echo=typer.echo)
    typer.echo("")
    for k, v in res["check"].items():
        if k != "results":
            typer.echo(f"  {k:<13} {v}")
    typer.echo(f"\nwrote {export_xlsx(store, cfg, out)}")
    store.close()


@app.command()
def calibrate(labels: Optional[Path] = typer.Option(None, help="Folder with the label files (default: labels/)."),
              reset: bool = typer.Option(False, "--reset", help="Go back to temperature 1.0 (uncalibrated).")):
    """Fit one temperature per question type on the label files and store them."""
    from dprcheck.eval.decisions import reset_calibration, run_calibrate
    cfg, store = ctx()
    if reset:
        reset_calibration(cfg, echo=typer.echo)
    else:
        run_calibrate(store, cfg, labels=labels, use_models=STATE["models"], echo=typer.echo)
    store.close()


@app.command()
def labels(out: Optional[Path] = typer.Option(None, help="Label folder (default: labels/).")):
    """Turn the officer decisions of this database into label files for calibration."""
    from dprcheck.eval.harvest import write_labels
    cfg, store = ctx()
    write_labels(store, cfg, Path(out) if out else cfg.path("labels"), echo=typer.echo)
    store.close()


@app.command("config-review")
def config_review(out: Path = typer.Argument(Path("out/config_review.xlsx"))):
    """Write a sign-off sheet: every placeholder value that an engineer has to confirm."""
    from dprcheck.report.signoff import export_signoff
    cfg, store = ctx()
    store.close()
    typer.echo(f"wrote {export_signoff(cfg, out)}")


@app.command()
def ui(port: int = typer.Option(8501), host: str = typer.Option("127.0.0.1"),
       open_browser: bool = typer.Option(False, "--open", help="Open the browser when the server is up.")):
    """Start the graphical interface: upload a DPR, run the check, review the findings."""
    root = load_config(STATE["root"]).root
    app_path = Path(__file__).parent / "ui" / "app.py"
    env = dict(os.environ, DPRCHECK_ROOT=str(root), STREAMLIT_BROWSER_GATHER_USAGE_STATS="false")
    # Always headless: without it Streamlit stops at a first-run prompt. The browser is opened here.
    cmd = [sys.executable, "-m", "streamlit", "run", str(app_path), "--server.port", str(port),
           "--server.address", host, "--browser.gatherUsageStats", "false", "--server.headless", "true",
           "--server.maxUploadSize", "2000", "--client.toolbarMode", "minimal",
           "--theme.base", "light", "--theme.primaryColor", "#1F4E8C"]
    proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL)
    url = f"http://{host}:{port}"
    if open_browser:
        import time
        import urllib.request
        import webbrowser
        for _ in range(120):
            if proc.poll() is not None:
                break
            try:
                urllib.request.urlopen(f"{url}/_stcore/health", timeout=1)
                webbrowser.open(url)
                break
            except Exception:
                time.sleep(0.5)
    typer.echo(f"DPR Validation Assistant is running at {url}. Close this window or press Ctrl+C to stop it.")
    try:
        raise typer.Exit(proc.wait())
    except KeyboardInterrupt:
        proc.terminate()
        raise typer.Exit(0)


@app.command()
def synth(out: Path = typer.Argument(Path("data/synthetic")),
          labels: bool = typer.Option(True, help="Also write label files for the synthetic package.")):
    """Write a synthetic DPR package with planted errors (fictitious values, for tests and demos)."""
    from dprcheck.eval import synth as s
    cfg, store = ctx()
    store.close()
    truth = s.build(out, seed=int(cfg.settings.get("seed", 0)))
    typer.echo(f"wrote {len(truth['documents'])} documents and truth.json to {out}")
    if labels:
        ldir = cfg.path("labels") / "synthetic"
        typer.echo(f"wrote label files to {ldir}: {s.write_labels(truth, ldir)}")
        typer.echo(f"wrote constructed decision items: {s.write_decision_labels(ldir, seed=int(cfg.settings.get('seed', 0)))}")


# ----------------------------------------------------------------------------- eval

LabelsOpt = typer.Option(None, help="Folder with the label files (default: labels/).")


@eval_app.command("extraction")
def eval_extraction(labels: Optional[Path] = LabelsOpt):
    """Precision and recall of attribute values against labels/rows.csv."""
    from dprcheck.eval.extraction import run
    cfg, store = ctx()
    run(store, cfg, labels, echo=typer.echo)
    store.close()


@eval_app.command("decisions")
def eval_decisions(labels: Optional[Path] = LabelsOpt):
    """Accuracy and calibration error of the decision questions, before and after the fit."""
    from dprcheck.eval.decisions import run
    cfg, store = ctx()
    run(store, cfg, labels, use_models=STATE["models"], echo=typer.echo)
    store.close()


@eval_app.command("seeded")
def eval_seeded(per_kind: int = typer.Option(20, help="Errors injected per kind.")):
    """Inject errors into a copy of the store and report the share detected, for each rule."""
    from dprcheck.eval.seeded import run
    cfg, store = ctx()
    run(store, cfg, per_kind=per_kind, use_models=STATE["models"], echo=typer.echo)
    store.close()


@eval_app.command("speed")
def eval_speed():
    """Pages per minute for each stage on this machine."""
    from dprcheck.eval.speed import run
    cfg, store = ctx()
    run(store, cfg, echo=typer.echo)
    store.close()


@eval_app.command("router")
def eval_router(labels: Optional[Path] = LabelsOpt):
    """Router agreement with labels/pages.csv, with and without the vision model."""
    from dprcheck.eval.extraction import run_router
    cfg, store = ctx()
    run_router(store, cfg, labels, use_models=STATE["models"], echo=typer.echo)
    store.close()


@eval_app.command("blind")
def eval_blind(labels: Path = typer.Argument(Path("labels/blind"), help="Folder with rows_by_page.csv and pages.csv."),
               project: Optional[str] = typer.Option(None, help="Only the label rows of this project.")):
    """Extraction and routing against labels typed blind from page images."""
    from dprcheck.eval.extraction import run_blind, run_router_blind
    cfg, store = ctx()
    run_blind(store, cfg, labels / "rows_by_page.csv", project, echo=typer.echo)
    if (labels / "pages.csv").exists():
        run_router_blind(store, cfg, labels / "pages.csv", project, echo=typer.echo)
    store.close()


@eval_app.command("coverage")
def eval_coverage(show: int = typer.Option(60, help="Number of skipped tables to print.")):
    """Tables that look relevant but were not used, with the reason."""
    from dprcheck.eval.coverage import run
    cfg, store = ctx()
    run(store, cfg, show=show, echo=typer.echo)
    store.close()


@eval_app.command("planted")
def eval_planted(truth: Path = typer.Argument(Path("data/synthetic/truth.json"))):
    """Synthetic package only: share of the planted errors that the findings cover."""
    from dprcheck.eval.seeded import run_planted
    cfg, store = ctx()
    run_planted(store, cfg, truth, echo=typer.echo)
    store.close()


if __name__ == "__main__":
    app()
