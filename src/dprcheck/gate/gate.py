"""Stage 8: confidence gate (build spec sections 6.10 and 10.2), and the check
stage that ties rules, judge, gate and templates together.

A finding is routed to auto only when all of the following hold:
  * every model decision behind it has a calibrated confidence at or above
    the auto threshold;
  * no model step abstained;
  * every fact behind it parsed with success and came from a page with status read.
Every other finding is routed to review. Findings from rules that use no model
are routed to auto.
"""
from __future__ import annotations

import json
import time

from dprcheck.judge.mismatch import Judgement, judge_mismatch
from dprcheck.report.templates import build_evidence, build_fields, render, signature
from dprcheck.rules import Mismatch, run_rules

CODE_READERS = {"native", "sheet", "titleblock"}
MATCH_RULES = {"C01", "C02", "C03", "C04"}
ABSENCE_RULES = {"K01", "K02"}


def _fuzzy_ok(step: dict, cfg, merged: bool) -> bool:
    hi = float((cfg.rules.get("matcher") or {}).get("fuzzy_threshold", 80)) / 100.0
    return (step["prob"] >= hi) if merged else True


def entity_steps(store, cfg, mm: Mismatch) -> list[dict]:
    """Match decisions behind a finding: merges for a conflict, rejections for an absence."""
    if mm.entity_id is None or mm.rule_id not in MATCH_RULES | ABSENCE_RULES:
        return []
    ent = store.entity(mm.entity_id)
    if ent is None or not ent["probs_json"]:
        return []
    data = json.loads(ent["probs_json"])
    auto = float(cfg.settings["gate"]["auto_threshold"])
    out = []
    use_merged = mm.rule_id in MATCH_RULES
    for s in data.get("merged" if use_merged else "rejected", []):
        if s.get("method") in ("exact", "unrelated") or s.get("question") != "same_structure":
            continue
        conf = float(s["prob"]) if use_merged else 1.0 - float(s["prob"])
        step = {"question": "same_structure", "model": s.get("model", s.get("method")),
                "answer": "yes" if use_merged else "no", "conf": round(conf, 4),
                "abstain": bool(s.get("abstain", False)), "pair": [s["record_a"], s["record_b"]],
                "calibrated": bool(s.get("calibrated", False)), "is_model": s.get("method") != "fuzzy"}
        if s.get("method") == "fuzzy":
            step["ok"] = _fuzzy_ok(s, cfg, use_merged) and not step["abstain"]
        else:
            step["ok"] = conf >= auto and not step["abstain"] and not s.get("disagree", False)
        if s.get("disagree"):
            step["disagree"] = True
            step["second_model"] = s.get("second_model")
        out.append(step)
    return out


def fact_steps(store, cfg, fact_ids: list[int]) -> tuple[list[dict], list[str]]:
    """Model steps behind the facts (table class, column mapping, OCR) and plain problems."""
    auto = float(cfg.settings["gate"]["auto_threshold"])
    steps, problems, seen = [], [], set()
    for fid in fact_ids:
        row = store.one("SELECT f.*, r.table_id FROM fact f JOIN record r USING(record_id) WHERE f.fact_id = ?",
                        (fid,))
        if not row:
            continue
        if not row["parsed_ok"]:
            problems.append(f"value '{row['raw_text'][:30]}' did not parse")
        status = store.page_status(row["doc_id"], row["page_no"])
        if status != "read":
            problems.append(f"page {row['page_no']} has status {status}")
        if row["reader"] not in CODE_READERS:
            conf = row["confidence"]
            key = ("ocr", row["doc_id"], row["page_no"], row["reader"])
            if key not in seen:
                seen.add(key)
                trust = bool(cfg.settings["gate"].get("trust_ocr_confidence", False))
                steps.append({"question": "ocr", "model": row["reader"], "conf": conf, "abstain": False,
                              "ok": trust and conf is not None and conf >= auto, "is_model": True,
                              "calibrated": False,
                              "note": "value read by OCR: the reader's confidence is not calibrated"})
        if row["table_id"] is None:
            continue
        t = store.one("SELECT class_json, mapping_json FROM raw_table WHERE table_id = ?", (row["table_id"],))
        if not t:
            continue
        cj = json.loads(t["class_json"] or "{}")
        key = ("table_class", row["table_id"])
        if cj.get("decision") and key not in seen:
            seen.add(key)
            conf = float(cj.get("confidence", cj["decision"].get("confidence", 0.0)))
            steps.append({"question": "table_class", "model": cj.get("method"), "answer": cj["decision"].get("answer"),
                          "conf": conf, "abstain": bool(cj["decision"].get("abstain")),
                          "ok": conf >= auto and not cj["decision"].get("abstain"), "is_model": True,
                          "calibrated": cfg.calibrated})
        attribute = row["attribute"]
        for m in json.loads(t["mapping_json"] or "[]"):
            fld = m.get("field")
            if not (fld == attribute or (fld == "chainage_range" and attribute in ("from_chainage_m", "to_chainage_m"))):
                continue
            key = ("column_field", row["table_id"], m["col"])
            method = str(m.get("method") or "")
            if method.startswith("alias") or method in ("none", "empty", "existing", "") or key in seen:
                continue     # decided by the alias table in code: no model step
            seen.add(key)
            conf = m.get("confidence")
            is_model = m.get("method") != "fuzzy"
            steps.append({"question": "column_field", "model": m.get("method"), "answer": fld,
                          "header": m.get("header"), "conf": conf, "abstain": bool(m.get("abstain", False)),
                          "ok": conf is not None and conf >= auto and not m.get("abstain", False),
                          "is_model": is_model, "calibrated": cfg.calibrated if is_model else False})
    return steps, problems


