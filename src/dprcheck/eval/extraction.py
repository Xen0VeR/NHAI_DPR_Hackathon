"""Evaluation: extraction and page routing (build spec section 12).

  labels/rows.csv         doc,page,table_ref,row_no,attribute,value
  labels/pages.csv        doc,page,page_type
  labels/titleblocks.csv  doc,page,drawing_no

A label file holds rows typed by hand from the PDF. The command compares the
stored facts with the labels and prints precision and recall for each attribute.
"""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

import pymupdf as fitz

from dprcheck.config import norm_key
from dprcheck.extract import parsers as P
from dprcheck.extract.records import parse_field


def labels_dir(cfg, given) -> Path:
    return Path(given) if given else cfg.path("labels")


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return [row for row in csv.DictReader(fh) if any((v or "").strip() for v in row.values())]


def _same_value(label: str, fact, header: str, cfg) -> bool:
    if P.clean(label).lower() == P.clean(fact.raw_text).lower():
        return True
    parsed = parse_field(fact.attribute, label, header, cfg)
    if parsed.ok and fact.parsed_ok:
        if isinstance(parsed.value, float) and isinstance(fact.value, (int, float)):
            return abs(parsed.value - float(fact.value)) < 1e-6
        return json.dumps(parsed.value, sort_keys=True) == json.dumps(fact.value, sort_keys=True)
    return False


def evaluate_rows(store, cfg, rows: list[dict]) -> dict:
    """Per attribute: labelled, stored, correct, precision, recall."""
    recs = {}
    headers: dict[tuple, str] = {}
    for kind in ("structure", "section", "boq_item", "summary_count", "drawing"):
        for r in store.record_views(kind):
            recs[(r.doc_name, norm_key(r.table_ref or ""), r.row_no)] = r
    for t in store.q("SELECT table_id, mapping_json FROM raw_table WHERE mapping_json IS NOT NULL"):
        for m in json.loads(t["mapping_json"]):
            if m.get("field"):
                headers[(t["table_id"], m["field"])] = m.get("header", "")
    stats: dict[str, Counter] = defaultdict(Counter)
    labelled_rows = set()
    misses = []
    for lab in rows:
        key = (lab["doc"].strip(), norm_key(lab["table_ref"]), int(lab["row_no"]))
        attribute = lab["attribute"].strip()
        stats[attribute]["labelled"] += 1
        rec = recs.get(key)
        labelled_rows.add((key, attribute))
        if rec is None or rec.fact(attribute) is None:
            misses.append((lab, "no fact stored"))
            continue
        fact = rec.fact(attribute)
        stats[attribute]["stored"] += 1
        if _same_value(lab["value"], fact, headers.get((rec.table_id, attribute), ""), cfg):
            stats[attribute]["correct"] += 1
        else:
            misses.append((lab, f"stored '{fact.raw_text}'"))
    # stored facts on labelled rows that carry no label count against precision
    row_keys = {k for k, _ in labelled_rows}
    attrs_by_row: dict[tuple, set] = defaultdict(set)
    for k, a in labelled_rows:
        attrs_by_row[k].add(a)
    for k in row_keys:
        rec = recs.get(k)
        if rec is None:
            continue
        for a in rec.facts:
            if a not in attrs_by_row[k] and a in stats:
                stats[a]["stored"] += 1
                stats[a]["extra"] += 1
    out = {}
    tot = Counter()
    for a, c in sorted(stats.items()):
        tot.update(c)
        out[a] = {"labelled": c["labelled"], "stored": c["stored"], "correct": c["correct"],
                  "precision": c["correct"] / c["stored"] if c["stored"] else float("nan"),
                  "recall": c["correct"] / c["labelled"] if c["labelled"] else float("nan")}
    out["ALL"] = {"labelled": tot["labelled"], "stored": tot["stored"], "correct": tot["correct"],
                  "precision": tot["correct"] / tot["stored"] if tot["stored"] else float("nan"),
                  "recall": tot["correct"] / tot["labelled"] if tot["labelled"] else float("nan")}
    out["_misses"] = misses
    return out


