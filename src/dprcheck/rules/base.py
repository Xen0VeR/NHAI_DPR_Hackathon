"""Rule interface (build spec section 9.1).

Each rule is a pure function from the store and the configuration to a list of
raw mismatches. A rule never calls a model.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable, Protocol

from dprcheck.store.db import FactView, RecordView


@dataclass
class Mismatch:
    rule_id: str
    entity_id: int | None
    fact_ids: list[int]
    detail: dict = field(default_factory=dict)   # values compared, difference, tolerance
    # detail keys used by the later stages:
    #   template      key in templates.yaml (default: rule_id)
    #   attribute     attribute compared
    #   needs_judge   True for consistency mismatches (stage 7)
    #   fields        extra template fields
    #   evidence      explicit evidence items when no fact exists (empty cell, unread page)


class Rule(Protocol):
    rule_id: str

    def run(self, store, cfg: dict) -> list[Mismatch]: ...


@dataclass
class FnRule:
    rule_id: str
    family: str
    fn: Callable

    def run(self, store, cfg) -> list[Mismatch]:
        return self.fn(Ctx(store, cfg))


REGISTRY: list[FnRule] = []


def rule(rule_id: str, family: str):
    def deco(fn):
        REGISTRY.append(FnRule(rule_id, family, fn))
        return fn
    return deco


class Ctx:
    """Read-only view of the store for the rules."""

    def __init__(self, store, cfg):
        self.store, self.cfg = store, cfg
        self._cache: dict = {}
        self.schedule_roles = set(cfg.rules.get("schedule_roles") or ["schedule"])
        self.reference_roles = set(cfg.rules.get("reference_roles") or ["report", "drawing"])

    def records(self, kind: str) -> list[RecordView]:
        if kind not in self._cache:
            self._cache[kind] = self.store.record_views(kind)
        return self._cache[kind]

    def structure_like(self) -> list[RecordView]:
        """Structure rows plus drawing records that name a chainage."""
        return self.records("structure") + [r for r in self.records("drawing") if r.entity_id is not None]

    def entities(self, kind: str) -> dict[int, list[RecordView]]:
        key = f"entities:{kind}"
        if key not in self._cache:
            recs = self.structure_like() if kind == "structure" else self.records(kind)
            out: dict[int, list[RecordView]] = {}
            for r in recs:
                if r.entity_id is not None:
                    out.setdefault(r.entity_id, []).append(r)
            for members in out.values():
                members.sort(key=lambda r: (0 if r.doc_role in self.schedule_roles else 1,
                                            0 if r.kind == "structure" else 1, r.doc_id, r.record_id))
            self._cache[key] = out
        return self._cache[key]

    def tol(self, name: str, default=None):
        return self.cfg.tol(name, default)

    def counterparts(self) -> dict[int, set[int]]:
        """table_id -> tables that carry the same title and class (the same list printed twice)."""
        if "counterparts" not in self._cache:
            from dprcheck.match.blocking import counterpart_tables
            self._cache["counterparts"] = counterpart_tables(self.store)
        return self._cache["counterparts"]

    def table_info(self, table_id: int) -> dict:
        key = f"table:{table_id}"
        if key not in self._cache:
            row = self.store.one("SELECT t.table_id, t.doc_id, t.table_ref, t.first_page, t.caption, t.class_json, "
                                 "d.path, d.doc_role FROM raw_table t JOIN document d USING(doc_id) "
                                 "WHERE t.table_id = ?", (table_id,))
            info = dict(row) if row else {}
            if info:
                info["doc"] = info["path"].replace("\\", "/").split("/")[-1]
                info["class_method"] = json.loads(info.get("class_json") or "{}").get("method")
            self._cache[key] = info
        return self._cache[key]

    def empty_cell_evidence(self, rec: RecordView, attribute: str) -> dict:
        """Evidence for a cell that holds no value: page, reference and the box of the empty cell."""
        ev = {"doc_id": rec.doc_id, "doc": rec.doc_name, "page": rec.page_no, "ref": rec.table_ref,
              "row_no": rec.row_no, "raw": "", "bbox": None, "attribute": attribute}
        if rec.table_id is None:
            return ev
        row = self.store.one("SELECT cells_json, mapping_json FROM raw_table WHERE table_id = ?", (rec.table_id,))
        if not row or not row["mapping_json"]:
            return ev
        cols = [m["col"] for m in json.loads(row["mapping_json"])
                if m.get("field") == attribute or (attribute in ("from_chainage_m", "to_chainage_m")
                                                   and m.get("field") == "chainage_range")]
        if not cols:
            ev["column_missing"] = True
            return ev
        for r in json.loads(row["cells_json"]).get("rows", []):
            if r["row_no"] == rec.row_no and cols[0] < len(r["cells"]):
                ev["bbox"] = r["cells"][cols[0]].get("b")
                break
        return ev


def lead_and_others(members: list[RecordView], attribute: str) -> tuple[FactView, RecordView, list] | None:
    """The first member that states the attribute, and the other members that state it.

    Members come from different tables (the matcher guarantees it): tables of
    different documents, or two tables of one document such as the executive
    summary and a later chapter. A second member of one document that states
    the same value again is skipped, so one disagreement gives one mismatch.
    """
    having = [(m, m.fact(attribute)) for m in members if m.fact(attribute) is not None and m.fact(attribute).parsed_ok]
    if len(having) < 2:
        return None
    lead_rec, lead_fact = having[0]
    others, seen = [], set()
    for rec, fact in having[1:]:
        key = (rec.doc_id, json.dumps(fact.value, sort_keys=True, default=str))
        if key in seen:
            continue
        seen.add(key)
        others.append((rec, fact))
    return lead_fact, lead_rec, others
