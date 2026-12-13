"""Stage 5, step 1: blocking in code (build spec section 6.7).

Two structure records are candidates when they come from different tables and
their chainages differ by less than the blocking tolerance.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from dprcheck.extract import parsers as P


@dataclass
class StructRef:
    """The part of a structure or drawing record that the matcher needs."""
    record_id: int
    table_id: int | None
    doc_id: int
    doc_role: str | None
    kind: str
    chainage_m: float | None
    structure_type: str | None
    type_text: str | None
    span: list[dict] | None
    span_text: str | None
    total_length_m: float | None
    deck_width_m: float | None
    title: str | None
    remarks: str | None

    def state(self, type_label: str | None) -> dict[str, Any]:
        """Short JSON state for the same-structure question."""
        out: dict[str, Any] = {"document": self.doc_role or "other"}
        if self.chainage_m is not None:
            out["chainage"] = P.format_chainage(self.chainage_m)
        if self.type_text or type_label:
            out["structure_type"] = self.type_text or type_label
        if self.span_text:
            out["span_arrangement"] = self.span_text
        if self.total_length_m is not None:
            out["total_length_m"] = self.total_length_m
        if self.deck_width_m is not None:
            out["deck_width_m"] = self.deck_width_m
        if self.title:
            out["drawing_title"] = self.title
        return out

    def fuzzy_fields(self, type_label: str | None) -> dict[str, str]:
        return {"structure_type_text": (type_label or self.type_text or ""),
                "span_arrangement_text": P.format_spans(self.span) if self.span else (self.span_text or "")}


def struct_ref(rec) -> StructRef:
    f = rec.facts
    return StructRef(
        record_id=rec.record_id, table_id=rec.table_id, doc_id=rec.doc_id, doc_role=rec.doc_role,
        kind=rec.kind, chainage_m=rec.value("chainage_m"), structure_type=rec.value("structure_type"),
        type_text=f["structure_type"].raw_text if "structure_type" in f and rec.kind == "structure" else None,
        span=rec.value("span_arrangement"),
        span_text=f["span_arrangement"].raw_text if "span_arrangement" in f else None,
        total_length_m=rec.value("total_length_m"), deck_width_m=rec.value("deck_width_m"),
        title=f["title"].raw_text if "title" in f else None,
        remarks=f["remarks"].raw_text if "remarks" in f else None)


def candidate_pairs(refs: list[StructRef], block_tol_m: float) -> list[tuple[StructRef, StructRef]]:
    """All pairs from different tables whose chainages differ by less than the tolerance."""
    with_ch = sorted((r for r in refs if r.chainage_m is not None), key=lambda r: r.chainage_m)
    pairs = []
    for i, a in enumerate(with_ch):
        for b in with_ch[i + 1:]:
            if b.chainage_m - a.chainage_m >= block_tol_m:
                break
            if a.table_id is not None and a.table_id == b.table_id:
                continue
            pairs.append((a, b))
    return pairs


# ----------------------------------------------------------------------------- counterpart tables

def caption_title(caption: str | None) -> str:
    """The caption without its number: 'Table 0-10: Proposal for Subway' -> 'proposal for subway'."""
    import re
    from dprcheck.config import norm_key
    if not caption:
        return ""
    t = re.sub(r"^\s*(table|annexure|annex|schedule|appendix|statement)\s*[-:.]?\s*(no\.?\s*)?"
               r"[A-Za-z]{0,3}[-.]?\d+(?:[.\-]\d+)*(?:\.?[A-Za-z]\b)?\s*[:.\-]?\s*", "", caption, flags=re.I)
    t = re.sub(r"\(?\bcont(?:d|inued)\b\.?\)?", " ", t, flags=re.I)
    return norm_key(t)


BY_TITLE: set[tuple[int, int]] = set()     # pairs linked by an equal numbered caption (filled by counterpart_tables)


def linked_by_title(ta: int, tb: int) -> bool:
    return (min(ta, tb), max(ta, tb)) in BY_TITLE


def _title_key(caption: str | None) -> str:
    """Title for comparison: number removed, plural endings ignored."""
    words = [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in caption_title(caption).split()]
    return " ".join(words)


def counterpart_tables(store, share: float = 0.6, tol_m: float = 10.0) -> dict[int, set[int]]:
    """Tables that print the same list twice. Returns table_id -> its counterparts.

    A report often prints a table in its executive summary and again in a later
    chapter. Such tables must agree row for row. Two tables of the same class are
    counterparts when

      * they carry the same title (table number and plural endings ignored), or
      * they are structure or road section tables and most of their chainages coincide: at least
        ``share`` of the rows of the longer table have a row of the other table
        within ``tol_m`` metres. This finds a list that is repeated under another
        caption or without one.
    """
    rows = store.q("SELECT table_id, doc_id, table_class, caption, table_ref FROM raw_table "
                   "WHERE table_class IN ('structure_schedule', 'section_schedule', 'summary_count', 'boq')")
    import re
    numbered = re.compile(r"^\s*(table|annexure|annex|appendix|statement)\b", re.I)
    # a title links two tables only when it is a numbered caption; a bare title line such as
    # "Minor Bridge" stands above different lists in different sections
    items = [(r["table_id"], r["table_class"], _title_key(r["caption"]) if numbered.match(r["caption"] or "") else "")
             for r in rows]
    out: dict[int, set[int]] = {}
    BY_TITLE.clear()

    def link(ta: int, tb: int, how: str = "title") -> None:
        out.setdefault(ta, set()).add(tb)
        out.setdefault(tb, set()).add(ta)
        if how == "title":
            BY_TITLE.add((min(ta, tb), max(ta, tb)))

    for i, (ta, ca, na) in enumerate(items):
        if len(na.split()) < 2:
            continue
        for tb, cb, nb in items[i + 1:]:
            if ca == cb and na == nb:      # equal titles only: "major bridge" and "minor bridge" differ
                link(ta, tb)
    # the same chainages: structure lists by their chainage, section lists by their start chainage
    for kind, attribute in (("structure", "chainage_m"), ("section", "from_chainage_m")):
        chain: dict[int, list[float]] = {}
        for r in store.q("SELECT r.table_id, f.value_norm FROM fact f JOIN record r USING(record_id) "
                         "WHERE r.kind = ? AND f.attribute = ? AND f.parsed_ok = 1", (kind, attribute)):
            chain.setdefault(r["table_id"], []).append(float(r["value_norm"]))
        ids = sorted(chain)
        for i, ta in enumerate(ids):
            for tb in ids[i + 1:]:
                a, b = (chain[ta], chain[tb]) if len(chain[ta]) <= len(chain[tb]) else (chain[tb], chain[ta])
                if len(a) < 2:
                    continue
                bs = sorted(b)
                hits = sum(1 for x in a if _near(bs, x, tol_m))
                if hits / max(len(a), len(b)) >= share:      # most rows of both tables, not of the shorter one
                    link(ta, tb, "content")
    return out


def _near(sorted_values: list[float], x: float, tol: float) -> bool:
    import bisect
    i = bisect.bisect_left(sorted_values, x - tol)
    return i < len(sorted_values) and sorted_values[i] <= x + tol