def evaluate_title_blocks(store, rows: list[dict]) -> dict:
    stored = {}
    for r in store.record_views("drawing"):
        if r.table_class == "title_block" and r.fact("drawing_no"):
            stored[(r.doc_name, r.page_no)] = (r.fact("drawing_no").raw_text, r.fact("drawing_no").reader)
    n = hit = 0
    by_reader: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for lab in rows:
        n += 1
        got = stored.get((lab["doc"].strip(), int(lab["page"])))
        reader = got[1] if got else "unread"
        by_reader[reader][1] += 1
        if got and P.clean(got[0]).lower() == P.clean(lab["drawing_no"]).lower():
            hit += 1
            by_reader[reader][0] += 1
    return {"labelled": n, "correct": hit, "by_reader": {k: tuple(v) for k, v in by_reader.items()}}


def run(store, cfg, labels=None, echo=print) -> dict:
    ldir = labels_dir(cfg, labels)
    rows = read_csv(ldir / "rows.csv")
    if not rows:
        echo(f"No labels found at {ldir / 'rows.csv'}. Expected columns: doc,page,table_ref,row_no,attribute,value")
        echo("Type 30 to 50 schedule rows by hand from the PDF, then run this command again.")
        return {}
    res = evaluate_rows(store, cfg, rows)
    n_rows = len({(r["doc"], r["table_ref"], r["row_no"]) for r in rows})
    echo(f"Extraction against {ldir / 'rows.csv'}: {n_rows} rows, {len(rows)} labelled values")
    echo(f"{'attribute':<22}{'labelled':>9}{'stored':>8}{'correct':>9}{'precision':>11}{'recall':>8}")
    for a, s in res.items():
        if a.startswith("_"):
            continue
        echo(f"{a:<22}{s['labelled']:>9}{s['stored']:>8}{s['correct']:>9}{s['precision']:>11.3f}{s['recall']:>8.3f}")
    for lab, why in res["_misses"][:15]:
        echo(f"  miss: {lab['doc']} {lab['table_ref']} row {lab['row_no']} {lab['attribute']}="
             f"'{lab['value']}' -> {why}")
    tb = read_csv(ldir / "titleblocks.csv")
    if tb:
        t = evaluate_title_blocks(store, tb)
        res["title_blocks"] = t
        echo(f"Title blocks: drawing number correct on {t['correct']} of {t['labelled']}  "
             f"(correct/labelled by reader: {t['by_reader']})")
    return res


def run_router(store, cfg, labels=None, use_models=True, echo=print) -> dict:
    """Router agreement on the labelled pages, as stored and with heuristics only."""
    from dprcheck.ingest.pdf import render_page
    from dprcheck.ingest.router import heuristic_route, page_stats, scan_guess
    ldir = labels_dir(cfg, labels)
    rows = read_csv(ldir / "pages.csv")
    if not rows:
        echo(f"No labels found at {ldir / 'pages.csv'}. Expected columns: doc,page,page_type")
        return {}
    rcfg = cfg.settings["router"]
    docs = {Path(d["path"]).name: d for d in store.documents()}
    n = agree_stored = agree_heur = 0
    confusion: Counter = Counter()
    methods: Counter = Counter()
    for lab in rows:
        d = docs.get(lab["doc"].strip())
        if d is None:
            continue
        page_no = int(lab["page"])
        p = store.one("SELECT * FROM page WHERE doc_id = ? AND page_no = ?", (d["doc_id"], page_no))
        if p is None:
            continue
        n += 1
        truth = lab["page_type"].strip()
        methods[p["route_method"]] += 1
        if p["page_type"] == truth:
            agree_stored += 1
        else:
            confusion[(truth, p["page_type"], p["route_method"])] += 1
        with fitz.open(d["path"]) as pdf:
            stats = page_stats(pdf[page_no - 1])
        ptype, conf, _, is_scan = heuristic_route(stats, rcfg)
        if is_scan:
            large = stats["width_pt"] * stats["height_pt"] > rcfg["a3_area_pt2"] * rcfg["large_page_factor"]
            img = render_page(d["path"], page_no, rcfg["render_dpi"], cfg.path("cache"), sha=d["sha256"])
            ptype, conf = scan_guess(img, large, rcfg)
        if ptype == truth:
            agree_heur += 1
    echo(f"Router agreement on {n} labelled pages ({ldir / 'pages.csv'})")
    echo(f"  heuristics only        {agree_heur}/{n}")
    echo(f"  as stored in this run  {agree_stored}/{n}   (methods used: {dict(methods)})")
    for (truth, got, method), c in sorted(confusion.items()):
        echo(f"  disagreement: labelled {truth}, routed {got} by {method}: {c}")
    return {"n": n, "heuristic": agree_heur, "stored": agree_stored, "methods": dict(methods)}


# ----------------------------------------------------------------------------- blind labels by page

