"""Mirage adapter (spec sections 6.1 and 8.2): page type and text boxes.

Mirage is the small vision model of Cactus Compute (Apache 2.0). The PyPI
package ``cactus-compute`` (4.3.1 checked) holds only Python glue: a native
engine (``libcactus.so``, about 2 MB) and the weights (``mirage.cact``, about
21 MB) are fetched from Hugging Face on first use, both pinned by commit and
SHA-256 inside the package. Inference is local and runs on the CPU.

Interface of the installed package, as verified (it differs a little from the
build spec):

* ``cactus.Mirage(weights=None)``; ``describe(image, **settings)`` takes a
  path, encoded bytes, a Pillow image or an RGB uint8 array and returns one
  JSON object with the sections ``scene``, ``objects``, ``regions``, ``text``,
  ``relations``, ``events`` and ``reasoning``. Text items are
  ``{"string", "bbox": [x0, y0, x1, y1], "score"}`` with the box on a 0-1000
  scale per axis.
* ``extract(image, form)`` takes a *form*, ``{"field": {"enum": [...]}}``,
  not a bare label list, and answers ``{"form": {"field": {"value": ...,
  "probabilities": {label: p, ..., "-": p}}}}``. The probabilities are native;
  ``"-"`` is the model's own "none of these" option and ``value`` is null when
  it wins.

Network: this adapter never lets the package go online unless
``allow_download`` is set. It hands the engine and weights paths to the
package itself, because ``cactus.Mirage()`` without a weights path contacts
Hugging Face on every start (a forced re-download of ``config.json`` that
counts downloads). The package's usage telemetry (``CACTUS_TELEMETRY``) is
switched off as well; the Mirage code path does not call it anyway.

Measured limits (toy pages, see ``tools/smoke_mirage.py``): the page type
choice is weak on document pages, so ``classify`` abstains below
``min_confidence``; text boxes are usable when a large page is read in tiles,
which ``text_boxes`` does. The text reader covers Latin script only.

Importing this module never imports ``cactus``.
"""
from __future__ import annotations

import hashlib
import math
import os
import threading
from typing import Any

from .base import Decision, ModelUnavailable
from .cache import cached_call, file_sha256

ADAPTER_REV = "a1"      # bump when prompts or post-processing change (part of the cache key)

DEFAULTS: dict[str, Any] = {
    "weights": None,            # path of mirage.cact; default: the package's cache folder
    "lib_path": None,           # path of libcactus.so; default: the package's cache folder
    "allow_download": False,    # False: never go online, engine and weights must be on disk
    "threads": 0,               # CPU threads of the engine, 0 = automatic
    # classify
    "question_key": "type",     # name of the form field shown to the model
    "label_prompts": {},        # label -> wording shown to the model (default: the label itself)
    "min_confidence": 0.5,      # abstain when the chosen label's probability is below this
    # text_boxes
    "tile_px": 1536,            # longest side handed to the model in one call (its largest canvas)
    "tile_overlap": 0.12,       # share of a tile that overlaps its neighbour
    "text_conf": None,          # detection threshold of the engine (None = engine default)
    "max_text_lines": 200,      # per tile
    "min_score": 0.0,           # drop text boxes below this score
}


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _tiles(width: int, height: int, tile: int, overlap: float) -> list[tuple[int, int, int, int]]:
    """Evenly spread, overlapping tiles (x0, y0, x1, y1) that cover the image."""
    def cuts(size: int) -> list[tuple[int, int]]:
        if size <= tile:
            return [(0, size)]
        step = tile * (1.0 - overlap)
        n = max(2, math.ceil((size - tile) / step) + 1)
        return [(round(i * (size - tile) / (n - 1)), round(i * (size - tile) / (n - 1)) + tile) for i in range(n)]

    return [(x0, y0, x1, y1) for y0, y1 in cuts(height) for x0, x1 in cuts(width)]


def _overlap_ratio(a: dict, b: dict) -> float:
    """Intersection area over the smaller of the two box areas."""
    w = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
    h = min(a["y1"], b["y1"]) - max(a["y0"], b["y0"])
    if w <= 0 or h <= 0:
        return 0.0
    small = min((a["x1"] - a["x0"]) * (a["y1"] - a["y0"]), (b["x1"] - b["x0"]) * (b["y1"] - b["y0"]))
    return (w * h) / small if small > 0 else 0.0


