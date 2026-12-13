"""The project functions behind the graphical interface: upload, run, list, delete."""
import shutil
from pathlib import Path

from dprcheck.eval import synth
from dprcheck.store.db import Store
from dprcheck.ui import projects as P

REPO = Path(__file__).resolve().parents[1]


def test_upload_run_list_delete(tmp_path):
    root = tmp_path / "app"
    shutil.copytree(REPO / "config", root / "config")
    synth.build(tmp_path / "pkg")
    files = [(f.name, f.read_bytes()) for f in sorted((tmp_path / "pkg").iterdir()) if f.suffix in (".pdf", ".xlsx")]
    roles = {"Schedule_B_Technical_Schedules.pdf": "schedule", "Main_Report_Chapter_5_Structures.pdf": "report",
             "Drawings_Volume_IX_Structures.pdf": "drawing", "BOQ_Cost_Estimate.xlsx": "auto",
             "../../evil.pdf": "other"}
    slug = P.create_project(root, "My first check!", files + [("../../evil.pdf", b"%PDF-1.4")], roles)
    assert slug == "my-first-check"
    folder = P.project_path(root, slug)
    assert (folder / "files" / "evil.pdf").exists() and not (tmp_path / "evil.pdf").exists()   # no path escape
    (folder / "files" / "evil.pdf").unlink()
    assert P.create_project(root, "My first check!", files[:1], {}) == "my-first-check-2"      # names never clash

    seen = []
    out = P.run_project(root, slug, use_models=False, progress=lambda i, title, state, info: seen.append((i, state)))
    assert [s for s in seen if s[1] == "done"] == [(i, "done") for i in range(1, 6)]
    assert out["check"]["findings"] > 20

    listed = {m["slug"]: m for m in P.list_projects(root)}
    assert listed[slug]["has_results"] and listed[slug]["findings"] == out["check"]["findings"]
    assert not listed["my-first-check-2"]["has_results"]
    store = Store(P.project_cfg(root, slug).db_path)
    roles_in_db = {Path(d["path"]).name: d["doc_role"] for d in store.documents()}
    store.close()
    assert roles_in_db["Schedule_B_Technical_Schedules.pdf"] == "schedule"
    assert roles_in_db["BOQ_Cost_Estimate.xlsx"] == "boq"            # left on automatic

    P.delete_project(root, slug)
    assert slug not in {m["slug"] for m in P.list_projects(root)}
