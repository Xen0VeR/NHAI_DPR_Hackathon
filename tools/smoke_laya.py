"""Smoke test for the Laya adapter (spec sections 8.4 and 8.6).

Loads the adapter, asks one yes/no ``same_structure`` question and one
4-option ``mismatch_class`` question on invented toy records, and prints the
Decisions and the seconds per call.

    python tools/smoke_laya.py                         # typed-decisions checkpoint
    python tools/smoke_laya.py --checkpoint vega-4b    # vega engine, 4B reader
    HF_HUB_OFFLINE=1 python tools/smoke_laya.py        # no network

All values are invented. There is no real DPR data in this file.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

# Two records of one toy structure, as two documents might print them.
SAME_STATE = {
    "record_a": {"document": "Technical Schedule B", "structure_type": "Minor Bridge",
                 "chainage_m": 12450, "span_arrangement": "3 x 20.0 m", "total_length_m": 60.0,
                 "deck_width_m": 12.5},
    "record_b": {"document": "Drawing register", "structure_type": "MNB",
                 "chainage_m": 12452, "span_arrangement": "3x20", "total_length_m": 60,
                 "remarks": "GAD of minor bridge at Km 12+450"},
}
MISMATCH_STATE = {
    "attribute": "total_length_m",
    "structure": "Minor Bridge at chainage 12450 m",
    "document_a": {"name": "Technical Schedule B", "value": "60.0 m"},
    "document_b": {"name": "Main report, Table 4.3", "value": "60 m"},
}


def questions():
    from dprcheck.models.base import Question

    same = Question(
        name="same_structure", qtype="yesno",
        instructions=("The state holds two records of highway structures taken from two "
                      "documents of the same project. Answer yes if both describe the same "
                      "physical structure."))
    mismatch = Question(
        name="mismatch_class", qtype="choice",
        instructions=("The state gives one attribute and its value as printed in two "
                      "documents. Choose why the two values differ."),
        options={
            "real_conflict": "the two documents state different engineering values",
            "format_variant": "same value written in another unit or notation",
            "rounding": "same value at a different precision",
            "extraction_error": "one value looks misread or cut off",
        })
    return same, mismatch


def gpu_memory_mib() -> str:
    import subprocess
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        return out.splitlines()[0] + " MiB"
    except Exception:
        return "n/a"


def smoke_cache_root() -> Path:
    """Point the model cache at a fresh temp folder that is removed at exit.

    Call it before ``load``: it must be registered first so that it is cleaned
    up last, after an adapter has stopped its server.
    """
    import atexit
    import shutil

    from dprcheck.models import cache

    root = Path(tempfile.mkdtemp(prefix="dprcheck_smoke_cache_"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    cache.configure(root)
    return root


def run(model, root: Path, label: str = "") -> None:
    """Ask both questions cold, warm and from the disk cache; print everything."""
    from dprcheck.models import cache

    same, mismatch = questions()
    cases = [("same_structure", SAME_STATE, same), ("mismatch_class", MISMATCH_STATE, mismatch)]

    for tag in ("cold", "warm"):
        cache.configure(root / tag)                                         # empty cache: the model runs
        for name, state, q in cases:
            t0 = time.perf_counter()
            (d,) = model.decide(state, [q])
            s = time.perf_counter() - t0
            print(f"\n== {label}{name} ({tag}): {s:.4f} s")
            print(json.dumps(d.to_dict(), indent=2))
            assert set(d.probs) == set(q.option_names()), "a probability for every option"
            assert abs(sum(d.probs.values()) - 1.0) < 1e-3, "probabilities sum to 1"
            assert abs(d.confidence - d.probs[d.answer]) < 1e-9
            native = getattr(model, "last_native", None)
            if tag == "cold" and native:
                extra = {k: v for k, v in native[0].items()
                         if k in ("prediction_set", "abstain", "unbound", "route", "route_reason", "_usage")}
                print("native extras:", json.dumps(extra, default=str))

    for name, state, q in cases:                                            # same cache folder: disk hit
        t0 = time.perf_counter()
        model.decide(state, [q])
        print(f"cached {name}: {time.perf_counter() - t0:.5f} s")
    print("cache stats:", cache.stats())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--checkpoint", default=None,
                    help="typed-decisions (default) | english | multilingual | vega | vega-4b")
    ap.add_argument("--device", default=None, help="auto | cuda | cpu")
    args = ap.parse_args()

    from dprcheck.models import laya
    from dprcheck.models.base import DecisionModel, ModelUnavailable

    cfg = {}
    if args.checkpoint:
        cfg["checkpoint"] = args.checkpoint
    if args.device:
        cfg["device"] = args.device

    root = smoke_cache_root()
    print(f"gpu memory before load: {gpu_memory_mib()}")
    t0 = time.perf_counter()
    try:
        model = laya.load(cfg)
    except ModelUnavailable as exc:
        print(f"Laya unavailable: {exc}")
        return 2
    print(f"loaded {model.name} version={model.version} engine={model.engine} "
          f"in {time.perf_counter() - t0:.2f} s; DecisionModel protocol: {isinstance(model, DecisionModel)}")
    print(f"gpu memory after load: {gpu_memory_mib()}")
    run(model, root)
    print(f"gpu memory after calls: {gpu_memory_mib()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
