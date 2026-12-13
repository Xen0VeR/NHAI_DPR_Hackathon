"""Consistency rules C01 to C05 (build spec section 9). Mandatory.

Each compares the normalised values of one matched entity in two documents.
The raw mismatches go to the mismatch judge before they become findings.
"""
from __future__ import annotations

from dprcheck.config import norm_key
from dprcheck.extract import parsers as P
from dprcheck.rules.base import Ctx, Mismatch, lead_and_others, rule


@rule("C01", "consistency")
def structure_type_differs(ctx: Ctx) -> list[Mismatch]:
    out = []
    for eid, members in ctx.entities("structure").items():
        got = lead_and_others(members, "structure_type")
        if not got:
            continue
        lead, _, others = got
        for _, f in others:
            if f.value != lead.value:
                out.append(Mismatch("C01", eid, [lead.fact_id, f.fact_id],
                                    {"attribute": "structure_type", "needs_judge": True,
                                     "values": [lead.value, f.value]}))
    return out


@rule("C02", "consistency")
def span_arrangement_differs(ctx: Ctx) -> list[Mismatch]:
    out = []
    for eid, members in ctx.entities("structure").items():
        got = lead_and_others(members, "span_arrangement")
        if not got:
            continue
        lead, _, others = got
        for _, f in others:
            if not P.spans_equal(lead.value, f.value):
                out.append(Mismatch("C02", eid, [lead.fact_id, f.fact_id],
                                    {"attribute": "span_arrangement", "needs_judge": True,
                                     "values": [P.format_spans(lead.value), P.format_spans(f.value)]}))
    return out


@rule("C03", "consistency")
def length_or_width_differs(ctx: Ctx) -> list[Mismatch]:
    out = []
    for attribute, tol_name in (("total_length_m", "length_m"), ("deck_width_m", "width_m")):
        tol = float(ctx.tol(tol_name, 0.05))
        for eid, members in ctx.entities("structure").items():
            got = lead_and_others(members, attribute)
            if not got:
                continue
            lead, _, others = got
            for _, f in others:
                diff = abs(float(lead.value) - float(f.value))
                if diff > tol + 1e-9:
                    out.append(Mismatch("C03", eid, [lead.fact_id, f.fact_id],
                                        {"attribute": attribute, "needs_judge": True,
                                         "values": [lead.value, f.value], "difference": round(diff, 4),
                                         "tolerance": tol, "unit": "m"}))
    return out


@rule("C04", "consistency")
def chainage_differs(ctx: Ctx) -> list[Mismatch]:
    tol = float(ctx.tol("chainage_report_m", 5))
    out = []
    for eid, members in ctx.entities("structure").items():
        got = lead_and_others(members, "chainage_m")
        if not got:
            continue
        lead, _, others = got
        for _, f in others:
            diff = abs(float(lead.value) - float(f.value))
            if diff > tol + 1e-9:
                out.append(Mismatch("C04", eid, [lead.fact_id, f.fact_id],
                                    {"attribute": "chainage_m", "needs_judge": True,
                                     "values": [lead.value, f.value], "difference": round(diff, 3),
                                     "tolerance": tol, "unit": "m"}))
    return out


@rule("C05", "consistency")
def lane_or_carriageway_differs(ctx: Ctx) -> list[Mismatch]:
    min_overlap = float(ctx.tol("section_min_overlap_m", 1))
    wtol = float(ctx.tol("width_m", 0.05))
    recs = [r for r in ctx.records("section")
            if r.value("from_chainage_m") is not None and r.value("to_chainage_m") is not None]
    recs.sort(key=lambda r: (0 if r.doc_role in ctx.schedule_roles else 1, r.doc_id, r.record_id))
    stated = ctx.schedule_roles | ctx.reference_roles
    out = []
    for i, a in enumerate(recs):
        a0, a1 = sorted((a.value("from_chainage_m"), a.value("to_chainage_m")))
        for b in recs[i + 1:]:
            if a.table_id == b.table_id:
                continue
            if a.doc_id != b.doc_id and not (a.doc_role in stated and b.doc_role in stated):
                continue     # between documents: technical schedules and reports only
            if a.doc_id == b.doc_id and (a.entity_id is None or a.entity_id != b.entity_id):
                # Inside one document only the matched rows of two tables with the same title are
                # compared. Other overlapping rows belong to different roads or carriageways.
                continue
            b0, b1 = sorted((b.value("from_chainage_m"), b.value("to_chainage_m")))
            lo, hi = max(a0, b0), min(a1, b1)
            if hi - lo < min_overlap:
                continue
            overlap = f"{P.format_chainage(lo)} to {P.format_chainage(hi)}"
            fa, fb = a.fact("lane_configuration"), b.fact("lane_configuration")
            if fa and fb and fa.parsed_ok and fb.parsed_ok and fa.value != fb.value:
                out.append(Mismatch("C05", a.entity_id, [fa.fact_id, fb.fact_id],
                                    {"attribute": "lane_configuration", "needs_judge": True,
                                     "values": [fa.value, fb.value], "fields": {"overlap": overlap},
                                     "overlap_m": [lo, hi]}))
            fa, fb = a.fact("tcs_type"), b.fact("tcs_type")
            if fa and fb and a.entity_id is not None and a.entity_id == b.entity_id and \
                    norm_key(str(fa.value)) != norm_key(str(fb.value)):
                # the cross section type of one matched section, printed in two tables
                out.append(Mismatch("C05", a.entity_id, [fa.fact_id, fb.fact_id],
                                    {"attribute": "tcs_type", "needs_judge": True,
                                     "values": [fa.value, fb.value], "fields": {"overlap": overlap},
                                     "overlap_m": [lo, hi]}))
            fa, fb = a.fact("carriageway_width_m"), b.fact("carriageway_width_m")
            if fa and fb and fa.parsed_ok and fb.parsed_ok:
                diff = abs(float(fa.value) - float(fb.value))
                if diff > wtol + 1e-9:
                    out.append(Mismatch("C05", a.entity_id, [fa.fact_id, fb.fact_id],
                                        {"attribute": "carriageway_width_m", "needs_judge": True,
                                         "values": [fa.value, fb.value], "difference": round(diff, 4),
                                         "tolerance": wtol, "unit": "m", "fields": {"overlap": overlap},
                                         "overlap_m": [lo, hi]}))
    return out


@rule("C06", "consistency")
def boq_amount_differs(ctx: Ctx) -> list[Mismatch]:
    """Added to the catalogue: the amount of one BOQ item differs between two tables.

    The items are matched by item number and description across documents and
    across counterpart tables (an abstract of cost printed in the executive
    summary and again in the cost chapter).
    """
    rel = float(ctx.tol("amount_relative", 0.001))
    out = []
    for eid, members in ctx.entities("boq_item").items():
        got = lead_and_others(members, "amount")
        if not got:
            continue
        lead, lead_rec, others = got
        for rec, f in others:
            a, b = float(lead.value), float(f.value)
            if abs(a - b) > rel * max(abs(a), abs(b), 1e-9) + 1e-9:
                out.append(Mismatch("C06", eid, [lead.fact_id, f.fact_id],
                                    {"attribute": "amount", "needs_judge": True, "values": [a, b],
                                     "difference": round(abs(a - b), 2), "tolerance": rel,
                                     "fields": {"item_no": lead_rec.value("item_no") or rec.value("item_no") or "?",
                                                "description": (lead_rec.fact("description").raw_text
                                                                if lead_rec.fact("description") else "")}}))
    return out
