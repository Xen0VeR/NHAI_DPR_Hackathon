"""Stage 5: entity matcher (build spec section 6.7).

Blocking in code, exact matches in code, then a yes or no question to the
matcher model for the unclear pairs. Without the model the fallback is a
RapidFuzz token score with a fixed threshold. No entity holds two records
from the same table.
"""
from __future__ import annotations

import re

import json
import time

from dprcheck.config import norm_key
from dprcheck.extract import parsers as P
from dprcheck.gate.calibrate import apply_temperature
from dprcheck.match.blocking import StructRef, candidate_pairs, counterpart_tables, struct_ref
from dprcheck.models import question_from_config
from dprcheck.models.fallbacks import FuzzyMatcher


class Clusters:
    """Union-find that refuses to put two records of one table in one cluster."""

    def __init__(self, items: dict[int, int | None], doc_of_table: dict | None = None,
                 counterparts: dict | None = None):
        self.parent = {rid: rid for rid in items}
        self.tables = {rid: ({tid} if tid is not None else set()) for rid, tid in items.items()}
        self.steps: dict[int, list[dict]] = {rid: [] for rid in items}
        self.doc_of_table = doc_of_table or {}
        self.counterparts = counterparts or {}

    def _unrelated(self, ta: set, tb: set) -> bool:
        """Two tables of one document that are not counterparts would meet in the merged cluster.

        Without this test two different rows of one document could be joined through a row of
        another document that lies between them.
        """
        if not self.doc_of_table:
            return False
        for x in ta:
            for y in tb:
                if x != y and self.doc_of_table.get(x) is not None and \
                        self.doc_of_table.get(x) == self.doc_of_table.get(y) and \
                        y not in self.counterparts.get(x, ()):
                    return True
        return False

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def can_merge(self, a: int, b: int) -> bool:
        ra, rb = self.find(a), self.find(b)
        return ra != rb and not (self.tables[ra] & self.tables[rb]) and \
            not self._unrelated(self.tables[ra], self.tables[rb])

    def merge(self, a: int, b: int, step: dict) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb or (self.tables[ra] & self.tables[rb]) or self._unrelated(self.tables[ra], self.tables[rb]):
            return False
        self.parent[rb] = ra
        self.tables[ra] |= self.tables.pop(rb)
        self.steps[ra] = self.steps[ra] + self.steps.pop(rb) + [step]
        return True

    def groups(self) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {}
        for rid in self.parent:
            out.setdefault(self.find(rid), []).append(rid)
        return out


def decide_pair(a: StructRef, b: StructRef, cfg, matcher, second, fuzzy: FuzzyMatcher,
                counterparts: dict | None = None) -> dict:
    """Probability that two candidate records describe the same structure."""
    tol = float(cfg.tol("chainage_match_m", 10))
    gap = abs(a.chainage_m - b.chainage_m)
    step = {"question": "same_structure", "record_a": a.record_id, "record_b": b.record_id,
            "gap_m": round(gap, 3)}
    if a.doc_id == b.doc_id and a.kind == b.kind == "structure" and \
            b.table_id not in (counterparts or {}).get(a.table_id, ()):
        # Two tables of one document that do not carry the same title list different things
        # (main carriageway here, service road there). Rows in them are different objects even
        # when type and chainage agree, so they are never matched.
        step.update(method="unrelated", prob=0.0, abstain=False)
        return step
    if a.structure_type and a.structure_type == b.structure_type and gap < tol:
        step.update(method="exact", prob=1.0, abstain=False)
        return step
    if a.doc_id == b.doc_id and a.kind == b.kind == "structure" and gap < tol:
        # two rows at the same chainage in two tables that print the same list are the same row,
        # whatever type each prints: a difference in type is then reported by rule C01
        step.update(method="exact", prob=1.0, abstain=False, by="position")
        return step
    la, lb = cfg.structure_label(a.structure_type) if a.structure_type else None, \
        cfg.structure_label(b.structure_type) if b.structure_type else None
    if matcher is None:
        d = fuzzy.decide({"record_a": a.fuzzy_fields(la), "record_b": b.fuzzy_fields(lb)},
                         [question_from_config(cfg, "same_structure")])[0]
        step.update(method="fuzzy", model=fuzzy.name, prob=float(d.probs["yes"]), raw_prob=float(d.probs["yes"]),
                    answer=d.answer, abstain=False, calibrated=False)
        return step
    q = question_from_config(cfg, "same_structure")
    state = {"record_a": a.state(la), "record_b": b.state(lb)}
    temp = cfg.temperature("same_structure")
    try:
        d = matcher.decide(state, [q])[0]
    except Exception as e:      # the model failed on this pair: fall back and say so
        d = fuzzy.decide({"record_a": a.fuzzy_fields(la), "record_b": b.fuzzy_fields(lb)}, [q])[0]
        step.update(method="fuzzy", model=fuzzy.name, prob=float(d.probs["yes"]), raw_prob=float(d.probs["yes"]),
                    answer=d.answer, abstain=True, calibrated=False, error=f"{type(e).__name__}: {e}")
        return step
    probs = apply_temperature(d.probs, temp)
    step.update(method=matcher.name, model=d.model, prob=float(probs.get("yes", 0.0)),
                raw_prob=float(d.probs.get("yes", 0.0)), answer=d.answer, abstain=bool(d.abstain),
                calibrated=cfg.calibrated)
    if second is not None:
        # the same question may be put to both models; a disagreement routes to review
        try:
            d2 = second.decide(state, [q])[0]
            p2 = apply_temperature(d2.probs, temp)
            step["second_model"] = d2.model
            step["second_prob"] = float(p2.get("yes", 0.0))
            step["disagree"] = (d2.answer != d.answer)
        except Exception as e:
            step["second_error"] = f"{type(e).__name__}: {e}"
    return step


