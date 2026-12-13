"""Stage 7: mismatch judge (build spec section 6.9).

Normalisers in code run first and remove the plain cases. The judge model then
answers one single choice question for each remaining consistency mismatch.
The state holds the attribute name and both raw cell texts.

  real_conflict     -> a finding under its rule
  extraction_error  -> an Advisory finding under rule K05
  format_variant,
  rounding          -> logged and dropped

A mismatch is dropped or downgraded only when the judge is confident. A weak
or abstaining answer keeps the finding and sends it to the officer queue, so
no conflict disappears on a guess.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from dprcheck.extract import parsers as P
from dprcheck.gate.calibrate import apply_temperature
from dprcheck.models import question_from_config
from dprcheck.rules.base import Mismatch

CLASSES = ("real_conflict", "format_variant", "rounding", "extraction_error")
NUMERIC = {"total_length_m", "deck_width_m", "carriageway_width_m", "section_length_m", "chainage_m",
           "from_chainage_m", "to_chainage_m", "amount", "quantity", "rate"}


@dataclass
class Judgement:
    judge_class: str          # one of CLASSES
    method: str               # normaliser | <model name> | none
    step: dict | None = None  # the model step for the gate, when a model answered
    kept_uncertain: bool = False


def printed_step(attribute: str, raw: str, value: float | None) -> float | None:
    """Smallest step, in metres, of the number as printed. None when it cannot be told."""
    if value is None:
        return None
    t = P.clean(raw)
    if attribute in ("chainage_m", "from_chainage_m", "to_chainage_m"):
        hits = P.find_chainages(t)
        if len(hits) == 1:
            t = hits[0][1]
        elif re.search(r"[A-Za-z]{4,}", t):
            return None
        m = re.search(r"\d+\s*[+/]\s*\d+(?:\.(\d+))?", t)
        if m:
            return 10.0 ** -(len(m.group(1)) if m.group(1) else 0)
        m = re.search(r"\d+(?:\.(\d+))?", t)
        if not m:
            return None
        d = len(m.group(1)) if m.group(1) else 0
        number = float(m.group(0))
        factor = 1000.0 if number and abs(value / number - 1000.0) < 1e-6 else 1.0
        return factor * 10.0 ** -d
    m = re.search(r"[\d,]*\d(?:\.(\d+))?", t)
    if not m:
        return None
    number = float(m.group(0).replace(",", ""))
    d = len(m.group(1)) if m.group(1) else 0
    factor = abs(value / number) if number else 1.0
    return factor * 10.0 ** -d


def normaliser_class(attribute: str, fa, fb) -> str | None:
    """Plain cases decided in code. None when the code cannot decide."""
    if attribute in NUMERIC and fa.value is not None and fb.value is not None:
        sa, sb = printed_step(attribute, fa.raw_text, fa.value), printed_step(attribute, fb.raw_text, fb.value)
        if sa and sb and abs(sa - sb) > 1e-12:
            coarse = max(sa, sb)
            if abs(float(fa.value) - float(fb.value)) <= coarse / 2.0 + 1e-9:
                return "rounding"       # same value printed at a different precision
    return None


def judge_mismatch(mm: Mismatch, fa, fb, cfg, judge=None) -> Judgement:
    attribute = mm.detail.get("attribute", "")
    plain = normaliser_class(attribute, fa, fb)
    if plain:
        return Judgement(plain, "normaliser")
    if judge is None:
        return Judgement("real_conflict", "none")       # fallback: normalisers in code only
    q = question_from_config(cfg, "mismatch_class")
    state = {"attribute": cfg.attribute_label(attribute), "value_in_document_a": fa.raw_text,
             "value_in_document_b": fb.raw_text}
    try:
        d = judge.decide(state, [q])[0]
    except Exception as e:
        step = {"question": "mismatch_class", "model": getattr(judge, "name", "judge"), "answer": None,
                "conf": None, "abstain": True, "ok": False, "error": f"{type(e).__name__}: {e}"}
        return Judgement("real_conflict", "none", step, kept_uncertain=True)
    probs = apply_temperature(d.probs, cfg.temperature("mismatch_class"))
    conf = float(probs.get(d.answer, d.confidence))
    auto = float(cfg.settings["gate"]["auto_threshold"])
    step = {"question": "mismatch_class", "model": d.model, "answer": d.answer, "probs": probs,
            "raw_probs": dict(d.probs),
            "raw_conf": float(d.confidence), "conf": conf, "abstain": bool(d.abstain),
            "calibrated": cfg.calibrated, "ok": (conf >= auto and not d.abstain)}
    if d.answer in CLASSES and d.answer != "real_conflict" and not step["ok"]:
        # not confident enough to drop or downgrade: keep the finding for the officer
        return Judgement("real_conflict", d.model, step, kept_uncertain=True)
    if d.answer not in CLASSES:
        step["ok"] = False
        return Judgement("real_conflict", d.model, step, kept_uncertain=True)
    return Judgement(d.answer, d.model, step)
