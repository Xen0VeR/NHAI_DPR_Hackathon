"""Stage 3, step 2: column header -> schema field (build spec section 6.5).

The alias table of the vocabulary file is looked up first. For a header that
is not found, the mapper model answers one single choice question whose
options are the schema fields plus "none". An accepted mapping goes to the
alias cache. Without the model the fallback is a fuzzy match on the alias table.

Headers of real reports are matched a little more freely, always against the
alias table and never by guessing a meaning:

  * modifier words are ignored      "Proposed Span Arrangement", "Design Chainage"
  * "<chainage alias> of ..."       "Chainage of Main Carriageway"
  * spaces are ignored              "Design chainag e (Km)" (broken by a line wrap)
  * a cut off header is completed   "Proposed Span Arrange" -> span arrangement
  * a column about the existing asset maps to no field: the checks compare the
    proposal, and an existing value must never be compared with a proposed one
"""
from __future__ import annotations

from rapidfuzz import fuzz, process

from dprcheck.config import norm_key
from dprcheck.extract.fields import TEXT_FIELDS, parse_share
from dprcheck.gate.calibrate import apply_temperature
from dprcheck.models import question_from_config


def _alias_rank(cfg, kind: str) -> dict[str, int]:
    rank = {}
    for aliases in ((cfg.vocabulary.get("header_aliases") or {}).get(kind) or {}).values():
        for i, a in enumerate(aliases or []):
            rank.setdefault(norm_key(a), i)
    return rank


def strip_modifiers(key: str, cfg) -> str:
    mods = set(cfg.vocabulary.get("header_modifiers") or [])
    return " ".join(w for w in key.split() if w not in mods)


def is_existing(key: str, cfg) -> bool:
    words = set(key.split())
    return bool(words & set(cfg.vocabulary.get("existing_words") or []))


def lookup_alias(header: str, alias: dict[str, str], cfg, kind: str = "") -> tuple[str, str, str] | None:
    """Return (field, method, matched alias) from the alias table, or None."""
    key = norm_key(header)
    if not key:
        return None
    if is_existing(key, cfg):
        return "none", "existing", ""
    stripped = strip_modifiers(key, cfg)
    words = stripped.split()
    if len(words) > 1 and words[-1] in ("m", "mm", "km"):      # a unit left over: "Span (No. x Length)m"
        stripped = " ".join(words[:-1])
    for cand in (key, stripped):
        if cand and cand in alias:
            return alias[cand], "alias", cand
    best = None
    for cand in (key, stripped):
        for a, f in alias.items():
            if "chainage" in f and cand.startswith(a + " of ") and (best is None or len(a) > len(best)):
                best = a
    if best:
        return alias[best], "alias-prefix", best
    import re as _re
    for fld, patterns in ((cfg.vocabulary.get("header_patterns") or {}).get(kind) or {}).items():
        if any(_re.search(p, key) for p in patterns or []):
            return fld, "alias-pattern", ""
    sq = stripped.replace(" ", "")
    for mod in (cfg.vocabulary.get("header_modifiers") or []):
        if len(mod) >= 6:                 # "propose d total length" -> "totallength"
            sq = sq.replace(mod, "")
    squashed: dict[str, set] = {}
    for a, f in alias.items():
        squashed.setdefault(a.replace(" ", ""), set()).add((f, a))
    if sq in squashed and len({f for f, _ in squashed[sq]}) == 1:
        f, a = next(iter(squashed[sq]))
        return f, "alias-squashed", a
    if len(sq) >= 10:
        hits = {(f, a) for a_sq, fa in squashed.items() if a_sq.startswith(sq) for f, a in fa}
        if len({f for f, _ in hits}) == 1:
            f, a = sorted(hits)[0]
            return f, "alias-truncated", a
    return None


