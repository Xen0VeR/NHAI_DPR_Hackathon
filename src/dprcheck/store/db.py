"""SQLite fact store (build spec sections 6.6 and 7).

Every stage reads from and writes to this store, so any stage can be rerun alone.
A stage that is rerun first removes its own earlier output and everything that
was derived from it.
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

SCHEMA = Path(__file__).with_name("schema.sql")


@dataclass
class FactView:
    fact_id: int
    record_id: int
    attribute: str
    value: Any                # decoded value_norm
    unit: str | None
    raw_text: str
    parsed_ok: bool
    doc_id: int
    page_no: int
    source_ref: str
    bbox: list[float] | None
    reader: str
    confidence: float | None


@dataclass
class RecordView:
    record_id: int
    table_id: int | None
    doc_id: int
    kind: str
    row_no: int | None
    page_no: int | None
    entity_id: int | None
    row_role: str | None
    doc_name: str
    doc_role: str | None
    table_ref: str | None
    table_class: str | None
    facts: dict[str, FactView] = field(default_factory=dict)

    def value(self, attribute: str) -> Any:
        f = self.facts.get(attribute)
        return f.value if f is not None and f.parsed_ok else None

    def fact(self, attribute: str) -> FactView | None:
        return self.facts.get(attribute)


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(finding)")}
        if "officer_class" not in cols:           # a database written before this column existed
            self.conn.execute("ALTER TABLE finding ADD COLUMN officer_class TEXT")
        self.conn.commit()

    # ---- basics ------------------------------------------------------------
    def close(self) -> None:
        self.conn.commit()
        self.conn.close()

    def commit(self) -> None:
        self.conn.commit()

    def q(self, sql: str, params: Iterable = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, tuple(params)).fetchall()

    def one(self, sql: str, params: Iterable = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, tuple(params)).fetchone()

    def scalar(self, sql: str, params: Iterable = ()) -> Any:
        row = self.one(sql, params)
        return row[0] if row else None

    def insert(self, table: str, **values: Any) -> int:
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        cur = self.conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values()))
        return int(cur.lastrowid)

    def update(self, table: str, key: str, key_value: Any, **values: Any) -> None:
        sets = ", ".join(f"{c} = ?" for c in values)
        self.conn.execute(f"UPDATE {table} SET {sets} WHERE {key} = ?", (*values.values(), key_value))

    # ---- runs --------------------------------------------------------------
    def new_run(self, settings: dict | None = None, models: dict | None = None, note: str = "") -> str:
        base = time.strftime("%Y%m%d-%H%M%S")
        run_id, n = base, 1
        while self.one("SELECT 1 FROM run WHERE run_id = ?", (run_id,)):
            n += 1
            run_id = f"{base}-{n}"
        self.insert("run", run_id=run_id, started=time.strftime("%Y-%m-%dT%H:%M:%S"),
                    settings_json=json.dumps(settings or {}, default=str),
                    models_json=json.dumps(models or {}, default=str), note=note)
        self.commit()
        return run_id

    def current_run(self, create: bool = True) -> str | None:
        row = self.one("SELECT run_id FROM run ORDER BY started DESC, rowid DESC LIMIT 1")
        if row:
            return row["run_id"]
        return self.new_run() if create else None

    def set_run_info(self, run_id: str, settings: dict | None = None, models: dict | None = None) -> None:
        if settings is not None:
            self.update("run", "run_id", run_id, settings_json=json.dumps(settings, default=str))
        if models is not None:
            old = json.loads(self.scalar("SELECT models_json FROM run WHERE run_id = ?", (run_id,)) or "{}")
            old.update(models)
            self.update("run", "run_id", run_id, models_json=json.dumps(old, default=str))
        self.commit()

    def log_stage(self, run_id: str, stage: str, seconds: float, pages: int | None = None,
                  counts: dict | None = None) -> None:
        self.insert("stage_log", run_id=run_id, stage=stage, seconds=seconds, pages=pages,
                    counts_json=json.dumps(counts or {}, default=str))
        self.commit()

    def log_model_call(self, call: dict) -> None:
        self.insert("model_call", **call)

    # ---- clearing a stage and what depends on it ---------------------------
    def clear(self, stage: str) -> None:
        """Remove the output of ``stage`` and of every later stage.

        Findings and officer decisions of earlier runs are kept: a finding holds
        its own evidence snapshot, so it stays readable after a rerun.
        """
        order = ["ingest", "read", "extract", "match"]
        todo = order[order.index(stage):] if stage in order else []
        c = self.conn
        if "match" in todo:
            c.execute("UPDATE record SET entity_id = NULL")
            c.execute("DELETE FROM entity")
        if "extract" in todo:
            c.execute("DELETE FROM fact")
            c.execute("DELETE FROM record")
            c.execute("UPDATE raw_table SET table_class = NULL, class_json = NULL, mapping_json = NULL")
        if "read" in todo:
            c.execute("DELETE FROM raw_table")
            c.execute("DELETE FROM text_block")
            c.execute("UPDATE page SET status = NULL, unread_reason = NULL")
        if "ingest" in todo:
            c.execute("DELETE FROM page")
            c.execute("DELETE FROM document")
        c.commit()

    # ---- documents and pages ----------------------------------------------
    def documents(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM document ORDER BY doc_id")

    def doc_name(self, doc_id: int) -> str:
        p = self.scalar("SELECT path FROM document WHERE doc_id = ?", (doc_id,))
        return Path(p).name if p else f"doc {doc_id}"

    def pages(self, doc_id: int | None = None) -> list[sqlite3.Row]:
        if doc_id is None:
            return self.q("SELECT * FROM page ORDER BY doc_id, page_no")
        return self.q("SELECT * FROM page WHERE doc_id = ? ORDER BY page_no", (doc_id,))

    def page_status(self, doc_id: int, page_no: int) -> str | None:
        return self.scalar("SELECT status FROM page WHERE doc_id = ? AND page_no = ?", (doc_id, page_no))

    def set_page_status(self, doc_id: int, page_no: int, status: str, reason: str | None = None) -> None:
        self.conn.execute("UPDATE page SET status = ?, unread_reason = ? WHERE doc_id = ? AND page_no = ?",
                          (status, reason, doc_id, page_no))

    # ---- records and facts -------------------------------------------------
    def add_fact(self, record_id: int, attribute: str, value: Any, unit: str | None, raw_text: str,
                 parsed_ok: bool, doc_id: int, page_no: int, source_ref: str,
                 bbox: list[float] | None, reader: str, confidence: float | None = None,
                 formula: str | None = None) -> int:
        """Provenance first: a fact without document, page and source reference is refused."""
        if doc_id is None or page_no is None or not source_ref:
            raise ValueError("a fact needs doc_id, page_no and source_ref")
        return self.insert(
            "fact", record_id=record_id, attribute=attribute,
            value_norm=None if value is None else json.dumps(value, default=str),
            unit=unit, raw_text=str(raw_text), parsed_ok=int(bool(parsed_ok)), doc_id=doc_id,
            page_no=int(page_no), source_ref=source_ref,
            bbox_json=None if bbox is None else json.dumps([round(float(v), 2) for v in bbox]),
            reader=reader, confidence=confidence, formula=formula)

    def record_views(self, kind: str | None = None, where: str = "", params: Iterable = ()) -> list[RecordView]:
        sql = ("SELECT r.*, d.path AS doc_path, d.doc_role AS doc_role, t.table_ref AS table_ref, "
               "t.table_class AS table_class FROM record r JOIN document d ON d.doc_id = r.doc_id "
               "LEFT JOIN raw_table t ON t.table_id = r.table_id WHERE 1=1")
        args: list[Any] = []
        if kind:
            sql += " AND r.kind = ?"
            args.append(kind)
        if where:
            sql += f" AND ({where})"
            args.extend(params)
        sql += " ORDER BY r.doc_id, r.table_id, r.row_no, r.record_id"
        rows = self.q(sql, args)
        views = {
            r["record_id"]: RecordView(
                record_id=r["record_id"], table_id=r["table_id"], doc_id=r["doc_id"], kind=r["kind"],
                row_no=r["row_no"], page_no=r["page_no"], entity_id=r["entity_id"], row_role=r["row_role"],
                doc_name=Path(r["doc_path"]).name, doc_role=r["doc_role"], table_ref=r["table_ref"],
                table_class=r["table_class"])
            for r in rows
        }
        if not views:
            return []
        ids = list(views)
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" for _ in chunk)
            for f in self.q(f"SELECT * FROM fact WHERE record_id IN ({marks}) ORDER BY fact_id", chunk):
                views[f["record_id"]].facts[f["attribute"]] = _fact_view(f)
        return list(views.values())

    def fact_view(self, fact_id: int) -> FactView | None:
        row = self.one("SELECT * FROM fact WHERE fact_id = ?", (fact_id,))
        return _fact_view(row) if row else None

    def entity(self, entity_id: int) -> sqlite3.Row | None:
        return self.one("SELECT * FROM entity WHERE entity_id = ?", (entity_id,))

    # ---- counts for reports ------------------------------------------------
    def counts(self) -> dict:
        names = ["document", "page", "raw_table", "record", "fact", "entity", "finding", "model_call"]
        return {n: self.scalar(f"SELECT COUNT(*) FROM {n}") for n in names}


def _fact_view(f: sqlite3.Row) -> FactView:
    return FactView(
        fact_id=f["fact_id"], record_id=f["record_id"], attribute=f["attribute"],
        value=None if f["value_norm"] is None else json.loads(f["value_norm"]),
        unit=f["unit"], raw_text=f["raw_text"], parsed_ok=bool(f["parsed_ok"]), doc_id=f["doc_id"],
        page_no=f["page_no"], source_ref=f["source_ref"],
        bbox=None if f["bbox_json"] is None else json.loads(f["bbox_json"]),
        reader=f["reader"], confidence=f["confidence"])


def open_store(cfg) -> Store:
    return Store(cfg.db_path)
