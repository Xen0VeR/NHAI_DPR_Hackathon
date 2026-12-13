"""Stage 3, steps 3 and 4: typed records and facts (build spec sections 6.5 and 7.2).

Each cell is parsed with the parsers of section 6.12. The row is validated with
its Pydantic record. One fact per attribute is stored with its source
reference. A cell that fails to parse is stored as raw text with a parse flag.
An empty cell stores nothing: a missing value is never filled with a guess.
"""
from __future__ import annotations

import json
import time
from typing import Optional

from pydantic import BaseModel, ValidationError

from dprcheck.config import norm_key
from dprcheck.extract import parsers as P
from dprcheck.extract.tables import KIND_OF_CLASS, classify_and_map


# ----------------------------------------------------------------------------- typed records

class Span(BaseModel):
    count: int
    length_m: float
    height_m: Optional[float] = None       # added: box opening height, "1 x 6.0 x 4.0"


class StructureRecord(BaseModel):
    chainage_m: Optional[float] = None
    structure_type: Optional[str] = None   # canonical type
    span_arrangement: Optional[list[Span]] = None
    total_length_m: Optional[float] = None
    deck_width_m: Optional[float] = None
    remarks: Optional[str] = None
    structure_no: Optional[str] = None     # added
    to_chainage_m: Optional[float] = None  # added: end chainage of a structure given as a range
    type_text: Optional[str] = None        # added: form of the structure when the caption gives the type


class SectionRecord(BaseModel):
    from_chainage_m: Optional[float] = None
    to_chainage_m: Optional[float] = None
    lane_configuration: Optional[str] = None
    carriageway_width_m: Optional[float] = None
    section_length_m: Optional[float] = None   # added
    remarks: Optional[str] = None              # added
    tcs_type: Optional[str] = None             # added: typical cross section type, as printed


class BoqItemRecord(BaseModel):
    item_no: Optional[str] = None
    description: Optional[str] = None
    unit: Optional[str] = None
    quantity: Optional[float] = None
    rate: Optional[float] = None
    amount: Optional[float] = None
    amount_scaled: Optional[float] = None   # added: the amount printed again in crores or lakhs


class SummaryCountRecord(BaseModel):
    structure_type: str
    count: int


class DrawingRecord(BaseModel):
    drawing_no: Optional[str] = None
    title: Optional[str] = None
    chainage_m: Optional[float] = None
    structure_type: Optional[str] = None
    revision: Optional[str] = None


MODELS = {"structure": StructureRecord, "section": SectionRecord, "boq_item": BoqItemRecord,
          "summary_count": SummaryCountRecord, "drawing": DrawingRecord}

from dprcheck.extract.fields import parse_field  # noqa: E402,F401  (re-exported)


def structure_type_of(cell_text: str, caption_type: str | None, cfg) -> tuple[P.Parsed, str]:
    """Structure type of a row: (parsed, where it came from).

    1. the cell names a canonical type           "VUP", "Minor Bridge"
    2. the table caption names one specific type "Details of Minor Bridges Proposed"
    3. the cell names a shape of the vocabulary  "Box" in a table of culverts
    4. the table caption names a general type    "Details of the Culverts"
    """
    alias = cfg.structure_alias_map()
    p = P.parse_structure_type(cell_text, alias) if not P.is_empty(cell_text) else P.FAIL
    if p.ok:
        return p, "cell"
    generic = set(cfg.vocabulary.get("generic_types") or [])
    if caption_type and caption_type not in generic:
        return P.Parsed(caption_type, None, True), "caption"
    shapes = {norm_key(k): v for k, v in (cfg.vocabulary.get("shape_aliases") or {}).items()}
    key = norm_key(P.clean(cell_text))
    if key in shapes:
        return P.Parsed(shapes[key], None, True), "shape"
    if caption_type:
        return P.Parsed(caption_type, None, True), "caption"
    return P.FAIL, "none"


def total_role(text: str, cfg) -> str | None:
    """'subtotal' or 'total' when the text is a total label, else None."""
    key = norm_key(text)
    if not key:
        return None
    kw = cfg.vocabulary.get("total_keywords") or {}
    for role in ("subtotal", "total"):
        for w in kw.get(role, []) or []:
            wk = norm_key(w)
            if key == wk or key.startswith(wk + " ") or (role == "subtotal" and f" {wk} " in f" {key} "):
                return role
    return None


