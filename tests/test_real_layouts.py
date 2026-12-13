"""Tests for layouts met in real reports: one document that prints a table twice,
headers with modifier words, merged cells, spacer columns and nested cost tables.
All values are invented."""
import pytest

from dprcheck.extract import parsers as P
from dprcheck.extract.columns import lookup_alias, map_columns
from dprcheck.extract.records import structure_type_of
from dprcheck.extract.tables import classify_and_map
from dprcheck.match.blocking import caption_title, counterpart_tables
from dprcheck.readers.native import _carry_merged_cells, _compact_columns, _is_header_repeat, table_ref

BASE = dict(chainage_m="12+450", structure_type="Minor Bridge", span_arrangement="3 x 20.0",
            total_length_m="60.00", deck_width_m="12.50")


# ----------------------------------------------------------------------------- parsers

@pytest.mark.parametrize("text,metres", [
    ("63+90 4", 63904.0),                         # a number broken by a line wrap
    ("Km 23+130 of the expressway", 23130.0),     # a location that states one chainage
    ("Underpass at Ch. 24+700", 24700.0),
])
def test_chainage_repairs(text, metres):
    assert P.parse_chainage(text).value == metres


@pytest.mark.parametrize("text", ["20+980 21+170", "20+160 to 20+980", "between 12+450 and 13+100"])
def test_chainage_refuses_two_chainages(text):
    assert not P.parse_chainage(text).ok


def test_single_span_needs_its_unit_and_nil_is_zero():
    assert P.parse_span_arrangement("4 m").value == [{"count": 1, "length_m": 4.0}]
    assert not P.parse_span_arrangement("4").ok
    assert P.parse_count("NIL").value == 0 and not P.parse_count("-").ok
    assert P.parse_length("2 x 12.5", per_unit=True).value == 12.5
    assert not P.parse_length("2 x 12.5").ok
    assert P.money_scale("TOTAL CIVIL COST (in crores)") == 1e7 and P.money_scale("Amount (Rs)") == 1.0


# ----------------------------------------------------------------------------- headers and classes

def test_header_lookup_variants(cfg):
    alias = cfg.header_alias_map("structure")
    assert lookup_alias("Proposed Span Arrangement (No. x Length)", alias, cfg)[0] == "span_arrangement"
    assert lookup_alias("Design chainag e (Km)", alias, cfg)[0] == "chainage_m"            # broken by a wrap
    assert lookup_alias("Propose d Total Length (m)", alias, cfg)[0] == "total_length_m"
    assert lookup_alias("Width of proposed structure (m)", alias, cfg)[0] == "deck_width_m"
    assert lookup_alias("Design Chainage of Main Carriageway", alias, cfg)[0] == "chainage_m"
    assert lookup_alias("Proposed Span (Unit x Span x Height)m", alias, cfg)[0] == "span_arrangement"
    assert lookup_alias("Type of Intersection", alias, cfg) is None                       # no "<type> of" rule
    # a column about the existing asset maps to no field
    assert lookup_alias("Existing Span Arrangement", alias, cfg)[:2] == ("none", "existing")
    assert lookup_alias("Type of Ex. Culvert", alias, cfg)[:2] == ("none", "existing")


def test_start_and_end_chainage_columns(cfg):
    rows = [["1", "20+160", "20+520", "360", "Elevated Structure"]]
    m = map_columns(["S. No.", "Design Chainage", "Design Chainage", "Length (m)", "Proposed Structure"],
                    rows, "structure", cfg, fallbacks=False)
    assert [x["field"] for x in m] == [None, "chainage_m", "to_chainage_m", "total_length_m", "structure_type"]


