"""Arithmetic rules A01 to A04 (build spec section 9). Stretch.

These mismatches skip the judge and become findings directly.
"""
from __future__ import annotations

import re
from collections import Counter

from dprcheck.config import norm_key
from dprcheck.extract import parsers as P
from dprcheck.rules.base import Ctx, Mismatch, rule


def _beyond(a: float, b: float, rel: float) -> bool:
    return abs(a - b) > rel * max(abs(a), abs(b), 1e-9) + 1e-9


_ADDENDS = re.compile(r"\(\s*([A-Za-z0-9]{1,4}(?:\s*\+\s*[A-Za-z0-9]{1,4})+)\s*\)")


def _named_addends(label: str, rec, recs: list) -> tuple[list[str], float] | None:
    """Rows named in a total's label, "(B+C+D+E)" or "(1+2)": their numbers and the sum of their amounts.

    Each name is looked up as the item number of the nearest row above the total. None when the
    label names no rows or one of them is not found.
    """
    m = _ADDENDS.search(label or "")
    if not m:
        return None
    names = [n.strip().lower() for n in m.group(1).split("+")]
    above = [x for x in recs if (x.row_no or 0) < (rec.row_no or 0)]
    total, found = 0.0, []
    for name in names:
        hit = None
        for x in reversed(above):
            no = re.sub(r"[^a-z0-9]", "", str(x.value("item_no") or "").lower())
            f = x.fact("amount")
            if no == name and f is not None and f.parsed_ok:
                hit = x
                break
        if hit is None:
            return None
        total += float(hit.fact("amount").value)
        found.append(str(hit.value("item_no")))
    return found, total


def _money(v: float) -> str:
    return f"{v:,.2f}"


def _scales(unit: str | None) -> set[float]:
    """Scale words noted with an amount: 'header x1e+07; label x1' -> {1e7}."""
    out = set()
    for part in (unit or "").split(";"):
        try:
            out.add(float(part.split("x")[-1]))
        except ValueError:
            pass
    return out - {1.0}


@rule("A01", "arithmetic")
def quantity_times_rate(ctx: Ctx) -> list[Mismatch]:
    rel = float(ctx.tol("amount_relative", 0.001))
    out = []
    for r in ctx.records("boq_item"):
        if r.row_role != "item":
            continue
        q, rate, amt = r.fact("quantity"), r.fact("rate"), r.fact("amount")
        if not (q and rate and amt and q.parsed_ok and rate.parsed_ok and amt.parsed_ok):
            continue
        expected = float(q.value) * float(rate.value)
        if _beyond(expected, float(amt.value), rel):
            out.append(Mismatch("A01", r.entity_id, [amt.fact_id, q.fact_id, rate.fact_id], {
                "attribute": "amount", "values": [float(amt.value), expected],
                "difference": round(abs(expected - float(amt.value)), 2), "tolerance": rel,
                "fields": {"item_no": r.value("item_no") or "?", "row_no": r.row_no,
                           "quantity": f"{float(q.value):,.3f}".rstrip("0").rstrip("."),
                           "rate": _money(float(rate.value)), "expected": _money(expected),
                           "value_a": _money(float(amt.value)),
                           "difference": _money(abs(expected - float(amt.value)))}}))
    return out


SKIP_TOTAL = ("per km", "per kilometre", "per kilometer", "percent", "%", "rate per", "per sqm", "per cum",
              "total area", "total length", "total quantity", "total qty", "total nos")     # not sums of money
FORMULA = re.compile(r"@|%|\bgst\b|\d\s*[=+x]\s*\d", re.I)


