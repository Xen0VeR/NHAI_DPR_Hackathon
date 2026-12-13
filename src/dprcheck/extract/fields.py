"""Which parser reads which schema field."""
from __future__ import annotations

from dprcheck.extract import parsers as P

LENGTH_FIELDS = {"total_length_m", "deck_width_m", "carriageway_width_m", "section_length_m"}
CHAINAGE_FIELDS = {"chainage_m", "from_chainage_m", "to_chainage_m"}
NUMBER_FIELDS = {"quantity", "rate", "amount", "amount_scaled"}
TEXT_FIELDS = {"remarks", "structure_no", "item_no", "description", "unit", "drawing_no", "title", "revision",
               "label", "type_text", "tcs_type"}


def parse_field(field: str, text: str, header: str, cfg) -> P.Parsed:
    if field in CHAINAGE_FIELDS:
        return P.parse_chainage(text)
    if field == "chainage_range":
        return P.parse_chainage_range(text)
    if field == "structure_type":
        return P.parse_structure_type(text, cfg.structure_alias_map())
    if field == "span_arrangement":
        return P.parse_span_arrangement(text)
    if field in LENGTH_FIELDS:
        return P.parse_length(text, default_unit=P.unit_from_header(header) or "m",
                              per_unit=field in ("deck_width_m", "carriageway_width_m"))
    if field == "lane_configuration":
        return P.parse_lane_configuration(text, cfg.vocabulary.get("lane_words") or {})
    if field in NUMBER_FIELDS:
        return P.parse_number(text)
    if field == "count":
        return P.parse_count(text)
    return P.parse_text(text)


def parse_share(field: str, cells: list[str], header: str, cfg) -> float | None:
    """Share of the non empty cells that the field's parser reads. None when all are empty."""
    vals = [c for c in cells if not P.is_empty(c)]
    if not vals:
        return None
    return sum(1 for c in vals if parse_field(field, c, header, cfg).ok) / len(vals)
