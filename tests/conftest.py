"""Shared helpers. Tests use synthetic records only: no model and no sample DPR."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from dprcheck.config import load_config
from dprcheck.extract import parsers as P
from dprcheck.extract.records import parse_field
from dprcheck.store.db import Store

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def cfg(tmp_path):
    c = load_config(ROOT)
    c = copy.deepcopy(c)
    c.settings["paths"]["db"] = str(tmp_path / "t.db")
    c.settings["paths"]["cache"] = str(tmp_path / "cache")
    c.settings["calibration"] = {"calibrated": False, "temperatures": {}}
    c.code_limits = []
    return c


class Builder:
    """Writes documents, tables, records and facts straight into a store."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.store = Store(cfg.db_path)
        self.run_id = self.store.new_run()
        self.docs: dict[str, int] = {}
        self.tables: dict[tuple, int] = {}
        self.rows: dict[int, int] = {}

    def doc(self, name: str, role: str) -> int:
        if name not in self.docs:
            self.docs[name] = self.store.insert("document", path=f"/synthetic/{name}", title=name,
                                                doc_role=role, sha256="0" * 64)
            self.store.insert("page", doc_id=self.docs[name], page_no=1, page_type="table", has_text=1,
                              route_method="heuristic", route_conf=0.95, status="read")
        return self.docs[name]

    def table(self, doc: str, ref: str, tclass: str, reader: str = "native", caption: str | None = None) -> int:
        key = (doc, ref)
        if key not in self.tables:
            from dprcheck.extract.tables import KIND_OF_CLASS
            fields = self.cfg.schema_fields(KIND_OF_CLASS.get(tclass, "")) if tclass in KIND_OF_CLASS else []
            self.tables[key] = self.store.insert(
                "raw_table", doc_id=self.docs[doc], first_page=1, last_page=1, table_ref=ref,
                table_class=tclass, reader=reader, cells_json=json.dumps({"header": [], "rows": []}),
                caption=caption,
                mapping_json=json.dumps([{"col": i, "field": f, "header": f, "method": "alias"}
                                         for i, f in enumerate(fields)]),
                class_json=json.dumps({"method": "caption"}))
        return self.tables[key]

    def record(self, doc: str, ref: str, kind: str, tclass: str, role: str = "item", **cells) -> int:
        """cells: attribute -> raw text as printed. Parsed with the real parsers."""
        tid = self.table(doc, ref, tclass)
        self.rows[tid] = self.rows.get(tid, 0) + 1
        rid = self.store.insert("record", table_id=tid, doc_id=self.docs[doc], kind=kind,
                                row_no=self.rows[tid], page_no=1, row_role=role, valid=1)
        for attribute, raw in cells.items():
            if raw is None or P.is_empty(raw):
                continue
            if attribute == "chainage_range":
                p = P.parse_chainage_range(raw)
                for name, i in (("from_chainage_m", 0), ("to_chainage_m", 1)):
                    self.store.add_fact(rid, name, p.value[i] if p.ok else None, "m", str(raw), p.ok,
                                        self.docs[doc], 1, ref, [0, 0, 10, 10], "native")
                continue
            p = parse_field(attribute, str(raw), "", self.cfg)
            self.store.add_fact(rid, attribute, p.value if p.ok else None, p.unit, str(raw), p.ok,
                                self.docs[doc], 1, ref, [0, 0, 10, 10], "native")
        self.store.commit()
        return rid

    def structure(self, doc: str, ref: str = "T1", **cells) -> int:
        return self.record(doc, ref, "structure", "structure_schedule", **cells)

    def section(self, doc: str, ref: str = "S1", **cells) -> int:
        return self.record(doc, ref, "section", "section_schedule", **cells)

    def boq(self, doc: str, ref: str = "Bill 1", role: str = "item", **cells) -> int:
        return self.record(doc, ref, "boq_item", "boq", role=role, **cells)

    def summary(self, doc: str, ref: str = "Summary", role: str = "item", **cells) -> int:
        return self.record(doc, ref, "summary_count", "summary_count", role=role, **cells)

    def drawing(self, doc: str, ref: str, title: str, drawing_no: str = "D-1") -> int:
        from dprcheck.extract.records import derive_from_title
        tid = self.table(doc, ref, "title_block", reader="titleblock")
        rid = self.store.insert("record", table_id=tid, doc_id=self.docs[doc], kind="drawing", row_no=1,
                                page_no=1, row_role="item", valid=1)
        for name, raw in (("drawing_no", drawing_no), ("title", title)):
            self.store.add_fact(rid, name, raw, None, raw, True, self.docs[doc], 1, ref, [0, 0, 10, 10], "titleblock")
        derive_from_title(self.store, rid, title, [0, 0, 10, 10], self.docs[doc], 1, ref, "titleblock", None,
                          self.cfg.structure_alias_map(), {})
        self.store.commit()
        return rid

    def match(self, models=None) -> dict:
        from dprcheck.match.matcher import match_all
        self.store.clear("match")
        return match_all(self.store, self.cfg, self.run_id, models=models)

    def mismatches(self, only=None):
        from dprcheck.rules import run_rules
        return run_rules(self.store, self.cfg, only=only)

    def check(self, models=None) -> dict:
        from dprcheck.gate.gate import check_all
        return check_all(self.store, self.cfg, self.run_id, models=models)


@pytest.fixture()
def b(cfg):
    builder = Builder(cfg)
    builder.doc("schedule.pdf", "schedule")
    builder.doc("report.pdf", "report")
    builder.doc("drawings.pdf", "drawing")
    builder.doc("boq.xlsx", "boq")
    yield builder
    builder.store.close()