def match_structures(store, cfg, run_id: str, models=None) -> dict:
    matcher = getattr(models, "matcher", None) if models is not None else None
    other = getattr(models, "mapper", None) if models is not None else None
    cross = bool((cfg.settings.get("models", {}).get("laya", {}) or {}).get("cross_check", False))
    second = other if (cross and matcher is not None and other is not None and other is not matcher) else None
    mcfg = cfg.rules.get("matcher") or {}
    gate = cfg.settings["gate"]
    fuzzy = FuzzyMatcher(threshold=float(mcfg.get("fuzzy_threshold", 80)))
    recs = store.record_views("structure") + [r for r in store.record_views("drawing")]
    refs = [struct_ref(r) for r in recs]
    refs = [r for r in refs if r.kind == "structure" or r.chainage_m is not None]
    by_id = {r.record_id: r for r in refs}
    pairs = candidate_pairs(refs, float(cfg.tol("chainage_block_m", 100)))
    cps = counterpart_tables(store)
    steps = [decide_pair(a, b, cfg, matcher, second, fuzzy, cps) for a, b in pairs]
    n_model = sum(1 for s in steps if s["method"] not in ("exact", "fuzzy", "unrelated"))
    for s in steps:
        if s["method"] == "fuzzy":
            hi, lo = float(mcfg.get("fuzzy_threshold", 80)) / 100.0, float(mcfg.get("fuzzy_review_threshold", 60)) / 100.0
        else:
            hi, lo = float(gate["match_threshold"]), float(gate["review_threshold"])
        s["merge"] = s["prob"] >= lo
        s["flag_review"] = s["merge"] and (s["prob"] < hi or s.get("disagree", False) or s.get("abstain", False))
    order = sorted((s for s in steps if s["merge"]),
                   key=lambda s: (0 if s["method"] == "exact" else 1, -s["prob"], s["gap_m"]))
    doc_of_table = {r.table_id: r.doc_id for r in refs if r.kind == "structure" and r.table_id is not None}
    clusters = Clusters({r.record_id: r.table_id for r in refs}, doc_of_table, cps)
    for s in order:
        s["merged"] = clusters.merge(s["record_a"], s["record_b"], s)
    rejected: dict[int, list[dict]] = {}
    for s in steps:
        if not s.get("merged"):
            for rid in (s["record_a"], s["record_b"]):
                rejected.setdefault(clusters.find(rid), []).append(s)
    n_entities = 0
    for members in clusters.groups().values():
        root = clusters.find(members[0])
        msteps = clusters.steps[root]
        rsteps = [s for s in rejected.get(root, [])
                  if clusters.find(s["record_a"]) != clusters.find(s["record_b"])]
        members_refs = sorted((by_id[m] for m in members),
                              key=lambda r: (0 if r.doc_role in (cfg.rules.get("schedule_roles") or ["schedule"]) else 1,
                                             0 if r.kind == "structure" else 1, r.record_id))
        lead = members_refs[0]
        stype = next((r.structure_type for r in members_refs if r.structure_type), None)
        chain = next((r.chainage_m for r in members_refs if r.chainage_m is not None), None)
        label = cfg.structure_label(stype) if stype else "Structure"
        label += f" at {P.format_chainage(chain)}" if chain is not None else f" (row of {lead.doc_role or 'document'})"
        if not msteps:
            prob, method = None, "single"
        else:
            prob = min(s["prob"] for s in msteps)
            methods = {s["method"] for s in msteps}
            method = "exact" if methods == {"exact"} else ("fuzzy" if "fuzzy" in methods else sorted(methods - {"exact"})[0])
        eid = store.insert("entity", kind="structure", chainage_m=chain, label=label, match_prob=prob,
                           match_method=method,
                           probs_json=json.dumps({"merged": msteps, "rejected": rsteps}), run_id=run_id)
        marks = ",".join("?" for _ in members)
        store.conn.execute(f"UPDATE record SET entity_id = ? WHERE record_id IN ({marks})", (eid, *members))
        n_entities += 1
    return {"records": len(refs), "candidate_pairs": len(pairs),
            "exact": sum(1 for s in steps if s["method"] == "exact"),
            "model_pairs": n_model, "fuzzy_pairs": sum(1 for s in steps if s["method"] == "fuzzy"),
            "merged": sum(1 for s in steps if s.get("merged")),
            "flagged": sum(1 for s in steps if s.get("merged") and s["flag_review"]),
            "entities": n_entities}