def dedupe_boxes(boxes: list[dict], threshold: float = 0.6) -> list[dict]:
    """Drop repeated reads of the same text line (tile overlaps, partial reads).

    Two boxes are the same line when they overlap by ``threshold`` of the
    smaller one and have a similar height. The wider box wins, because a read
    that was cut off at a tile edge is the shorter one; equal widths are
    settled by the score.
    """
    def width(b):
        return b["x1"] - b["x0"]

    def same_line(a, b):
        ha, hb = a["y1"] - a["y0"], b["y1"] - b["y0"]
        if min(ha, hb) <= 0 or max(ha, hb) / min(ha, hb) > 2.0:
            return False
        return _overlap_ratio(a, b) >= threshold

    kept: list[dict] = []
    for box in sorted(boxes, key=lambda b: (-round(width(b) / 8), -b["score"])):
        if not any(same_line(box, k) for k in kept):
            kept.append(box)
    return sorted(kept, key=lambda b: (round(b["y0"] / 20), b["x0"]))


class Mirage:
    """``PageVision`` implementation on Cactus Mirage."""

    name = "mirage"

    def __init__(self, model, cfg: dict, version: str, info: dict):
        self._model = model
        self.cfg = cfg
        self.version = version
        self._info = info
        self._lock = threading.Lock()
        #: raw form answer of the last ``classify`` call, with the model's "-" (none of these) share
        self.last_raw: dict | None = None

    def info(self) -> dict:
        return dict(self._info)

    # -- page type ------------------------------------------------------------
    def classify(self, image_path: str, labels: list[str]) -> Decision:
        """Choose one of ``labels`` for the page image.

        ``probs`` are the model's own probabilities per label (not rescaled; the
        rest of the mass is the model's "none of these" option). ``abstain`` is
        True when the model chose "none of these" or the chosen label is below
        ``min_confidence``; ``answer`` then still names the most probable label.
        """
        labels = [str(x) for x in labels]
        if not labels:
            raise ValueError("classify needs at least one label")
        key = str(self.cfg["question_key"])
        prompts = [str(self.cfg["label_prompts"].get(lab, lab)) for lab in labels]
        if len(set(prompts)) != len(prompts):
            raise ValueError("label_prompts must give every label a different wording")
        payload = {"image": file_sha256(image_path), "labels": labels, "key": key, "prompts": prompts,
                   "min_confidence": self.cfg["min_confidence"]}

        def compute() -> dict:
            with self._lock:
                raw = self._model.extract(image_path, {key: {"enum": prompts}})
            field = ((raw or {}).get("form") or {}).get(key) or {}
            native = field.get("probabilities") or {}
            probs = {lab: float(native.get(p, 0.0)) for lab, p in zip(labels, prompts)}
            none_share = float(native.get("-", 0.0))
            value = field.get("value")
            chosen = labels[prompts.index(value)] if value in prompts else None
            best = max(labels, key=lambda lab: probs[lab])
            answer = chosen or best
            confidence = probs[answer]
            abstain = chosen is None or not native or confidence < float(self.cfg["min_confidence"])
            return {"name": "page_type", "answer": answer, "probs": probs, "confidence": confidence,
                    "abstain": bool(abstain), "model": self.name,
                    "none_share": none_share, "model_value": value}

        out = cached_call(self.name, self.version, "classify", payload, compute, question="page_type")
        self.last_raw = {"none_share": out.get("none_share"), "model_value": out.get("model_value")}
        return Decision.from_dict(out)

    # -- text boxes -----------------------------------------------------------
    def text_boxes(self, image_path: str) -> list[dict]:
        """Text items of the page: ``text, x0, y0, x1, y1`` in page pixels, and ``score``.

        A page larger than ``tile_px`` is read in overlapping tiles, because the
        model shrinks its input to at most 1536 px and small lettering is lost
        otherwise. ``score`` is the model's detection score of the item.
        """
        cfg = self.cfg
        payload = {"image": file_sha256(image_path), "tile_px": cfg["tile_px"], "tile_overlap": cfg["tile_overlap"],
                   "text_conf": cfg["text_conf"], "max_text_lines": cfg["max_text_lines"],
                   "min_score": cfg["min_score"]}

        def compute() -> list[dict]:
            from PIL import Image

            settings: dict[str, Any] = {"sections": ["text"], "max_text_lines": int(cfg["max_text_lines"])}
            if cfg["text_conf"] is not None:
                settings["text_conf"] = float(cfg["text_conf"])
            boxes: list[dict] = []
            with Image.open(image_path) as opened:
                page = opened.convert("RGB")
            for x0, y0, x1, y1 in _tiles(page.width, page.height, int(cfg["tile_px"]), float(cfg["tile_overlap"])):
                tile = page if (x0, y0, x1, y1) == (0, 0, page.width, page.height) else page.crop((x0, y0, x1, y1))
                with self._lock:
                    raw = self._model.describe(tile, **settings)
                sx, sy = (x1 - x0) / 1000.0, (y1 - y0) / 1000.0
                for item in (raw or {}).get("text") or []:
                    bbox, text = item.get("bbox"), item.get("string")
                    score = item.get("score")
                    if not text or not bbox or len(bbox) != 4 or score is None:
                        continue
                    if float(score) < float(cfg["min_score"]):
                        continue
                    boxes.append({"text": str(text),
                                  "x0": round(x0 + bbox[0] * sx, 1), "y0": round(y0 + bbox[1] * sy, 1),
                                  "x1": round(x0 + bbox[2] * sx, 1), "y1": round(y0 + bbox[3] * sy, 1),
                                  "score": round(float(score), 4)})
            return dedupe_boxes(boxes)

        return cached_call(self.name, self.version, "text_boxes", payload, compute, question="text_boxes")


