"""Completeness rules K01 to K06 (build spec section 9). Mandatory.

These mismatches skip the judge and become findings directly.

Two situations are covered. Between documents with roles (technical schedule
against report and drawings) the rules work as the specification describes.
Inside one document, where a report prints the same table twice (executive
summary and a later chapter), the two *counterpart* tables are compared with
each other.
"""
from __future__ import annotations

from collections import Counter

from dprcheck.extract import parsers as P
from dprcheck.match.blocking import linked_by_title
from dprcheck.rules.base import Ctx, Mismatch, rule


def _doc_names(ctx: Ctx, roles: set[str]) -> list[str]:
    """Documents of the given roles that hold structure or drawing records."""
    seen = {}
    for r in ctx.structure_like():
        if r.doc_role in roles:
            seen[r.doc_id] = r.doc_name
    return [seen[k] for k in sorted(seen)]


def _anchor_fact(rec):
    for name in ("chainage_m", "structure_type", "title", "drawing_no", "span_arrangement"):
        f = rec.fact(name)
        if f is not None:
            return f
    return next(iter(rec.facts.values()), None)


@rule("K01", "completeness")
def schedule_structure_without_match(ctx: Ctx) -> list[Mismatch]:
    """A structure of a technical schedule with no match in the report or the drawings.

    When the report and the drawings list no structure of that type at all (a
    report that names the bridges but not each pipe culvert), the structures of
    the type are reported together in one finding, routed to review, instead of
    one finding each.
    """
    out = []
    searched = _doc_names(ctx, ctx.reference_roles)
    if searched:       # with no report or drawing read there is nothing to compare against
        listed_types = {r.value("structure_type") for r in ctx.structure_like()
                        if r.doc_role in ctx.reference_roles and r.value("structure_type")}
        groups: dict[tuple, list] = {}
        for eid, members in ctx.entities("structure").items():
            if any(m.doc_role not in ctx.schedule_roles for m in members):
                continue
            lead = members[0]
            f = _anchor_fact(lead)
            if f is None:
                continue
            stype = lead.value("structure_type")
            if stype in listed_types:
                out.append(Mismatch("K01", eid, [f.fact_id], {"fields": {"searched": ", ".join(searched)}}))
            else:
                groups.setdefault((lead.doc_id, stype), []).append((eid, lead, f))
        for (_, stype), items in groups.items():
            items.sort(key=lambda x: (x[1].value("chainage_m") is None, x[1].value("chainage_m") or 0))
            lead, f = items[0][1], items[0][2]
            chain = [P.format_chainage(x[1].value("chainage_m")) for x in items if x[1].value("chainage_m") is not None]
            label = ctx.cfg.structure_label(stype) if stype else "structure of unknown type"
            out.append(Mismatch("K01", items[0][0] if len(items) == 1 else None, [x[2].fact_id for x in items], {
                "template": "K01_type_not_listed", "type": stype, "n_structures": len(items),
                "review_reason": "the report and the drawings list no structure of this type",
                "fields": {"n_structures": len(items), "structure_type": label, "searched": ", ".join(searched),
                           "tables": ", ".join(sorted({x[1].table_ref or "" for x in items})),
                           "chainages": ", ".join(chain[:40]) + (" ..." if len(chain) > 40 else "")}}))
    out.extend(_counterpart_rows_missing(ctx))
    return out


def _counterpart_rows_missing(ctx: Ctx) -> list[Mismatch]:
    """A structure listed in one table and missing from the table that carries the same title."""
    cps = ctx.counterparts()
    out = []
    unread_tables = {r.table_id for r in ctx.records("structure") if r.value("chainage_m") is None}
    for eid, members in ctx.entities("structure").items():
        tables = {m.table_id for m in members}
        for m in members:
            if m.kind != "structure" or m.table_id not in cps or m.value("chainage_m") is None:
                continue     # a row without a readable chainage cannot be looked up in the other table
            for other in sorted(cps[m.table_id] - tables):
                if not linked_by_title(m.table_id, other):
                    continue     # tables that only share chainages may be partial lists of each other
                info = ctx.table_info(other)
                f = _anchor_fact(m)
                if not info or f is None:
                    continue
                roles = {m.doc_role, info.get("doc_role")}
                if info["doc_id"] != m.doc_id and roles & ctx.schedule_roles and roles & ctx.reference_roles:
                    continue     # schedule against report or drawings: rules K01 and K02 cover it
                detail = {"template": "K01_counterpart", "counterpart_table": other,
                          "fields": {"doc_b": info["doc"], "ref_b": info["table_ref"],
                                     "page_b": info["first_page"]}}
                if other in unread_tables:
                    detail["review_reason"] = "the other table holds rows whose chainage could not be read"
                out.append(Mismatch("K01", eid, [f.fact_id], detail))
    return out