def map_columns(header: list[str], sample_rows: list[list[str]], kind: str, cfg, judge=None,
                fallbacks: bool = True) -> list[dict]:
    """Return one mapping per column: {col, header, field, method, confidence, decision}.

    ``fallbacks=False`` uses the alias table only (used to decide the table class).
    """
    alias = cfg.header_alias_map(kind)
    rank = _alias_rank(cfg, kind)
    fields = cfg.schema_fields(kind)
    min_conf = float(cfg.settings["extract"]["column_min_confidence"])
    fuzzy_min = float(cfg.settings["extract"]["header_fuzzy_threshold"])
    out: list[dict] = []
    for col, h in enumerate(header):
        key = norm_key(h)
        m = {"col": col, "header": h, "field": None, "method": "none", "confidence": None}
        hit = lookup_alias(h, alias, cfg, kind) if key else None
        if not key:
            m["method"] = "empty"
        elif hit:
            fld, method, matched = hit
            m.update(field=None if fld == "none" else fld, method=method, rank=rank.get(matched, 99))
        elif not fallbacks:
            pass
        elif judge is not None:
            options = {f: cfg.attribute_label(f) for f in fields}
            options["none"] = "no schema field"
            q = question_from_config(cfg, "column_field", options=options)
            samples = [r[col] for r in sample_rows if col < len(r) and r[col]][:3]
            try:
                d = judge.decide({"header": h, "samples": samples}, [q])[0]
                probs = apply_temperature(d.probs, cfg.temperature("column_field"))
                conf = float(probs.get(d.answer, d.confidence))
                m.update(method=judge.name, confidence=conf, decision=d.to_dict(), abstain=bool(d.abstain))
                if not d.abstain and conf >= min_conf and d.answer in options:
                    m["field"] = None if d.answer == "none" else d.answer
                    if conf >= float(cfg.settings["gate"]["auto_threshold"]):
                        cfg.add_alias(kind, h, d.answer)     # accepted mapping -> alias cache
                else:
                    m["rejected"] = True
            except Exception as e:
                m.update(method="none", error=f"{type(e).__name__}: {e}")
        else:
            got = process.extractOne(strip_modifiers(key, cfg), list(alias), scorer=fuzz.token_sort_ratio)
            if got and got[1] >= fuzzy_min:
                fld = alias[got[0]]
                m.update(field=None if fld == "none" else fld, method="fuzzy",
                         confidence=round(got[1] / 100.0, 3), matched_alias=got[0])
        out.append(m)
    _resolve_duplicates(out, sample_rows, kind, cfg)
    return out


def _cells(sample_rows: list[list[str]], col: int) -> list[str]:
    return [r[col] for r in sample_rows if col < len(r)]


def _resolve_duplicates(out: list[dict], sample_rows: list[list[str]], kind: str, cfg) -> None:
    """One column per field. Start and end chainage columns are told apart first."""
    by_field: dict[str, list[dict]] = {}
    for m in out:
        if m["field"]:
            by_field.setdefault(m["field"], []).append(m)

    # two chainage columns side by side are the start and the end of a range
    if kind == "section" and len(by_field.get("chainage_range", [])) >= 2 and \
            not ({"from_chainage_m", "to_chainage_m"} & set(by_field)):
        cols = by_field.pop("chainage_range")
        single = parse_share("from_chainage_m", _cells(sample_rows, cols[0]["col"]), "", cfg) or 0.0
        ranged = parse_share("chainage_range", _cells(sample_rows, cols[0]["col"]), "", cfg) or 0.0
        if single >= ranged:
            cols[0]["field"], cols[1]["field"] = "from_chainage_m", "to_chainage_m"
            by_field["from_chainage_m"], by_field["to_chainage_m"] = [cols[0]], [cols[1]]
            for extra in cols[2:]:
                extra["field"], extra["duplicate_of"] = None, cols[0]["col"]
        else:
            by_field["chainage_range"] = cols
    if kind == "structure" and len(by_field.get("chainage_m", [])) >= 2 and "to_chainage_m" not in by_field:
        cols = by_field["chainage_m"]
        cols[1]["field"] = "to_chainage_m"
        by_field["to_chainage_m"] = [cols[1]]
        for extra in cols[2:]:
            extra["field"], extra["duplicate_of"] = None, cols[0]["col"]
        by_field["chainage_m"] = [cols[0]]

    if kind == "boq_item" and len(by_field.get("amount", [])) >= 2:
        # the same amount printed twice, in rupees and in crores or lakhs
        from dprcheck.extract.parsers import money_scale
        plain = [m for m in by_field["amount"] if money_scale(m["header"]) == 1.0]
        scaled = [m for m in by_field["amount"] if money_scale(m["header"]) != 1.0]
        if plain and scaled:
            scaled[0]["field"] = "amount_scaled"
            by_field["amount"] = [m for m in by_field["amount"] if m is not scaled[0]]

    for fld, cols in by_field.items():
        if len(cols) < 2:
            continue

        def score(m):
            cells = _cells(sample_rows, m["col"])
            if fld in TEXT_FIELDS:      # a text field: the column that is filled in more rows
                share = round(sum(1 for c in cells if c.strip()) / len(cells), 1) if cells else None
            else:                       # a parsed field: the column whose cells the parser reads
                share = parse_share(fld, cells, m["header"], cfg)
            proposed = bool(set(norm_key(m["header"]).split()) & set(cfg.vocabulary.get("header_modifiers") or []))
            by_table = 0 if str(m.get("method", "")).startswith("alias") else 1     # the alias table before a model answer
            return (by_table, 0 if proposed else 1, -(share if share is not None else 0.5), m.get("rank", 99), m["col"])

        keep = min(cols, key=score)
        for m in cols:
            if m is not keep:
                m["field"], m["duplicate_of"] = None, keep["col"]
    fields = {m["field"] for m in out if m["field"]}
    # a range column is not needed when from and to columns exist
    if {"chainage_range", "from_chainage_m", "to_chainage_m"} <= fields:
        for m in out:
            if m["field"] == "chainage_range":
                m["field"] = None
