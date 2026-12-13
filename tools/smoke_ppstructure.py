"""Smoke test for the PaddleOCR PP-StructureV3 adapter (CPU fallback of the OCR stage).

Reads the toy scanned table and the toy title block and prints the results,
the score against the known toy values and the seconds per call.

    python tools/smoke_ppstructure.py               # offline, models must be on disk
    python tools/smoke_ppstructure.py --download    # allow the one-time model download (about 1 GB)
    python tools/smoke_ppstructure.py --ocr-models server

The toy images come from ``smoke_glmocr.make_images`` (invented values).
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_glmocr import (DEFAULT_DIR, TITLE_SCHEMA, make_images, score_fields, score_table, timed)  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", default=str(DEFAULT_DIR), help="folder for the toy images")
    ap.add_argument("--download", action="store_true", help="allow the one-time model download")
    ap.add_argument("--ocr-models", default=None, help="mobile | server")
    ap.add_argument("--backend", default=None, help="auto | inprocess | worker")
    args = ap.parse_args()

    paths = make_images(args.dir)

    from dprcheck.models import cache, ppstructure
    from dprcheck.models.base import ModelUnavailable, OcrModel

    cache.configure(tempfile.mkdtemp(prefix="dprcheck_ppstructure_cache_"))
    cfg: dict = {"allow_download": args.download}
    if args.ocr_models:
        cfg["ocr_models"] = args.ocr_models
    if args.backend:
        cfg["backend"] = args.backend
    try:
        model, load_s = timed(ppstructure.load, cfg)
    except ModelUnavailable as exc:
        print(f"PP-StructureV3 unavailable: {exc}")
        return 2
    print(f"loaded {model.name} version={model.version} in {load_s:.2f} s; OcrModel protocol: "
          f"{isinstance(model, OcrModel)}; info: {json.dumps(model.info())}")

    table_img, title_img = str(paths["table_scan_300.png"]), str(paths["title_block_300.png"])

    rows, s = timed(model.table, table_img)
    print(f"\n== table({paths['table_scan_300.png'].name}) cold: {s:.2f} s, last_confidence={model.last_confidence}, "
          f"method={model.last_details.get('method')}")
    for row in rows:
        print("   ", " | ".join(row))
    print("score:", json.dumps(score_table(rows), ensure_ascii=False))
    print("text lines lying across cells:", json.dumps(model.last_details.get("spanning_text"), ensure_ascii=False))
    html_rows = model.last_details.get("html_rows") or []
    print("for comparison, the table as assembled by the pipeline itself (not used):")
    for row in html_rows:
        print("   ", " | ".join(row))
    print("score of the pipeline's own table:", json.dumps({k: v for k, v in score_table(html_rows).items()
                                                            if k != "wrong"}))

    rec, s = timed(model.extract, title_img, TITLE_SCHEMA)
    lines = rec.pop("_lines")
    print(f"\n== extract({paths['title_block_300.png'].name}) cold: {s:.2f} s, last_confidence={model.last_confidence}")
    print(json.dumps(rec, indent=2, ensure_ascii=False))
    print("field details:", json.dumps(model.last_details.get("fields"), ensure_ascii=False))
    print("_lines:", json.dumps(lines, ensure_ascii=False))
    print("score:", json.dumps(score_fields(rec), ensure_ascii=False))

    cache.configure(tempfile.mkdtemp(prefix="dprcheck_ppstructure_cache_"))
    _, s1 = timed(model.table, table_img)
    _, s2 = timed(model.extract, title_img, TITLE_SCHEMA)
    print(f"\nwarm (model loaded, cache empty): table {s1:.2f} s, extract {s2:.2f} s")
    _, s3 = timed(model.table, table_img)
    _, s4 = timed(model.extract, title_img, TITLE_SCHEMA)
    print(f"cached (disk cache hit): table {s3:.4f} s, extract {s4:.4f} s; cache stats {cache.stats()}")
    try:
        import subprocess
        pid = model._engine._client._proc.pid        # worker backend only
        rss = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        print(f"worker process RSS now: {int(rss) / 1024:.0f} MiB")
    except Exception:
        pass
    model.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