# ----------------------------------------------------------------------------- stage entry

def extract_all(store, cfg, run_id: str, models=None) -> dict:
    mapper = getattr(models, "mapper", None) if models is not None else None   # table class and columns
    t0 = time.perf_counter()
    counts = {"tables": 0, "tables_other": 0, "records": 0, "facts": 0, "parse_failures": 0,
              "invalid_records": 0, "by_class": {}}
    alias_map = cfg.structure_alias_map()
    roles = {d["doc_id"]: d["doc_role"] for d in store.documents()}
    store.conn.execute("UPDATE page SET status = 'read', unread_reason = NULL "
                       "WHERE status = 'unread' AND unread_reason LIKE 'OCR table%'")
    for t in store.q("SELECT * FROM raw_table ORDER BY table_id"):
        cj = json.loads(t["cells_json"])
        counts["tables"] += 1
        if t["table_class"] == "title_block" or "fields" in cj:
            _extract_title_block(store, cfg, t, cj, run_id, alias_map, counts)
            counts["by_class"]["title_block"] = counts["by_class"].get("title_block", 0) + 1
            continue
        header = cj.get("header") or []
        rows = cj.get("rows") or []
        samples = [[c["t"] for c in r["cells"]] for r in rows[:25]]
        role = roles.get(t["doc_id"])
        if role == "existing":
            tclass, how, mapping = "other", {"method": "existing",
                                             "note": "document about the existing site: not checked"}, []
        else:
            tclass, how, mapping = classify_and_map(t["caption"], header, samples, cfg, mapper)
        if tclass in ("section_schedule", "structure_schedule") and \
                (role == "boq" or (role == "other" and t["reader"] == "sheet")):
            # Lists with chainages in a cost or data workbook (quantities per station, crash barriers,
            # structure cost summaries) are not schedules: they often use another chainage origin.
            tclass, how, mapping = "other", {"method": "role", "candidate": tclass,
                                             "note": "a list of locations in a cost or data workbook"}, []
        kind = KIND_OF_CLASS.get(tclass)
        counts["by_class"][tclass] = counts["by_class"].get(tclass, 0) + 1
        store.update("raw_table", "table_id", t["table_id"], table_class=tclass, class_json=json.dumps(how),
                     mapping_json=json.dumps(mapping) if mapping else None)
        if kind is None:
            counts["tables_other"] += 1
            if t["reader"] not in ("native", "sheet") and (not header or any(not h for h in header)):
                # an OCR table with an incomplete header that no class fits: never dropped in silence
                store.set_page_status(t["doc_id"], t["first_page"], "unread",
                                      "OCR table with an incomplete header row could not be classified")
                counts["ocr_tables_unclassified"] = counts.get("ocr_tables_unclassified", 0) + 1
            continue
        fields = {m["col"]: m for m in mapping if m["field"]}
        caption_type = P.find_structure_type(t["caption"], alias_map) if (kind == "structure" and t["caption"]) else None
        has_type_col = any(m["field"] == "structure_type" for m in fields.values())
        for r in rows:
            cells = r["cells"]
            filled = [c for c in cells if c["t"]]
            if len(filled) <= 1:
                continue        # a heading row inside the table
            if kind in ("structure", "section") and _is_note_row(cells, fields):
                continue        # a heading or a note that spans the row: no chainage in it
            if kind in ("structure", "section", "boq_item") and not any(
                    any(ch.isdigit() for ch in cells[c]["t"]) for c in fields if c < len(cells)):
                continue        # a label row or a repeated header row: no number in any column
            if _is_column_number_row(cells):
                continue        # the row "1 2 3 4 ..." that numbers the columns under a header
            if kind == "section" and not any(
                    any(ch.isdigit() for ch in cells[c]["t"]) for c, m in fields.items()
                    if c < len(cells) and m["field"] in ("from_chainage_m", "to_chainage_m", "chainage_range")):
                continue        # "Total Length (m)" under a section list: no chainage in the row
            role = "item"
            label_col = None
            for col, m in fields.items():
                if m["field"] in ("description", "structure_type") and col < len(cells):
                    tr = total_role(cells[col]["t"], cfg)
                    if tr and kind in ("boq_item", "summary_count"):
                        role = tr
            if role == "item" and kind == "boq_item":
                # a total row often prints its label in another column: "Total Rs." under Quantity
                for j, c in enumerate(cells):
                    tr = total_role(c["t"], cfg) if c["t"] and not any(ch.isdigit() for ch in c["t"]) else None
                    if tr:
                        role, label_col = tr, j
                        break
            rec_id = store.insert("record", table_id=t["table_id"], doc_id=t["doc_id"], kind=kind,
                                  row_no=r["row_no"], page_no=r["page"], row_role=role, run_id=run_id)
            counts["records"] += 1
            values: dict = {}

            def put(field, parsed, raw, cell, **extra):
                store.add_fact(rec_id, field, parsed.value if parsed.ok else None, parsed.unit, raw, parsed.ok,
                               doc_id=t["doc_id"], page_no=r["page"], source_ref=t["table_ref"],
                               bbox=(cell or {}).get("b"), reader=t["reader"], confidence=t["reader_conf"],
                               formula=(cell or {}).get("f"))
                counts["facts"] += 1
                if parsed.ok:
                    values[field] = parsed.value
                else:
                    counts["parse_failures"] += 1

            for col, m in fields.items():
                if col >= len(cells):
                    continue
                cell = cells[col]
                text = cell["t"]
                field = m["field"]
                if label_col is not None:
                    if col == label_col:
                        put("description", P.parse_text(text), text, cell)
                        continue
                    if field != "amount":
                        continue          # a total row carries its label and its amount only
                nil_count = field == "count" and P.parse_count(text).ok       # "NIL" in a count column is zero
                if P.is_empty(text) and not cell.get("f") and not nil_count:
                    continue
                raw = text if not P.is_empty(text) else str(cell.get("f"))
                if role != "item" and field == "structure_type":
                    put("label", P.parse_text(text), raw, cell)
                    continue
                if kind == "structure" and field == "structure_type":
                    parsed, source = structure_type_of(text, caption_type, cfg)
                    if source == "caption":
                        # the caption gives the type; the cell describes the form of the structure
                        put("type_text", P.parse_text(text), raw, cell)
                        continue
                    put("structure_type", parsed, raw, cell)
                    continue
                if P.is_empty(text) and not nil_count:
                    put(field, P.FAIL, raw, cell)
                    continue
                if field == "chainage_range" or (kind == "structure" and field == "chainage_m"
                                                 and not P.parse_chainage(text).ok
                                                 and P.parse_chainage_range(text).ok):
                    rng = P.parse_chainage_range(text)
                    first = "from_chainage_m" if kind == "section" else "chainage_m"
                    for name, idx in ((first, 0), ("to_chainage_m", 1)):
                        put(name, P.Parsed(rng.value[idx] if rng.ok else None, rng.unit, rng.ok), raw, cell)
                    continue
                parsed = parse_field(field, text, m["header"], cfg)
                if field == "amount_scaled" and parsed.ok:
                    parsed = P.Parsed(parsed.value, f"x{P.money_scale(m['header']):g}", True)
                if field == "amount" and parsed.ok:
                    # The number is stored as printed. A scale word in the column header or in the
                    # label of a total row ("in crores") is kept as the unit, never applied: such
                    # words are not always true for every row of a table.
                    head, label = P.money_scale(m["header"]), 1.0
                    if role != "item":
                        label = max((P.money_scale(c["t"]) for c in cells if c is not cell), default=1.0)
                    parsed = P.Parsed(parsed.value, f"header x{head:g}; label x{label:g}", True)
                put(field, parsed, raw, cell)
            if kind == "structure" and role == "item" and "structure_type" not in values and caption_type:
                # no type cell in this row: the caption of the table names the type
                store.add_fact(rec_id, "structure_type", caption_type, None, t["caption"], True,
                               doc_id=t["doc_id"], page_no=t["first_page"], source_ref=t["table_ref"],
                               bbox=None, reader=t["reader"], confidence=t["reader_conf"])
                counts["facts"] += 1
                values["structure_type"] = caption_type
            valid = _validate(kind, values) if role == "item" else True
            if not valid:
                counts["invalid_records"] += 1
            store.update("record", "record_id", rec_id, valid=int(valid))
    store.commit()
    counts["facts"] += derive_drawing_list_facts(store, cfg)
    store.log_stage(run_id, "extract", time.perf_counter() - t0,
                    pages=store.scalar("SELECT COUNT(*) FROM page WHERE status = 'read'"), counts=counts)
    return counts