@rule("K02", "completeness")
def structure_missing_from_schedules(ctx: Ctx) -> list[Mismatch]:
    searched = _doc_names(ctx, ctx.schedule_roles)
    if not searched:
        return []      # no technical schedule was read
    out = []
    for eid, members in ctx.entities("structure").items():
        if any(m.doc_role in ctx.schedule_roles for m in members):
            continue
        members = [m for m in members if m.doc_role in ctx.reference_roles]
        if not members:
            continue           # a row of a cost workbook or of another document: not report or drawings
        lead = members[0]
        f = _anchor_fact(lead)
        if f is None:
            continue
        facts = [f.fact_id]
        for m in members[1:]:
            if m.doc_id != lead.doc_id and _anchor_fact(m) is not None:
                facts.append(_anchor_fact(m).fact_id)
                break
        out.append(Mismatch("K02", eid, facts, {"fields": {"searched": ", ".join(searched)}}))
    return out


@rule("K03", "completeness")
def summary_count_differs(ctx: Ctx) -> list[Mismatch]:
    """A count in a summary table against the structures listed for that type.

    The structures are counted per document: the summary's own document when it
    lists structures, and every technical schedule. A structure that several
    tables of one document list is counted once. Two summary tables that carry
    the same title are also compared with each other.
    """
    listed: dict[int, Counter] = {}
    refs: dict[int, dict[str, set]] = {}
    names: dict[int, str] = {}
    roles: dict[int, str | None] = {}
    seen: set = set()
    for r in ctx.records("structure"):
        t = r.value("structure_type")
        names[r.doc_id], roles[r.doc_id] = r.doc_name, r.doc_role
        listed.setdefault(r.doc_id, Counter())
        refs.setdefault(r.doc_id, {})
        if not t:
            continue
        refs[r.doc_id].setdefault(t, set()).add(r.table_ref or "")
        key = (r.doc_id, t, ("e", r.entity_id) if r.entity_id is not None else ("r", r.record_id))
        if key in seen:
            continue           # the same structure, listed again in another table of this document
        seen.add(key)
        listed[r.doc_id][t] += 1
    out = []
    none_groups: dict[tuple, list] = {}
    summaries = [s for s in ctx.records("summary_count") if s.row_role == "item"]
    for s in summaries:
        ft, fc = s.fact("structure_type"), s.fact("count")
        if not (ft and fc and ft.parsed_ok and fc.parsed_ok):
            continue
        for doc_id, counter in listed.items():
            if doc_id != s.doc_id and roles.get(doc_id) not in ctx.schedule_roles:
                continue
            n = counter.get(ft.value, 0)
            if n == int(fc.value):
                continue
            detail = {
                "attribute": "count", "values": [int(fc.value), n],
                "fields": {"count_stated": int(fc.value), "count_listed": n,
                           "structure_type": ctx.cfg.structure_label(ft.value), "doc_b": names[doc_id],
                           "ref_b": ", ".join(sorted(refs[doc_id].get(ft.value) or
                                                     {x for v in refs[doc_id].values() for x in v}))},
                "type": ft.value, "listed_doc_id": doc_id}
            if n == 0:
                # nothing of this type was read: the list may sit on a page that was not read as a table.
                # Collected below into one finding for each summary table and document.
                if int(fc.value) > 0:
                    none_groups.setdefault((s.table_id, doc_id), []).append((s, ft, fc))
                continue
            if doc_id != s.doc_id:
                detail["review_reason"] = ("the summary and the lists are in different documents: "
                                           "the lists may leave out retained structures")
            out.append(Mismatch("K03", None, [fc.fact_id, ft.fact_id], detail))
    for (_, doc_id), items in none_groups.items():
        types = "; ".join(f"{ctx.cfg.structure_label(ft.value)} {int(fc.value)}" for _, ft, fc in items)
        out.append(Mismatch("K03", None, [x.fact_id for _, ft, fc in items for x in (fc, ft)][:2] +
                            [fc.fact_id for _, _, fc in items[1:]], {
            "template": "K03_none", "attribute": "count", "n_types": len(items),
            "review_reason": "no row of these types was found in the tables that were read",
            "fields": {"types": types, "doc_b": names[doc_id], "n_types": len(items)}}))
    # two summary tables with the same title
    cps = ctx.counterparts()
    by_table: dict[int, dict] = {}
    for s in summaries:
        ft, fc = s.fact("structure_type"), s.fact("count")
        if ft and fc and ft.parsed_ok and fc.parsed_ok:
            by_table.setdefault(s.table_id, {})[ft.value] = fc
    for ta, types in by_table.items():
        for tb in sorted(cps.get(ta, ())):
            if tb <= ta or tb not in by_table:
                continue
            for t, fa in types.items():
                fb = by_table[tb].get(t)
                if fb is not None and int(fa.value) != int(fb.value):
                    out.append(Mismatch("K03", None, [fa.fact_id, fb.fact_id], {
                        "template": "K03_counterpart", "attribute": "count", "type": t,
                        "values": [int(fa.value), int(fb.value)],
                        "fields": {"structure_type": ctx.cfg.structure_label(t),
                                   "count_stated": int(fa.value), "count_listed": int(fb.value)}}))
    return out


