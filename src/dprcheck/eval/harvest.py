"""Label files from officer decisions.

Every Accept or Reject in the review screen is a label. This module writes
them in the label formats of build spec section 12, so that `dprcheck eval
decisions` and `dprcheck calibrate` can use them:

  accepted consistency finding          -> mismatch label "real_conflict", pair label "yes"
  rejected, reason format or rounding   -> mismatch label of that class,   pair label "yes"
  rejected, reason misread              -> mismatch label "extraction_error"
  rejected, reason not the same row     -> pair label "no"

A rejection without a reason gives no label.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from dprcheck.eval.extraction import read_csv
from dprcheck.match.blocking import struct_ref

RULES = ("C01", "C02", "C03", "C04", "C05", "C06")
CLASSES = ("real_conflict", "format_variant", "rounding", "extraction_error")


def harvest(store, cfg) -> dict:
    """Return {"mismatches": [(attribute, raw_a, raw_b, label)], "pairs": [{record_a, record_b, label}]}."""
    recs = {r.record_id: r for r in store.record_views("structure") + store.record_views("drawing")}
    mism, pairs, seen = [], [], set()
    for f in store.q("SELECT * FROM finding WHERE officer_decision IS NOT NULL AND officer_class IS NOT NULL "
                     "ORDER BY finding_id"):
        if f["rule_id"] not in RULES:
            continue
        if f["signature"] in seen:
            continue                       # the same finding of an earlier run
        seen.add(f["signature"])
        detail = json.loads(f["detail_json"] or "{}")
        ev = detail.get("evidence") or []
        if len(ev) < 2:
            continue
        oclass = f["officer_class"]
        if oclass in CLASSES:
            mism.append((detail.get("attribute", ""), ev[0].get("raw", ""), ev[1].get("raw", ""), oclass))
        ids = json.loads(f["fact_ids"] or "[]")[:2]
        rids = [store.scalar("SELECT record_id FROM fact WHERE fact_id = ?", (i,)) for i in ids]
        if f["rule_id"] in ("C01", "C02", "C03", "C04") and len(rids) == 2 and all(r in recs for r in rids):
            a, b = struct_ref(recs[rids[0]]), struct_ref(recs[rids[1]])
            label = "no" if oclass == "not_same_structure" else "yes"
            pairs.append({"record_a": a.state(cfg.structure_label(a.structure_type) if a.structure_type else None),
                          "record_b": b.state(cfg.structure_label(b.structure_type) if b.structure_type else None),
                          "label": label})
    return {"mismatches": mism, "pairs": pairs}


def write_labels(store, cfg, labels_dir: Path, echo=print) -> dict:
    got = harvest(store, cfg)
    labels_dir.mkdir(parents=True, exist_ok=True)
    path = labels_dir / "mismatches.csv"
    have = {(r["attribute"], r["raw_a"], r["raw_b"]) for r in read_csv(path)}
    new_m = [m for m in got["mismatches"] if m[:3] not in have]
    write_header = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if write_header:
            w.writerow(["attribute", "raw_a", "raw_b", "label"])
        w.writerows(new_m)
    ppath = labels_dir / "pairs_states.jsonl"
    old = set(ppath.read_text(encoding="utf-8").splitlines()) if ppath.exists() else set()
    lines = [json.dumps(p, sort_keys=True) for p in got["pairs"]]
    new_p = [ln for ln in lines if ln not in old]
    with open(ppath, "a", encoding="utf-8") as fh:
        for ln in new_p:
            fh.write(ln + "\n")
    echo(f"From the officer decisions in {store.path.name}: {len(new_m)} new mismatch labels -> {path}, "
         f"{len(new_p)} new pair labels -> {ppath}")
    echo(f"Totals now: {len(have) + len(new_m)} mismatch labels, {len(old) + len(new_p)} pair labels. "
         "The specification asks for about 50 and about 100 before the temperatures are fitted.")
    return {"mismatches": len(new_m), "pairs": len(new_p)}