def match_sections(store, cfg, run_id: str) -> dict:
    """Road sections: rows of different tables are one entity when their ranges
    overlap for most of their length. Pairs are taken best first, one partner per table."""
    recs = [r for r in store.record_views("section")
            if r.value("from_chainage_m") is not None and r.value("to_chainage_m") is not None]

    def iou(a, b) -> float:
        a0, a1 = sorted((a.value("from_chainage_m"), a.value("to_chainage_m")))
        b0, b1 = sorted((b.value("from_chainage_m"), b.value("to_chainage_m")))
        inter = max(0.0, min(a1, b1) - max(a0, b0))
        union = max(a1, b1) - min(a0, b0)
        return inter / union if union > 0 else 0.0

    cps = counterpart_tables(store)
    pairs = []
    for i, a in enumerate(recs):
        for b in recs[i + 1:]:
            if a.table_id == b.table_id:
                continue
            if a.doc_id == b.doc_id and b.table_id not in cps.get(a.table_id, ()):
                continue        # unrelated section tables of one document
            s = iou(a, b)
            if s < 0.5:
                continue
            same = sum(1 for k in ("carriageway_width_m", "lane_configuration", "section_length_m")
                       if a.value(k) is not None and a.value(k) == b.value(k))
            pairs.append((-s, -same, abs((a.row_no or 0) - (b.row_no or 0)), a.record_id, b.record_id))
    clusters = Clusters({r.record_id: r.table_id for r in recs})
    # best overlap first; among equal ranges the rows that agree most, then the nearest row numbers
    for neg_s, _, _, ra, rb in sorted(pairs):
        clusters.merge(ra, rb, {"question": "section_overlap", "method": "exact", "prob": 1.0,
                                "record_a": ra, "record_b": rb, "iou": round(-neg_s, 3)})
    by_id = {r.record_id: r for r in recs}
    n = 0
    for members in clusters.groups().values():
        root = clusters.find(members[0])
        lead = by_id[sorted(members)[0]]
        a, b = lead.value("from_chainage_m"), lead.value("to_chainage_m")
        steps = clusters.steps[root]
        eid = store.insert("entity", kind="section", chainage_m=a,
                           label=f"Road section {P.format_chainage(a)} to {P.format_chainage(b)}",
                           match_prob=1.0 if steps else None, match_method="exact" if steps else "single",
                           probs_json=json.dumps({"merged": steps, "rejected": []}), run_id=run_id)
        marks = ",".join("?" for _ in members)
        store.conn.execute(f"UPDATE record SET entity_id = ? WHERE record_id IN ({marks})", (eid, *members))
        n += 1
    return {"records": len(recs), "entities": n}


