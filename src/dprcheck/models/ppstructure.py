"""PaddleOCR PP-StructureV3 adapter: the CPU fallback of the OCR stage (spec 6.3).

Packages: ``paddleocr`` 3.8.0 with ``paddlepaddle`` 3.3.1 (CPU build), both
Apache 2.0. They pin ``numpy<2.4`` and ``PyYAML==6.0.2``, which clash with the
main venv, so they live in ``.venvs/paddle`` and this adapter talks to a child
process of that venv (JSON lines on stdin/stdout, no network socket). When
``paddleocr`` is importable in the current interpreter it runs in process.

Things that differ from a plain ``PPStructureV3().predict()`` call, all found
by running it on the toy pages:

* ``enable_mkldnn`` is off: with PaddlePaddle 3.3.1 the layout model fails
  under oneDNN ("ConvertPirAttribute2RuntimeAttribute not support").
* the mobile PP-OCRv5 models are the default and ``cpu_threads`` is capped at
  8: the server OCR models needed about 45 GB of memory and a minute for one
  300 dpi page on this machine, which no GPU-less computer can be asked for.
* ``table`` does **not** use the HTML that the pipeline assembles. On a scan
  that is skewed by half a degree that HTML had the cells of a row in the wrong
  order (first column moved to the end). The grid is rebuilt here from the
  pipeline's own cell boxes and text boxes: cells are grouped into rows by
  their vertical position and ordered left to right, then every text line goes
  into the cell it overlaps most. The assembled HTML is only the fallback when
  no cell boxes come back.
* ``extract`` reads the text lines and fills a schema field only when the line
  carries its printed label: ``LABEL: value`` on one line, or the value printed
  directly under a ``LABEL:`` line inside the same detected cell. Everything
  else is None. The raw lines are returned under ``"_lines"``.

Models are fetched by PaddleX on first use into ``~/.paddlex/official_models``
(about 1 GB). PaddleX falls back from Hugging Face to AI Studio and ModelScope
on its own, so with ``allow_download`` off this adapter first checks that
every model folder is present and then starts the child with the Hugging Face
hub offline and a dead local proxy, so that no download can start.

Importing this module never imports paddle.
"""
from __future__ import annotations

import importlib.util
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

try:
    from .base import ModelUnavailable
    from .cache import cached_call, file_sha256
    from .glmocr import DEFAULTS as _GLM_DEFAULTS
    from .glmocr import _WorkerClient, _label_key, normalise_schema, parse_tables
except ImportError:  # executed as the worker script inside the paddle venv
    class ModelUnavailable(RuntimeError):  # type: ignore[no-redef]
        pass

    cached_call = file_sha256 = _WorkerClient = _label_key = normalise_schema = parse_tables = None  # type: ignore
    _GLM_DEFAULTS = {"label_aliases": {}}

_REPO_ROOT = Path(__file__).resolve().parents[3]
ADAPTER_REV = "a1"      # bump when post-processing changes (part of the cache key)

DEFAULTS: dict[str, Any] = {
    "backend": "auto",            # auto | inprocess | worker
    "python": str(_REPO_ROOT / ".venvs" / "paddle" / "bin" / "python"),   # worker interpreter
    "device": "cpu",              # cpu | gpu:0 (needs a paddlepaddle-gpu build, not installed here)
    "cpu_threads": 8,
    "enable_mkldnn": False,       # True fails with paddlepaddle 3.3.1 (oneDNN bug in the layout model)
    "ocr_models": "mobile",       # mobile | server (PP-OCRv5 text detection + recognition). Measured on one
                                  # 300 dpi A4 page: mobile 15 s and 4 GB; server 63 s and 45 GB of memory,
                                  # and it dropped the spaces between words
    "allow_download": False,      # False: never go online, the model folders must be on disk
    "model_home": None,           # PaddleX model folder (default ~/.paddlex/official_models)
    "min_line_score": 0.0,        # drop text lines below this recognition score
    "label_aliases": {k: list(v) for k, v in _GLM_DEFAULTS["label_aliases"].items()},
    "worker_start_timeout": 600.0,
    "call_timeout": 900.0,
    "worker_log": None,           # file for the worker's stderr (default: a temp file)
}

_COMMON_MODELS = ["PP-DocLayout_plus-L", "PP-DocBlockLayout", "PP-LCNet_x1_0_doc_ori", "PP-LCNet_x1_0_textline_ori",
                  "PP-LCNet_x1_0_table_cls", "SLANeXt_wired", "SLANet_plus",
                  "RT-DETR-L_wired_table_cell_det", "RT-DETR-L_wireless_table_cell_det"]


