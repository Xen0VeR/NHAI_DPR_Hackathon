"""Stage 3, step 1: table class (build spec section 6.5).

Title keywords are used first, then the header row. The mapper model is asked
a single choice question when neither decides.

A class is accepted only when the table carries the columns that the class
needs and when the cells of those columns can be read (the *signature*). A
table that does not pass is class "other" and produces no record. This keeps
the many tables of a report that only look like a schedule (soil tests,
intersections, traffic counts) out of the checks.

A table about the existing asset is not classified: the checks compare what is
proposed, and an inventory of existing structures is a different list.
"""
from __future__ import annotations

from dprcheck.config import norm_key
from dprcheck.extract import parsers as P
from dprcheck.extract.columns import map_columns
from dprcheck.extract.fields import parse_share
from dprcheck.gate.calibrate import apply_temperature
from dprcheck.models import question_from_config

KIND_OF_CLASS = {
    "structure_schedule": "structure",
    "section_schedule": "section",
    "boq": "boq_item",
    "summary_count": "summary_count",
    "drawing_list": "drawing",
    "title_block": "drawing",
}
ORDER = ["structure_schedule", "section_schedule", "summary_count", "boq", "drawing_list"]


def _has(text: str, word: str) -> bool:
    return f" {norm_key(word)} " in f" {text} "


def class_by_caption(caption: str | None, cfg) -> tuple[str, str] | None:
    if not caption:
        return None
    cap = norm_key(caption)
    best = None
    for cls, spec in (cfg.vocabulary.get("table_classes") or {}).items():
        for kw in spec.get("caption", []) or []:
            if _has(cap, kw) and (best is None or len(kw) > len(best[1])):
                best = (cls, kw)
    return best


def caption_is_existing(caption: str | None, cfg) -> bool:
    """A caption about the existing asset ("Summary of Existing Structures")."""
    if not caption:
        return False
    words = set(norm_key(caption).split())
    proposal = set(cfg.vocabulary.get("header_modifiers") or []) | set(cfg.vocabulary.get("proposal_words") or [])
    return bool(words & set(cfg.vocabulary.get("existing_words") or [])) and not (words & proposal)


def caption_names_structures(caption: str | None, cfg) -> bool:
    """The caption names a structure type or a general word for structures."""
    if not caption:
        return False
    cap = norm_key(caption)
    if any(_has(cap, w) for w in (cfg.vocabulary.get("structure_words") or [])):
        return True
    return any(_has(cap, a) for a in cfg.structure_alias_map())


def signature(kind: str, mapping: list[dict], samples: list[list[str]], caption: str | None, cfg) -> tuple[bool, str]:
    """Does the table carry the columns of this kind, and can their cells be read?"""
    min_share = float(cfg.settings["extract"].get("min_parse_share", 0.5))
    col = {m["field"]: m for m in mapping if m["field"]}

    def share(field: str) -> float:
        m = col[field]
        s = parse_share(field, [r[m["col"]] for r in samples if m["col"] < len(r)], m["header"], cfg)
        return 1.0 if s is None else s

    if kind == "structure":
        if "chainage_m" not in col:
            return False, "no chainage column"
        ch = col["chainage_m"]
        cells = [r[ch["col"]] for r in samples if ch["col"] < len(r) and not P.is_empty(r[ch["col"]])]
        ok = sum(1 for c in cells if P.parse_chainage(c).ok or P.parse_chainage_range(c).ok)
        if cells and ok / len(cells) < min_share:
            return False, "chainage cells cannot be read"
        named = caption_names_structures(caption, cfg)
        if "span_arrangement" in col and (named or share("span_arrangement") >= min_share):
            return True, "chainage and span"
        if "structure_type" in col and share("structure_type") >= min_share:
            return True, "chainage and structure type"
        if named and ({"total_length_m", "deck_width_m", "structure_type"} & set(col)):
            return True, "caption names structures"
        return False, "no span or structure type column"
    if kind == "section":
        if not ({"from_chainage_m", "to_chainage_m"} <= set(col) or "chainage_range" in col):
            return False, "no chainage range"
        if not ({"lane_configuration", "carriageway_width_m", "tcs_type"} & set(col)):
            return False, "no lane, width or cross section type column"
        key = "chainage_range" if "chainage_range" in col else "from_chainage_m"
        if share(key) < min_share:
            return False, "chainage cells cannot be read"
        return True, "range and lane, width or cross section type"
    if kind == "summary_count":
        if not {"structure_type", "count"} <= set(col):
            return False, "no type and count columns"
        if any("chainage" in norm_key(m["header"]) for m in mapping):
            return False, "a chainage column: this is a list, not a summary"
        if share("structure_type") < min_share or share("count") < min_share:
            return False, "types or counts cannot be read"
        return True, "type and count"
    if kind == "boq_item":
        if not {"description", "amount"} <= set(col):
            return False, "no description and amount columns"
        if share("amount") < min_share:
            return False, "amounts cannot be read"
        return True, "description and amount"
    if kind == "drawing":
        return ({"drawing_no", "title"} <= set(col)), "drawing number and title"
    return False, "unknown kind"