@rule("A02", "arithmetic")
def subtotal_differs(ctx: Ctx) -> list[Mismatch]:
    """A subtotal or total against the sum of its items.

    Cost abstracts are often nested: bills, then a line that adds them, then a
    total of such lines. A line whose amount equals the sum of the items above it
    is taken as a subtotal even when its label does not say so. A row that is
    labelled as a total is then accepted when it equals one of the plain readings:
    the items since the last subtotal, the subtotals since the last total, both
    together, or every item above it. Only a total that fits none of them is
    reported. In a nested table the finding goes to review, because the
    structure of the table is inferred.
    """
    rel = float(ctx.tol("amount_relative", 0.001))
    by_table: dict[int, list] = {}
    for r in ctx.records("boq_item"):
        by_table.setdefault(r.table_id, []).append(r)
    out = []
    for recs in by_table.values():
        recs.sort(key=lambda r: (r.row_no or 0, r.record_id))
        pending: list[float] = []        # items since the last subtotal
        subtotals: list[float] = []      # subtotals since the last total
        all_items: list[float] = []
        nested = False
        formula = False                  # a line since the last total is computed from other lines
        for r in recs:
            amt = r.fact("amount")
            if not (amt and amt.parsed_ok):
                continue
            value = float(amt.value)
            label = r.fact("description").raw_text if r.fact("description") else (r.row_role or "")
            if r.row_role == "item":
                if FORMULA.search(label):
                    formula = True
                if len(pending) >= 2 and not _beyond(sum(pending), value, rel):
                    subtotals.append(value)       # an unlabelled subtotal: it adds the items above it
                    pending, nested = [], True
                else:
                    pending.append(value)
                    all_items.append(value)
                continue
            if any(w in label.lower() for w in SKIP_TOTAL):
                continue                          # a rate per km or a percentage, not a sum
            named = _named_addends(label, r, recs)
            if named is not None:
                # the label names the rows it adds: check exactly that
                refs, total = named
                scales = {1.0} | {s for s in _scales(amt.unit) for s in (s, 1.0 / s)}
                if all(_beyond(total, value * s, rel) for s in scales):
                    out.append(Mismatch("A02", None, [amt.fact_id], {
                        "template": "A02_named", "attribute": "amount", "values": [value, total],
                        "difference": round(abs(total - value), 2), "tolerance": rel,
                        "review_reason": "the rows are taken from the label of the total",
                        "fields": {"label": label, "row_no": r.row_no, "refs": ", ".join(refs),
                                   "expected": _money(total), "value_a": _money(value),
                                   "difference": _money(abs(total - value))}}))
                subtotals, pending, formula = [], [], False
                continue
            if formula:
                # lines such as "GST @ 18% on 6" are computed from other lines: this total is
                # not a plain sum of the rows above it, so it is not checked
                subtotals, pending, formula = [], [], False
                continue
            candidates = {}
            if pending:
                candidates["the items since the last subtotal"] = (sum(pending), len(pending))
            if subtotals:
                candidates["the subtotals above it"] = (sum(subtotals), len(subtotals))
            if pending and subtotals:
                candidates["the subtotals and the items after them"] = (sum(subtotals) + sum(pending),
                                                                        len(subtotals) + len(pending))
            if all_items:
                candidates["all items above it"] = (sum(all_items), len(all_items))
            # a total printed in crores or lakhs under items printed in rupees, or the reverse
            scales = {1.0} | {s for s in _scales(amt.unit) for s in (s, 1.0 / s)}
            if candidates and all(_beyond(v, value * s, rel) for v, _ in candidates.values() for s in scales):
                name, (expected, n) = min(candidates.items(), key=lambda kv: abs(kv[1][0] - value))
                detail = {"attribute": "amount", "values": [value, expected],
                          "difference": round(abs(expected - value), 2), "tolerance": rel,
                          "fields": {"label": label, "row_no": r.row_no, "n_items": n, "summed": name,
                                     "expected": _money(expected), "value_a": _money(value),
                                     "difference": _money(abs(expected - value))}}
                if nested or len(candidates) > 1 and len({round(v, 2) for v, _ in candidates.values()}) > 1:
                    detail["review_reason"] = "the table is nested: which rows the total adds is inferred"
                out.append(Mismatch("A02", None, [amt.fact_id], detail))
            if r.row_role == "subtotal":
                subtotals.append(value)
                pending = []
            else:
                subtotals, pending = [], []          # the rows after a total start a new block
    return out


@rule("A03", "arithmetic")
def duplicate_items(ctx: Ctx) -> list[Mismatch]:
    groups: dict[tuple, list] = {}
    for r in ctx.records("boq_item"):
        if r.row_role != "item":
            continue
        d, u = r.fact("description"), r.fact("unit")
        if not (d and u):
            continue
        # inside one table: the same abstract printed in two chapters is not a duplicate
        # every word of the description counts, also those in brackets
        full = " ".join(re.sub(r"[^a-z0-9]+", " ", str(d.raw_text).lower()).split())
        groups.setdefault((r.table_id, full, norm_key(u.raw_text)), []).append(r)
    out = []
    for recs in groups.values():
        first = recs[0]
        for other in recs[1:]:
            out.append(Mismatch("A03", first.entity_id,
                                [first.fact("description").fact_id, other.fact("description").fact_id], {
                "attribute": "description",
                "fields": {"item_no": first.value("item_no") or "?", "item_no_b": other.value("item_no") or "?",
                           "description": first.fact("description").raw_text,
                           "unit": first.fact("unit").raw_text,
                           "row_no": first.row_no, "row_no_b": other.row_no}}))
    return out


