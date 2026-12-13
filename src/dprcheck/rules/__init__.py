"""Rule engine (build spec section 6.8): Python rules with YAML thresholds."""
from __future__ import annotations

from dprcheck.rules import arithmetic, completeness, consistency, limits  # noqa: F401  (fill the registry)
from dprcheck.rules.base import REGISTRY, Ctx, Mismatch, Rule

__all__ = ["REGISTRY", "Ctx", "Mismatch", "Rule", "run_rules"]


def run_rules(store, cfg, only: set[str] | None = None) -> list[Mismatch]:
    """Run every enabled rule. ``only`` limits the run to some rule ids."""
    disabled = set(cfg.rules.get("disabled") or [])
    out: list[Mismatch] = []
    for r in REGISTRY:
        if r.rule_id in disabled or (only is not None and r.rule_id not in only):
            continue
        out.extend(m for m in r.run(store, cfg) if m.rule_id not in disabled)
    return out
