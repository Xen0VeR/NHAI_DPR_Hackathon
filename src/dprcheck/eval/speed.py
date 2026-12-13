"""Evaluation: speed (build spec section 12).

Prints pages per minute for each stage on the current machine. The figures
come from the stage log of the latest run. Model outputs are cached on disk,
so a rerun is much faster than a first run: the cache counters are printed
next to the figures so that the two cases are not confused.
"""
from __future__ import annotations

import json

STAGES = ["route", "read_native", "read_sheets", "read_titleblocks", "read_scans", "extract", "match", "check"]
WHAT = {
    "route": "all PDF pages", "read_native": "text and table pages with a text layer",
    "read_sheets": "sheets", "read_titleblocks": "drawing pages", "read_scans": "scanned text and table pages",
    "extract": "pages read", "match": "pages read", "check": "pages read",
}


def run(store, cfg, echo=print) -> dict:
    run_id = store.current_run(create=False)
    if not run_id:
        echo("No run in the store. Run `dprcheck run <data folder>` first.")
        return {}
    rows = store.q("SELECT * FROM stage_log WHERE run_id = ? ORDER BY log_id", (run_id,))
    latest = {}
    for r in rows:
        latest[r["stage"]] = r
    if not latest:
        echo("The latest run has no stage log.")
        return {}
    total_pages = store.scalar("SELECT COUNT(*) FROM page") or 0
    calls = store.q("SELECT model, COUNT(*) n, SUM(CASE WHEN seconds > 0 THEN 1 ELSE 0 END) fresh, "
                    "SUM(seconds) s FROM model_call GROUP BY model")
    echo(f"Speed of run {run_id} on this machine ({total_pages} pages in the store)")
    echo(f"{'stage':<18}{'pages':>7}{'seconds':>10}{'pages/min':>12}   counted pages")
    out = {}
    total_s = 0.0
    for stage in STAGES:
        r = latest.get(stage)
        if r is None:
            continue
        pages, secs = r["pages"] or 0, r["seconds"] or 0.0
        total_s += secs
        ppm = pages / secs * 60.0 if secs > 0 and pages else None
        out[stage] = {"pages": pages, "seconds": round(secs, 3), "pages_per_minute": ppm}
        echo(f"{stage:<18}{pages:>7}{secs:>10.2f}{(f'{ppm:,.0f}' if ppm else '-'):>12}   {WHAT[stage]}")
    if total_s > 0:
        echo(f"{'whole pipeline':<18}{total_pages:>7}{total_s:>10.2f}{total_pages / total_s * 60:>12,.0f}   all pages")
        out["whole"] = {"pages": total_pages, "seconds": round(total_s, 3),
                        "pages_per_minute": total_pages / total_s * 60}
    if calls:
        echo("\nModel calls logged in this store (a cached call takes no model time)")
        for c in calls:
            fresh = c["fresh"] or 0
            mean = (c["s"] / fresh) if fresh else 0.0
            echo(f"  {c['model']:<14}{c['n']:>6} calls, {fresh:>5} computed, {c['n'] - fresh:>5} from cache, "
                 f"{mean * 1000:8.1f} ms per computed call")
    else:
        echo("\nNo model call is logged: this run used the fallbacks only.")
    return out
