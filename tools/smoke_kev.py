"""Smoke test for the Kev adapter (spec sections 8.5 and 8.6).

Loads the adapter, asks one yes/no ``same_structure`` question and one
4-option ``mismatch_class`` question on invented toy records, and prints the
Decisions and the seconds per call.

    python tools/smoke_kev.py                                       # kev-4b, server started if needed
    python tools/smoke_kev.py --weights jaredpalmer/kev-0.8b@v1.0 --port 8720
    HF_HUB_OFFLINE=1 python tools/smoke_kev.py                      # no network

The adapter starts the Kev server (127.0.0.1 only) when none answers and stops
it again when this script exits. The toy records and the two questions are the
ones of ``smoke_laya.py``.

All values are invented. There is no real DPR data in this file.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from smoke_laya import gpu_memory_mib, run, smoke_cache_root  # noqa: E402  (same toy records and questions)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--weights", default=None,
                    help="jaredpalmer/kev-4b@v1.0 (default) | jaredpalmer/kev-0.8b@v1.0 | a run directory")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--device", default=None, help="auto | cuda | cpu")
    ap.add_argument("--no-autostart", action="store_true", help="only use a server that already runs")
    args = ap.parse_args()

    from dprcheck.models import kev
    from dprcheck.models.base import DecisionModel, ModelUnavailable

    cfg = {}
    if args.weights:
        cfg["weights"] = args.weights
    if args.port:
        cfg["port"] = args.port
    if args.device:
        cfg["device"] = args.device
    if args.no_autostart:
        cfg["autostart"] = False

    root = smoke_cache_root()          # also holds the server's working folder and log
    print(f"gpu memory before load: {gpu_memory_mib()}")
    t0 = time.perf_counter()
    try:
        model = kev.load(cfg)
    except ModelUnavailable as exc:
        print(f"Kev unavailable: {exc}")
        return 2
    print(f"loaded {model.name} version={model.version} at {model.base_url} "
          f"(started by this script: {model.owns_server}) in {time.perf_counter() - t0:.2f} s; "
          f"DecisionModel protocol: {isinstance(model, DecisionModel)}")
    info = model.server_info
    print("server:", json.dumps({k: info.get(k) for k in ("run", "base", "device", "backend", "dtype", "temperature")}))
    print(f"gpu memory after load: {gpu_memory_mib()}")
    run(model, root)
    print(f"gpu memory after calls: {gpu_memory_mib()}")
    model.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
