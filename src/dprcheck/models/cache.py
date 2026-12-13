"""Disk cache for model outputs (spec section 4).

Every model output is stored under a hash of its input, so a rerun is free and
repeatable. Each call, cached or not, can also be logged to the ``model_call``
table of the store through an optional sink.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Callable

_SINK: Callable[[dict], None] | None = None
_CACHE_DIR = Path("cache")
_STATS = {"hits": 0, "misses": 0}


def configure(cache_dir: str | Path, sink: Callable[[dict], None] | None = None) -> None:
    """Set the cache folder and the optional sink that logs calls to the store."""
    global _CACHE_DIR, _SINK
    _CACHE_DIR = Path(cache_dir)
    _SINK = sink


def stats() -> dict:
    return dict(_STATS)


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def input_hash(model: str, version: str, kind: str, payload: Any) -> str:
    """Stable hash of a model input. ``payload`` must be JSON serialisable.

    For an image input pass the sha256 of the file, not its path.
    """
    blob = json.dumps(
        {"model": model, "version": version, "kind": kind, "payload": payload},
        sort_keys=True, ensure_ascii=False, default=str,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def cached_call(model: str, version: str, kind: str, payload: Any,
                compute: Callable[[], Any], question: str | None = None) -> Any:
    """Return the cached output for this input, or compute and store it.

    ``compute`` must return a JSON serialisable value. Exceptions are not cached.
    """
    key = input_hash(model, version, kind, payload)
    path = _CACHE_DIR / model.replace("/", "_") / key[:2] / f"{key}.json"
    if path.exists():
        try:
            out = json.loads(path.read_text(encoding="utf-8"))["output"]
            _STATS["hits"] += 1
            _log(model, key, question or kind, out, 0.0)
            return out
        except (json.JSONDecodeError, KeyError):
            pass  # corrupt entry: recompute
    t0 = time.perf_counter()
    out = compute()
    seconds = time.perf_counter() - t0
    _STATS["misses"] += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"model": model, "version": version, "kind": kind,
                               "output": out}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    _log(model, key, question or kind, out, seconds)
    return out


def _log(model: str, key: str, question: str, out: Any, seconds: float) -> None:
    if _SINK is None:
        return
    try:
        _SINK({"model": model, "input_hash": key, "question": question,
               "output_json": json.dumps(out, ensure_ascii=False, default=str),
               "seconds": seconds})
    except Exception:
        pass  # logging must never break a model call