@rule("K04", "completeness")
def required_field_empty(ctx: Ctx) -> list[Mismatch]:
    required = ctx.cfg.rules.get("required_fields") or {}
    out = []
    for kind, fields in required.items():
        for rec in ctx.records(kind):
            if rec.row_role not in (None, "item"):
                continue
            if rec.doc_role in ("boq", "existing"):
                continue         # a cost workbook or a site inventory is not a schedule
            for attribute in fields or []:
                if rec.fact(attribute) is not None:
                    continue     # present; a value that failed to parse is reported by K05
                ev = ctx.empty_cell_evidence(rec, attribute)
                if ev.get("column_missing"):
                    continue     # the table has no such column: nothing in this row is empty
                anchor = _anchor_fact(rec)
                out.append(Mismatch("K04", rec.entity_id, [anchor.fact_id] if anchor else [], {
                    "attribute": attribute, "evidence": [ev], "fields": {"row_no": rec.row_no}}))
    return out


@rule("K05", "completeness")
def unread_or_unparsed(ctx: Ctx) -> list[Mismatch]:
    out = []
    for p in ctx.store.q("SELECT p.*, d.path FROM page p JOIN document d USING(doc_id) "
                         "WHERE p.status = 'unread' ORDER BY p.doc_id, p.page_no"):
        name = p["path"].replace("\\", "/").split("/")[-1]
        out.append(Mismatch("K05", None, [], {
            "template": "K05_unread",
            "evidence": [{"doc_id": p["doc_id"], "doc": name, "page": p["page_no"], "ref": p["label"] or "page",
                          "raw": "", "bbox": None, "page_status": "unread"}],
            "fields": {"page_type": p["page_type"] or "unknown", "reason": p["unread_reason"] or "not read"}}))
    # cells that failed to parse: one finding per column of a table, with every cell listed
    groups: dict[tuple, list] = {}
    formulas: dict[int, list] = {}
    for kind in ("structure", "section", "boq_item", "summary_count", "drawing"):
        for rec in ctx.records(kind):
            for f in rec.facts.values():
                if not f.parsed_ok:
                    if str(f.raw_text or "").lstrip().startswith("="):
                        formulas.setdefault(rec.table_id, []).append((rec, f))
                    else:
                        groups.setdefault((rec.table_id, f.attribute), []).append((rec, f))
    for items in formulas.values():
        rec, f = items[0]
        broken = sum(1 for _, x in items if "#REF" in str(x.raw_text))
        examples = "; ".join(f'row {r.row_no}: "{P.clean(x.raw_text)[:32]}"' for r, x in items[:3])
        out.append(Mismatch("K05", None, [x.fact_id for _, x in items], {
            "template": "K05_formula", "n_cells": len(items),
            "fields": {"n_cells": len(items), "n_broken": broken, "examples": examples}}))
    for (_, attribute), items in groups.items():
        rec, f = items[0]
        if len(items) == 1:
            out.append(Mismatch("K05", rec.entity_id, [f.fact_id], {
                "template": "K05_parse", "attribute": attribute, "fields": {"row_no": rec.row_no}}))
            continue
        examples = "; ".join(f'row {r.row_no}: "{P.clean(x.raw_text)[:40]}"' for r, x in items[:4])
        out.append(Mismatch("K05", None, [x.fact_id for _, x in items], {
            "template": "K05_parse_many", "attribute": attribute, "n_cells": len(items),
            "fields": {"n_cells": len(items), "examples": examples,
                       "rows": ", ".join(str(r.row_no) for r, _ in items[:30])}}))
    return out


