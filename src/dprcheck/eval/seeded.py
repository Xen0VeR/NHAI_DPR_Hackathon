"""Evaluation: seeded errors (build spec section 12).

The command copies the store and injects one error at a time at the fact
level: swapped digits in a chainage, a changed span count, a changed width, a
deleted row, a changed summary count and (for the BOQ) a changed amount and a
changed subtotal. It reruns the matcher and the rules on the copy and prints
the share of injected errors that were detected, for each rule.

This measures the rules and the matcher. It does not measure extraction.
"""
from __future__ import annotations

import json
import random
import shutil
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from dprcheck.extract import parsers as P
from dprcheck.judge.mismatch import normaliser_class
from dprcheck.match.matcher import match_all
from dprcheck.models import get_models, setup_cache
from dprcheck.rules import run_rules
from dprcheck.store.db import Store

EXPECTED = {
    "chainage_digits_swapped": ["C04", "K01", "K02"],
    "span_count_changed": ["C02"],
    "width_changed": ["C03"],
    "row_deleted": ["K01", "K02"],
    "summary_count_changed": ["K03"],
    "boq_amount_changed": ["A01"],
    "boq_subtotal_changed": ["A02"],
}


def mismatch_keys(store, cfg) -> Counter:
    """Stable keys of the mismatches that would become findings (ids change after a rematch)."""
    keys: Counter = Counter()
    for mm in run_rules(store, cfg):
        facts = [store.fact_view(f) for f in mm.fact_ids]
        if mm.detail.get("needs_judge") and len(facts) >= 2 and all(facts[:2]):
            if normaliser_class(mm.detail.get("attribute", ""), facts[0], facts[1]) in ("rounding", "format_variant"):
                continue
        where = []
        for f in facts:
            if f is None:
                continue
            row = store.one("SELECT r.doc_id, r.table_id, r.row_no FROM record r WHERE r.record_id = ?",
                            (f.record_id,))
            where.append((row["doc_id"], row["table_id"], row["row_no"], f.attribute))
        for ev in mm.detail.get("evidence") or []:
            where.append((ev.get("doc_id"), ev.get("ref"), ev.get("row_no"), ev.get("attribute"), ev.get("page")))
        extra = (mm.detail.get("fields") or {}).get("doc_b"), mm.detail.get("type"), mm.detail.get("values")
        keys[json.dumps([mm.rule_id, mm.detail.get("template"), mm.detail.get("attribute"),
                         sorted(where, key=str), extra], default=str)] += 1
    return keys


def _set_fact(store, fact, value, raw: str) -> None:
    store.conn.execute("UPDATE fact SET value_norm = ?, raw_text = ?, parsed_ok = 1 WHERE fact_id = ?",
                       (json.dumps(value), raw, fact.fact_id))


def _swap_digits(metres: float, rng: random.Random) -> float | None:
    s = f"{int(round(metres)):d}"
    idx = [i for i in range(len(s) - 1) if s[i] != s[i + 1]]
    if not idx:
        return None
    i = rng.choice(idx)
    return float(s[:i] + s[i + 1] + s[i] + s[i + 2:])