def test_class_needs_its_signature(cfg):
    rows = [["1", "55+335", "1 x 13.5", "13.5"], ["2", "56+744", "1 x 27", "27.0"]]
    cls, how, _ = classify_and_map("Table 6.9b: Details of Minor Bridges Proposed",
                                   ["Sl No.", "Design chainage (Km)", "Proposed Span Arrangement", "Proposed Total Length (m)"],
                                   rows, cfg)
    assert cls == "structure_schedule"
    # looks like a schedule by its words, but holds no chainage
    cls, _, _ = classify_and_map("Table 4.18 : Criteria for Sub Soil Investigation",
                                 ["Sl No.", "Description", "Span", "Location of Boring"],
                                 [["1", "Overall Length 6m-30m", "Single", "One abutment location"]], cfg)
    assert cls == "other"
    # an intersection list: a chainage and a "Type" column whose values are not structure types
    cls, _, _ = classify_and_map("Table 6.13b: Improvement Proposals of Minor Intersections",
                                 ["Sl no.", "Design Chainage", "Type", "Side", "Remarks"],
                                 [["1", "55+790", "Minor", "LHS", "Median opening"]], cfg)
    assert cls == "other"
    # a table about the existing asset is not checked
    cls, how, _ = classify_and_map("Table 2.8 : Summary of Existing Structures", ["Type of Structure", "Nos."],
                                   [["Minor Bridge", "4"]], cfg)
    assert cls == "other" and how["method"] == "existing"


def test_structure_type_from_cell_caption_and_shape(cfg):
    assert structure_type_of("VUP", "underpass", cfg) == (P.Parsed("vup", None, True), "cell")
    assert structure_type_of("RCC I-Girder", "minor_bridge", cfg)[1] == "caption"
    assert structure_type_of("Box", None, cfg)[0].value == "box_culvert"
    assert structure_type_of("Box", "subway", cfg)[0].value == "subway"          # a specific caption wins
    assert structure_type_of("Box", "culvert", cfg)[0].value == "box_culvert"    # a general caption does not
    assert structure_type_of("", "culvert", cfg)[0].value == "culvert"
    assert not structure_type_of("Steel truss", None, cfg)[0].ok


# ----------------------------------------------------------------------------- reading

def cell(t, x0, x1, y0=0.0, y1=10.0):
    return {"t": t, "b": [x0, y0, x1, y1]}


def test_merged_cell_is_carried_down():
    rows = [[cell("1", 0, 20, 0, 30), cell("20+160", 20, 80, 0, 10)],
            [{"t": "", "b": None}, cell("20+520", 20, 80, 10, 20)],
            [{"t": "", "b": None}, cell("20+680", 20, 80, 20, 30)],
            [{"t": "", "b": None}, cell("21+000", 20, 80, 30, 40)]]      # below the merged cell
    _carry_merged_cells(rows)
    assert [r[0]["t"] for r in rows] == ["1", "1", "1", ""]
    assert rows[1][0].get("v") and not rows[3][0].get("v")


def test_spacer_columns_are_rebuilt():
    header = [cell("", 0, 5), cell("S No", 5, 35), cell("", 35, 40), cell("", 40, 45), cell("Chainage", 45, 135),
              cell("", 135, 140)]
    data = [cell("1", 0, 40, 10, 20), {"t": "", "b": None}, {"t": "", "b": None},
            cell("57+603", 40, 140, 10, 20), {"t": "", "b": None}, {"t": "", "b": None}]
    out = _compact_columns([header, data])
    assert [c["t"] for c in out[0]] == ["S No", "Chainage"]
    assert [c["t"] for c in out[1]] == ["1", "57+603"]
    plain = [[cell("a", 0, 50), cell("b", 50, 100)]]
    assert _compact_columns(plain) is plain                       # an ordinary grid is left alone


def test_header_repeat_and_caption_helpers():
    keys, words = ["sno", "designchainage", "span"], {"sno", "designchainage", "span"}
    assert _is_header_repeat([{"t": "S. No."}, {"t": "Design Chainage"}, {"t": "Span"}], keys, words)
    assert not _is_header_repeat([{"t": "7"}, {"t": "66+891"}, {"t": "1x30"}], keys, words)
    assert table_ref("Table 6.12.A: Details of Underpasses", 1, 1) == "Table 6.12.A"
    assert table_ref("Table 0-10: Proposal for Subway", 1, 1) == "Table 0-10"
    assert caption_title("Table 0-10: Proposal for Subway") == "proposal for subway"
    assert caption_title("Table 8-13: Proposal for Subway (contd.)") == "proposal for subway"