KEY_ATTRS = ("chainage_m", "from_chainage_m", "item_no", "description", "structure_type")
CORE = {
    "structure": {"chainage_m", "to_chainage_m", "structure_type", "span_arrangement", "total_length_m", "deck_width_m"},
    "section": {"from_chainage_m", "to_chainage_m", "section_length_m", "lane_configuration",
                "carriageway_width_m", "tcs_type"},
    "summary_count": {"structure_type", "count"},
    "boq_item": {"item_no", "description", "amount", "quantity", "rate", "unit"},
}


def _kind_of(attrs: set) -> str:
    if "from_chainage_m" in attrs:
        return "section"
    if "chainage_m" in attrs:
        return "structure"
    if "count" in attrs:
        return "summary_count"
    return "boq_item"


def _label_rows(rows: list[dict]) -> list[dict]:
    """Group the label lines into rows: (doc, page, caption, row_on_page) -> {attribute: value}."""
    out: dict[tuple, dict] = {}
    for r in rows:
        key = (r["doc"].strip(), int(r["page"]), (r.get("table_caption") or "").strip(), int(r["row_on_page"]))
        row = out.setdefault(key, {"doc": key[0], "page": key[1], "caption": key[2], "row": key[3], "values": {}})
        if (r.get("value") or "").strip() not in ("", "?"):
            row["values"][r["attribute"].strip()] = r["value"].strip()
    return [r for r in out.values() if r["values"]]


def _matches(label_values: dict, rec, cfg, headers: dict) -> int:
    """How many label values the record holds. Used to find the record of a labelled row."""
    n = 0
    for a, v in label_values.items():
        f = rec.fact(a)
        if f is not None and _same_value(v, f, headers.get((rec.table_id, a), ""), cfg):
            n += 1
    return n


def evaluate_blind(store, cfg, rows: list[dict]) -> dict:
    """Score the stored facts against rows that were typed from page images alone.

    A labelled row is looked up among the records of its page: the record that
    agrees with it on the most values, and on at least its key value (chainage,
    item or type). A labelled row with no such record counts as a row that was
    not extracted, and all its values as missed.
    """
    headers: dict[tuple, str] = {}
    for t in store.q("SELECT table_id, mapping_json FROM raw_table WHERE mapping_json IS NOT NULL"):
        for m in json.loads(t["mapping_json"]):
            if m.get("field"):
                headers[(t["table_id"], m["field"])] = m.get("header", "")
    by_page: dict[tuple, list] = defaultdict(list)
    for kind in CORE:
        for r in store.record_views(kind):
            by_page[(r.doc_name, r.page_no, kind)].append(r)
    stats: dict[str, Counter] = defaultdict(Counter)
    kinds: dict[str, Counter] = defaultdict(Counter)
    lost, wrong, taken = [], [], set()
    labelled = _label_rows(rows)
    for lab in labelled:
        kind = _kind_of(set(lab["values"]))
        kinds[kind]["rows"] += 1
        order = ("description", "item_no") if kind == "boq_item" else KEY_ATTRS
        key_attr = next((a for a in order if a in lab["values"]), None)   # a cost row is found by its description
        best, best_n = None, 0
        for rec in by_page.get((lab["doc"], lab["page"], kind), []):
            if rec.record_id in taken:
                continue
            f = rec.fact(key_attr) if key_attr else None
            if f is None or not _same_value(lab["values"][key_attr], f, headers.get((rec.table_id, key_attr), ""), cfg):
                continue
            n = _matches(lab["values"], rec, cfg, headers)
            if n > best_n:
                best, best_n = rec, n
        for a in lab["values"]:
            stats[a]["labelled"] += 1
        if best is None:
            lost.append(lab)
            continue
        taken.add(best.record_id)
        kinds[kind]["found"] += 1
        for a, v in lab["values"].items():
            f = best.fact(a)
            if f is None:
                stats[a]["missing"] += 1
                wrong.append((lab, a, v, "(not stored)"))
            elif _same_value(v, f, headers.get((best.table_id, a), ""), cfg):
                stats[a]["correct"] += 1
                stats[a]["stored"] += 1
            else:
                stats[a]["stored"] += 1
                other = best.fact("type_text") if a == "structure_type" else None
                if other is not None and P.clean(other.raw_text).lower() == P.clean(v).lower():
                    # the cell was read as printed; the tool took the type from the table caption
                    # and kept this cell as the form of the structure
                    stats[a]["as_type_text"] += 1
                    continue
                wrong.append((lab, a, v, f.raw_text))
        for a in CORE[kind] - set(lab["values"]):
            if best.fact(a) is not None:
                stats[a]["stored"] += 1          # the tool stores a value where the label has none
                stats[a]["extra"] += 1
                wrong.append((lab, a, "(no label)", best.fact(a).raw_text))
    convention = sum(c["as_type_text"] for c in stats.values())
    out = {"rows": len(labelled), "rows_found": sum(k["found"] for k in kinds.values()), "convention": convention,
           "by_kind": {k: dict(v) for k, v in kinds.items()}, "attributes": {}, "lost": lost, "wrong": wrong}
    tot = Counter()
    for a, c in sorted(stats.items()):
        tot.update(c)
        out["attributes"][a] = {"labelled": c["labelled"], "stored": c["stored"], "correct": c["correct"],
                                "precision": c["correct"] / c["stored"] if c["stored"] else float("nan"),
                                "recall": c["correct"] / c["labelled"] if c["labelled"] else float("nan")}
    out["attributes"]["ALL"] = {"labelled": tot["labelled"], "stored": tot["stored"], "correct": tot["correct"],
                                "precision": tot["correct"] / tot["stored"] if tot["stored"] else float("nan"),
                                "recall": tot["correct"] / tot["labelled"] if tot["labelled"] else float("nan")}
    return out