def load(cfg: dict | None = None) -> Mirage:
    """Build the adapter. Raises ``ModelUnavailable`` when Mirage cannot run here.

    ``cfg`` keys and defaults: see ``DEFAULTS`` at the top of this module.
    """
    merged = dict(DEFAULTS)
    # "enabled" and "_"-prefixed keys (e.g. "_root") belong to the model registry, not to the adapter
    user = {k: v for k, v in dict(cfg or {}).items() if k != "enabled" and not str(k).startswith("_")}
    unknown = sorted(set(user) - set(DEFAULTS))
    if unknown:
        raise ModelUnavailable(f"Mirage: unknown cfg keys {unknown}; known keys: {sorted(DEFAULTS)}")
    merged.update(user)

    os.environ["CACTUS_TELEMETRY"] = "0"      # usage pings of the package: off
    try:
        import cactus
        from cactus.agent import fetch
    except Exception as exc:
        raise ModelUnavailable(f"Mirage needs the cactus-compute package (pip install cactus-compute): {exc}") from exc
    if not hasattr(cactus, "Mirage") or not hasattr(fetch, "MIRAGE"):
        raise ModelUnavailable(f"cactus-compute {getattr(cactus, '__version__', '?')} has no Mirage class")

    online = bool(merged["allow_download"])
    hint = ("Run `python tools/smoke_mirage.py --download` once while online, or set allow_download: true.")
    try:
        lib = merged["lib_path"] or os.environ.get("CACTUS_LIB_PATH") or \
            os.path.join(fetch.engine_cache_dir(), fetch.lib_name())
        if not os.path.isfile(lib):
            if not online or merged["lib_path"]:
                raise ModelUnavailable(f"Mirage engine not found at {lib}. {hint}")
            lib = fetch.fetch_library(dest_dir=fetch.engine_cache_dir())
        weights = merged["weights"] or os.path.join(fetch.cache_dir(fetch.MIRAGE), fetch.base_weights(fetch.MIRAGE))
        if not os.path.isfile(weights):
            if not online or merged["weights"]:
                raise ModelUnavailable(f"Mirage weights not found at {weights}. {hint}")
            weights = fetch.fetch_weights(fetch.MIRAGE)
        digest = _sha256(weights)
        expected = getattr(fetch, "MODEL_SHA256", {}).get(fetch.MIRAGE)
        if not merged["weights"] and expected and digest != expected:
            raise ModelUnavailable(f"Mirage weights at {weights} do not match the checksum pinned in cactus-compute")
        os.environ["CACTUS_LIB_PATH"] = lib      # the package then loads this file and asks nobody
        if merged["threads"]:
            cactus.set_threads(int(merged["threads"]))
        model = cactus.Mirage(weights=weights)
    except ModelUnavailable:
        raise
    except Exception as exc:
        raise ModelUnavailable(f"Mirage could not be loaded: {type(exc).__name__}: {exc}") from exc

    version = f"{cactus.__version__}-e{fetch.ENGINE_VERSION}-{digest[:12]}-{ADAPTER_REV}"
    info = {"package": f"cactus-compute {cactus.__version__}", "engine": fetch.ENGINE_VERSION,
            "engine_path": lib, "weights": weights, "weights_sha256": digest,
            "weights_bytes": os.path.getsize(weights), "device": "cpu"}
    return Mirage(model, merged, version, info)