def _model_home(cfg: dict) -> Path:
    if cfg.get("model_home"):
        return Path(cfg["model_home"])
    base = os.environ.get("PADDLE_PDX_CACHE_HOME") or str(Path.home() / ".paddlex")
    return Path(base) / "official_models"


def _needed_models(cfg: dict) -> list[str]:
    kind = cfg["ocr_models"]
    return _COMMON_MODELS + [f"PP-OCRv5_{kind}_det", f"PP-OCRv5_{kind}_rec"]


def _missing_models(cfg: dict) -> list[str]:
    home = _model_home(cfg)
    return [m for m in _needed_models(cfg) if not (home / m).is_dir()]


# ----------------------------------------------------------------------------
# Engine: the only part that touches paddle / paddleocr
# ----------------------------------------------------------------------------
class _Engine:
    def __init__(self, cfg: dict):
        if cfg["ocr_models"] not in ("server", "mobile"):
            raise ModelUnavailable(f"PP-StructureV3: ocr_models must be server or mobile, not {cfg['ocr_models']!r}")
        if not cfg["allow_download"]:
            missing = _missing_models(cfg)
            if missing:
                raise ModelUnavailable(
                    f"PP-StructureV3 models missing in {_model_home(cfg)}: {missing}. Run "
                    "`python tools/smoke_ppstructure.py --download` once while online, or set allow_download: true.")
            os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
        if cfg.get("model_home"):
            os.environ["PADDLE_PDX_CACHE_HOME"] = str(Path(cfg["model_home"]).parent)
        try:
            import paddle
            import paddleocr
            from paddleocr import PPStructureV3
        except Exception as exc:
            raise ModelUnavailable(f"PP-StructureV3 needs paddlepaddle and paddleocr>=3: "
                                   f"{type(exc).__name__}: {exc}") from exc
        device = str(cfg["device"])
        if device.startswith("gpu") and not paddle.is_compiled_with_cuda():
            raise ModelUnavailable("PP-StructureV3: device gpu requested but this paddlepaddle build is CPU only")
        kind = cfg["ocr_models"]
        try:
            self.pipeline = PPStructureV3(
                device=device, enable_mkldnn=bool(cfg["enable_mkldnn"]), cpu_threads=int(cfg["cpu_threads"]),
                text_detection_model_name=f"PP-OCRv5_{kind}_det",
                text_recognition_model_name=f"PP-OCRv5_{kind}_rec",
                use_doc_orientation_classify=False, use_doc_unwarping=False, use_textline_orientation=False,
                use_seal_recognition=False, use_formula_recognition=False, use_chart_recognition=False)
        except Exception as exc:
            raise ModelUnavailable(f"PP-StructureV3 could not be built: {type(exc).__name__}: {exc}") from exc
        self._info = {"backend": "inprocess", "device": device, "paddle": paddle.__version__,
                      "paddleocr": paddleocr.__version__, "ocr_models": kind,
                      "cpu_threads": int(cfg["cpu_threads"]), "model_home": str(_model_home(cfg))}

    def info(self) -> dict:
        return dict(self._info)

    def predict(self, image_path: str) -> dict:
        t0 = time.perf_counter()
        results = list(self.pipeline.predict(image_path))
        if not results:
            raise RuntimeError("PP-StructureV3 returned no result")
        res = results[0].json
        res = res.get("res", res)

        def box(b):
            return [round(float(v), 1) for v in b]

        ocr = res.get("overall_ocr_res") or {}
        lines = [{"text": str(t), "score": round(float(s), 4), "box": box(b)}
                 for t, s, b in zip(ocr.get("rec_texts") or [], ocr.get("rec_scores") or [], ocr.get("rec_boxes") or [])]
        tables = []
        for tb in res.get("table_res_list") or []:
            tocr = tb.get("table_ocr_pred") or {}
            tables.append({
                "html": tb.get("pred_html") or "",
                "cells": [box(c) for c in (tb.get("cell_box_list") or []) if len(c) == 4],
                "ocr": [{"text": str(t), "score": round(float(s), 4), "box": box(b)}
                        for t, s, b in zip(tocr.get("rec_texts") or [], tocr.get("rec_scores") or [],
                                           tocr.get("rec_boxes") or [])],
            })
        layout = [{"label": b.get("label"), "score": round(float(b.get("score", 0.0)), 3), "box": box(b["coordinate"])}
                  for b in ((res.get("layout_det_res") or {}).get("boxes") or [])]
        return {"width": res.get("width"), "height": res.get("height"), "lines": lines, "tables": tables,
                "layout": layout, "seconds": round(time.perf_counter() - t0, 3)}

    def close(self) -> None:
        self.pipeline = None


