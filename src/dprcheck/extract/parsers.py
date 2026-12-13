"""Parsers and normalisers (build spec section 6.12).

Plain functions with unit tests. Each returns a ``Parsed`` with a value, a unit
and a success flag. A parser never guesses: text it cannot read gives ok=False
and the caller stores the raw text with a parse flag.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from dprcheck.config import norm_key


@dataclass
class Parsed:
    value: Any
    unit: str | None
    ok: bool


FAIL = Parsed(None, None, False)

_NUM = r"\d+(?:\.\d+)?"
_DASHES = "‐‑‒–—−"


def clean(text: Any) -> str:
    """Trim, join broken lines and squeeze spaces."""
    if text is None:
        return ""
    t = str(text).replace(" ", " ")
    for d in _DASHES:
        t = t.replace(d, "-")
    return " ".join(t.split())


def is_empty(text: Any) -> bool:
    return clean(text) in ("", "-", "--", "---", "nil", "Nil", "NIL", "n/a", "N/A", "NA", "na")


# --------------------------------------------------------------------------- chainage

_CH_PLUS = re.compile(rf"(\d+)\s*[+/]\s*({_NUM})")
_CH_KM = re.compile(rf"\bkm\b\.?\s*({_NUM})|({_NUM})\s*km\b", re.I)
_CH_CH = re.compile(rf"\bch(?:ainage)?\b\.?\s*:?\s*({_NUM})", re.I)
_PREFIX = re.compile(r"\b(?:km|ch|chainage|design|existing|at)\b\.?|:", re.I)


def _chainage_core(t: str, allow_bare: bool) -> float | None:
    m = _CH_PLUS.search(t)
    if m:
        km, metres = int(m.group(1)), float(m.group(2))
        if metres >= 1000:
            return None
        return km * 1000.0 + metres
    m = _CH_KM.search(t)
    if m:
        return float(m.group(1) or m.group(2)) * 1000.0
    m = _CH_CH.search(t)
    if m:
        s = m.group(1)
        return float(s) * 1000.0 if "." in s else float(s)
    if allow_bare:
        s = t.strip()
        if re.fullmatch(_NUM, s):
            # a bare decimal is read as kilometres, a bare whole number as metres
            return float(s) * 1000.0 if "." in s else float(s)
    return None


def parse_chainage(text: Any) -> Parsed:
    """Accept 12+450, Km 12+450, Km 12.450, 12/450, CH 12450. Return metres.

    Two repairs for cells of real reports, both limited to explicit forms:
    a number broken by a line wrap ("63+90 4") is joined, and a location text
    that states exactly one chainage with a plus sign or a Km / CH prefix
    ("Km 23+130 of the expressway") gives that chainage.
    """
    p = _parse_chainage_strict(text)
    if p.ok:
        return p
    t = clean(text)
    joined = re.sub(r"(?<=\d)\s+(?=\d)", "", t)
    if joined != t and re.fullmatch(r"(?:km|ch|chainage)?\.?\s*\d+\s*\+\s*\d{3}(?:\.\d+)?", joined, re.I):
        p = _parse_chainage_strict(joined)
        if p.ok:
            return p
    hits = find_chainages(t)
    if len(hits) == 1 and not _RANGE_WORD.search(t):
        return Parsed(hits[0][0], "m", True)
    return FAIL


_RANGE_WORD = re.compile(r"\bto\b|\bbetween\b|\bfrom\b", re.I)


def _parse_chainage_strict(text: Any) -> Parsed:
    t = clean(text)
    if not t:
        return FAIL
    rest = _PREFIX.sub(" ", t)
    rest = re.sub(r"\(.*?\)", " ", rest)
    # refuse text that holds more than one chainage or stray words
    if re.search(r"[a-zA-Z]{2,}", rest):
        return FAIL
    if len(_CH_PLUS.findall(t)) > 1:
        return FAIL
    m = _CH_PLUS.search(t)
    if m and re.search(r"\d", t[:m.start()] + t[m.end():]):
        return FAIL        # stray digits beside the chainage: a broken or a second number
    v = _chainage_core(t, allow_bare=False)
    if v is None:
        v = _chainage_core(rest, allow_bare=True)
    if v is None:
        return FAIL
    return Parsed(round(v, 3), "m", True)


_RANGE_SPLIT = re.compile(r"\s+to\s+|\s*-\s*|\s*~\s*", re.I)


def parse_chainage_range(text: Any) -> Parsed:
    """Accept a range such as 'Km 10+000 to Km 12+500'. Return [from, to] in metres."""
    t = clean(text)
    if not t:
        return FAIL
    parts = [p for p in _RANGE_SPLIT.split(t) if p.strip()]
    if len(parts) != 2:
        return FAIL
    a, b = _parse_chainage_strict(parts[0]), _parse_chainage_strict(parts[1])
    if not (a.ok and b.ok):       # a wrapped number inside one end of the range
        a, b = parse_chainage(parts[0]), parse_chainage(parts[1])
    if not (a.ok and b.ok):
        return FAIL
    return Parsed([a.value, b.value], "m", True)


_FIND_CH = re.compile(
    rf"(?:\b(?:km|ch|chainage)\b\.?\s*:?\s*)?(\d+\s*[+/]\s*{_NUM})|\b(?:km|ch|chainage)\b\.?\s*:?\s*({_NUM})", re.I)


def find_chainages(text: Any) -> list[tuple[float, str]]:
    """Find explicit chainages inside free text such as a drawing title.

    Only marked forms are accepted (a plus sign, or a Km / CH prefix). Returns
    (metres, matched text) pairs in reading order.
    """
    t = clean(text)
    out: list[tuple[float, str]] = []
    for m in _FIND_CH.finditer(t):
        p = _parse_chainage_strict(m.group(0))
        if p.ok:
            out.append((p.value, m.group(0).strip()))
    return out


# --------------------------------------------------------------------------- span arrangement

_SEG = re.compile(
    rf"^(\d+)\s*x\s*({_NUM})\s*(mm|m)?(?:\s*x\s*({_NUM})\s*(mm|m)?)?\s*(?:dia|diameter)?$")
_SEG_BARE = re.compile(rf"^({_NUM})\s*(mm|m)?$")


def parse_span_arrangement(text: Any) -> Parsed:
    """Accept 3 x 20, 3 X 20.0 m, 1 x 30 + 2 x 20, 1 x 6.0 x 4.0, 2 x 1200 mm dia.

    Returns a list of {count, length_m} (plus height_m for a box opening), with
    equal neighbours merged, so 20 + 20 + 20 equals 3 x 20.
    """
    t = clean(text).lower()
    if not t:
        return FAIL
    t = t.replace("×", "x").replace("*", "x")
    t = re.sub(r"\bnos?\b\.?|\bspans?\b|\bc/c\b|\bof\b|\brows?\b", lambda m: " x " if m.group(0).startswith("row") else " ", t)
    t = re.sub(r"\bmet(?:re|er)s?\b|\bmtrs?\b", "m", t)
    t = re.sub(r"(?<=\d)\s*m\b(?!m)", " m", t)
    t = re.sub(r"\s*x\s*(?:x\s*)+", " x ", t)
    segs = [s.strip() for s in re.split(r"\+|&|\band\b", t)]
    if not segs or any(not s for s in segs):
        return FAIL
    spans: list[dict] = []
    for s in segs:
        s = " ".join(s.split())
        m = _SEG.match(s)
        if m:
            count = int(m.group(1))
            length = float(m.group(2)) / (1000.0 if m.group(3) == "mm" else 1.0)
            span = {"count": count, "length_m": round(length, 4)}
            if m.group(4):
                unit2 = m.group(5) or m.group(3)
                span["height_m"] = round(float(m.group(4)) / (1000.0 if unit2 == "mm" else 1.0), 4)
            spans.append(span)
            continue
        m = _SEG_BARE.match(s)
        # a bare length is accepted inside a sum, or alone when its unit is printed ("4 m")
        if m and (len(segs) > 1 or m.group(2)):
            length = float(m.group(1)) / (1000.0 if m.group(2) == "mm" else 1.0)
            spans.append({"count": 1, "length_m": round(length, 4)})
            continue
        return FAIL
    if any(sp["count"] <= 0 or sp["length_m"] <= 0 for sp in spans):
        return FAIL
    return Parsed(merge_spans(spans), "m", True)


def merge_spans(spans: list[dict]) -> list[dict]:
    out: list[dict] = []
    for sp in spans:
        if out and abs(out[-1]["length_m"] - sp["length_m"]) < 1e-6 and out[-1].get("height_m") == sp.get("height_m"):
            out[-1] = {**out[-1], "count": out[-1]["count"] + sp["count"]}
        else:
            out.append(dict(sp))
    return out


def spans_equal(a: list[dict] | None, b: list[dict] | None, eps: float = 1e-3) -> bool:
    """Two arrangements are equal only when the lists match in the same order."""
    if a is None or b is None or len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x["count"] != y["count"] or abs(x["length_m"] - y["length_m"]) > eps:
            return False
        hx, hy = x.get("height_m"), y.get("height_m")
        if hx is not None and hy is not None and abs(hx - hy) > eps:
            return False
    return True


def format_spans(spans: list[dict] | None) -> str:
    if not spans:
        return ""
    parts = []
    for sp in spans:
        s = f"{sp['count']} x {sp['length_m']:g}"
        if sp.get("height_m") is not None:
            s += f" x {sp['height_m']:g}"
        parts.append(s)
    return " + ".join(parts) + " m"


def spans_total_length(spans: list[dict] | None) -> float | None:
    if not spans:
        return None
    return sum(sp["count"] * sp["length_m"] for sp in spans)


# --------------------------------------------------------------------------- length and width

_LEN = re.compile(rf"^([\d,]*\d(?:\.\d+)?)\s*(mm|cm|km|m|met(?:re|er)s?|mtrs?)?\.?$", re.I)
_UNIT_M = {"mm": 0.001, "cm": 0.01, "m": 1.0, "km": 1000.0}


def unit_from_header(header: Any) -> str | None:
    """Unit printed in a column header, e.g. 'Deck Width (mm)' -> 'mm'."""
    t = clean(header).lower()
    m = re.search(r"[\(\[\s,]\s*(?:in\s+)?(mm|cm|km|m|met(?:re|er)s?|mtrs?)\.?\s*[\)\]]?\s*$", t)
    if not m:
        return None
    u = m.group(1)
    return "m" if u.startswith(("met", "mtr")) else u


_N_BY_W = re.compile(rf"^(\d)\s*[xX\u00d7]\s*({_NUM})\s*(mm|m)?\.?$")


def parse_length(text: Any, default_unit: str = "m", per_unit: bool = False) -> Parsed:
    """Accept metres and millimetres. Return metres.

    With ``per_unit`` a width printed per carriageway or per structure,
    "2 x 12.5", gives the width of one (12.5 m); the count stays in the raw text.
    """
    t = clean(text)
    m = _LEN.match(t)
    if not m and per_unit:
        n = _N_BY_W.match(t)
        if n:
            unit = (n.group(3) or default_unit).lower()
            return Parsed(round(float(n.group(2)) * _UNIT_M.get(unit, 1.0), 4), f"m each of {n.group(1)}", True)
    if not m:
        return FAIL
    num = m.group(1).replace(",", "")
    unit = (m.group(2) or default_unit).lower()
    if unit.startswith(("met", "mtr")):
        unit = "m"
    try:
        return Parsed(round(float(num) * _UNIT_M[unit], 4), "m", True)
    except (ValueError, KeyError):
        return FAIL


# --------------------------------------------------------------------------- structure type

def type_key(text: Any) -> str:
    """Like norm_key, but text in brackets is kept: "Vehicle Underpasses (VUP)" names the type there."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", clean(text).lower()).split())