# ----------------------------------------------------------------------------- one document, two tables

def two_tables(b, title_a="Table 0-10: Proposal for Subway", title_b="Table 8-13: Proposal for Subway"):
    b.table("report.pdf", "Table 0-10", "structure_schedule", caption=title_a)
    b.table("report.pdf", "Table 8-13", "structure_schedule", caption=title_b)


def test_counterpart_tables_by_title_and_by_content(b):
    two_tables(b)
    b.structure("report.pdf", "Table 0-10", **BASE)
    b.structure("report.pdf", "Table 8-13", **BASE)
    cps = counterpart_tables(b.store)
    assert cps[b.tables[("report.pdf", "Table 0-10")]] == {b.tables[("report.pdf", "Table 8-13")]}
    # "major" and "minor" bridge tables are different lists
    b.table("report.pdf", "T-major", "structure_schedule", caption="Table 6.9a: Details of Major Bridges Proposed")
    b.table("report.pdf", "T-minor", "structure_schedule", caption="Table 6.9b: Details of Minor Bridges Proposed")
    b.structure("report.pdf", "T-major", **{**BASE, "chainage_m": "70+000", "structure_type": "Major Bridge"})
    b.structure("report.pdf", "T-minor", **{**BASE, "chainage_m": "80+000"})
    assert b.tables[("report.pdf", "T-minor")] not in counterpart_tables(b.store).get(b.tables[("report.pdf", "T-major")], set())
    # the same chainages under another caption are the same list
    b.table("report.pdf", "A", "structure_schedule", caption="Table 1.4 Details of Major Bridges")
    b.table("report.pdf", "B", "structure_schedule", caption=None)
    for ch in ("87+437", "103+164", "104+012"):
        b.structure("report.pdf", "A", **{**BASE, "chainage_m": ch, "structure_type": "Major Bridge"})
        b.structure("report.pdf", "B", **{**BASE, "chainage_m": ch, "structure_type": "Major Bridge"})
    assert b.tables[("report.pdf", "B")] in counterpart_tables(b.store)[b.tables[("report.pdf", "A")]]


def test_executive_summary_against_chapter(b):
    two_tables(b)
    b.structure("report.pdf", "Table 0-10", **{**BASE, "total_length_m": "90m"})
    b.structure("report.pdf", "Table 8-13", **{**BASE, "total_length_m": "100m"})
    b.structure("report.pdf", "Table 0-10", **{**BASE, "chainage_m": "24+600"})     # only in the summary
    b.structure("report.pdf", "Table 8-13", **{**BASE, "chainage_m": "24+120"})     # only in the chapter
    b.match()
    c03 = b.mismatches(only={"C03"})
    assert len(c03) == 1 and c03[0].detail["difference"] == 10.0
    k01 = b.mismatches(only={"K01"})
    assert sorted(m.detail["template"] for m in k01) == ["K01_counterpart", "K01_counterpart"]
    assert sorted(b.store.entity(m.entity_id)["chainage_m"] for m in k01) == [24120.0, 24600.0]


def test_unrelated_tables_of_one_document_are_not_matched(b):
    b.table("report.pdf", "Main", "structure_schedule", caption="Table 0-5: Structures on the main carriageway")
    b.table("report.pdf", "Service", "structure_schedule", caption="Table 0-9: Structures on the service road")
    a = b.structure("report.pdf", "Main", **{**BASE, "total_length_m": "360"})
    c = b.structure("report.pdf", "Service", **{**BASE, "total_length_m": "820"})   # same type and chainage
    b.match()
    ents = [b.store.scalar("SELECT entity_id FROM record WHERE record_id = ?", (r,)) for r in (a, c)]
    assert ents[0] != ents[1]
    assert b.mismatches(only={"C03", "K01"}) == []


