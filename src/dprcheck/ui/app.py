"""DPR Validation Assistant: graphical interface (build spec section 11.3, extended).

One application for the reviewing officer. A DPR package is uploaded as a
project, checked with one button and reviewed on screen: the findings, the
evidence next to its two source pages, a summary, the documents and tables that
were read, and the exports. Nothing needs the command line.

Start it with the desktop launcher or with `dprcheck ui`.
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
from pathlib import Path

import pandas as pd
import pymupdf as fitz
import streamlit as st
from PIL import Image, ImageDraw

from dprcheck.config import load_config
from dprcheck.report.templates import SEVERITY_ORDER
from dprcheck.store.db import Store
from dprcheck.ui import projects as P

os.environ.setdefault("USE_HUB_KERNELS", "NO")
os.environ.setdefault("HF_HUB_OFFLINE", "1")          # all models run locally; no page leaves this machine
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

st.set_page_config(page_title="DPR Validation Assistant", page_icon="\U0001f6e3️", layout="wide")

VIEWS = ["New check", "Overview", "Findings", "Evidence", "Documents", "Export"]
SEVERITIES = ["Critical", "Major", "Minor", "Advisory"]
SEV_ICON = {"Critical": "⛔", "Major": "⚠️", "Minor": "ℹ️", "Advisory": "\U0001f4dd"}
REJECT_RULES = {"C01", "C02", "C03", "C04", "C05", "C06"}
REJECT_REASONS = {
    "unknown": "(no reason given)",
    "format_variant": "Same value, written in another unit or notation",
    "rounding": "Same value, at a different precision",
    "extraction_error": "The tool misread one of the values",
    "not_same_structure": "The two rows are not the same structure",
}
CLASS_LABEL = {
    "structure_schedule": "Structure list", "section_schedule": "Road section / cross section schedule",
    "boq": "Cost table", "summary_count": "Summary of structures", "drawing_list": "Drawing list",
    "title_block": "Drawing title block", "other": "Not used",
}


# ----------------------------------------------------------------------------- shared helpers

@st.cache_resource
def app_root() -> Path:
    return load_config(os.environ.get("DPRCHECK_ROOT")).root


def goto(view: str, **state) -> None:
    """Switch the view on the next run (a widget value cannot be changed after it is drawn)."""
    st.session_state["_goto"] = view
    for k, v in state.items():
        st.session_state[f"_set_{k}"] = v
    st.rerun()


def apply_pending() -> None:
    if "_goto" in st.session_state:
        st.session_state["view"] = st.session_state.pop("_goto")
    for key in [k for k in st.session_state if k.startswith("_set_")]:
        st.session_state[key[5:]] = st.session_state.pop(key)


def latest_run(store: Store) -> str | None:
    return store.scalar("SELECT run_id FROM finding ORDER BY finding_id DESC LIMIT 1") or store.current_run(create=False)


def load_findings(store: Store, cfg, run_id: str) -> pd.DataFrame:
    rows = store.q("SELECT f.*, e.label AS entity_label FROM finding f LEFT JOIN entity e USING(entity_id) "
                   "WHERE f.run_id = ?", (run_id,))
    recs = []
    for r in rows:
        detail = json.loads(r["detail_json"] or "{}")
        ev = detail.get("evidence") or []
        docs = sorted({e.get("doc") for e in ev if e.get("doc")} | ({detail.get("fields", {}).get("doc_b")} - {None}))
        pages = sorted({e.get("page") for e in ev if e.get("page")})
        recs.append({
            "No.": r["finding_id"], "Severity": r["severity"], "Rule": r["rule_id"],
            "Check": detail.get("rule_name") or cfg.rule_name(r["rule_id"]),
            "About": r["entity_label"] or "", "Observation": r["message"], "Route": r["route"],
            "Confidence": r["min_conf"], "Decision": r["officer_decision"] or "pending",
            "Pages": ", ".join(str(p) for p in pages), "Documents": ", ".join(docs), "_docs": docs,
            "_sev": SEVERITY_ORDER.get(r["severity"], 9),
        })
    df = pd.DataFrame(recs)
    if not df.empty:
        df = df.sort_values(["_sev", "Rule", "No."]).reset_index(drop=True)
    return df


@st.cache_data(show_spinner=False)
def render_page_image(path: str, page_no: int, bbox: tuple | None, zoom_to_box: bool, mtime: float,
                      target_px: float = 1500.0):
    """Render a page with the cell highlighted. Returns PNG bytes."""
    with fitz.open(path) as doc:
        page = doc[page_no - 1]
        rect = page.rect
        clip = None
        if zoom_to_box and bbox:
            pad_x, pad_y = max(120.0, rect.width * 0.12), max(90.0, rect.height * 0.10)
            clip = fitz.Rect(max(rect.x0, bbox[0] - pad_x), max(rect.y0, bbox[1] - pad_y),
                             min(rect.x1, bbox[2] + pad_x), min(rect.y1, bbox[3] + pad_y))
        width = (clip.width if clip else rect.width)
        scale = min(3.0, max(0.5, target_px / max(width, 1.0)))
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        if bbox:
            ox, oy = (clip.x0, clip.y0) if clip else (rect.x0, rect.y0)
            box = [(bbox[0] - ox) * scale - 3, (bbox[1] - oy) * scale - 3,
                   (bbox[2] - ox) * scale + 3, (bbox[3] - oy) * scale + 3]
            overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
            d = ImageDraw.Draw(overlay)
            d.rectangle(box, fill=(255, 214, 0, 70), outline=(214, 40, 40, 255), width=max(3, int(scale * 1.5)))
            img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def table_frame(cj: dict) -> pd.DataFrame:
    header = [h or f"column {i + 1}" for i, h in enumerate(cj.get("header") or [])]
    seen, names = {}, []
    for h in header:                       # column names must be unique for the grid
        seen[h] = seen.get(h, 0) + 1
        names.append(h if seen[h] == 1 else f"{h} ({seen[h]})")
    rows = cj.get("rows") or []
    data = [[c["t"] for c in r["cells"]][:len(names)] + [""] * max(0, len(names) - len(r["cells"])) for r in rows]
    df = pd.DataFrame(data, columns=names)
    df.insert(0, "page", [r["page"] for r in rows])
    df.insert(1, "row", [r["row_no"] for r in rows])
    return df


# ----------------------------------------------------------------------------- new check

def view_new(root: Path, projects: list[dict]):
    st.title("DPR Validation Assistant")
    st.caption("Technical schedule validation and cross-document consistency checking. "
               "Everything runs on this computer. No page leaves it.")
    st.subheader("Check a DPR")
    with st.container(border=True):
        name = st.text_input("Name of this check (optional)",
                             placeholder="for example: NH-515 Section 3, March 2023 submission")
        files = st.file_uploader("DPR files: reports, schedules, drawings as PDF; BOQ and cost estimates as Excel",
                                 type=P.FILE_TYPES, accept_multiple_files=True)
        roles = {}
        if files:
            st.markdown("**What is each file?** Leave it on automatic if you are not sure. Naming the technical "
                        "schedule and the report lets the tool check one against the other.")
            for f in files:
                c1, c2 = st.columns([3, 2])
                c1.markdown(f"\U0001f4c4 {f.name}  \n<small>{f.size / 1e6:.1f} MB</small>", unsafe_allow_html=True)
                roles[f.name] = c2.selectbox("Kind of document", list(P.ROLE_CHOICES), key=f"role_{f.name}",
                                             format_func=lambda k: P.ROLE_CHOICES[k], label_visibility="collapsed")
        use_models = st.toggle("Also use the AI models", value=False,
                               help="Off (recommended): rules on the text of the pages. This is the mode that was "
                                    "measured on real reports; about 20 seconds for 240 pages. "
                                    "On: scanned pages and scanned title blocks are read by OCR and unclear cases "
                                    "are judged by local models. Needs the graphics card and takes longer, and "
                                    "most findings are then sent to review because the models are not yet tuned.")
        ready = bool(files)
        if st.button("Run the check", type="primary", disabled=not ready):
            title = name.strip() or Path(files[0].name).stem.replace("_", " ")
            slug = P.create_project(root, title, [(f.name, f.getvalue()) for f in files], roles)
            run_with_progress(root, slug, use_models)
        if not ready:
            st.caption("Add at least one file to start.")

    st.subheader("Earlier checks")
    if not projects:
        st.info("No check yet. Upload a DPR above to start.")
        return
    for m in projects:
        with st.container(border=True):
            c1, c2, c3, c4 = st.columns([5, 1.2, 1.2, 1.2])
            status = (f"{m.get('findings', '?')} findings, last run {m.get('last_run', '')}"
                      if m["has_results"] else "not run yet")
            c1.markdown(f"**{m['name']}**  \n<small>{len(m['files'])} file(s): {', '.join(m['files'][:4])}"
                        f"{' ...' if len(m['files']) > 4 else ''} • {status}</small>", unsafe_allow_html=True)
            if c2.button("Open", key=f"open_{m['slug']}", disabled=not m["has_results"], type="primary"):
                goto("Overview", project=m["slug"])
            if c3.button("Run again", key=f"rerun_{m['slug']}"):
                run_with_progress(root, m["slug"], m.get("use_models", True))
            with c4.popover("Delete"):
                st.write(f"Delete **{m['name']}** with its uploaded files and all officer decisions?")
                if st.button("Yes, delete it", key=f"del_{m['slug']}"):
                    P.delete_project(root, m["slug"])
                    st.session_state.pop("project", None)
                    st.rerun()


def run_with_progress(root: Path, slug: str, use_models: bool):
    lines = {}
    with st.status("Checking the documents. Please keep this page open.", expanded=True) as status:
        if use_models:
            st.caption("The first check after starting the program loads the models and takes longer.")

        def progress(i, title, state, info):
            if state == "running":
                lines[i] = st.empty()
                lines[i].markdown(f"⏳ Step {i} of {len(P.STAGES)}: {title} ...")
            else:
                lines[i].markdown(f"✅ Step {i} of {len(P.STAGES)}: {title} ({info['seconds']:.1f} s)")
        try:
            out = P.run_project(root, slug, use_models, progress)
        except Exception as e:                       # show the reason instead of a broken page
            status.update(label="The check stopped with an error", state="error")
            st.error(f"{type(e).__name__}: {e}")
            st.caption("The uploaded files are kept. You can run the check again from the list below, "
                       "or with the AI models switched off.")
            return
        n = out.get("check", {}).get("findings", 0)
        status.update(label=f"Check complete: {n} findings", state="complete")
    goto("Overview", project=slug)


# ----------------------------------------------------------------------------- overview

def view_overview(store: Store, cfg, df: pd.DataFrame, run_id: str, meta: dict):
    st.title(meta.get("name", "Check"))
    st.info(cfg.templates.get("fixed_label", "Machine generated. Pending officer review.") +
            " The tool assists the reviewing officer. It states only what the documents print, with the page.")
    cols = st.columns(len(SEVERITIES) + 2)
    for col, s in zip(cols, SEVERITIES):
        col.metric(f"{SEV_ICON[s]} {s}", int((df["Severity"] == s).sum()) if not df.empty else 0)
    cols[-2].metric("To review by hand", int(((df["Route"] == "review") & (df["Decision"] == "pending")).sum()) if not df.empty else 0)
    cols[-1].metric("Decided", int((df["Decision"] != "pending").sum()) if not df.empty else 0)

    left, right = st.columns([3, 2])
    with left:
        st.subheader("Main observations")
        main = df[~df["Rule"].isin(["K05"])] if not df.empty else df
        if main.empty:
            st.success("No inconsistency was found in the tables that were read. See the advisories under "
                       "Findings for pages and cells that could not be read.")
        for _, r in main.head(12).iterrows():
            with st.container(border=True):
                c1, c2 = st.columns([8, 1])
                c1.markdown(f"{SEV_ICON.get(r['Severity'], '')} **{r['Check']}** • {r['Severity']} • "
                            f"{'review' if r['Route'] == 'review' else 'auto'} • {r['Decision']}  \n{r['Observation']}")
                if c2.button("Open", key=f"ov_{r['No.']}"):
                    goto("Evidence", finding_id=int(r["No."]))
        if len(main) > 12:
            st.caption(f"{len(main) - 12} more under Findings.")
    with right:
        st.subheader("What was read")
        n_pages = store.scalar("SELECT COUNT(*) FROM page") or 0
        n_unread = store.scalar("SELECT COUNT(*) FROM page WHERE status = 'unread'") or 0
        n_tables = store.scalar("SELECT COUNT(*) FROM raw_table WHERE table_class IS NOT 'title_block'") or 0
        n_used = store.scalar("SELECT COUNT(*) FROM raw_table WHERE table_class NOT IN ('other', 'title_block')") or 0
        n_rec = store.scalar("SELECT COUNT(*) FROM record") or 0
        n_match = store.scalar("SELECT COUNT(*) FROM entity e WHERE (SELECT COUNT(DISTINCT table_id) FROM record r "
                               "WHERE r.entity_id = e.entity_id) > 1") or 0
        a, b = st.columns(2)
        a.metric("Pages", n_pages, f"{n_unread} not read" if n_unread else "all read", delta_color="off")
        b.metric("Tables found", n_tables)
        a.metric("Tables used in checks", n_used)
        b.metric("Rows compared between two tables", n_match)
        st.caption(f"{n_rec} rows were turned into records. Tables that are not schedules, summaries or cost "
                   "tables (traffic, soil, surveys) are read but not checked. See Documents.")
        st.subheader("Findings by check")
        if not df.empty:
            t = df.groupby(["Rule", "Check"]).agg(Findings=("No.", "count"),
                                                  Review=("Route", lambda s: int((s == "review").sum()))).reset_index()
            st.dataframe(t, hide_index=True, width="stretch")
        run = store.one("SELECT * FROM run WHERE run_id = ?", (run_id,))
        info = json.loads(run["models_json"] or "{}") if run else {}
        with st.expander("Models and confidence"):
            rows = []
            for role, what in (("vision", "Page type, title block location"), ("ocr", "Scanned pages and title blocks"),
                               ("mapper", "Unknown column headers"), ("judge", "Why two values differ"),
                               ("matcher", "Same structure or not")):
                m = info.get(role) or {}
                rows.append({"Task": what, "Model": m.get("model") or "none (rules only)"})
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
            if cfg.calibrated:
                st.caption("Model confidences are calibrated on labelled data.")
            else:
                st.caption("Model confidences are uncalibrated. A finding that depends on an unsure model answer "
                           "is sent to review instead of being released automatically.")


# ----------------------------------------------------------------------------- findings

def view_findings(df: pd.DataFrame):
    st.title("Findings")
    if df.empty:
        st.info("This check has no findings.")
        return
    c1, c2, c3, c4, c5 = st.columns([2, 2, 3, 1.4, 1.6])
    queue = c5.toggle("Review queue", value=False,
                      help="Only findings that need a decision by hand and have none yet.")
    sev = c1.multiselect("Severity", SEVERITIES, default=[])
    rules = c2.multiselect("Check", sorted(df["Rule"].unique()),
                           format_func=lambda r: f"{r}  {df[df['Rule'] == r]['Check'].iloc[0]}", default=[])
    docs = c3.multiselect("Document", sorted({d for ds in df["_docs"] for d in ds}), default=[])
    route = c4.selectbox("Route", ["all", "auto", "review"], disabled=queue)
    view = df
    if queue:
        view = view[(view["Route"] == "review") & (view["Decision"] == "pending")]
    elif route != "all":
        view = view[view["Route"] == route]
    if sev:
        view = view[view["Severity"].isin(sev)]
    if rules:
        view = view[view["Rule"].isin(rules)]
    if docs:
        view = view[view["_docs"].apply(lambda ds: any(d in ds for d in docs))]
    search = st.text_input("Search in the observations", placeholder="for example: 23+130, subway, Table 8-13")
    if search.strip():
        view = view[view["Observation"].str.contains(search.strip(), case=False, regex=False)]
    st.caption(f"{len(view)} of {len(df)} findings. Click a row to open it with its source pages.")
    shown = view[["No.", "Severity", "Rule", "Check", "About", "Observation", "Pages", "Route", "Confidence", "Decision"]]
    event = st.dataframe(
        shown, width="stretch", hide_index=True, height=560, on_select="rerun", selection_mode="single-row",
        key=f"findings_table_{st.session_state.get('table_no', 0)}",
        column_config={"Observation": st.column_config.TextColumn(width="large"),
                       "Confidence": st.column_config.NumberColumn(format="%.2f",
                                                                   help="Lowest model confidence behind the finding. "
                                                                        "Empty: no model was involved.")})
    st.session_state["filtered_ids"] = [int(v) for v in view["No."].tolist()]
    sel = event.selection.rows if event and event.selection else []
    if sel:
        # a fresh table next time, so that coming back to the list does not reopen the same row
        goto("Evidence", finding_id=int(shown.iloc[sel[0]]["No."]),
             table_no=st.session_state.get("table_no", 0) + 1)


# ----------------------------------------------------------------------------- evidence

def show_sheet_rows(store: Store, doc_id: int, sheet: str, row_no: int | None):
    t = store.one("SELECT cells_json FROM raw_table WHERE doc_id = ? AND table_ref = ?", (doc_id, sheet))
    if not t:
        st.info("The sheet is not in the store.")
        return
    cj = json.loads(t["cells_json"])
    rows = cj["rows"]
    idx = next((i for i, r in enumerate(rows) if r["row_no"] == row_no), 0)
    lo, hi = max(0, idx - 4), min(len(rows), idx + 5)
    names, seen = [], {}
    for i, h in enumerate(cj["header"]):            # column names must be unique for the grid
        h = h or f"col {i + 1}"
        seen[h] = seen.get(h, 0) + 1
        names.append(h if seen[h] == 1 else f"{h} ({seen[h]})")
    data = [([c["t"] for c in r["cells"]] + [""] * len(names))[:len(names)] for r in rows[lo:hi]]
    df = pd.DataFrame(data, columns=names)
    df.insert(0, "row", [r["row_no"] for r in rows[lo:hi]])
    mark = [r["row_no"] == row_no for r in rows[lo:hi]]

    def hl(row):
        return ["background-color: #ffe9a8" if mark[row.name] else "" for _ in row]

    st.dataframe(df.style.apply(hl, axis=1), width="stretch", hide_index=True)


def show_evidence(store: Store, ev: dict, title: str):
    st.markdown(f"**{title}: {ev.get('doc', '')}**")
    ref = ev.get("ref") or ""
    row = f", row {ev['row_no']}" if ev.get("row_no") is not None else ""
    st.caption(f"page {ev.get('page', '?')}, {ref}{row}" + ("" if ev.get("parsed_ok", True) else "  |  value did not parse"))
    val = ev.get("value") if ev.get("value") not in (None, "") else "(empty)"
    st.markdown(f"Value read: `{val}`")
    doc = store.one("SELECT path FROM document WHERE doc_id = ?", (ev.get("doc_id"),))
    if not doc or not Path(doc["path"]).exists():
        st.warning("The source file is not on this computer any more.")
        return
    path = Path(doc["path"])
    if path.suffix.lower() != ".pdf":
        show_sheet_rows(store, ev["doc_id"], ref, ev.get("row_no"))
        return
    bbox = tuple(ev["bbox"]) if ev.get("bbox") else None
    with fitz.open(path) as d:
        r = d[ev["page"] - 1].rect
        large = r.width * r.height > 1.2e6
    zoom = st.toggle("Zoom to the highlighted cell",
                     value=bool(bbox) and (large or bool(st.session_state.get("zoom_default"))),
                     key=f"zoom_{title}_{ev.get('fact_id')}_{ev.get('page')}", disabled=bbox is None)
    st.image(render_page_image(str(path), int(ev["page"]), bbox, zoom, path.stat().st_mtime), width="stretch")
    if bbox is None:
        st.caption("No cell position is stored for this value. The whole page is shown.")


def view_evidence(store: Store, df: pd.DataFrame, cfg):
    st.title("Evidence")
    if df.empty:
        st.info("This check has no findings.")
        return
    all_ids = [int(v) for v in df["No."].tolist()]
    ids = [i for i in (st.session_state.get("filtered_ids") or all_ids) if i in all_ids] or all_ids
    fid = st.session_state.get("finding_id")
    if fid not in all_ids:
        fid = ids[0]
    if fid not in ids:
        ids = all_ids
    pos = ids.index(fid)
    n1, n2, n3, n4 = st.columns([1, 1, 1.4, 5])
    if n1.button("← Previous", disabled=pos <= 0):
        fid = ids[pos - 1]
    if n2.button("Next →", disabled=pos >= len(ids) - 1):
        fid = ids[pos + 1]
    if n3.button("Back to the list"):
        goto("Findings")
    st.session_state["finding_id"] = fid
    n4.caption(f"Finding {ids.index(fid) + 1} of {len(ids)}")
    r = store.one("SELECT f.*, e.label AS entity_label FROM finding f LEFT JOIN entity e USING(entity_id) "
                  "WHERE f.finding_id = ?", (fid,))
    if not r:
        st.warning("Finding not found.")
        return
    detail = json.loads(r["detail_json"] or "{}")
    steps = json.loads(r["probs_json"] or "[]")
    name = detail.get("rule_name") or cfg.rule_name(r["rule_id"])
    st.markdown(f"### {SEV_ICON.get(r['severity'], '')} {name}  <small>#{r['finding_id']} • {r['rule_id']}</small>",
                unsafe_allow_html=True)
    a, b, c, d = st.columns(4)
    a.metric("Severity", r["severity"])
    b.metric("Route", "Review by hand" if r["route"] == "review" else "Automatic")
    c.metric("Model confidence", "no model used" if r["min_conf"] is None else f"{r['min_conf']:.2f}")
    d.metric("Your decision", r["officer_decision"] or "pending")
    if r["entity_label"]:
        st.markdown(f"**About:** {r['entity_label']}")
    st.markdown(f"**Observation:** {r['message']}")
    if r["requirement"]:
        st.markdown(f"**Requirement relied upon:** {r['requirement']}")
    st.markdown(f"**Suggested compliance action:** {r['action']}")
    st.caption(cfg.templates.get("fixed_label", "Machine generated. Pending officer review.") +
               f"  Why this route: {r['route_reason']}.")

    with st.container(border=True):
        st.markdown("**Your decision**")
        note = st.text_input("Note (optional)", value=r["officer_note"] or "", key=f"note_{fid}")
        reason = None
        if r["rule_id"] in REJECT_RULES:
            keys = list(REJECT_REASONS)
            current = r["officer_class"] if r["officer_class"] in keys else keys[0]
            reason = st.selectbox("If you reject it: why is it not a conflict?", keys, index=keys.index(current),
                                  format_func=lambda k: REJECT_REASONS[k], key=f"reason_{fid}",
                                  help="Your answer teaches the tool: it is used to tune the model confidences.")
        b1, b2, b3, _ = st.columns([1.3, 1.3, 1, 5])
        for col, label, value in ((b1, "✓ Accept", "accepted"), (b2, "✗ Reject", "rejected"), (b3, "Clear", None)):
            if col.button(label, key=f"{label}_{fid}", type="primary" if value == "accepted" else "secondary"):
                oclass = "real_conflict" if value == "accepted" else (reason if value == "rejected" else None)
                if oclass == "unknown" or r["rule_id"] not in REJECT_RULES:
                    oclass = None
                store.conn.execute("UPDATE finding SET officer_decision = ?, officer_note = ?, officer_class = ? "
                                   "WHERE finding_id = ?", (value, note or None, oclass, fid))
                store.commit()
                st.rerun()

    ev = detail.get("evidence") or []
    if ev:
        cols = st.columns(2 if len(ev) > 1 else 1)
        with cols[0]:
            show_evidence(store, ev[0], "Source A")
        if len(ev) > 1:
            with cols[1]:
                show_evidence(store, ev[1], "Source B")
        for extra in ev[2:8]:
            st.caption(f"Also used: {extra.get('doc')}, page {extra.get('page')}, {extra.get('ref')}: "
                       f"{extra.get('attribute')} = {extra.get('value')}")
    else:
        st.caption("This finding has no page level evidence.")
    with st.expander("Model steps behind this finding"):
        if steps:
            st.dataframe(pd.DataFrame([{
                "Question": s.get("question"), "Model": s.get("model"), "Answer": s.get("answer"),
                "Confidence": s.get("conf"), "Cleared threshold": s.get("ok"), "Abstained": s.get("abstain")}
                for s in steps]), hide_index=True, width="stretch")
        else:
            st.write("None. This finding comes from rules in plain code on values read from the text of the page.")


# ----------------------------------------------------------------------------- documents

def view_documents(store: Store, cfg):
    st.title("Documents")
    tab_pages, tab_used, tab_other, tab_viewer = st.tabs(["Pages", "Tables used in the checks",
                                                          "Tables not used", "Page viewer"])
    pages = pd.DataFrame([dict(r) for r in store.q(
        "SELECT d.path, d.doc_role, p.page_no, p.page_type, p.status, p.unread_reason FROM page p "
        "JOIN document d USING(doc_id) ORDER BY d.doc_id, p.page_no")])
    with tab_pages:
        if pages.empty:
            st.info("No pages.")
        else:
            pages["Document"] = pages["path"].apply(lambda p: Path(p).name)
            st.markdown("**Pages by kind**")
            st.dataframe(pages.pivot_table(index="Document", columns="page_type", values="page_no", aggfunc="count",
                                           fill_value=0), width="stretch")
            unread = pages[pages["status"] == "unread"]
            st.markdown(f"**Pages that were not read: {len(unread)}**")
            if len(unread):
                st.caption("Their content is covered by no check. Each one is also listed as an advisory finding.")
                st.dataframe(unread[["Document", "page_no", "page_type", "unread_reason"]].rename(
                    columns={"page_no": "Page", "page_type": "Kind", "unread_reason": "Reason"}),
                    hide_index=True, width="stretch")
            else:
                st.success("Every page was read.")
    tables = store.q("SELECT t.*, d.path FROM raw_table t JOIN document d USING(doc_id) "
                     "WHERE t.table_class IS NOT 'title_block' ORDER BY t.doc_id, t.first_page, t.table_id")
    used = [t for t in tables if t["table_class"] not in (None, "other")]
    with tab_used:
        if not used:
            st.info("No table passed as a schedule, a summary or a cost table.")
        else:
            labels = {t["table_id"]: f"{Path(t['path']).name}  p{t['first_page']}"
                      f"{'-' + str(t['last_page']) if t['last_page'] != t['first_page'] else ''}  •  "
                      f"{t['table_ref']}  •  {CLASS_LABEL.get(t['table_class'], t['table_class'])}" for t in used}
            tid = st.selectbox(f"{len(used)} tables", list(labels), format_func=lambda k: labels[k])
            t = next(x for x in used if x["table_id"] == tid)
            cj = json.loads(t["cells_json"])
            if t["caption"]:
                st.markdown(f"**{t['caption']}**")
            mapping = [m for m in json.loads(t["mapping_json"] or "[]") if m.get("field")]
            if mapping:
                st.caption("Columns understood: " + "; ".join(
                    f"“{m['header'][:40]}” → {cfg.attribute_label(m['field'])}" for m in mapping))
            st.dataframe(table_frame(cj), hide_index=True, width="stretch", height=460)
            if Path(t["path"]).suffix.lower() == ".pdf" and Path(t["path"]).exists():
                with st.expander(f"Show page {t['first_page']} of {Path(t['path']).name}, where this table starts"):
                    st.image(render_page_image(t["path"], int(t["first_page"]), None, False,
                                               Path(t["path"]).stat().st_mtime, 1300.0), width="stretch")
    with tab_other:
        from dprcheck.eval.coverage import collect
        res = collect(store, cfg)
        missed = [m for m in res["skipped"] if not m["reason"].startswith("about the existing")]
        st.caption(f"{len(tables) - len(used)} tables were read and not used. Most are outside the checks "
                   "(traffic, soil, surveys). The ones below look relevant by their caption or header; "
                   "have a look whether a schedule is among them.")
        if missed:
            st.dataframe(pd.DataFrame([{"Document": m["doc"], "Page": m["page"], "Table": m["ref"],
                                        "Caption": m["caption"], "Rows": m["rows"], "Why not used": m["reason"]}
                                       for m in missed]), hide_index=True, width="stretch")
        else:
            st.success("No relevant-looking table was left out.")
    with tab_viewer:
        docs = [d for d in store.documents() if Path(d["path"]).suffix.lower() == ".pdf" and Path(d["path"]).exists()]
        if not docs:
            st.info("No PDF document.")
        else:
            paths = [d["path"] for d in docs]
            start = st.session_state.get("viewer_doc")
            c1, c2 = st.columns([3, 1])
            path = c1.selectbox("Document", paths, index=paths.index(start) if start in paths else 0,
                                format_func=lambda p: Path(p).name)
            with fitz.open(path) as d:
                n = d.page_count
            page_no = c2.number_input("Page", min_value=1, max_value=n,
                                      value=min(int(st.session_state.get("viewer_page", 1)), n))
            row = store.one("SELECT p.page_type, p.status FROM page p JOIN document d USING(doc_id) "
                            "WHERE d.path = ? AND p.page_no = ?", (path, int(page_no)))
            if row:
                st.caption(f"Page {page_no} of {n} • kind: {row['page_type']} • {row['status']}")
            st.image(render_page_image(path, int(page_no), None, False, Path(path).stat().st_mtime, 1300.0),
                     width="stretch")


# ----------------------------------------------------------------------------- export

def view_export(root: Path, store: Store, cfg, run_id: str, meta: dict, df: pd.DataFrame):
    st.title("Export")
    from dprcheck.report.excel import export_xlsx
    st.subheader("Review report")
    c1, c2 = st.columns(2)
    with tempfile.TemporaryDirectory() as tmp:
        xlsx = export_xlsx(store, cfg, Path(tmp) / "findings.xlsx", run_id=run_id).read_bytes()
    c1.download_button("⬇ Spreadsheet (Excel)", data=xlsx, file_name=f"{meta.get('slug', 'dpr')}_findings.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type="primary")
    c1.caption("One row per finding with both sources, the requirement, the suggested action and your decision. "
               "Further sheets: pages not read, settings of the run, differences that were dropped as harmless.")
    if c2.button("Prepare the PDF report"):
        from dprcheck.report.pdf import export_pdf
        with tempfile.TemporaryDirectory() as tmp:
            st.session_state["pdf_bytes"] = export_pdf(store, cfg, Path(tmp) / "report.pdf", run_id=run_id).read_bytes()
            st.session_state["pdf_for"] = (meta.get("slug"), run_id)
    if st.session_state.get("pdf_for") == (meta.get("slug"), run_id):
        c2.download_button("⬇ PDF report", data=st.session_state["pdf_bytes"],
                           file_name=f"{meta.get('slug', 'dpr')}_review_report.pdf", mime="application/pdf")
    c2.caption("The same content laid out for reading and printing.")

    st.subheader("For the engineer and the administrator")
    with st.expander("Tolerances, severities and code limits"):
        st.write("Every tolerance and severity the tool uses is a placeholder until a highway engineer confirms it, "
                 "and no limit from an IRC code or MoRTH requirement is loaded. The sign-off sheet lists each value.")
        from dprcheck.report.signoff import export_signoff
        with tempfile.TemporaryDirectory() as tmp:
            data = export_signoff(cfg, Path(tmp) / "config_review.xlsx").read_bytes()
        st.download_button("⬇ Sign-off sheet (Excel)", data=data, file_name="dpr_check_config_review.xlsx")
        tol = cfg.rules.get("tolerances") or {}
        st.dataframe(pd.DataFrame([{"Setting": k, "Value in use": "(not set)" if v is None else str(v)}
                                   for k, v in tol.items()]),
                     hide_index=True, width="stretch")
    with st.expander("Teach the tool from your decisions"):
        n_dec = int((df["Decision"] != "pending").sum()) if not df.empty else 0
        st.write(f"You have decided {n_dec} findings in this check. Each Accept or Reject is an example for the "
                 "models. About 50 decided consistency findings are needed before the model confidences can be tuned.")
        if st.button("Save my decisions as examples"):
            from dprcheck.eval.harvest import write_labels
            msgs = []
            write_labels(store, cfg, cfg.path("labels"), echo=msgs.append)
            for m in msgs:
                st.write(m)
        st.caption("Tuning itself needs the models and is run by the administrator (`dprcheck calibrate`).")
    with st.expander("This check"):
        st.write(f"Files: {', '.join(meta.get('files', []))}")
        st.write(f"Last run: {meta.get('last_run', 'unknown')}"
                 + (f", {meta['seconds']} s" if meta.get("seconds") else "")
                 + (", with AI models" if meta.get("use_models") else ", rules only"))
        c1, c2 = st.columns(2)
        if c1.button("Run again with AI models"):
            run_with_progress(root, meta["slug"], True)
        if c2.button("Run again, rules only"):
            run_with_progress(root, meta["slug"], False)
        st.caption("Your decisions are kept when a check is run again.")


# ----------------------------------------------------------------------------- main

def main():
    root = app_root()
    if "booted" not in st.session_state:             # a link such as ?project=dpr-1&view=Evidence&finding=12
        st.session_state["booted"] = True
        qp = st.query_params
        if qp.get("project"):
            st.session_state["project"] = qp.get("project")
        if qp.get("view") in VIEWS:
            st.session_state["view"] = qp.get("view")
        if str(qp.get("finding", "")).isdigit():
            st.session_state["finding_id"] = int(qp.get("finding"))
        st.session_state["zoom_default"] = qp.get("zoom") == "1"
    apply_pending()
    if "imported" not in st.session_state:
        P.import_existing(root)                      # earlier command line runs appear as checks
        st.session_state["imported"] = True
    projects = P.list_projects(root)
    done = [m for m in projects if m["has_results"]]

    st.sidebar.markdown("## \U0001f6e3️ DPR Validation Assistant")
    slug = None
    if done:
        slugs = [m["slug"] for m in done]
        if st.session_state.get("project") not in slugs:
            st.session_state["project"] = slugs[0]
        slug = st.sidebar.selectbox("Check", slugs, key="project",
                                    format_func=lambda s: next(m["name"] for m in done if m["slug"] == s))
    if st.session_state.get("view") not in VIEWS or (not done and st.session_state.get("view") != "New check"):
        st.session_state["view"] = "New check" if not done else "Overview"
    view = st.sidebar.radio("View", VIEWS if done else ["New check"], key="view")
    st.sidebar.divider()
    st.sidebar.caption("Machine generated findings assist the reviewing officer and stay pending until decided. "
                       "All processing is local.")

    if view == "New check" or slug is None:
        view_new(root, projects)
        return
    cfg = P.project_cfg(root, slug)
    meta = next(m for m in done if m["slug"] == slug)
    try:
        store = Store(cfg.db_path)
    except sqlite3.Error as e:
        st.error(f"The results of this check could not be opened: {e}")
        return
    run_id = latest_run(store)
    df = load_findings(store, cfg, run_id) if run_id else pd.DataFrame()
    if view == "Overview":
        view_overview(store, cfg, df, run_id, meta)
    elif view == "Findings":
        view_findings(df)
    elif view == "Evidence":
        view_evidence(store, df, cfg)
    elif view == "Documents":
        view_documents(store, cfg)
    else:
        view_export(root, store, cfg, run_id, meta, df)
    store.close()


main()