def route_finding(steps: list[dict], problems: list[str]) -> tuple[str, str, float | None]:
    """Return (route, reason, lowest model confidence)."""
    confs = [s["conf"] for s in steps if s.get("is_model", True) and s.get("conf") is not None]
    min_conf = min(confs) if confs else None
    reasons = list(problems)
    for s in steps:
        if s.get("abstain"):
            reasons.append(f"{s.get('model')} abstained on {s['question']}")
        elif s.get("disagree"):
            reasons.append(f"{s.get('model')} and {s.get('second_model')} disagree on {s['question']}")
        elif not s.get("ok") and s.get("question") == "ocr":
            reasons.append(f"value read by OCR ({s.get('model')}): to be checked against the page")
        elif not s.get("ok"):
            conf = "no confidence" if s.get("conf") is None else f"confidence {s['conf']:.2f}"
            reasons.append(f"{s['question']} by {s.get('model')}: {conf} below the threshold")
    if reasons:
        return "review", "; ".join(dict.fromkeys(reasons)), min_conf
    if not steps:
        return "auto", "no model step behind this finding", None
    return "auto", "every step cleared its threshold", min_conf


def check_all(store, cfg, run_id: str, models=None, mismatches: list[Mismatch] | None = None,
              write: bool = True) -> dict:
    """Rules -> judge -> gate -> templates -> findings."""
    judge = getattr(models, "judge", None) if models is not None else None
    t0 = time.perf_counter()
    raw = run_rules(store, cfg) if mismatches is None else mismatches
    old = {r["signature"]: (r["officer_decision"], r["officer_note"], r["officer_class"])
           for r in store.q("SELECT signature, officer_decision, officer_note, officer_class FROM finding "
                            "WHERE officer_decision IS NOT NULL ORDER BY finding_id")}
    if write:
        store.conn.execute("DELETE FROM finding WHERE run_id = ?", (run_id,))
        store.conn.execute("DELETE FROM dropped_mismatch WHERE run_id = ?", (run_id,))
    counts = {"raw_mismatches": len(raw), "dropped": 0, "downgraded_to_K05": 0, "findings": 0,
              "auto": 0, "review": 0, "by_rule": {}, "by_severity": {}}
    results = []
    for mm in raw:
        jstep = None
        if mm.detail.get("needs_judge") and len(mm.fact_ids) >= 2:
            fa, fb = store.fact_view(mm.fact_ids[0]), store.fact_view(mm.fact_ids[1])
            j: Judgement = judge_mismatch(mm, fa, fb, cfg, judge)
            jstep = j.step
            mm.detail["judge"] = {"class": j.judge_class, "method": j.method, "kept_uncertain": j.kept_uncertain}
            if j.judge_class in ("format_variant", "rounding"):
                counts["dropped"] += 1
                if write:
                    store.insert("dropped_mismatch", run_id=run_id, rule_id=mm.rule_id, entity_id=mm.entity_id,
                                 fact_ids=json.dumps(mm.fact_ids), judge_class=j.judge_class,
                                 judge_method=j.method,
                                 detail_json=json.dumps({**mm.detail, "raw": [fa.raw_text, fb.raw_text],
                                                         "step": jstep}, default=str))
                continue
            if j.judge_class == "extraction_error":
                counts["downgraded_to_K05"] += 1
                mm = Mismatch("K05", mm.entity_id, mm.fact_ids,
                              {**mm.detail, "template": "K05_misread", "from_rule": mm.rule_id})
        evidence = build_evidence(store, cfg, mm)
        steps, problems = fact_steps(store, cfg, mm.fact_ids)
        for ev in evidence:
            if ev.get("page_status") == "unread" and not any("status" in p for p in problems):
                problems.append(f"page {ev.get('page')} has status unread")
        if mm.detail.get("review_reason"):
            problems.append(mm.detail["review_reason"])
        steps += entity_steps(store, cfg, mm)
        if jstep:
            steps.append({**jstep, "is_model": True})
        route, reason, min_conf = route_finding(steps, problems)
        fields = build_fields(store, cfg, mm, evidence)
        message, action, requirement = render(cfg, mm, fields)
        severity = mm.detail.get("severity") or cfg.severity(mm.rule_id)
        sig = signature(mm, evidence)
        detail = {k: v for k, v in mm.detail.items() if k != "evidence"}
        detail.update(evidence=evidence, template=mm.detail.get("template") or mm.rule_id,
                      calibrated=cfg.calibrated, rule_name=cfg.rule_name(mm.rule_id))
        results.append({"rule_id": mm.rule_id, "severity": severity, "entity_id": mm.entity_id,
                        "route": route, "message": message, "detail": detail, "fact_ids": mm.fact_ids})
        counts["findings"] += 1
        counts[route] += 1
        counts["by_rule"][mm.rule_id] = counts["by_rule"].get(mm.rule_id, 0) + 1
        counts["by_severity"][severity] = counts["by_severity"].get(severity, 0) + 1
        if write:
            decision, note, oclass = old.get(sig, (None, None, None))
            store.insert("finding", run_id=run_id, rule_id=mm.rule_id, severity=severity, entity_id=mm.entity_id,
                         fact_ids=json.dumps(mm.fact_ids), requirement=requirement or None, message=message,
                         action=action, probs_json=json.dumps(steps, default=str), route=route,
                         officer_decision=decision, officer_note=note, officer_class=oclass,
                         detail_json=json.dumps(detail, default=str), min_conf=min_conf, route_reason=reason,
                         signature=sig)
    if write:
        store.commit()
        store.log_stage(run_id, "check", time.perf_counter() - t0,
                        pages=store.scalar("SELECT COUNT(*) FROM page WHERE status = 'read'"), counts=counts)
    counts["run_id"] = run_id
    counts["calibrated"] = cfg.calibrated
    counts["results"] = results
    return counts