def classify_and_map(caption: str | None, header: list[str], samples: list[list[str]], cfg,
                     mapper=None) -> tuple[str, dict, list[dict]]:
    """Return (table class, how it was decided, column mapping)."""
    if caption_is_existing(caption, cfg):
        return "other", {"method": "existing", "note": "table about the existing asset"}, []
    cap_hit = class_by_caption(caption, cfg)
    passed: dict[str, tuple[list[dict], str]] = {}
    for cls in ORDER:
        kind = KIND_OF_CLASS[cls]
        mapping = map_columns(header, samples, kind, cfg, fallbacks=False)
        ok, why = signature(kind, mapping, samples, caption, cfg)
        if ok:
            passed[cls] = (mapping, why)
    chosen, how = None, {}
    if cap_hit and cap_hit[0] in passed:
        chosen, how = cap_hit[0], {"method": "caption", "keyword": cap_hit[1], "signature": passed[cap_hit[0]][1]}
    elif passed:
        chosen = next(c for c in ORDER if c in passed)
        how = {"method": "header", "signature": passed[chosen][1]}
    elif cap_hit:
        chosen, how = cap_hit[0], {"method": "caption", "keyword": cap_hit[1]}
    elif mapper is not None and sum(1 for h in header if h) >= 3:
        q = question_from_config(cfg, "table_class")
        try:
            d = mapper.decide({"caption": caption or "", "header": [h for h in header if h][:20]}, [q])[0]
        except Exception as e:
            return "other", {"method": "none", "error": f"{type(e).__name__}: {e}"}, []
        conf = float(apply_temperature(d.probs, cfg.temperature("table_class")).get(d.answer, d.confidence))
        how = {"method": mapper.name, "decision": d.to_dict(), "confidence": conf}
        if d.abstain or d.answer not in KIND_OF_CLASS or \
                conf < float(cfg.settings["extract"]["column_min_confidence"]):
            how["rejected"] = True
            return "other", how, []
        chosen = d.answer
    if chosen is None:
        return "other", {"method": "none"}, []
    # full mapping for the chosen class (model or fuzzy for headers the alias table does not know)
    kind = KIND_OF_CLASS[chosen]
    mapping = map_columns(header, samples, kind, cfg, judge=mapper, fallbacks=True)
    ok, why = signature(kind, mapping, samples, caption, cfg)
    if not ok:
        how.update(rejected=True, note=f"signature failed: {why}", candidate=chosen)
        return "other", how, mapping
    how["signature"] = why
    return chosen, how, mapping


def classify_table(caption: str | None, header: list[str], cfg, judge=None) -> tuple[str, dict]:
    """Class only (kept for callers that have no rows at hand)."""
    cls, how, _ = classify_and_map(caption, header, [], cfg, mapper=judge)
    return cls, how
