"""Finding text (build spec sections 11.1 and 11.2).

The text of a finding comes from a template and from extracted values, never
from a generative model. A value that the sources do not state is printed as
"(not stated)".
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from dprcheck.config import norm_key
from dprcheck.extract import parsers as P
from dprcheck.rules.base import Mismatch

SEVERITY_ORDER = {"Critical": 0, "Major": 1, "Minor": 2, "Advisory": 3}


class _Missing(dict):
    def __init__(self, data: dict, missing: str):
        super().__init__(data)
        self._missing = missing

    def __missing__(self, key):
        return self._missing


def display_value(fact, cfg) -> str:
    """The value as printed, with the normalised reading when that helps the officer."""
    raw = P.clean(fact.raw_text)
    if not fact.parsed_ok or fact.value is None:
        return raw
    a = fact.attribute
    if a == "structure_type":
        label = cfg.structure_label(fact.value)
        return label if norm_key(raw) == norm_key(label) else f'{label} (printed "{_short(raw)}")'
    if a in ("chainage_m", "from_chainage_m", "to_chainage_m"):
        shown = P.format_chainage(float(fact.value))
        return shown if len(raw) <= 14 else f'{shown} (printed "{_short(raw)}")'
    if a in ("total_length_m", "deck_width_m", "carriageway_width_m", "section_length_m"):
        num = P.parse_number(raw.split()[0]) if raw else P.FAIL
        if num.ok and abs(num.value - float(fact.value)) < 1e-9:
            return f"{raw} m" if raw.replace(".", "").replace(",", "").isdigit() else raw
        return f"{raw} (= {float(fact.value):g} m)"
    if a == "lane_configuration":
        return raw if norm_key(raw) == norm_key(str(fact.value)) else f'{fact.value} (printed "{_short(raw)}")'
    return raw


def _short(text: str, n: int = 70) -> str:
    return text if len(text) <= n else text[: n - 1] + "..."


def fact_evidence(store, cfg, fact_id: int) -> dict | None:
    row = store.one("SELECT f.*, r.row_no, r.kind, d.path FROM fact f JOIN record r USING(record_id) "
                    "JOIN document d ON d.doc_id = f.doc_id WHERE f.fact_id = ?", (fact_id,))
    if not row:
        return None
    fv = store.fact_view(fact_id)
    return {"fact_id": fact_id, "doc_id": row["doc_id"], "doc": Path(row["path"]).name, "page": row["page_no"],
            "ref": row["source_ref"], "row_no": row["row_no"], "attribute": row["attribute"],
            "raw": row["raw_text"], "value": display_value(fv, cfg), "norm": fv.value,
            "bbox": fv.bbox, "reader": row["reader"], "parsed_ok": bool(row["parsed_ok"]),
            "confidence": row["confidence"],
            "page_status": store.page_status(row["doc_id"], row["page_no"])}


def build_evidence(store, cfg, mm: Mismatch) -> list[dict]:
    if mm.detail.get("evidence"):
        out = []
        for ev in mm.detail["evidence"]:
            ev = dict(ev)
            ev.setdefault("value", ev.get("raw", ""))
            ev.setdefault("page_status", store.page_status(ev["doc_id"], ev["page"]) if ev.get("page") else None)
            ev.setdefault("parsed_ok", True)
            out.append(ev)
        return out
    return [e for e in (fact_evidence(store, cfg, fid) for fid in mm.fact_ids) if e]


def build_fields(store, cfg, mm: Mismatch, evidence: list[dict]) -> dict:
    missing = cfg.templates.get("missing_value", "(not stated)")
    f: dict = {}
    ent = store.entity(mm.entity_id) if mm.entity_id is not None else None
    if ent is not None:
        f["entity"] = ent["label"] or missing
        if ent["chainage_m"] is not None:
            f["chainage"] = P.format_chainage(ent["chainage_m"])
        if ent["kind"] == "structure":
            label = (ent["label"] or "").split(" at ")[0].split(" (row")[0]
            f["structure_type"] = label or "Structure"
    else:
        f["entity"] = "this row"
    for tag, ev in zip(("a", "b"), evidence[:2]):
        f[f"doc_{tag}"] = ev.get("doc", missing)
        f[f"page_{tag}"] = ev.get("page", missing)
        f[f"ref_{tag}"] = ev.get("ref") or missing
        f[f"value_{tag}"] = ev.get("value") if ev.get("value") not in (None, "") else missing
    same_doc = len(evidence) > 1 and evidence[0].get("doc") == evidence[1].get("doc")
    for tag, ev in zip(("a", "b"), evidence[:2]):
        f[f"where_{tag}"] = (ev.get("ref") or missing) if same_doc else ev.get("doc", missing)
    if evidence and evidence[0].get("row_no") is not None:
        f["row_no"] = evidence[0]["row_no"]
    attribute = mm.detail.get("attribute")
    if attribute:
        f["attribute_label"] = cfg.attribute_label(attribute)
        f["attribute_label_lower"] = cfg.attribute_label(attribute).lower()
    unit = mm.detail.get("unit", "")
    if "difference" in mm.detail:
        f["difference"] = f"{mm.detail['difference']:g} {unit}".strip()
    if "tolerance" in mm.detail:
        f["tolerance"] = f"{mm.detail['tolerance']:g} {unit}".strip()
    f.update(mm.detail.get("fields") or {})
    return f


def render(cfg, mm: Mismatch, fields: dict) -> tuple[str, str, str]:
    """Return (message, action, requirement)."""
    key = mm.detail.get("template") or mm.rule_id
    tpl = cfg.templates.get(key) or cfg.templates.get(mm.rule_id) or {}
    data = _Missing(fields, cfg.templates.get("missing_value", "(not stated)"))

    def fill(text: str) -> str:
        return " ".join(str(text or "").format_map(data).split())

    return fill(tpl.get("message", "")), fill(tpl.get("action", "")), fill(tpl.get("requirement", ""))


def signature(mm: Mismatch, evidence: list[dict]) -> str:
    key = [mm.rule_id, mm.detail.get("template"), mm.detail.get("attribute"),
           sorted((e.get("doc"), e.get("page"), e.get("ref"), e.get("row_no"), e.get("raw")) for e in evidence),
           mm.detail.get("fields", {}).get("doc_b")]
    return hashlib.sha1(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:20]


def print_findings(store, cfg, run_id: str, limit: int = 40, echo=print) -> None:
    rows = store.q("SELECT * FROM finding WHERE run_id = ?", (run_id,))
    rows = sorted(rows, key=lambda r: (SEVERITY_ORDER.get(r["severity"], 9), r["rule_id"], r["finding_id"]))
    echo(f"Findings of run {run_id}: {len(rows)}  [{cfg.templates.get('fixed_label', '')}]"
         + ("" if cfg.calibrated else "  (model confidences are UNCALIBRATED)"))
    for n, r in enumerate(rows[:limit], start=1):
        conf = "" if r["min_conf"] is None else f", lowest model confidence {r['min_conf']:.2f}"
        echo(f"\n#{r['finding_id']} [{r['severity']}] {r['rule_id']} {cfg.rule_name(r['rule_id'])} "
             f"-> {r['route']}{conf}")
        echo(f"   {r['message']}")
        echo(f"   Action: {r['action']}")
    if len(rows) > limit:
        echo(f"\n... {len(rows) - limit} more. Use `dprcheck export` or `dprcheck ui` to see all.")