def run_blind(store, cfg, labels_file, project: str | None = None, echo=print, show: int = 25) -> dict:
    """Extraction against labels typed blind from page images (rows_by_page.csv)."""
    rows = read_csv(Path(labels_file))
    if project:
        rows = [r for r in rows if r.get("project", "").strip() == project]
    if not rows:
        echo(f"No labels for this project in {labels_file}.")
        return {}
    res = evaluate_blind(store, cfg, rows)
    pages = len({(r["doc"], r["page"]) for r in rows})
    echo(f"Blind labels: {res['rows']} rows on {pages} pages. Rows found in the store: {res['rows_found']} "
         f"({res['rows_found'] / res['rows']:.3f}).")
    for kind, c in res["by_kind"].items():
        echo(f"  {kind:<14} rows {c.get('rows', 0):>4}  found {c.get('found', 0):>4}")
    echo(f"{'attribute':<22}{'labelled':>9}{'stored':>8}{'correct':>9}{'precision':>11}{'recall':>8}")
    for a, s in res["attributes"].items():
        echo(f"{a:<22}{s['labelled']:>9}{s['stored']:>8}{s['correct']:>9}{s['precision']:>11.3f}{s['recall']:>8.3f}")
    if res["convention"]:
        echo(f"  {res['convention']} structure_type labels are the cell of a 'Structure Type' column that the tool read "
             "correctly but stored as the form of the structure, because the table caption names the type.")
    lost_tables = Counter((l["doc"], l["page"], l["caption"][:50]) for l in res["lost"])
    for (doc, page, cap), n in lost_tables.most_common(show):
        echo(f"  rows not extracted: {n:>3}  {doc} p{page}  {cap!r}")
    for lab, a, v, got in res["wrong"][:show]:
        echo(f"  differs: {lab['doc']} p{lab['page']} row {lab['row']} {a}: label '{v}' | stored '{got}'")
    return res


def run_router_blind(store, cfg, labels_file, project: str | None = None, echo=print) -> dict:
    """Router agreement against page types typed from thumbnails (pages.csv with a project column)."""
    rows = [r for r in read_csv(Path(labels_file)) if not project or r.get("project", "").strip() == project]
    docs = {Path(d["path"]).name: d for d in store.documents()}
    n = hit = 0
    confusion: Counter = Counter()
    for lab in rows:
        d = docs.get(lab["doc"].strip())
        p = store.one("SELECT page_type FROM page WHERE doc_id = ? AND page_no = ?",
                      (d["doc_id"], int(lab["page"]))) if d else None
        if p is None:
            continue
        n += 1
        if p["page_type"] == lab["page_type"].strip():
            hit += 1
        else:
            confusion[(lab["page_type"].strip(), p["page_type"])] += 1
    echo(f"Router agreement on {n} blind labelled pages: {hit}/{n}")
    for (truth, got), c in sorted(confusion.items()):
        echo(f"  labelled {truth}, routed {got}: {c}")
    return {"n": n, "agree": hit, "confusion": {f"{a}->{b}": c for (a, b), c in confusion.items()}}
