"""Smoke test for the Mirage adapter (spec sections 6.1 and 8.2).

Runs the page type question on the toy pages and reads text boxes from the
title block crop and from the full A1 sheet at 150 dpi, then checks whether
the densest cluster of boxes near the border finds the title block.

    python tools/smoke_mirage.py              # offline, engine and weights must be on disk
    python tools/smoke_mirage.py --download   # allow the one-time download (about 24 MB)

The toy images come from ``smoke_glmocr.make_images`` (invented values).
"""
from __future__ import annotations

import argparse
import json
import resource
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_glmocr import (A1_H, A1_W, DEFAULT_DIR, PAGE_LABELS, PAGE_TRUTH, TB_RECT, TITLE_BLOCK,  # noqa: E402
                          _norm, make_images, timed)

REAL_PHOTO = Path("/usr/share/backgrounds/Monument_valley_by_orbitelambda.jpg")   # a stock wallpaper, if present


def rss_mib() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def densest_border_cluster(boxes: list[dict], width: int, height: int,
                           gap: float = 0.03, band: float = 0.35) -> tuple[float, float, float, float] | None:
    """Bounding box of the largest group of text boxes that lies near the page border.

    Two boxes belong to one group when the gap between them is below
    ``gap`` x page width. A group counts as "near the border" when its centre is
    within ``band`` of the right or the bottom edge. This is the test stand-in
    for the title block finder of stage 2b.
    """
    n = len(boxes)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    lim = gap * width
    for i in range(n):
        for j in range(i + 1, n):
            a, b = boxes[i], boxes[j]
            dx = max(a["x0"] - b["x1"], b["x0"] - a["x1"], 0)
            dy = max(a["y0"] - b["y1"], b["y0"] - a["y1"], 0)
            if dx <= lim and dy <= lim:
                parent[find(i)] = find(j)
    groups: dict[int, list[dict]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(boxes[i])
    best = None
    for members in groups.values():
        x0, y0 = min(b["x0"] for b in members), min(b["y0"] for b in members)
        x1, y1 = max(b["x1"] for b in members), max(b["y1"] for b in members)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if cx < width * (1 - band) and cy < height * (1 - band):
            continue
        if best is None or len(members) > best[0]:
            best = (len(members), (x0, y0, x1, y1))
    return best[1] if best else None


def iou(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", default=str(DEFAULT_DIR), help="folder for the toy images")
    ap.add_argument("--download", action="store_true", help="allow the one-time engine and weights download")
    ap.add_argument("--min-confidence", type=float, default=None)
    args = ap.parse_args()

    paths = make_images(args.dir)

    from PIL import Image
    from dprcheck.models import cache, mirage
    from dprcheck.models.base import ModelUnavailable, PageVision

    cache.configure(tempfile.mkdtemp(prefix="dprcheck_mirage_cache_"))
    cfg: dict = {"allow_download": args.download}
    if args.min_confidence is not None:
        cfg["min_confidence"] = args.min_confidence
    rss0 = rss_mib()
    try:
        model, load_s = timed(mirage.load, cfg)
    except ModelUnavailable as exc:
        print(f"Mirage unavailable: {exc}")
        return 2
    print(f"loaded {model.name} version={model.version} in {load_s:.2f} s; PageVision protocol: "
          f"{isinstance(model, PageVision)}")
    print("info:", json.dumps(model.info()))

    # ---- page type ---------------------------------------------------------
    print(f"\n== classify(labels={PAGE_LABELS}), min_confidence={model.cfg['min_confidence']}")
    cases = [(paths[name], want) for name, want in PAGE_TRUTH.items()]
    if REAL_PHOTO.exists():
        cases.append((REAL_PHOTO, "photo"))
    right = wrong = abstained = 0
    for path, want in cases:
        d, s = timed(model.classify, str(path), PAGE_LABELS)
        probs = " ".join(f"{k}={v:.3f}" for k, v in d.probs.items())
        if d.abstain:
            abstained += 1
            verdict = "ABSTAIN"
        elif d.answer == want:
            right += 1
            verdict = "right"
        else:
            wrong += 1
            verdict = "WRONG"
        print(f"  {path.name:<38} want={want:<8} answer={d.answer:<8} conf={d.confidence:.3f} abstain={d.abstain} "
              f"[{verdict}] {s:.2f} s | {probs} | none={model.last_raw['none_share']:.3f}")
    print(f"page type: {right} right, {wrong} wrong, {abstained} abstained of {len(cases)}")

    # ---- text boxes --------------------------------------------------------
    tb = paths["title_block_300.png"]
    boxes, s = timed(model.text_boxes, str(tb))
    with Image.open(tb) as im:
        size = im.size
    print(f"\n== text_boxes({tb.name}, {size[0]}x{size[1]}): {len(boxes)} boxes, cold {s:.2f} s")
    for b in boxes:
        print(f"  ({b['x0']:>7.1f},{b['y0']:>7.1f})-({b['x1']:>7.1f},{b['y1']:>7.1f}) score={b['score']:.2f} {b['text']!r}")
    read = {_norm(b["text"]) for b in boxes}
    wanted = list(TITLE_BLOCK.values())
    exact = [v for v in wanted if _norm(v) in read]
    print(f"title block values read exactly as one box: {len(exact)} of {len(wanted)} -> {exact}")

    a1 = paths["drawing_a1_150.png"]
    with Image.open(a1) as im:
        w, h = im.size
    boxes, s = timed(model.text_boxes, str(a1))
    k = w / A1_W
    truth = tuple(v * k for v in TB_RECT)
    inside = [b for b in boxes if truth[0] <= (b["x0"] + b["x1"]) / 2 <= truth[2]
              and truth[1] <= (b["y0"] + b["y1"]) / 2 <= truth[3]]
    print(f"\n== text_boxes({a1.name}, {w}x{h}, read in tiles): {len(boxes)} boxes, cold {s:.2f} s; "
          f"{len(inside)} boxes inside the true title block")
    for b in inside:
        print(f"  ({b['x0']:>7.1f},{b['y0']:>7.1f})-({b['x1']:>7.1f},{b['y1']:>7.1f}) score={b['score']:.2f} {b['text']!r}")
    found = densest_border_cluster(boxes, w, h)
    print("true title block (px):", tuple(round(v) for v in truth))
    if found:
        drg = [b for b in boxes if _norm(b["text"]) == _norm(TITLE_BLOCK["DRG. NO."])]
        covers = bool(drg) and found[0] <= drg[0]["x0"] and drg[0]["x1"] <= found[2] \
            and found[1] <= drg[0]["y0"] and drg[0]["y1"] <= found[3]
        print("densest cluster near the border (px):", tuple(round(v) for v in found),
              f"IoU with the true title block = {iou(found, truth):.2f}; drawing number box inside it: {covers}")
    else:
        print("no cluster of text boxes near the border")

    # ---- timings -----------------------------------------------------------
    cache.configure(tempfile.mkdtemp(prefix="dprcheck_mirage_cache_"))
    _, s1 = timed(model.classify, str(paths["prose_page_150.png"]), PAGE_LABELS)
    _, s2 = timed(model.text_boxes, str(tb))
    _, s3 = timed(model.text_boxes, str(a1))
    print(f"\nwarm (cache empty): classify {s1:.2f} s, text_boxes title block {s2:.2f} s, text_boxes A1 sheet {s3:.2f} s")
    _, s4 = timed(model.classify, str(paths["prose_page_150.png"]), PAGE_LABELS)
    _, s5 = timed(model.text_boxes, str(a1))
    print(f"cached (disk cache hit): classify {s4:.4f} s, text_boxes {s5:.4f} s; cache stats {cache.stats()}")
    print(f"process peak RSS: {rss_mib():.0f} MiB (was {rss0:.0f} MiB before load)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