def _is_column_number_row(cells: list[dict]) -> bool:
    filled = [c["t"].strip() for c in cells if c["t"].strip()]
    if len(filled) < 4 or not all(x.isdigit() and len(x) <= 2 for x in filled):
        return False
    nums = [int(x) for x in filled]
    return nums[0] == 1 and all(b > a for a, b in zip(nums, nums[1:]))      # 1 2 3 4 5 8: a column may be hidden


def _is_note_row(cells: list[dict], fields: dict) -> bool:
    """A row of a structure or section table with nothing in its chainage columns."""
    cols = [c for c, m in fields.items()
            if m["field"] in ("chainage_m", "from_chainage_m", "to_chainage_m", "chainage_range")]
    if not cols or not all(c >= len(cells) or P.is_empty(cells[c]["t"]) for c in cols):
        return False
    # a row that fills most other columns is a real row with an empty chainage (rule K04 reports it)
    filled = sum(1 for c in fields if c < len(cells) and not P.is_empty(cells[c]["t"]))
    return filled < 3


def _validate(kind: str, values: dict) -> bool:
    model = MODELS[kind]
    try:
        model(**{k: v for k, v in values.items() if k in model.model_fields})
        return True
    except ValidationError:
        return False


def _extract_title_block(store, cfg, t, cj: dict, run_id: str, alias_map: dict, counts: dict) -> None:
    fields = cj.get("fields") or {}
    rec_id = store.insert("record", table_id=t["table_id"], doc_id=t["doc_id"], kind="drawing", row_no=1,
                          page_no=t["first_page"], row_role="item", run_id=run_id)
    counts["records"] += 1
    values = {}
    for name in ("drawing_no", "title", "revision"):
        f = fields.get(name)
        if not f or P.is_empty(f["t"]):
            continue
        store.add_fact(rec_id, name, P.clean(f["t"]), None, f["t"], True, doc_id=t["doc_id"],
                       page_no=t["first_page"], source_ref=t["table_ref"], bbox=f.get("b"),
                       reader=t["reader"], confidence=t["reader_conf"])
        counts["facts"] += 1
        values[name] = P.clean(f["t"])
    title = fields.get("title")
    if title:
        counts["facts"] += derive_from_title(store, rec_id, title["t"], title.get("b"), t["doc_id"],
                                             t["first_page"], t["table_ref"], t["reader"], t["reader_conf"],
                                             alias_map, values)
    store.update("record", "record_id", rec_id, valid=int(_validate("drawing", values)))
    store.update("raw_table", "table_id", t["table_id"], table_class="title_block")