def parse_structure_type(text: Any, alias_map: dict[str, str]) -> Parsed:
    """Map the cell text to the canonical type list of the vocabulary file."""
    key = type_key(text)
    if not key:
        return FAIL
    if key in alias_map:
        return Parsed(alias_map[key], None, True)
    found = find_structure_type(text, alias_map)
    if found:
        return Parsed(found, None, True)
    return FAIL


def find_structure_type(text: Any, alias_map: dict[str, str]) -> str | None:
    """Longest alias found as whole words inside the text, or None.

    Text that names two different types is refused.
    """
    key = f" {type_key(text)} "
    hits: list[tuple[int, int, str]] = []
    for alias, canon in alias_map.items():
        pos = key.find(f" {alias} ")
        if pos >= 0:
            hits.append((len(alias), pos, canon))
    if not hits:
        return None
    hits.sort(reverse=True)
    best_len, best_pos, best = hits[0]
    for ln, pos, canon in hits[1:]:
        inside = best_pos <= pos and pos + ln <= best_pos + best_len
        if canon != best and not inside:
            return None
    return best


# --------------------------------------------------------------------------- lane configuration

_LANE_NUM = re.compile(r"(\d+)\s*-?\s*(?:lanes?|ln|l)\b", re.I)


def parse_lane_configuration(text: Any, lane_words: dict[str, int] | None = None) -> Parsed:
    """Map 4L, four lane and 4 lane divided to a canonical value such as '4L'."""
    t = clean(text).lower()
    if not t:
        return FAIL
    m = _LANE_NUM.search(t)
    if m:
        n = int(m.group(1))
        return Parsed(f"{n}L", None, True) if 0 < n <= 16 else FAIL
    for word, n in (lane_words or {}).items():
        if re.search(rf"\b{re.escape(word)}\s*-?\s*lanes?\b", t):
            return Parsed(f"{int(n)}L", None, True)
    return FAIL


