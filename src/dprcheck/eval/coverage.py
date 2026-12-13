"""Evaluation: coverage. Which tables that look relevant were not used, and why.

A table is *used* when it passed a class signature and produced records. This
command lists the tables whose caption or header suggests a structure list, a
road section list, a summary of structures or a cost table, but which ended as
class "other". It is the place to look for a schedule that the tool skipped.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from dprcheck.config import norm_key
from dprcheck.extract.tables import caption_is_existing, caption_names_structures, class_by_caption

HEADER_HINT = re.compile(r"\b(chainage|span|carriageway|lane|amount|rate|quantity|drawing no|drg no)\b")
CAPTION_HINT = re.compile(r"\b(cost|estimate|abstract|bill of quantit|schedule|cross section|carriageway|lane)\b")


def relevant(caption: str | None, header: list[str], cfg) -> str | None:
    """Why a table looks relevant, or None."""
    if class_by_caption(caption, cfg):
        return "caption keyword"
    if caption_names_structures(caption, cfg):
        return "caption names structures"
    if caption and CAPTION_HINT.search(norm_key(caption)):
        return "caption word"
    if sum(1 for h in header if HEADER_HINT.search(norm_key(h))) >= 2:
        return "header words"
    return None


def collect(store, cfg) -> dict:
    used, skipped = [], []
    for t in store.q("SELECT t.*, d.path FROM raw_table t JOIN document d USING(doc_id) ORDER BY t.doc_id, t.first_page"):
        cj = json.loads(t["cells_json"])
        if "rows" not in cj:
            continue
        header = cj.get("header") or []
        why = relevant(t["caption"], header, cfg)
        n_rec = store.scalar("SELECT COUNT(*) FROM record WHERE table_id = ?", (t["table_id"],))
        item = {"doc": Path(t["path"]).name, "page": t["first_page"], "ref": t["table_ref"],
                "caption": t["caption"] or "", "rows": len(cj.get("rows") or []), "class": t["table_class"],
                "records": n_rec, "header": header}
        if t["table_class"] not in (None, "other"):
            used.append(item)
            continue
        if why is None:
            continue
        how = json.loads(t["class_json"] or "{}")
        if caption_is_existing(t["caption"], cfg) or how.get("method") == "existing":
            reason = "about the existing asset (not checked by design)"
        elif how.get("note"):
            reason = how["note"]
        elif how.get("method") == "none":
            reason = "no class fits its columns"
        else:
            reason = how.get("method", "unknown")
        item.update(relevant=why, reason=reason)
        skipped.append(item)
    return {"used": used, "skipped": skipped}


def run(store, cfg, show: int = 60, echo=print) -> dict:
    res = collect(store, cfg)
    used, skipped = res["used"], res["skipped"]
    design = [s for s in skipped if s["reason"].startswith("about the existing")]
    missed = [s for s in skipped if s not in design]
    total = store.scalar("SELECT COUNT(*) FROM raw_table WHERE table_class IS NOT 'title_block'")
    echo(f"Tables read: {total}. Used: {len(used)} ({sum(u['rows'] for u in used)} rows). "
         f"Relevant-looking but not used: {len(missed)} ({sum(m['rows'] for m in missed)} rows). "
         f"About the existing asset: {len(design)}.")
    by = Counter(m["reason"] for m in missed)
    for reason, n in by.most_common():
        echo(f"  {n:>3}  {reason}")
    echo("")
    for m in missed[:show]:
        echo(f"  {m['doc']} p{m['page']} {m['ref'][:26]!r} rows={m['rows']} [{m['relevant']}] -> {m['reason']}")
        echo(f"       caption: {m['caption'][:90]}")
        echo(f"       header:  {[h[:22] for h in m['header']][:9]}")
    if len(missed) > show:
        echo(f"  ... {len(missed) - show} more")
    return {"tables": total, "used": len(used), "missed": len(missed), "existing": len(design),
            "reasons": dict(by)}
