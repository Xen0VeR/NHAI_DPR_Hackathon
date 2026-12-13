"""Evaluation: decision questions and calibration (build spec sections 10.1 and 12).

Label files (plain CSV so that a team member can fill them in a spreadsheet):

  labels/pairs.csv            record_id_a,record_id_b,same_structure
  labels/pairs_states.jsonl   optional: {"record_a": {...}, "record_b": {...}, "label": "yes"}
  labels/mismatches.csv       attribute,raw_a,raw_b,label
  labels/columns.csv          kind,header,sample_1,sample_2,sample_3,field

For each question the labels are split in two halves with a fixed seed. One
temperature is fitted on the first half. Accuracy and expected calibration
error (10 bins) are reported on the second half, before and after the fit.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from dprcheck.eval.extraction import labels_dir, read_csv
from dprcheck.extract import parsers as P
from dprcheck.extract.records import parse_field
from dprcheck.gate.calibrate import accuracy, calibration_report
from dprcheck.judge.mismatch import normaliser_class
from dprcheck.match.blocking import struct_ref
from dprcheck.models import get_models, question_from_config, setup_cache
from dprcheck.models.fallbacks import FuzzyMatcher

ROLE_OF_QUESTION = {"same_structure": "matcher", "mismatch_class": "judge", "column_field": "mapper"}


def load_pair_items(store, cfg, ldir: Path) -> list[tuple[dict, str]]:
    items = []
    recs = {r.record_id: r for r in store.record_views("structure") + store.record_views("drawing")}
    for row in read_csv(ldir / "pairs.csv"):
        a, b = recs.get(int(row["record_id_a"])), recs.get(int(row["record_id_b"]))
        if a is None or b is None:
            continue
        ra, rb = struct_ref(a), struct_ref(b)
        state = {"record_a": ra.state(cfg.structure_label(ra.structure_type) if ra.structure_type else None),
                 "record_b": rb.state(cfg.structure_label(rb.structure_type) if rb.structure_type else None)}
        items.append((state, row["same_structure"].strip().lower()))
    p = ldir / "pairs_states.jsonl"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                items.append(({"record_a": d["record_a"], "record_b": d["record_b"]}, d["label"].strip().lower()))
    return items


def load_mismatch_items(cfg, ldir: Path) -> list[tuple[dict, str, dict]]:
    out = []
    for row in read_csv(ldir / "mismatches.csv"):
        state = {"attribute": cfg.attribute_label(row["attribute"].strip()),
                 "value_in_document_a": row["raw_a"], "value_in_document_b": row["raw_b"]}
        out.append((state, row["label"].strip(), row))
    return out


def load_column_items(cfg, ldir: Path) -> list[tuple[dict, str, str]]:
    out = []
    for row in read_csv(ldir / "columns.csv"):
        samples = [row.get(f"sample_{i}", "") for i in (1, 2, 3)]
        out.append(({"header": row["header"], "samples": [s for s in samples if s]},
                    row["field"].strip(), row["kind"].strip()))
    return out


def model_probs(model, state: dict, question) -> dict[str, float] | None:
    try:
        return dict(model.decide(state, [question])[0].probs)
    except Exception:
        return None


def _fuzzy_state(rec: dict, cfg) -> dict:
    alias = cfg.structure_alias_map()
    t = P.parse_structure_type(rec.get("structure_type", ""), alias)
    if not t.ok and rec.get("drawing_title"):
        found = P.find_structure_type(rec["drawing_title"], alias)
        t = P.Parsed(found, None, bool(found))
    s = P.parse_span_arrangement(rec.get("span_arrangement", ""))
    return {"structure_type_text": cfg.structure_label(t.value) if t.ok else rec.get("structure_type", ""),
            "span_arrangement_text": P.format_spans(s.value) if s.ok else rec.get("span_arrangement", "")}


def _pseudo_fact(attribute: str, raw: str, cfg) -> SimpleNamespace:
    parsed = parse_field(attribute, raw, "", cfg)
    return SimpleNamespace(value=parsed.value if parsed.ok else None, raw_text=raw)


def collect(store, cfg, ldir: Path, models) -> dict:
    """Probabilities of every loaded decision model on every labelled item."""
    loaded = {}
    for role in ("matcher", "judge", "mapper"):
        m = getattr(models, role, None)
        if m is not None:
            loaded.setdefault(m.name, (set(), m))[0].add(role)
    out: dict = {"same_structure": {}, "mismatch_class": {}, "column_field": {}, "baselines": {}, "n": {}}
    seconds: dict[str, list[float]] = {name: [0.0, 0] for name in loaded}

    def timed(name, model, state, q):
        t0 = time.perf_counter()
        p = model_probs(model, state, q)
        seconds[name][0] += time.perf_counter() - t0
        seconds[name][1] += 1
        return p

    pairs = load_pair_items(store, cfg, ldir)
    out["n"]["same_structure"] = len(pairs)
    q = question_from_config(cfg, "same_structure")
    for name, (_, model) in loaded.items():
        items = [(p, lab) for p, lab in ((timed(name, model, st, q), lab) for st, lab in pairs) if p]
        out["same_structure"][name] = items
    if pairs:
        fz = FuzzyMatcher(threshold=float((cfg.rules.get("matcher") or {}).get("fuzzy_threshold", 80)))
        items = []
        for st, lab in pairs:
            d = fz.decide({"record_a": _fuzzy_state(st["record_a"], cfg),
                           "record_b": _fuzzy_state(st["record_b"], cfg)}, [q])[0]
            items.append(({d.answer: 1.0}, lab))
        out["baselines"]["same_structure"] = ("RapidFuzz token score, fixed threshold", accuracy(items), len(items))

    mism = load_mismatch_items(cfg, ldir)
    out["n"]["mismatch_class"] = len(mism)
    q = question_from_config(cfg, "mismatch_class")
    for name, (_, model) in loaded.items():
        out["mismatch_class"][name] = [(p, lab) for p, lab in
                                       ((timed(name, model, st, q), lab) for st, lab, _ in mism) if p]
    if mism:
        items = []
        for _, lab, row in mism:
            fa, fb = (_pseudo_fact(row["attribute"], raw, cfg) for raw in (row["raw_a"], row["raw_b"]))
            cls = normaliser_class(row["attribute"], fa, fb)
            if cls is None:
                same = fa.value is not None and json.dumps(fa.value, sort_keys=True) == json.dumps(fb.value, sort_keys=True)
                cls = "format_variant" if same else "real_conflict"
            items.append(({cls: 1.0}, lab))
        out["baselines"]["mismatch_class"] = ("parsers and normalisers in code only", accuracy(items), len(items))

    cols = load_column_items(cfg, ldir)
    out["n"]["column_field"] = len(cols)
    for name, (_, model) in loaded.items():
        items = []
        for st, lab, kind in cols:
            options = {f: cfg.attribute_label(f) for f in cfg.schema_fields(kind)}
            options["none"] = "no schema field"
            p = timed(name, model, st, question_from_config(cfg, "column_field", options=options))
            if p:
                items.append((p, lab))
        out["column_field"][name] = items
    out["seconds_per_call"] = {n: (s / c if c else None) for n, (s, c) in seconds.items()}
    out["loaded"] = {name: sorted(roles) for name, (roles, _) in loaded.items()}
    return out


def report(store, cfg, labels=None, use_models=True, echo=print) -> dict:
    ldir = labels_dir(cfg, labels)
    setup_cache(cfg, store)
    models = get_models(cfg, roles=("matcher", "judge", "mapper"), enabled=use_models)
    data = collect(store, cfg, ldir, models)
    seed = int(cfg.settings.get("seed", 0))
    echo(f"Decision questions against the labels in {ldir}")
    if not any(data["n"].values()):
        echo("No label files found. Expected pairs.csv (about 100 pairs), mismatches.csv (about 50 items) "
             "and optionally columns.csv.")
        return {}
    if not data["loaded"]:
        echo("No decision model is loaded, so there is nothing to calibrate. Fallback accuracy only.")
    rows = []
    for qname in ("same_structure", "mismatch_class", "column_field"):
        n = data["n"][qname]
        if not n:
            echo(f"\n{qname}: no labels")
            continue
        echo(f"\n{qname}: {n} labelled items")
        base = data["baselines"].get(qname)
        if base:
            echo(f"  fallback ({base[0]}): accuracy {base[1]:.3f} on all {base[2]} items")
        for name, items in data[qname].items():
            rep = calibration_report(items, seed)
            role = ", ".join(data["loaded"][name])
            used = "  <- used in the pipeline" if ROLE_OF_QUESTION[qname] in data["loaded"][name] else ""
            echo(f"  {name:<8} accuracy {rep['accuracy']:.3f} on the test half ({rep['n_test']} items) | "
                 f"ECE before {rep['ece_before']:.3f} -> after {rep['ece_after']:.3f} | "
                 f"temperature {rep['temperature']:.3f} (fitted on {rep['n_fit']} items){used}")
            rows.append({"question": qname, "model": name, "role": role, "used": bool(used),
                         "items": rep["n"], **{k: (round(v, 4) if isinstance(v, float) else v)
                                               for k, v in rep.items() if k != "n"},
                         "accuracy_all": round(accuracy(items), 4)})
    for name, s in (data.get("seconds_per_call") or {}).items():
        if s is not None:
            echo(f"\n{name}: {s * 1000:.1f} ms per call (cached calls count as zero)")
    return {"labels": str(ldir), "questions": rows, "baselines": {k: {"method": v[0], "accuracy": round(v[1], 4),
                                                                      "items": v[2]}
                                                                  for k, v in data["baselines"].items()}}


def run(store, cfg, labels=None, use_models=True, echo=print) -> dict:
    return report(store, cfg, labels, use_models, echo)


def run_calibrate(store, cfg, labels=None, use_models=True, echo=print) -> dict:
    """Fit and store the temperatures of the models that the pipeline uses."""
    res = report(store, cfg, labels, use_models, echo)
    used = [r for r in res.get("questions", []) if r["used"]]
    if not used:
        echo("\nNothing was fitted. Temperatures stay at 1.0 and every report carries the word uncalibrated.")
        return res
    cal = cfg.settings.setdefault("calibration", {})
    temps = cal.setdefault("temperatures", {})
    for r in used:
        temps[r["question"]] = float(r["temperature"])
    cal["calibrated"] = True
    cal["labels"] = res["labels"]
    cal["note"] = ("fitted on constructed synthetic items, not on hand labels of a real DPR"
                   if "synthetic" in str(res["labels"]) else "fitted on hand labelled items")
    cal["fitted"] = time.strftime("%Y-%m-%d %H:%M")
    cal["models"] = {r["question"]: r["model"] for r in used}
    cfg.save_settings()
    out = cfg.path("out") / "calibration.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    echo(f"\nStored temperatures {dict((r['question'], r['temperature']) for r in used)} in config/settings.yaml")
    echo(f"Wrote {out}")
    return res


def reset_calibration(cfg, echo=print) -> None:
    """Back to temperature 1.0. Every report then carries the word uncalibrated."""
    cal = cfg.settings.setdefault("calibration", {})
    cal["calibrated"] = False
    cal["temperatures"] = {k: 1.0 for k in ("same_structure", "mismatch_class", "column_field",
                                              "table_class", "page_type")}
    for k in ("labels", "fitted", "models", "note"):
        cal.pop(k, None)
    cfg.save_settings()
    out = cfg.path("out") / "calibration.json"
    if out.exists():
        out.unlink()
    echo("Calibration reset: temperatures are 1.0 and reports carry the word uncalibrated.")
