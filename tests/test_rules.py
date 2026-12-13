"""Rule tests on synthetic records. Values are invented test fixtures."""
from dprcheck.rules import REGISTRY


def rules_of(mismatches):
    return sorted(m.rule_id for m in mismatches)


def pair(b, sched: dict, report: dict):
    b.structure("schedule.pdf", **sched)
    b.structure("report.pdf", **report)
    b.match()


BASE = dict(chainage_m="12+450", structure_type="Minor Bridge", span_arrangement="3 x 20.0",
            total_length_m="60.00", deck_width_m="12.50")


def test_registry_covers_the_catalogue():
    ids = {r.rule_id for r in REGISTRY}
    assert {"C01", "C02", "C03", "C04", "C05", "K01", "K02", "K03", "K04", "K05", "K06",
            "A01", "A02", "A03", "A04", "L"} <= ids


def test_identical_rows_in_other_notation_give_no_mismatch(b):
    pair(b, BASE, dict(chainage_m="Km 12.450", structure_type="MNB", span_arrangement="3 X 20.0 m",
                       total_length_m="60.0", deck_width_m="12500 mm"))
    assert b.mismatches() == []


def test_c01_structure_type(b):
    # same chainage and spans, so the fuzzy fallback still merges the pair
    pair(b, BASE, {**BASE, "structure_type": "Major Bridge"})
    ms = b.mismatches(only={"C01"})
    assert rules_of(ms) == ["C01"]
    assert ms[0].detail["needs_judge"] and len(ms[0].fact_ids) == 2


def test_c02_span_arrangement_order_matters(b):
    pair(b, {**BASE, "span_arrangement": "1 x 30 + 2 x 15"}, {**BASE, "span_arrangement": "2 x 15 + 1 x 30"})
    assert rules_of(b.mismatches(only={"C02"})) == ["C02"]


def test_c03_length_and_width_tolerance(b):
    pair(b, BASE, {**BASE, "total_length_m": "60.04", "deck_width_m": "12.0"})
    ms = b.mismatches(only={"C03"})
    assert [m.detail["attribute"] for m in ms] == ["deck_width_m"]     # 0.04 m is inside the tolerance
    assert abs(ms[0].detail["difference"] - 0.5) < 1e-9


def test_c04_chainage_beyond_report_tolerance(b):
    pair(b, BASE, {**BASE, "chainage_m": "12+458"})
    ms = b.mismatches(only={"C04"})
    assert rules_of(ms) == ["C04"] and ms[0].detail["difference"] == 8.0


def test_c04_silent_inside_tolerance(b):
    pair(b, BASE, {**BASE, "chainage_m": "12+454"})
    assert b.mismatches(only={"C04"}) == []


def test_c05_lane_and_width_on_overlap(b):
    b.section("schedule.pdf", from_chainage_m="0+000", to_chainage_m="8+500", lane_configuration="4L",
              carriageway_width_m="17.5")
    b.section("report.pdf", chainage_range="0+000 to 8+500", lane_configuration="Six Lane",
              carriageway_width_m="17.0")
    b.section("report.pdf", chainage_range="8+500 to 12+000", lane_configuration="Six Lane",
              carriageway_width_m="26.0")           # no overlap with the schedule row
    b.match()
    ms = b.mismatches(only={"C05"})
    assert sorted(m.detail["attribute"] for m in ms) == ["carriageway_width_m", "lane_configuration"]


def test_k01_and_k02(b):
    b.structure("schedule.pdf", **BASE)
    b.structure("schedule.pdf", **{**BASE, "chainage_m": "20+000"})          # nowhere else
    b.structure("report.pdf", **BASE)
    b.structure("report.pdf", **{**BASE, "chainage_m": "25+000", "structure_type": "Box Culvert"})
    b.drawing("drawings.pdf", "Drawing D-9", "GENERAL ARRANGEMENT OF ROB AT KM 28+000", "D-9")
    b.match()
    k01 = b.mismatches(only={"K01"})
    k02 = b.mismatches(only={"K02"})
    assert len(k01) == 1 and len(k02) == 2
    assert b.store.entity(k01[0].entity_id)["chainage_m"] == 20000.0
    assert sorted(b.store.entity(m.entity_id)["chainage_m"] for m in k02) == [25000.0, 28000.0]


def test_k01_needs_a_reference_document(b):
    b.structure("schedule.pdf", **BASE)
    b.match()
    assert b.mismatches(only={"K01"}) == []       # no report or drawing was read: nothing is claimed


