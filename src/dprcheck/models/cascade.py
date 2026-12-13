"""Cascade from the small Kev model to a larger one (build spec section 3.2, stretch).

The small model answers first. When the probability of its answer is below
``escalate_below``, the same question goes to the large model and that answer
is used. Both run as local servers on 127.0.0.1, each on its own port.

Settings (``models.cascade`` in settings.yaml):

    small            settings of the small Kev adapter (weights, port, ...)
    large            settings of the large Kev adapter
    escalate_below   raw probability of the small model's answer below which
                     the large model is asked (default 0.90)

The ``Decision.model`` field says which of the two answered. The temperature
of a question type is fitted on the answers of the cascade as a whole.
"""
from __future__ import annotations

from dprcheck.models.base import Decision, ModelUnavailable, Question

DEFAULT_SMALL = {"weights": "jaredpalmer/kev-0.8b@v1.0", "port": 8718}
DEFAULT_LARGE = {"weights": "jaredpalmer/kev-4b@v1.0", "port": 8719}


class CascadeAdapter:
    name = "cascade"

    def __init__(self, small, large, escalate_below: float):
        self.small, self.large = small, large
        self.escalate_below = float(escalate_below)
        self.version = f"cascade<{self.escalate_below:g}/{small.version} -> {large.version}"
        self.stats = {"small": 0, "escalated": 0}

    def decide(self, state: str | dict, questions: list[Question]) -> list[Decision]:
        out = []
        for q in questions:
            d = self.small.decide(state, [q])[0]
            if d.confidence < self.escalate_below or d.abstain:
                d2 = self.large.decide(state, [q])[0]
                d2.model = f"{self.name}:large"
                self.stats["escalated"] += 1
                out.append(d2)
            else:
                d.model = f"{self.name}:small"
                self.stats["small"] += 1
                out.append(d)
        return out

    def close(self) -> None:
        for m in (self.small, self.large):
            if hasattr(m, "close"):
                m.close()


def load(cfg: dict | None = None) -> CascadeAdapter:
    from dprcheck.models import kev
    cfg = dict(cfg or {})
    small_cfg = {**DEFAULT_SMALL, **(cfg.get("small") or {})}
    large_cfg = {**DEFAULT_LARGE, **(cfg.get("large") or {})}
    if int(small_cfg["port"]) == int(large_cfg["port"]):
        raise ModelUnavailable("cascade: the small and the large model need different ports")
    small = kev.load(small_cfg)
    try:
        large = kev.load(large_cfg)
    except ModelUnavailable:
        if hasattr(small, "close"):
            small.close()
        raise
    return CascadeAdapter(small, large, cfg.get("escalate_below", 0.90))