def test_counterpart_rows_at_one_chainage_are_one_row_even_when_the_type_differs(b):
    two_tables(b)
    b.structure("report.pdf", "Table 0-10", **BASE)
    b.structure("report.pdf", "Table 8-13", **{**BASE, "structure_type": "Major Bridge"})
    b.match()
    assert [m.rule_id for m in b.mismatches(only={"C01", "K01"})] == ["C01"]


def test_summary_counts_a_repeated_structure_once(b):
    two_tables(b, "Table 1.4 Details of Minor Bridges", "Table 3.4: Details of Minor Bridge.")
    for ch in ("1+000", "2+000", "3+000"):
        b.structure("report.pdf", "Table 0-10", **{**BASE, "chainage_m": ch})
        b.structure("report.pdf", "Table 8-13", **{**BASE, "chainage_m": ch})
    b.summary("report.pdf", structure_type="Minor Bridges", count="03")
    b.summary("report.pdf", structure_type="Flyover", count="2")
    b.match()
    k03 = b.mismatches(only={"K03"})
    assert [m.detail["template"] for m in k03] == ["K03_none"]            # 3 against 3 is fine; no flyover row read
    assert k03[0].detail["review_reason"]


def test_two_summary_tables_with_one_title(b):
    b.table("report.pdf", "Table 1.3", "summary_count", caption="Table 1.3 Summary of Structures")
    b.table("report.pdf", "Table 3.3", "summary_count", caption="Table- 3.3 Summary of Structures")
    b.summary("report.pdf", "Table 1.3", structure_type="ROB", count="1")
    b.summary("report.pdf", "Table 3.3", structure_type="ROB", count="2")
    b.match()
    assert "K03_counterpart" in [m.detail.get("template") for m in b.mismatches(only={"K03"})]


def test_boq_amount_between_two_abstracts(b):
    b.table("report.pdf", "Table 1.20", "boq", caption="Table 1.20 Abstract of Cost Estimate")
    b.table("report.pdf", "Table 10.1", "boq", caption="Table 10.1 Abstract of Cost Estimate")
    b.boq("report.pdf", "Table 1.20", item_no="1", description="Site Clearance", amount="23,874,902.98")
    b.boq("report.pdf", "Table 10.1", item_no="1", description="Site Clearance", amount="1,96,52,908.29")
    b.boq("report.pdf", "Table 1.20", item_no="2", description="Earthwork", amount="100.00")
    b.boq("report.pdf", "Table 10.1", item_no="2", description="Earthwork", amount="100.00")
    b.match()
    c06 = b.mismatches(only={"C06"})
    assert len(c06) == 1 and c06[0].detail["fields"]["item_no"] == "1"
    assert b.mismatches(only={"A03"}) == []          # the same item in two tables is not a duplicate


def test_nested_cost_abstract(b):
    rows = [("BILL 1", "Earthwork", "100"), ("BILL 2", "Pavement", "200"), ("1", "Civil Cost for Highways", "300"),
            ("", "Culvert", "40"), ("", "Bridge", "60"), ("2", "Civil Cost for Structures", "100")]
    for no, desc, amt in rows:
        b.boq("boq.xlsx", item_no=no, description=desc, amount=amt)
    b.boq("boq.xlsx", role="total", description="Total Civil Cost (1+2)", amount="400")
    b.boq("boq.xlsx", role="total", description="Total Civil Cost per km", amount="14.27")
    b.match()
    assert b.mismatches(only={"A02"}) == []          # 300 and 100 are subtotals; "per km" is not a sum
    b.boq("boq.xlsx", "Bill 2", description="Road works", item_no="1", amount="72,11,51,855")
    b.boq("boq.xlsx", "Bill 2", description="Structures", item_no="2", amount="27,88,48,145")
    tot = b.boq("boq.xlsx", "Bill 2", role="total", description="TOTAL CIVIL COST (in crores)", amount="100.00")
    b.store.conn.execute("UPDATE fact SET unit = 'header x1; label x1e+07' WHERE record_id = ? AND attribute = 'amount'", (tot,))
    b.store.commit()
    assert b.mismatches(only={"A02"}) == []          # 100.00 crore is the sum of items printed in rupees