def _worker_main(argv: list[str]) -> int:
    cfg = dict(DEFAULTS)
    cfg.update(json.loads(argv[0]) if argv else {})
    channel = os.fdopen(os.dup(1), "w", buffering=1)   # protocol channel = the real stdout
    os.dup2(2, 1)                                       # library prints go to stderr (the log)
    sys.stdout = sys.stderr

    def send(obj: dict) -> None:
        channel.write(json.dumps(obj) + "\n")
        channel.flush()

    try:
        engine = _Engine(cfg)
    except Exception as exc:
        send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1
    send({"ok": True, "info": engine.info()})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            send({"ok": True, "result": engine.predict(req["image_path"])})
        except Exception as exc:
            send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return 0


class _Remote:
    """``_Engine`` interface on top of the shared worker client."""

    def __init__(self, cfg: dict):
        env = {}
        if not cfg["allow_download"]:
            dead = "http://127.0.0.1:9"       # nothing listens there: any download attempt fails at once
            env = {"PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK": "True", "HTTP_PROXY": dead, "HTTPS_PROXY": dead,
                   "http_proxy": dead, "https_proxy": dead, "ALL_PROXY": dead, "all_proxy": dead}
        worker_cfg = {k: cfg[k] for k in ("device", "cpu_threads", "enable_mkldnn", "ocr_models",
                                          "allow_download", "model_home")}
        self._client = _WorkerClient(cfg, script=__file__, worker_cfg=worker_cfg, label="PP-StructureV3", env=env)

    def info(self) -> dict:
        return self._client.info()

    def predict(self, image_path: str) -> dict:
        return self._client.request({"op": "predict", "image_path": os.path.abspath(image_path)})

    def close(self) -> None:
        self._client.close()


# ----------------------------------------------------------------------------
# Pure post-processing (no model, unit-testable)
# ----------------------------------------------------------------------------
def _cy(b) -> float:
    return (b[1] + b[3]) / 2.0


def _rows_by_y(boxes: list[list[float]]) -> list[list[int]]:
    """Group box indices into rows by vertical centre (tolerates a slightly skewed scan)."""
    if not boxes:
        return []
    tol = 0.5 * statistics.median(b[3] - b[1] for b in boxes)
    order = sorted(range(len(boxes)), key=lambda i: _cy(boxes[i]))
    rows: list[list[int]] = [[order[0]]]
    for i in order[1:]:
        ref = statistics.fmean(_cy(boxes[j]) for j in rows[-1])
        if _cy(boxes[i]) - ref > tol:
            rows.append([i])
        else:
            rows[-1].append(i)
    return [sorted(r, key=lambda i: boxes[i][0]) for r in rows]


