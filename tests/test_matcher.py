"""Matcher tests on synthetic records. A stub stands in for the decision model."""
from types import SimpleNamespace

from dprcheck.models.base import Decision

BASE = dict(chainage_m="12+450", structure_type="Minor Bridge", span_arrangement="3 x 20.0",
            total_length_m="60.00", deck_width_m="12.50")


class StubModel:
    """Answers the same-structure question with a fixed probability of yes."""
    name, version = "stub", "0"

    def __init__(self, p_yes: float, abstain: bool = False):
        self.p_yes, self.abstain, self.calls = p_yes, abstain, 0

    def decide(self, state, questions):
        self.calls += 1
        ans = "yes" if self.p_yes >= 0.5 else "no"
        probs = {"yes": self.p_yes, "no": 1 - self.p_yes}
        return [Decision(q.name, ans, probs, probs[ans], self.abstain, self.name) for q in questions]


def entity_of(b, record_id):
    return b.store.scalar("SELECT entity_id FROM record WHERE record_id = ?", (record_id,))


def test_same_type_inside_match_tolerance_is_exact(b):
    a = b.structure("schedule.pdf", **BASE)
    c = b.structure("report.pdf", **{**BASE, "chainage_m": "12+457"})
    out = b.match()
    assert out["structures"]["exact"] == 1 and out["structures"]["entities"] == 1
    ent = b.store.entity(entity_of(b, a))
    assert entity_of(b, a) == entity_of(b, c)
    assert ent["match_method"] == "exact" and ent["match_prob"] == 1.0


def test_records_outside_the_block_are_never_candidates(b):
    a = b.structure("schedule.pdf", **BASE)
    c = b.structure("report.pdf", **{**BASE, "chainage_m": "12+600"})
    out = b.match()
    assert out["structures"]["candidate_pairs"] == 0
    assert entity_of(b, a) != entity_of(b, c)


def test_no_entity_holds_two_records_of_one_table(b):
    a1 = b.structure("schedule.pdf", **BASE)
    a2 = b.structure("schedule.pdf", **{**BASE, "chainage_m": "12+455"})     # same table, 5 m apart
    r = b.structure("report.pdf", **BASE)
    out = b.match()
    assert out["same_table_clashes"] == 0
    assert entity_of(b, a1) == entity_of(b, r)          # the closest pair wins
    assert entity_of(b, a2) != entity_of(b, a1)


def test_unclear_pair_goes_to_the_model_and_thresholds_apply(b):
    a = b.structure("schedule.pdf", **BASE)
    c = b.structure("report.pdf", **{**BASE, "structure_type": "Box Culvert", "span_arrangement": "1 x 6.0 x 4.0"})
    for p_yes, merged, flagged in ((0.95, True, False), (0.65, True, True), (0.30, False, False)):
        stub = StubModel(p_yes)
        out = b.match(models=SimpleNamespace(matcher=stub, judge=None))
        assert stub.calls == 1 and out["structures"]["model_pairs"] == 1
        assert (entity_of(b, a) == entity_of(b, c)) is merged
        assert out["structures"]["flagged"] == (1 if flagged else 0)
        if merged:
            assert b.store.entity(entity_of(b, a))["match_method"] == "stub"


def test_exact_pairs_do_not_call_the_model(b):
    b.structure("schedule.pdf", **BASE)
    b.structure("report.pdf", **BASE)
    stub = StubModel(0.9)
    b.match(models=SimpleNamespace(matcher=stub, judge=None))
    assert stub.calls == 0


def test_fuzzy_fallback_merges_same_description_only(b):
    a = b.structure("schedule.pdf", **BASE)
    same = b.structure("report.pdf", **{**BASE, "chainage_m": "12+490"})          # 40 m off, same details
    other = b.structure("drawings.pdf", **{**BASE, "chainage_m": "12+400", "structure_type": "Pipe Culvert",
                                           "span_arrangement": "2 x 1200 mm dia"})
    out = b.match()
    assert out["structures"]["fuzzy_pairs"] >= 2
    assert entity_of(b, a) == entity_of(b, same)
    assert entity_of(b, other) != entity_of(b, a)
    assert b.store.entity(entity_of(b, a))["match_method"] == "fuzzy"


def test_drawing_title_joins_the_schedule_row(b):
    a = b.structure("schedule.pdf", **BASE)
    d = b.drawing("drawings.pdf", "Drawing D-7", "GENERAL ARRANGEMENT DRAWING OF MINOR BRIDGE AT KM 12+450", "D-7")
    b.match()
    assert entity_of(b, a) == entity_of(b, d)


def test_record_without_chainage_stays_single(b):
    a = b.structure("schedule.pdf", **{**BASE, "chainage_m": "near village"})
    b.structure("report.pdf", **BASE)
    out = b.match()
    assert out["structures"]["entities"] == 2
    assert b.store.entity(entity_of(b, a))["match_method"] == "single"


def test_sections_and_boq_items_get_entities(b):
    s1 = b.section("schedule.pdf", from_chainage_m="0+000", to_chainage_m="8+500", lane_configuration="4L")
    s2 = b.section("report.pdf", chainage_range="0+000 to 8+400", lane_configuration="4L")
    s3 = b.section("report.pdf", chainage_range="8+400 to 20+000", lane_configuration="4L")
    i1 = b.boq("boq.xlsx", item_no="1.01", description="Granular sub base", unit="Cum", quantity="1",
               rate="1", amount="1")
    out = b.match()
    assert entity_of(b, s1) == entity_of(b, s2) != entity_of(b, s3)
    assert out["boq_items"]["entities"] == 1 and entity_of(b, i1) is not None