# ----------------------------------------------------------------------------- cross section schedules and cost tables

def test_title_rows_above_the_header_are_skipped():
    from dprcheck.readers.native import split_header
    rows = [[cell("Bharatmala BOQ - Package 4", 0, 300), cell("Bharatmala", 0, 300), cell("Bharatmala", 0, 300)],
            [cell("ABSTRACT OF COST", 0, 300), {"t": "", "b": None}, {"t": "", "b": None}],
            [cell("Item", 0, 50), cell("Bill Description", 50, 200), cell("Amount (Rs)", 200, 300)],
            [cell("BILL# 01", 0, 50), cell("Earthwork", 50, 200), cell("100", 200, 300)],
            [cell("BILL# 02", 0, 50), cell("Pavement", 50, 200), cell("200", 200, 300)]]
    header, data, used = split_header(rows)
    assert header == ["Item", "Bill Description", "Amount (Rs)"] and used == 3 and len(data) == 2


def test_rows_split_by_inner_rules_are_joined():
    from dprcheck.readers.native import _merge_split_rows
    box = lambda t, x0, x1, y0, y1, v=False: {"t": t, "b": [x0, y0, x1, y1], **({"v": True} if v else {})}
    rows = [[box("4", 0, 20, 0, 30), box("56+440", 20, 80, 0, 30), box("56+900", 80, 140, 0, 30), box("Typical cross section", 140, 300, 0, 10)],
            [box("4", 0, 20, 0, 30, True), box("56+440", 20, 80, 0, 30, True), box("56+900", 80, 140, 0, 30, True), box("for new construction", 140, 300, 10, 20)],
            [box("5", 0, 20, 30, 40), box("56+900", 20, 80, 30, 40), box("57+588", 80, 140, 30, 40), box("Typical cross section", 140, 300, 30, 40)]]
    out = _merge_split_rows(rows)
    assert len(out) == 2 and out[0][3]["t"] == "Typical cross section for new construction"
    # a row with its own chainages is a row of its own, even when other cells are merged
    rows = [[box("1", 0, 20, 0, 20), box("20+160", 20, 80, 0, 10), box("20+520", 80, 140, 0, 10), box("Elevated", 140, 300, 0, 20)],
            [box("1", 0, 20, 0, 20, True), box("20+520", 20, 80, 10, 20), box("20+680", 80, 140, 10, 20), box("Elevated", 140, 300, 0, 20, True)]]
    assert len(_merge_split_rows(rows)) == 2


def tcs_tables(b):
    b.table("report.pdf", "Table 1.2", "section_schedule", caption="Table 1.2 Details of TCS Schedule")
    b.table("report.pdf", "Table 3.2", "section_schedule", caption="Table 3.2: TCS Schedule")
    rows = [("55+002", "55+670", "668", "TCS-II"), ("55+670", "55+870", "200", "TCS-I"), ("55+870", "56+440", "570", "TCS-II")]
    for ref in ("Table 1.2", "Table 3.2"):
        for a, c, length, tcs in rows:
            b.section("report.pdf", ref, from_chainage_m=a, to_chainage_m=c, section_length_m=length, tcs_type=tcs)