@rule("K06", "completeness")
def section_ranges(ctx: Ctx) -> list[Mismatch]:
    """Overlaps and gaps inside one road section schedule.

    Applied to a table of a technical schedule, or to a table whose caption says
    that it is a schedule of road sections. A table that was only recognised by
    its columns may list several roads or carriageways, where ranges overlap by design.
    """
    gap_tol = float(ctx.tol("section_gap_m", 0.5))
    min_overlap = float(ctx.tol("section_min_overlap_m", 1))
    project_length = ctx.tol("project_length_m")
    by_table: dict[int, list] = {}
    for r in ctx.records("section"):
        if r.value("from_chainage_m") is None or r.value("to_chainage_m") is None:
            continue
        by_table.setdefault(r.table_id, []).append(r)
    out = []

    def rng(r) -> str:
        return f"{P.format_chainage(r.value('from_chainage_m'))} to {P.format_chainage(r.value('to_chainage_m'))}"

    for table_id, recs in by_table.items():
        info = ctx.table_info(table_id) if table_id is not None else {}
        if info and info.get("doc_role") not in ctx.schedule_roles and info.get("class_method") != "caption":
            continue
        ok = []
        for r in recs:
            a, b = r.value("from_chainage_m"), r.value("to_chainage_m")
            ff, ft = r.fact("from_chainage_m"), r.fact("to_chainage_m")
            if b < a:
                out.append(Mismatch("K06", r.entity_id, [ff.fact_id, ft.fact_id],
                                    {"template": "K06_reversed", "fields": {"value_a": rng(r)}}))
                continue
            ok.append(r)
            if project_length is not None and b > float(project_length) + gap_tol:
                out.append(Mismatch("K06", r.entity_id, [ft.fact_id], {
                    "template": "K06_exceeds",
                    "fields": {"value_a": rng(r), "project_length": P.format_chainage(float(project_length))}}))
        ok.sort(key=lambda r: (r.value("from_chainage_m"), r.value("to_chainage_m")))
        joins = [abs(cur.value("from_chainage_m") - prev.value("to_chainage_m")) <= gap_tol
                 for prev, cur in zip(ok, ok[1:])]
        if len(joins) >= 6 and sum(joins) < 0.5 * len(joins):
            # A list of separate stretches (slip roads, service roads, crash barriers) is not a
            # schedule of the whole road: gaps and overlaps are its nature.
            continue
        for prev, cur in zip(ok, ok[1:]):
            end, start = prev.value("to_chainage_m"), cur.value("from_chainage_m")
            facts = [prev.fact("to_chainage_m").fact_id, cur.fact("from_chainage_m").fact_id]
            if end - start >= min_overlap:
                out.append(Mismatch("K06", cur.entity_id, facts, {
                    "template": "K06_overlap", "difference": round(end - start, 3), "unit": "m",
                    "fields": {"value_a": rng(prev), "value_b": rng(cur)}}))
            elif start - end > gap_tol:
                out.append(Mismatch("K06", cur.entity_id, facts, {
                    "template": "K06_gap", "difference": round(start - end, 3), "unit": "m",
                    "fields": {"value_a": rng(prev), "value_b": rng(cur)}}))
    return out
