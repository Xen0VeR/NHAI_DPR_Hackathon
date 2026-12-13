"""Fallbacks used when a model is absent (build spec table 1).

They are plain code. Their scores are rule strengths, not calibrated
probabilities, and every report that relies on them says so.
"""
from __future__ import annotations

import json

from rapidfuzz import fuzz

from dprcheck.models.base import Decision, Question


class FuzzyMatcher:
    """Replaces Kev for the same-structure question: a RapidFuzz token score on
    the type and description fields, with a fixed threshold."""

    name = "rapidfuzz"
    version = "token_set_ratio"

    def __init__(self, threshold: float = 80.0):
        self.threshold = float(threshold)

    @staticmethod
    def describe(rec: dict) -> str:
        parts = [rec.get("structure_type_text") or rec.get("structure_type") or "",
                 rec.get("span_arrangement_text") or rec.get("span_arrangement") or "",
                 rec.get("title") or "", rec.get("remarks") or "", rec.get("structure_no") or ""]
        return " ".join(str(p) for p in parts if p).lower()

    def score(self, a: dict, b: dict) -> float:
        da, db = self.describe(a), self.describe(b)
        if not da or not db:
            return 0.0
        return float(fuzz.token_set_ratio(da, db))

    def decide(self, state: str | dict, questions: list[Question]) -> list[Decision]:
        st = json.loads(state) if isinstance(state, str) else state
        s = self.score(st.get("record_a") or {}, st.get("record_b") or {}) / 100.0
        answer = "yes" if s * 100.0 >= self.threshold else "no"
        probs = {"yes": round(s, 4), "no": round(1.0 - s, 4)}
        return [Decision(name=q.name, answer=answer, probs=probs, confidence=probs[answer],
                         abstain=False, model=self.name) for q in questions]