def test_cross_section_schedules_printed_twice(b):
    tcs_tables(b)
    out = b.match()
    assert out["sections"]["entities"] == 3            # the two copies are matched by their chainages
    assert b.mismatches(only={"A05", "C05", "K06"}) == []
    # one copy prints another cross section type and a wrong length
    rid = b.section("report.pdf", "Table 1.2", from_chainage_m="56+440", to_chainage_m="56+900",
                    section_length_m="640", tcs_type="TCS-I")
    b.section("report.pdf", "Table 3.2", from_chainage_m="56+440", to_chainage_m="56+900",
              section_length_m="460", tcs_type="TCS-IV")
    b.match()
    a05 = b.mismatches(only={"A05"})
    assert len(a05) == 1 and a05[0].detail["values"] == [640.0, 460.0]
    c05 = b.mismatches(only={"C05"})
    assert [m.detail["attribute"] for m in c05] == ["tcs_type"]
    assert rid


def test_amount_in_rupees_against_crores(b):
    b.table("report.pdf", "Table 9.2", "boq", caption="Table 9.2 : Abstract of Cost")
    good = b.boq("report.pdf", "Table 9.2", item_no="1", description="Earthwork", amount="29,13,26,295")
    bad = b.boq("report.pdf", "Table 9.2", item_no="2", description="Forest diversion", amount="1,95,46,591")
    total = b.boq("report.pdf", "Table 9.2", item_no="3", description="Total civil cost", amount="3,92,74,01,435")
    for rid, crore in ((good, "29.13"), (bad, "1.69"), (total, "392.75")):      # 392.75 is a sum of rounded lines
        b.store.add_fact(rid, "amount_scaled", float(crore), "x1e+07", crore, True, b.docs["report.pdf"], 1,
                         "Table 9.2", [0, 0, 10, 10], "native")
    b.store.commit()
    b.match()
    a06 = b.mismatches(only={"A06"})
    assert len(a06) == 1 and a06[0].detail["fields"]["expected"] == "1.95"


def test_total_over_computed_lines_is_not_checked(b):
    for no, desc, amt in (("1", "Civil Cost", "400"), ("2", "GST @ 18% on 1", "72"), ("3", "Supervision @ 3% of 1", "12")):
        b.boq("boq.xlsx", item_no=no, description=desc, amount=amt)
    b.boq("boq.xlsx", role="total", description="Grand Total", amount="999")     # not a plain sum by design
    b.match()
    assert b.mismatches(only={"A02"}) == []


def test_officer_decisions_become_labels(b, tmp_path):
    from dprcheck.eval.harvest import harvest, write_labels
    two_tables(b)
    b.structure("report.pdf", "Table 0-10", **{**BASE, "total_length_m": "90m"})
    b.structure("report.pdf", "Table 8-13", **{**BASE, "total_length_m": "100m"})
    b.structure("report.pdf", "Table 0-10", **{**BASE, "chainage_m": "30+000", "deck_width_m": "12.5"})
    b.structure("report.pdf", "Table 8-13", **{**BASE, "chainage_m": "30+000", "deck_width_m": "12.0"})
    b.match()
    b.check()
    ids = [r["finding_id"] for r in b.store.q("SELECT finding_id FROM finding WHERE rule_id = 'C03' ORDER BY finding_id")]
    b.store.conn.execute("UPDATE finding SET officer_decision = 'accepted', officer_class = 'real_conflict' WHERE finding_id = ?", (ids[0],))
    b.store.conn.execute("UPDATE finding SET officer_decision = 'rejected', officer_class = 'not_same_structure' WHERE finding_id = ?", (ids[1],))
    b.store.commit()
    got = harvest(b.store, b.cfg)
    assert [m[3] for m in got["mismatches"]] == ["real_conflict"]
    assert sorted(p["label"] for p in got["pairs"]) == ["no", "yes"]
    assert write_labels(b.store, b.cfg, tmp_path, echo=lambda *_: None) == {"mismatches": 1, "pairs": 2}
    assert write_labels(b.store, b.cfg, tmp_path, echo=lambda *_: None) == {"mismatches": 0, "pairs": 0}
    b.check()                                           # a rerun keeps the decision and its reason
    kept = b.store.q("SELECT officer_class FROM finding WHERE officer_decision IS NOT NULL AND run_id = ? ORDER BY finding_id", (b.run_id,))
    assert sorted(r["officer_class"] for r in kept) == ["not_same_structure", "real_conflict"]