def test_k03_summary_count(b):
    for ch in ("1+000", "2+000", "3+000"):
        b.structure("schedule.pdf", **{**BASE, "chainage_m": ch})
    b.summary("report.pdf", structure_type="Minor Bridge", count="4")
    b.summary("report.pdf", structure_type="Box Culvert", count="0")
    b.summary("report.pdf", role="total", structure_type="Total", count="4")
    b.match()
    ms = b.mismatches(only={"K03"})
    assert len(ms) == 1
    assert ms[0].detail["fields"]["count_stated"] == 4 and ms[0].detail["fields"]["count_listed"] == 3


def test_k04_required_field_empty_and_k05_unparsed(b):
    b.structure("schedule.pdf", **{**BASE, "span_arrangement": "", "total_length_m": "as per site"})
    b.match()
    k04 = b.mismatches(only={"K04"})
    assert [m.detail["attribute"] for m in k04] == ["span_arrangement"]
    k05 = b.mismatches(only={"K05"})
    assert [m.detail["template"] for m in k05] == ["K05_parse"]


def test_k05_unread_page(b):
    b.store.insert("page", doc_id=b.docs["schedule.pdf"], page_no=9, page_type="table", has_text=0,
                   route_method="heuristic", route_conf=0.4, status="unread", unread_reason="scan")
    ms = b.mismatches(only={"K05"})
    assert [m.detail["template"] for m in ms] == ["K05_unread"]
    assert ms[0].detail["evidence"][0]["page"] == 9


def test_k06_overlap_gap_and_project_length(b):
    b.section("schedule.pdf", from_chainage_m="0+000", to_chainage_m="5+000", lane_configuration="4L")
    b.section("schedule.pdf", from_chainage_m="4+800", to_chainage_m="9+000", lane_configuration="4L")
    b.section("schedule.pdf", from_chainage_m="9+500", to_chainage_m="12+000", lane_configuration="4L")
    b.match()
    assert sorted(m.detail["template"] for m in b.mismatches(only={"K06"})) == ["K06_gap", "K06_overlap"]
    b.cfg.rules["tolerances"]["project_length_m"] = 11000
    assert "K06_exceeds" in [m.detail["template"] for m in b.mismatches(only={"K06"})]


def test_a01_to_a03(b):
    b.boq("boq.xlsx", item_no="1.01", description="Granular sub base", unit="Cum", quantity="100",
          rate="2,350.00", amount="2,35,000.00")
    b.boq("boq.xlsx", item_no="1.02", description="Wet mix macadam", unit="Cum", quantity="10",
          rate="2,680.00", amount="30,000.00")                       # should be 26,800
    b.boq("boq.xlsx", item_no="1.03", description="Granular sub base", unit="Cum", quantity="5",
          rate="2,350.00", amount="11,750.00")                       # duplicate of 1.01
    b.boq("boq.xlsx", role="subtotal", description="Sub Total", amount="3,00,000.00")   # items add to 2,76,750
    b.match()
    assert rules_of(b.mismatches(only={"A01"})) == ["A01"]
    a02 = b.mismatches(only={"A02"})
    assert len(a02) == 1 and abs(a02[0].detail["values"][1] - 276750.0) < 1e-6
    a03 = b.mismatches(only={"A03"})
    assert len(a03) == 1 and a03[0].detail["fields"]["item_no_b"] == "1.03"


def test_a04_boq_count_against_schedule(b):
    for ch in ("1+000", "2+000"):
        b.structure("schedule.pdf", **{**BASE, "chainage_m": ch})
    b.boq("boq.xlsx", item_no="2.01", description="Construction of Minor Bridge complete", unit="Nos",
          quantity="3", rate="100", amount="300")
    b.boq("boq.xlsx", item_no="2.02", description="Elastomeric bearings", unit="Nos", quantity="40",
          rate="10", amount="400")
    b.match()
    ms = b.mismatches(only={"A04"})
    assert len(ms) == 1 and ms[0].detail["values"] == [3, 2]


def test_code_limits_are_data_and_empty_file_disables_them(b):
    b.structure("schedule.pdf", **BASE)
    b.match()
    assert b.mismatches(only={"L"}) == []
    # a made-up limit, only to exercise the mechanism. It is not a code value.
    b.cfg.code_limits = [{"rule_id": "L01", "attribute": "deck_width_m", "operator": ">=", "limit": 99.0,
                          "unit": "m", "code": "TEST-CODE", "clause": "0.0", "severity": "Minor",
                          "applies_when": {"structure_type": "minor_bridge"}, "action": "Test action."}]
    ms = b.mismatches()
    assert [m.rule_id for m in ms] == ["L01"] and ms[0].detail["severity"] == "Minor"
    b.cfg.code_limits[0]["applies_when"] = {"structure_type": "rob"}
    assert b.mismatches() == []


def test_disabled_rule_is_skipped(b):
    pair(b, BASE, {**BASE, "chainage_m": "12+458"})
    b.cfg.rules["disabled"] = ["C04"]
    assert b.mismatches() == []