def match_boq(store, cfg, run_id: str) -> dict:
    """BOQ items: matched across tables by item number and then by description.

    Only tables of different documents, or counterpart tables of one document
    (the same abstract printed twice), are matched."""
    recs = [r for r in store.record_views("boq_item") if r.row_role == "item"]
    cps = counterpart_tables(store)
    by_id = {r.record_id: r for r in recs}
    clusters = Clusters({r.record_id: r.table_id for r in recs})   # one record per table in an entity
    from rapidfuzz import fuzz

    def text_key(v) -> str:          # every word counts: "(PCC Grade M15)" and "(RCC Grade M30)" differ
        return " ".join(re.sub(r"[^a-z0-9]+", " ", str(v or "").lower()).split())

    def allowed(a, b) -> bool:
        return a.doc_id != b.doc_id or b.table_id in cps.get(a.table_id, ())

    desc = {r.record_id: text_key(r.value("description")) for r in recs}
    # 1. the same item number and nearly the same description
    by_no: dict[str, list] = {}
    for r in recs:
        k = text_key(r.value("item_no"))
        if not k or not desc[r.record_id]:
            continue
        best, best_score = None, 90.0
        for other in by_no.get(k, []):
            if not allowed(other, r) or not clusters.can_merge(other.record_id, r.record_id):
                continue
            score = fuzz.ratio(desc[other.record_id], desc[r.record_id])
            if score >= best_score:
                best, best_score = other, score
        if best is not None:
            clusters.merge(best.record_id, r.record_id, {"question": "boq_item", "method": "exact", "prob": 1.0,
                                                         "by": "item_no and description", "record_a": best.record_id,
                                                         "record_b": r.record_id})
        by_no.setdefault(k, []).append(r)
    # 2. exactly the same description, whatever the item number
    seen: dict[str, int] = {}
    for r in recs:
        k = desc[r.record_id]
        if len(k) < 12:
            continue
        first = seen.get(k)
        if first is not None and allowed(by_id[first], r) and clusters.can_merge(first, r.record_id):
            clusters.merge(first, r.record_id, {"question": "boq_item", "method": "exact", "prob": 1.0,
                                                "by": "description", "record_a": first, "record_b": r.record_id})
        else:
            seen.setdefault(k, r.record_id)
    by_id = {r.record_id: r for r in recs}
    n = 0
    for members in clusters.groups().values():
        lead = by_id[sorted(members)[0]]
        steps = clusters.steps[clusters.find(members[0])]
        desc = str(lead.value("description") or "")
        label = f"Item {lead.value('item_no') or '?'}: {desc[:60]}"
        eid = store.insert("entity", kind="boq_item", chainage_m=None, label=label,
                           match_prob=1.0 if steps else None, match_method="exact" if steps else "single",
                           probs_json=json.dumps({"merged": steps, "rejected": []}), run_id=run_id)
        marks = ",".join("?" for _ in members)
        store.conn.execute(f"UPDATE record SET entity_id = ? WHERE record_id IN ({marks})", (eid, *members))
        n += 1
    return {"records": len(recs), "entities": n}


def match_all(store, cfg, run_id: str, models=None) -> dict:
    t0 = time.perf_counter()
    out = {"structures": match_structures(store, cfg, run_id, models),
           "sections": match_sections(store, cfg, run_id),
           "boq_items": match_boq(store, cfg, run_id)}
    store.commit()
    # acceptance check of the stage: no entity holds two records from the same table
    clash = store.scalar("SELECT COUNT(*) FROM (SELECT entity_id, table_id, COUNT(*) n FROM record "
                         "WHERE entity_id IS NOT NULL AND table_id IS NOT NULL AND kind != 'boq_item' "
                         "GROUP BY entity_id, table_id HAVING n > 1)")
    out["same_table_clashes"] = clash
    store.log_stage(run_id, "match", time.perf_counter() - t0,
                    pages=store.scalar("SELECT COUNT(*) FROM page WHERE status = 'read'"), counts=out)
    return out