def _area(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def grid_from_cells(cells: list[list[float]], ocr: list[dict]) -> tuple[list[list[str]], list[dict]]:
    """Rectangular grid of cell texts from detected cell boxes and text boxes.

    Returns ``(rows, spanning)``. ``spanning`` lists text lines that lie across
    two or more cells of one row (the text detector joined neighbours): such a
    text is kept whole in the cell it overlaps most and is never split by guess.
    """
    rows_idx = _rows_by_y(cells)
    # column starts: left edges of all cells, merged when closer than half the narrowest cell
    min_w = min(c[2] - c[0] for c in cells)
    starts: list[float] = []
    for x in sorted(c[0] for c in cells):
        if not starts or x - starts[-1] > 0.5 * min_w:
            starts.append(x)
    col_of = {}
    for r, idxs in enumerate(rows_idx):
        used: set[int] = set()
        for i in idxs:
            col = min(range(len(starts)), key=lambda k: abs(starts[k] - cells[i][0]))
            while col in used and col + 1 < len(starts):
                col += 1
            used.add(col)
            col_of[i] = (r, col)
    texts: dict[int, list[tuple[float, float, str]]] = {}
    spanning: list[dict] = []
    for item in ocr:
        b = item["box"]
        overlaps = sorted(((_area(b, c), i) for i, c in enumerate(cells)), reverse=True)
        if not overlaps or overlaps[0][0] <= 0:
            continue
        best = overlaps[0][1]
        texts.setdefault(best, []).append((_cy(b), b[0], item["text"]))
        own = max((b[2] - b[0]) * (b[3] - b[1]), 1e-6)
        shared = [i for a, i in overlaps if a / own >= 0.25 and col_of[i][0] == col_of[best][0]]
        if len(shared) > 1:
            spanning.append({"text": item["text"], "row": col_of[best][0],
                             "cols": sorted(col_of[i][1] for i in shared)})
    grid = [[""] * len(starts) for _ in rows_idx]
    for i, (r, col) in col_of.items():
        parts = sorted(texts.get(i, []))
        grid[r][col] = " ".join(t for _, _, t in parts)
    return grid, spanning


def reading_order(lines: list[dict]) -> list[dict]:
    """Text lines top to bottom, left to right (rows found by vertical centre)."""
    if not lines:
        return []
    boxes = [ln["box"] for ln in lines]
    return [lines[i] for row in _rows_by_y(boxes) for i in row]


def fill_from_labels(fields: list[dict], lines: list[dict], cells: list[list[float]]) -> tuple[dict, dict]:
    """Fill fields whose printed label is on the page; everything else stays None.

    Rule 1: ``LABEL: value`` inside one text line. Rule 2: a ``LABEL:`` line with
    the value printed directly under it (left aligned, less than 1.5 line
    heights below, and inside the same detected cell when cells are known).
    """
    record: dict[str, Any] = {f["name"]: None for f in fields}
    detail: dict[str, dict] = {f["name"]: {"source": None, "reason": "no printed label matched"} for f in fields}

    def cell_of(b):
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        hits = [i for i, c in enumerate(cells) if c[0] <= cx <= c[2] and c[1] <= cy <= c[3]]
        return min(hits, key=lambda i: (cells[i][2] - cells[i][0]) * (cells[i][3] - cells[i][1])) if hits else None

    for f in fields:
        keys = {_label_key(lab) for lab in f["labels"]}
        for ln in lines:
            text = ln["text"].strip()
            head, sep, tail = text.partition(":")
            if not sep or _label_key(head) not in keys:
                continue
            if tail.strip():
                record[f["name"]] = tail.strip()
                detail[f["name"]] = {"source": "label-same-line", "label": head.strip(), "score": ln["score"]}
                break
            b = ln["box"]
            h = b[3] - b[1]
            below = [o for o in lines if o is not ln and not o["text"].strip().endswith(":")
                     and 0 <= o["box"][1] - b[3] + 0.3 * h and o["box"][1] - b[3] < 1.5 * h
                     and abs(o["box"][0] - b[0]) < 1.5 * h]
            if cells:
                below = [o for o in below if cell_of(o["box"]) is not None and cell_of(o["box"]) == cell_of(b)]
            if len(below) == 1:
                record[f["name"]] = below[0]["text"].strip()
                detail[f["name"]] = {"source": "label-above", "label": head.strip(), "score": below[0]["score"]}
            else:
                detail[f["name"]] = {"source": None, "label": head.strip(),
                                     "reason": f"label printed, {len(below)} candidate values under it"}
            break
    return record, detail


# ----------------------------------------------------------------------------
# Adapter
# ----------------------------------------------------------------------------
class PPStructure:
    """``OcrModel`` implementation on PaddleOCR PP-StructureV3."""

    name = "pp-structurev3"

    def __init__(self, engine, cfg: dict):
        self._engine = engine
        self.cfg = cfg
        info = engine.info()
        self.version = (f"paddleocr{info.get('paddleocr', '?')}-paddle{info.get('paddle', '?')}-"
                        f"{info.get('ocr_models', '?')}-{ADAPTER_REV}")
        #: mean recognition score of the text lines used by the last call (the OCR model's own
        #: number, not calibrated); None before the first call or when no text was read
        self.last_confidence: float | None = None
        self.last_details: dict = {}

    def info(self) -> dict:
        return self._engine.info()

    def _page(self, image_path: str) -> dict:
        payload = {"image": file_sha256(image_path), "min_line_score": self.cfg["min_line_score"]}

        def compute() -> dict:
            page = self._engine.predict(image_path)
            keep = float(self.cfg["min_line_score"])
            page["lines"] = [ln for ln in page["lines"] if ln["score"] >= keep]
            for tb in page["tables"]:
                tb["ocr"] = [ln for ln in tb["ocr"] if ln["score"] >= keep]
            return page

        return cached_call(self.name, self.version, "page", payload, compute, question="page")

    def table(self, image_path: str) -> list[list[str]]:
        """Rows of cell strings of the (largest) table on the image, header row first."""
        page = self._page(image_path)
        best: tuple[list[list[str]], dict] | None = None
        for tb in page["tables"]:
            html_rows = (parse_tables(tb["html"]) or [[]])[0]
            if tb["cells"]:
                rows, spanning = grid_from_cells(tb["cells"], tb["ocr"])
                meta = {"method": "cell boxes", "spanning_text": spanning, "html_rows": html_rows}
            else:
                rows, meta = html_rows, {"method": "pipeline html", "spanning_text": [], "html_rows": html_rows}
            if not any(c.strip() for r in rows for c in r):
                continue
            scores = [ln["score"] for ln in tb["ocr"]]
            meta["confidence"] = round(sum(scores) / len(scores), 4) if scores else None
            if best is None or sum(len(r) for r in rows) > sum(len(r) for r in best[0]):
                best = (rows, meta)
        rows, meta = best if best else ([], {"method": None, "confidence": None})
        self.last_confidence = meta.get("confidence")
        self.last_details = dict(meta, tables_found=len(page["tables"]), seconds=page.get("seconds"))
        return [list(r) for r in rows]

    def extract(self, image_path: str, schema: dict) -> dict:
        """Schema fields read from labelled text lines, None otherwise, plus ``"_lines"``."""
        page = self._page(image_path)
        fields = normalise_schema(schema, self.cfg["label_aliases"])
        lines = reading_order(page["lines"])
        cells = [c for tb in page["tables"] for c in tb["cells"]]
        record, detail = fill_from_labels(fields, lines, cells)
        scores = [ln["score"] for ln in lines]
        self.last_confidence = round(sum(scores) / len(scores), 4) if scores else None
        self.last_details = {"fields": detail, "seconds": page.get("seconds")}
        out = {f["name"]: record[f["name"]] for f in fields}
        out["_lines"] = [ln["text"] for ln in lines]
        return out

    def close(self) -> None:
        self._engine.close()


def load(cfg: dict | None = None) -> PPStructure:
    """Build the adapter. Raises ``ModelUnavailable`` when PP-StructureV3 cannot run here.

    ``cfg`` keys and defaults: see ``DEFAULTS`` at the top of this module.
    """
    merged = dict(DEFAULTS)
    raw = dict(cfg or {})
    # "enabled" and "_"-prefixed keys (e.g. "_root") belong to the model registry, not to the adapter
    user = {k: v for k, v in raw.items() if k != "enabled" and not str(k).startswith("_")}
    unknown = sorted(set(user) - set(DEFAULTS))
    if unknown:
        raise ModelUnavailable(f"PP-StructureV3: unknown cfg keys {unknown}; known keys: {sorted(DEFAULTS)}")
    if "label_aliases" in user:
        aliases = {k: list(v) for k, v in DEFAULTS["label_aliases"].items()}
        aliases.update({k: list(v) for k, v in (user.pop("label_aliases") or {}).items()})
        merged["label_aliases"] = aliases
    merged.update(user)
    if "python" not in user and raw.get("_root"):
        candidate = Path(str(raw["_root"])) / ".venvs" / "paddle" / "bin" / "python"
        if candidate.exists() and not Path(merged["python"]).exists():
            merged["python"] = str(candidate)
    backend = merged["backend"]
    if backend not in ("auto", "inprocess", "worker"):
        raise ModelUnavailable(f"PP-StructureV3: backend must be auto, inprocess or worker, not {backend!r}")
    if merged["ocr_models"] not in ("server", "mobile"):
        raise ModelUnavailable(f"PP-StructureV3: ocr_models must be server or mobile, not {merged['ocr_models']!r}")
    if not merged["allow_download"]:
        missing = _missing_models(merged)
        if missing:
            raise ModelUnavailable(
                f"PP-StructureV3 models missing in {_model_home(merged)}: {missing}. Run "
                "`python tools/smoke_ppstructure.py --download` once while online, or set allow_download: true.")
    if backend == "auto":
        try:
            here = importlib.util.find_spec("paddleocr") is not None and importlib.util.find_spec("paddle") is not None
        except Exception:
            here = False
        backend = "inprocess" if here else "worker"
    if backend == "worker" and not (merged["python"] and Path(merged["python"]).exists()):
        raise ModelUnavailable(
            f"PP-StructureV3: paddleocr is not importable here and the worker venv {merged['python']!r} does not "
            "exist (python -m venv .venvs/paddle; pip install paddlepaddle==3.3.1 'paddleocr[doc-parser]==3.8.0')")
    engine = _Engine(merged) if backend == "inprocess" else _Remote(merged)
    return PPStructure(engine, merged)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--worker":
        raise SystemExit(_worker_main(sys.argv[2:]))
    raise SystemExit("this module is an adapter; run tools/smoke_ppstructure.py for a smoke test")