# ----------------------------------------------------------------------------- a full package: schedules, report, cost workbook

def test_schedule_headers_spread_over_rows_and_split_spans():
    from dprcheck.readers.native import _merge_x_columns, find_caption, split_header
    c = lambda t: {"t": t, "b": [0, 0, 1, 1] if t else None}
    rows = [[c(""), c("Design"), c("Arrangement"), c(""), c(""), c("")],          # each header cell over several lines
            [c("Sr."), c(""), c("Nos."), c("x"), c("Span"), c("Remarks")],
            [c("No."), c("Chainage"), c(""), c(""), c(""), c("")],
            [c(""), c("(Km)"), c(""), c(""), c("(m)"), c("")],
            [c("1"), c("119+192"), c("2"), c("x"), c("7.0"), c("")],
            [c("2"), c("121+570"), c("1"), c("x"), c("10.0"), c("")]]
    merged = _merge_x_columns(rows)
    assert [x["t"] for x in merged[4]] == ["1", "119+192", "2 x 7.0", ""]
    header, data, used = split_header(merged)
    assert header == ["Sr. No.", "Design Chainage (Km)", "Arrangement Nos. x Span (m)", "Remarks"]
    assert used == 4 and [x["t"] for x in data[0]][:3] == ["1", "119+192", "2 x 7.0"]


def test_span_pattern_and_headers_of_a_concession_schedule(cfg):
    alias = cfg.header_alias_map("structure")
    assert lookup_alias("Arrangement Nos. x Span (m)", alias, cfg, "structure")[0] == "span_arrangement"
    assert lookup_alias("Span Arrangement Nos. x (m)", alias, cfg, "structure")[0] == "span_arrangement"
    assert lookup_alias("*Clear Span Arrangement", alias, cfg, "structure")[0] == "span_arrangement"
    assert lookup_alias("Type of Crossing", alias, cfg, "structure")[0] == "none"      # stream, canal: not a type
    assert P.parse_structure_type("Vehicle Underpasses (VUP)", cfg.structure_alias_map()).value == "vup"
    assert P.find_structure_type("2.9.5 Cattle/ Pedestrian Underpasses (PUP)", cfg.structure_alias_map()) == "pup"
    assert P.parse_count("02 Nos.").value == 2


def test_existing_site_document_and_cost_workbook_take_no_part(cfg):
    from dprcheck.extract.tables import caption_is_existing
    assert caption_is_existing("Table 2.8 : Summary of Existing Structures", cfg)
    assert not caption_is_existing("7.2.8 Reconstruction of Existing Culverts:", cfg)     # work on them is a proposal
    from pathlib import Path
    from dprcheck.ingest.pdf import guess_role
    names = {"Schedule A (NH-753B).pdf": "existing", "Schedule B (NH-753B).pdf": "schedule",
             "TCS Schedule NH-753B.pdf": "schedule", "NH 753B TCS -02-09-2026.pdf": "drawing",
             "NH 753B - Plan & Profile.pdf": "drawing", "Cost Estimate - Road works.xlsx": "boq",
             "Curve Reports NH-753B.xlsx": "other", "NH 753B Draft DPR (Main Report)-R1.pdf": "report"}
    assert {n: guess_role(Path(n), cfg, {}) for n in names} == names


def test_rows_of_one_document_are_not_joined_through_another(b):
    # an underpass and a culvert of the schedule 50 m apart, and one report row between them
    b.table("schedule.pdf", "LVUP", "structure_schedule", caption="2.9.3 Light Vehicle Underpasses (LVUP)")
    b.table("schedule.pdf", "PIPE", "structure_schedule", caption="7.2.8 Additional pipe culverts")
    a = b.structure("schedule.pdf", "LVUP", chainage_m="161+930", structure_type="LVUP", span_arrangement="1 x 12")
    c = b.structure("schedule.pdf", "PIPE", chainage_m="161+980", structure_type="Pipe Culvert", span_arrangement="1 x 1.2")
    r = b.structure("report.pdf", chainage_m="161+930", structure_type="LVUP", span_arrangement="1 x 12")
    b.match()
    ent = lambda rid: b.store.scalar("SELECT entity_id FROM record WHERE record_id = ?", (rid,))
    assert ent(a) == ent(r) and ent(c) != ent(a)
    assert b.mismatches(only={"C01", "C02", "C04"}) == []