# --------------------------------------------------------------------------- money and quantity

_MULT = {"lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "crore": 1e7, "crores": 1e7, "cr": 1e7}
_NUM_RE = re.compile(r"^\(?-?[\d,]*\d(?:\.\d+)?\)?$|^\(?-?\.\d+\)?$")


def parse_number(text: Any) -> Parsed:
    """Strip separators in the Indian numbering style. Return a number."""
    if isinstance(text, bool):
        return FAIL
    if isinstance(text, (int, float)):
        return Parsed(float(text), None, True) if text == text else FAIL
    t = clean(text).lower()
    if not t:
        return FAIL
    t = t.replace("₹", " ").replace("/-", " ")
    t = re.sub(r"\b(?:rs|inr)\b\.?", " ", t).strip()
    mult = 1.0
    m = re.search(r"\b(lakhs?|lacs?|crores?|cr)\b\.?$", t)
    if m:
        mult = _MULT[m.group(1)]
        t = t[:m.start()].strip()
    t = t.replace(" ", "")
    if not _NUM_RE.match(t):
        return FAIL
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()").replace(",", "")
    try:
        v = float(t) * mult
    except ValueError:
        return FAIL
    return Parsed(-v if neg else v, None, True)


_SCALE_WORDS = ((re.compile(r"\b(?:crores?|crs?)\b", re.I), 1e7), (re.compile(r"\b(?:lakhs?|lacs?)\b", re.I), 1e5))


def money_scale(text: Any) -> float:
    """Multiplier printed with a money column or a total label: crore 1e7, lakh 1e5, else 1."""
    t = clean(text)
    for rx, mult in _SCALE_WORDS:
        if rx.search(t):
            return mult
    return 1.0


def parse_count(text: Any) -> Parsed:
    if isinstance(text, str) and clean(text).lower().rstrip(".") in ("nil", "none", "zero"):
        return Parsed(0, None, True)
    if isinstance(text, str):
        text = re.sub(r"\s*\b(?:nos?|numbers?)\b\.?\s*$", "", clean(text), flags=re.I)     # "02 Nos."
    p = parse_number(text)
    if not p.ok or abs(p.value - round(p.value)) > 1e-9 or p.value < 0:
        return FAIL
    return Parsed(int(round(p.value)), None, True)


def parse_text(text: Any) -> Parsed:
    t = clean(text)
    return Parsed(t, None, True) if t else FAIL


# --------------------------------------------------------------------------- display

def format_chainage(metres: float | None) -> str:
    if metres is None:
        return ""
    km = int(metres // 1000)
    rest = metres - km * 1000
    if abs(rest - round(rest)) < 1e-6:
        return f"Km {km}+{int(round(rest)):03d}"
    return f"Km {km}+{rest:07.3f}"


def decimals_in(text: Any) -> int | None:
    """Number of decimal places printed in the first number of the text."""
    m = re.search(r"\d+(?:\.(\d+))?", clean(text).replace(",", ""))
    if not m:
        return None
    return len(m.group(1)) if m.group(1) else 0