def candidates(store, cfg) -> dict[str, list]:
    """Records that each kind of error can be injected into."""
    schedule_roles = set(cfg.rules.get("schedule_roles") or ["schedule"])
    structures = store.record_views("structure")
    by_entity = defaultdict(list)
    for r in structures + store.record_views("drawing"):
        if r.entity_id is not None:
            by_entity[r.entity_id].append(r)
    # matched across tables: tables of different documents, or two tables of one document
    matched = [r for r in structures if len({m.table_id for m in by_entity.get(r.entity_id, [])}) >= 2]
    out = {
        "chainage_digits_swapped": [r for r in matched if r.value("chainage_m") is not None],
        "span_count_changed": [r for r in matched if r.value("span_arrangement")
                               and any(m.record_id != r.record_id and m.table_id != r.table_id
                                       and m.value("span_arrangement") for m in by_entity[r.entity_id])],
        "width_changed": [r for r in matched if r.value("deck_width_m") is not None
                          and any(m.record_id != r.record_id and m.table_id != r.table_id
                                  and m.value("deck_width_m") is not None for m in by_entity[r.entity_id])],
        "row_deleted": [r for r in matched
                        if len([m for m in by_entity[r.entity_id] if m.table_id == r.table_id]) == 1
                        and (r.doc_role in schedule_roles
                             or len({m.table_id for m in by_entity[r.entity_id]}) == 2)],
        "summary_count_changed": [r for r in store.record_views("summary_count")
                                  if r.row_role == "item" and r.value("count") is not None
                                  and r.value("structure_type")],
        "boq_amount_changed": [r for r in store.record_views("boq_item") if r.row_role == "item"
                               and all(r.value(a) is not None for a in ("quantity", "rate", "amount"))],
        "boq_subtotal_changed": [r for r in store.record_views("boq_item")
                                 if r.row_role in ("subtotal", "total") and r.value("amount") is not None],
    }
    return out


def inject(store, kind: str, rec, rng: random.Random) -> str | None:
    """Apply one error to the copy. Returns a short description, or None when it cannot be applied."""
    if kind == "chainage_digits_swapped":
        f = rec.fact("chainage_m")
        new = _swap_digits(float(f.value), rng)
        if new is None or new == f.value:
            return None
        _set_fact(store, f, new, P.format_chainage(new).replace("Km ", ""))
        return f"chainage {P.format_chainage(f.value)} -> {P.format_chainage(new)}"
    if kind == "span_count_changed":
        f = rec.fact("span_arrangement")
        spans = [dict(s) for s in f.value]
        spans[0]["count"] += 1
        _set_fact(store, f, spans, P.format_spans(spans))
        return f"span {P.format_spans(f.value)} -> {P.format_spans(spans)}"
    if kind == "width_changed":
        f = rec.fact("deck_width_m")
        new = round(float(f.value) + rng.choice([-1.0, -0.5, 0.5, 1.0, 2.0]), 3)
        _set_fact(store, f, new, f"{new:.2f}")
        return f"deck width {f.value} -> {new}"
    if kind == "row_deleted":
        store.conn.execute("DELETE FROM fact WHERE record_id = ?", (rec.record_id,))
        store.conn.execute("DELETE FROM record WHERE record_id = ?", (rec.record_id,))
        return f"row {rec.row_no} of {rec.doc_name} {rec.table_ref} deleted"
    if kind == "summary_count_changed":
        f = rec.fact("count")
        new = int(f.value) + rng.choice([-1, 1, 2])
        if new < 0:
            new = int(f.value) + 1
        _set_fact(store, f, new, str(new))
        return f"summary count {f.value} -> {new}"
    if kind in ("boq_amount_changed", "boq_subtotal_changed"):
        f = rec.fact("amount")
        new = round(float(f.value) * rng.choice([0.9, 0.97, 1.02, 1.1, 1.5]), 2)
        _set_fact(store, f, new, f"{new:.2f}")
        return f"amount {f.value} -> {new}"
    return None