def test_unlisted_types_are_reported_once_per_type(b):
    for ch in ("117+020", "118+780", "123+185"):
        b.structure("schedule.pdf", chainage_m=ch, structure_type="Pipe Culvert", span_arrangement="1 x 1.2")
    b.structure("schedule.pdf", chainage_m="130+250", structure_type="VUP", span_arrangement="1 x 20")
    b.structure("report.pdf", chainage_m="130+250", structure_type="VUP", span_arrangement="1 x 20")
    b.structure("schedule.pdf", chainage_m="140+000", structure_type="VUP", span_arrangement="1 x 20")
    b.match()
    k01 = b.mismatches(only={"K01"})
    assert sorted(m.detail.get("template", "K01") for m in k01) == ["K01", "K01_type_not_listed"]
    grouped = next(m for m in k01 if m.detail.get("template") == "K01_type_not_listed")
    assert grouped.detail["n_structures"] == 3 and grouped.detail["review_reason"]


def test_total_that_names_its_rows(b):
    rows = [("(A)", "Total civil cost", "840"), ("i", "GST @ 18% on civil cost", "151"), ("(B)", "Civil construction cost", "991"),
            ("ii", "Pre-operative expenses @ 1%", "8"), ("iii", "Financing cost", "8"), ("iv", "Interest during construction", "56")]
    for no, desc, amt in rows:
        b.boq("boq.xlsx", item_no=no, description=desc, amount=amt)
    b.boq("boq.xlsx", role="total", item_no="(C)", description="Total Estimated Project Cost (A+ii+iii+iv):", amount="1063")
    b.match()
    a02 = b.mismatches(only={"A02"})
    assert [m.detail.get("template") for m in a02] == ["A02_named"]       # 1063 is B+ii+iii+iv; the label says A
    assert a02[0].detail["values"] == [1063.0, 912.0] and a02[0].detail["review_reason"]


def test_boq_items_need_number_and_description_to_match(b):
    b.table("boq.xlsx", "Abs-Drain", "boq", caption="Abstract sheet: drain")
    b.table("report.pdf", "Table 10-1", "boq", caption="Table 10-1 Summary of the Project Cost")
    b.boq("boq.xlsx", "Abs-Drain", item_no="1", description="Excavation for structures", amount="3364347")
    b.boq("report.pdf", "Table 10-1", item_no="1", description="Sub Estimate No. 1 : Road Work", amount="2356525539")
    b.boq("boq.xlsx", "Abs-Drain", item_no="2", description="Plain cement concrete (PCC Grade M15) in foundation", unit="Cum", amount="5")
    b.boq("boq.xlsx", "Abs-Drain", item_no="3", description="Plain cement concrete (RCC Grade M30) in foundation", unit="Cum", amount="6")
    b.match()
    assert b.mismatches(only={"C06", "A03"}) == []      # item 1 of two different lists; the grades differ


def test_separate_stretches_are_not_checked_for_gaps(b):
    b.table("schedule.pdf", "Slip", "section_schedule", caption="2.8.4 (a) Slip Road")
    for a, c in (("124+040", "124+590"), ("125+830", "126+440"), ("127+640", "128+580"), ("130+100", "130+200"),
                 ("131+060", "131+300"), ("137+160", "137+800"), ("139+920", "140+640"), ("141+600", "142+050")):
        b.section("schedule.pdf", "Slip", from_chainage_m=a, to_chainage_m=c, carriageway_width_m="7.5")
    b.match()
    assert b.mismatches(only={"K06"}) == []
