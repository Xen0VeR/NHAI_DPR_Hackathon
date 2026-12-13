"""Code limit rules L01+ (build spec section 9.3). Stretch.

Limits are data. Every entry of config/code_limits.yaml is written and checked
by a highway engineer. An empty file disables these rules. Nothing in this
module holds a limit value.
"""
from __future__ import annotations

from dprcheck.rules.base import Ctx, Mismatch, rule

KINDS = ("structure", "section", "boq_item", "drawing")
OPS = {
    ">=": lambda v, lim: v >= lim,
    "<=": lambda v, lim: v <= lim,
    "==": lambda v, lim: v == lim,
    "in": lambda v, lim: v in lim,
}


def _applies(rec, when: dict | None) -> bool:
    for attribute, wanted in (when or {}).items():
        have = rec.value(attribute)
        allowed = wanted if isinstance(wanted, list) else [wanted]
        if have not in allowed:
            return False
    return True


def check_limits(ctx: Ctx) -> tuple[list[Mismatch], list[str]]:
    """Return the mismatches and a list of entries that could not be used."""
    out, problems = [], []
    for i, entry in enumerate(ctx.cfg.code_limits or []):
        rid = str(entry.get("rule_id") or f"L{i + 1:02d}")
        op, attribute, limit = entry.get("operator"), entry.get("attribute"), entry.get("limit")
        if op not in OPS or not attribute or limit is None:
            problems.append(f"{rid}: entry needs attribute, operator and limit")
            continue
        for kind in KINDS:
            for rec in ctx.records(kind):
                f = rec.fact(attribute)
                if f is None or not f.parsed_ok or not _applies(rec, entry.get("applies_when")):
                    continue
                try:
                    ok = OPS[op](f.value, limit)
                except TypeError:
                    problems.append(f"{rid}: value {f.value!r} cannot be compared with {limit!r}")
                    continue
                if not ok:
                    out.append(Mismatch(rid, rec.entity_id, [f.fact_id], {
                        "template": "L", "attribute": attribute, "severity": entry.get("severity"),
                        "values": [f.value, limit],
                        "fields": {"operator": op, "limit": limit, "unit": entry.get("unit") or "",
                                   "code": entry.get("code") or "(code not stated)",
                                   "clause": entry.get("clause") or "(clause not stated)",
                                   "limit_action": entry.get("action") or "Review against the cited clause."}}))
    return out, problems


@rule("L", "limits")
def code_limits(ctx: Ctx) -> list[Mismatch]:
    return check_limits(ctx)[0]