def run(store, cfg, per_kind: int = 20, use_models: bool = True, echo=print) -> dict:
    seed = int(cfg.settings.get("seed", 0))
    rng = random.Random(seed)
    setup_cache(cfg, None)
    models = get_models(cfg, roles=("matcher", "judge"), enabled=use_models)
    cands = candidates(store, cfg)
    if not any(cands.values()):
        echo("The store holds no matched records. Run `dprcheck run <data folder>` first.")
        return {}
    store.commit()
    tmpdir = Path(tempfile.mkdtemp(prefix="dprcheck_seeded_"))
    results: dict[str, dict] = {}
    try:
        base_path = tmpdir / "base.db"
        _copy_db(store, base_path)
        base = Store(base_path)
        base.clear("match")
        match_all(base, cfg, base.current_run(), models=models)
        baseline = mismatch_keys(base, cfg)
        base.close()
        for kind, recs in cands.items():
            recs = list(recs)
            rng.shuffle(recs)
            stat = {"injected": 0, "detected": 0, "by_expected_rule": 0, "caught_by": Counter(), "missed": []}
            for rec in recs[:per_kind]:
                path = tmpdir / "work.db"
                shutil.copyfile(base_path, path)
                work = Store(path)
                target = next((r for r in work.record_views(rec.kind, "r.record_id = ?", (rec.record_id,))), None)
                what = inject(work, kind, target, rng) if target is not None else None
                if what is None:
                    work.close()
                    continue
                work.commit()
                if kind not in ("boq_amount_changed", "boq_subtotal_changed", "summary_count_changed"):
                    work.clear("match")
                    match_all(work, cfg, work.current_run(), models=models)
                new = mismatch_keys(work, cfg) - baseline
                work.close()
                rules_hit = {json.loads(k)[0] for k in new}
                stat["injected"] += 1
                if rules_hit:
                    stat["detected"] += 1
                    stat["caught_by"].update(rules_hit)
                    if rules_hit & set(EXPECTED[kind]):
                        stat["by_expected_rule"] += 1
                else:
                    stat["missed"].append(what)
            results[kind] = stat
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    matcher = getattr(models, "matcher", None)
    echo(f"Seeded errors, one at a time, on a copy of {store.path.name} "
         f"(matcher: {matcher.name if matcher else 'RapidFuzz fallback'}, seed {seed})")
    echo(f"{'error kind':<26}{'expected rule':<16}{'injected':>9}{'detected':>9}{'share':>8}  caught by")
    tot_i = tot_d = 0
    for kind, s in results.items():
        if not s["injected"]:
            echo(f"{kind:<26}{'/'.join(EXPECTED[kind]):<16}{0:>9}{'-':>9}{'-':>8}  (nothing to inject into)")
            continue
        tot_i += s["injected"]
        tot_d += s["detected"]
        caught = ", ".join(f"{r} x{n}" for r, n in sorted(s["caught_by"].items()))
        echo(f"{kind:<26}{'/'.join(EXPECTED[kind]):<16}{s['injected']:>9}{s['detected']:>9}"
             f"{s['detected'] / s['injected']:>8.2f}  {caught}")
        for m in s["missed"][:3]:
            echo(f"      missed: {m}")
    if tot_i:
        echo(f"{'ALL':<26}{'':<16}{tot_i:>9}{tot_d:>9}{tot_d / tot_i:>8.2f}")
    by_rule: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for kind, s in results.items():
        rule = "/".join(EXPECTED[kind])
        by_rule[rule][0] += s["injected"]
        by_rule[rule][1] += s["by_expected_rule"]
    echo("\nShare detected by the expected rule")
    for rule, (i, d) in by_rule.items():
        if i:
            echo(f"  {rule:<14}{d}/{i} = {d / i:.2f}")
    return {k: {"injected": v["injected"], "detected": v["detected"], "by_expected_rule": v["by_expected_rule"],
                "caught_by": dict(v["caught_by"]), "missed": v["missed"]} for k, v in results.items()}


def _copy_db(store, dest: Path) -> None:
    import sqlite3
    out = sqlite3.connect(str(dest))
    store.conn.backup(out)
    out.close()


# ----------------------------------------------------------------------------- synthetic package