@rule("A04", "arithmetic")
def boq_structure_count(ctx: Ctx) -> list[Mismatch]:
    """A BOQ item that counts structures of one type against the rows of the schedules."""
    count_units = {norm_key(u) for u in (ctx.cfg.vocabulary.get("count_units") or [])}
    alias = ctx.cfg.structure_alias_map()
    listed: dict[int, Counter] = {}
    names: dict[int, str] = {}
    refs: dict[int, set] = {}
    for r in ctx.records("structure"):
        if r.doc_role not in ctx.schedule_roles:
            continue
        names[r.doc_id] = r.doc_name
        listed.setdefault(r.doc_id, Counter())
        refs.setdefault(r.doc_id, set()).add(r.table_ref or "")
        if r.value("structure_type"):
            listed[r.doc_id][r.value("structure_type")] += 1
    if not listed:
        return []
    out = []
    for r in ctx.records("boq_item"):
        if r.row_role != "item":
            continue
        d, u, q = r.fact("description"), r.fact("unit"), r.fact("quantity")
        if not (d and u and q and q.parsed_ok) or norm_key(u.raw_text) not in count_units:
            continue
        stype = P.find_structure_type(d.raw_text, alias)
        if not stype or abs(float(q.value) - round(float(q.value))) > 1e-9:
            continue
        for doc_id, counter in listed.items():
            n = counter.get(stype, 0)
            if n != int(round(float(q.value))):
                out.append(Mismatch("A04", r.entity_id, [q.fact_id, d.fact_id], {
                    **({"review_reason": "no row of this type was found in the schedule tables that were read"}
                       if n == 0 else {}),
                    "attribute": "quantity", "values": [int(round(float(q.value))), n], "type": stype,
                    "fields": {"item_no": r.value("item_no") or "?", "row_no": r.row_no,
                               "count_stated": int(round(float(q.value))), "count_listed": n,
                               "structure_type": ctx.cfg.structure_label(stype),
                               "doc_b": names[doc_id],
                               "ref_b": ", ".join(sorted(x for x in refs[doc_id] if x)[:6])}}))
    return out


@rule("A05", "arithmetic")
def section_length_differs(ctx: Ctx) -> list[Mismatch]:
    """Added to the catalogue: the length printed for a road section against its chainage range."""
    tol = float(ctx.tol("section_length_m", 1.0))
    out = []
    for r in ctx.records("section"):
        ff, ft, fl = r.fact("from_chainage_m"), r.fact("to_chainage_m"), r.fact("section_length_m")
        if not (ff and ft and fl and ff.parsed_ok and ft.parsed_ok and fl.parsed_ok):
            continue
        expected = abs(float(ft.value) - float(ff.value))
        diff = abs(expected - float(fl.value))
        if diff > tol + 1e-9:
            out.append(Mismatch("A05", r.entity_id, [fl.fact_id, ff.fact_id, ft.fact_id], {
                "attribute": "section_length_m", "values": [float(fl.value), expected],
                "difference": round(diff, 3), "tolerance": tol, "unit": "m",
                "fields": {"row_no": r.row_no, "expected": f"{expected:g} m",
                           "range": f"{P.format_chainage(float(ff.value))} to {P.format_chainage(float(ft.value))}"}}))
    return out


@rule("A06", "arithmetic")
def amount_in_two_units(ctx: Ctx) -> list[Mismatch]:
    """Added to the catalogue: one row prints its amount in rupees and again in crores or lakhs."""
    out = []
    for r in ctx.records("boq_item"):
        fa, fs = r.fact("amount"), r.fact("amount_scaled")
        if not (fa and fs and fa.parsed_ok and fs.parsed_ok):
            continue
        scale = next(iter(_scales(fs.unit)), None)
        if not scale:
            continue
        decimals = P.decimals_in(fs.raw_text) or 0
        half_step = 0.5 * scale * 10.0 ** -decimals            # rounding of the printed crore figure
        diff = abs(float(fa.value) - float(fs.value) * scale)
        rel = float(ctx.tol("amount_relative", 0.001))
        # beyond the rounding of the printed figure, and beyond the amount tolerance: a total in
        # crores is often the sum of rounded lines and may differ in its last digit
        if diff > half_step * 1.02 + 1e-6 and diff > rel * abs(float(fa.value)):
            unit = "crore" if scale == 1e7 else "lakh"
            label = r.fact("description").raw_text if r.fact("description") else ""
            out.append(Mismatch("A06", r.entity_id, [fa.fact_id, fs.fact_id], {
                "attribute": "amount", "values": [float(fa.value), float(fs.value) * scale],
                "difference": round(diff, 2),
                "fields": {"row_no": r.row_no, "label": label, "unit_word": unit,
                           "expected": f"{float(fa.value) / scale:.{decimals}f}",
                           "item_no": r.value("item_no") or ""}}))
    return out