def derive_from_title(store, rec_id: int, title: str, bbox, doc_id: int, page_no: int, ref: str,
                      reader: str, conf, alias_map: dict, values: dict) -> int:
    """Chainage and structure type printed inside a drawing title.

    Only explicit forms are taken. A title with no chainage, or with more than
    one, stores no chainage.
    """
    n = 0
    hits = P.find_chainages(title)
    if len(hits) == 1 and "chainage_m" not in values:
        store.add_fact(rec_id, "chainage_m", hits[0][0], "m", title, True, doc_id=doc_id, page_no=page_no,
                       source_ref=ref, bbox=bbox, reader=reader, confidence=conf)
        values["chainage_m"] = hits[0][0]
        n += 1
    stype = P.find_structure_type(title, alias_map)
    if stype and "structure_type" not in values:
        store.add_fact(rec_id, "structure_type", stype, None, title, True, doc_id=doc_id, page_no=page_no,
                       source_ref=ref, bbox=bbox, reader=reader, confidence=conf)
        values["structure_type"] = stype
        n += 1
    return n


def derive_drawing_list_facts(store, cfg) -> int:
    """Drawing list rows: derive chainage and type from the title column."""
    alias_map = cfg.structure_alias_map()
    n = 0
    for rec in store.record_views("drawing"):
        if rec.table_class != "drawing_list":
            continue
        title = rec.fact("title")
        if not title:
            continue
        values = {k: f.value for k, f in rec.facts.items() if f.parsed_ok}
        n += derive_from_title(store, rec.record_id, title.raw_text, title.bbox, rec.doc_id, title.page_no,
                               title.source_ref, title.reader, title.confidence, alias_map, values)
    store.commit()
    return n