def run_planted(store, cfg, truth_path: Path, echo=print) -> dict:
    """Share of the planted errors of the synthetic package that the findings cover."""
    truth_path = Path(truth_path)
    if not truth_path.exists():
        echo(f"{truth_path} not found. This command is for the synthetic package of `dprcheck synth`.")
        return {}
    truth = json.loads(truth_path.read_text(encoding="utf-8"))
    run_id = store.scalar("SELECT run_id FROM finding ORDER BY finding_id DESC LIMIT 1")
    findings = []
    for r in store.q("SELECT f.*, e.chainage_m FROM finding f LEFT JOIN entity e USING(entity_id) "
                     "WHERE f.run_id = ?", (run_id,)):
        d = json.loads(r["detail_json"] or "{}")
        findings.append({"id": r["finding_id"], "rule": r["rule_id"], "chainage": r["chainage_m"],
                         "detail": d, "message": r["message"], "used": False})
    run = store.one("SELECT models_json FROM run WHERE run_id = ?", (run_id,))
    info = json.loads(run["models_json"] or "{}") if run else {}
    has = {role: bool((info.get(role) or {}).get("model")) for role in ("ocr", "matcher", "judge", "vision")}

    def near(f, ch, tol=60.0):
        if f["chainage"] is not None and abs(f["chainage"] - ch) <= tol:
            return True
        for ev in f["detail"].get("evidence") or []:
            if isinstance(ev.get("norm"), (int, float)) and abs(ev["norm"] - ch) <= tol \
                    and ev.get("attribute", "").endswith("chainage_m"):
                return True
        ov = f["detail"].get("overlap_m")
        return bool(ov and ov[0] - 1 <= ch <= ov[1] + 1)

    def matches(f, exp, rules) -> bool:
        if f["rule"] not in rules:
            return False
        fields = f["detail"].get("fields") or {}
        if "attribute" in exp and f["detail"].get("attribute") != exp["attribute"]:
            return False
        if "chainage_m" in exp:
            return near(f, exp["chainage_m"])
        if "structure_type" in exp:
            return f["detail"].get("type") == exp["structure_type"]
        if "item_no" in exp:
            return str(fields.get("item_no")) == exp["item_no"]
        if "sheet" in exp:
            return any(ev.get("ref") == exp["sheet"] for ev in f["detail"].get("evidence") or [])
        if "page" in exp:
            return any(ev.get("doc") == exp["doc"] and ev.get("page") == exp["page"]
                       for ev in f["detail"].get("evidence") or [])
        return False

    echo(f"Planted errors of the synthetic package against run {run_id}")
    hit = total = 0
    rows = []
    for exp in truth["expected"]:
        if exp.get("only_without") and has.get(exp["only_without"]):
            continue
        total += 1
        strict = [f for f in findings if matches(f, exp, exp["rules"])]
        loose = [f for f in findings if matches(f, exp, exp.get("fallback_rules", exp["rules"]))]
        got = strict or loose
        for f in got:
            f["used"] = True
        status = "detected" if strict else ("detected as " + "/".join(sorted({f["rule"] for f in loose}))
                                            if loose else "MISSED")
        hit += bool(got)
        rows.append((exp["plant"], "/".join(exp["rules"]), status))
        echo(f"  {exp['plant']:<24}{'/'.join(exp['rules']):<6}{status}")
    bad = 0
    for exp in truth.get("must_not", []):
        wrong = [f for f in findings if matches(f, exp, exp["rules"])]
        bad += bool(wrong)
        echo(f"  {exp['plant']:<24}{'/'.join(exp['rules']):<6}{'WRONGLY REPORTED' if wrong else 'correctly not reported'}")
    cons = truth.get("scan_consequence") or {}
    for f in findings:
        if not f["used"] and f["rule"] == cons.get("rule") and any(near(f, c, 5) for c in cons.get("chainages_m", [])):
            f["used"] = "consequence"
    others = [f for f in findings if not f["used"]]
    n_cons = sum(1 for f in findings if f["used"] == "consequence")
    echo(f"\nPlanted errors detected: {hit}/{total}.  Must-not cases wrongly reported: {bad}.")
    echo(f"Findings in the run: {len(findings)}. Explained by a plant: {sum(1 for f in findings if f['used'] is True)}. "
         f"Consequence of the unread scanned page: {n_cons}. Other findings: {len(others)}.")
    for f in others:
        echo(f"  other: #{f['id']} {f['rule']} {f['message'][:120]}")
    return {"detected": hit, "planted": total, "wrong": bad, "other": len(others), "rows": rows}
