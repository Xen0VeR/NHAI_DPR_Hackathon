"""Gate, calibration and judge tests. Stubs stand in for the models."""
import math
from types import SimpleNamespace

import pytest

from dprcheck.gate import calibrate as C
from dprcheck.gate.gate import route_finding
from dprcheck.judge.mismatch import normaliser_class, printed_step
from dprcheck.models.base import Decision

BASE = dict(chainage_m="12+450", structure_type="Minor Bridge", span_arrangement="3 x 20.0",
            total_length_m="60.00", deck_width_m="12.50")


class StubJudge:
    name, version = "stubjudge", "0"

    def __init__(self, answer: str, conf: float, abstain: bool = False):
        self.answer, self.conf, self.abstain = answer, conf, abstain

    def decide(self, state, questions):
        out = []
        for q in questions:
            names = q.option_names()
            rest = (1 - self.conf) / max(len(names) - 1, 1)
            probs = {n: (self.conf if n == self.answer else rest) for n in names}
            out.append(Decision(q.name, self.answer, probs, self.conf, self.abstain, self.name))
        return out


class StubMatcher(StubJudge):
    name = "stubmatcher"


# ----------------------------------------------------------------------------- calibration maths

def test_temperature_one_is_identity_and_high_temperature_flattens():
    p = {"yes": 0.9, "no": 0.1}
    assert C.apply_temperature(p, 1.0) == p
    q = C.apply_temperature(p, 3.0)
    assert 0.5 < q["yes"] < 0.9 and q["yes"] + q["no"] == pytest.approx(1.0)
    assert C.apply_temperature({"yes": 1.0, "no": 0.0}, 2.0)["yes"] < 1.0     # zero is clipped, not a crash


def test_fit_temperature_cools_an_overconfident_model():
    # 70 % of the answers are right, yet every answer claims 0.99
    items = [({"yes": 0.99, "no": 0.01}, "yes")] * 70 + [({"yes": 0.99, "no": 0.01}, "no")] * 30
    t = C.fit_temperature(items)
    assert t > 1.5
    assert C.ece(items, t) < C.ece(items, 1.0)
    assert C.apply_temperature(items[0][0], t)["yes"] == pytest.approx(0.70, abs=0.03)


def test_ece_of_perfect_calibration_and_split():
    items = [({"a": 1.0, "b": 0.0}, "a")] * 10
    assert C.ece(items) == pytest.approx(0.0)
    assert C.accuracy(items) == 1.0
    a, b_ = C.split_halves(list(range(11)), seed=7)
    assert len(a) == 5 and len(b_) == 6 and sorted(a + b_) == list(range(11))
    assert C.split_halves(list(range(11)), seed=7) == (a, b_)                 # fixed seed
    assert C.fit_temperature([]) == 1.0 and math.isnan(C.ece([]))


def test_calibration_report_fields():
    items = [({"yes": 0.95, "no": 0.05}, "yes")] * 30 + [({"yes": 0.95, "no": 0.05}, "no")] * 10
    rep = C.calibration_report(items, seed=1)
    assert rep["n_fit"] == 20 and rep["n_test"] == 20
    assert rep["ece_after"] <= rep["ece_before"] + 0.05


# ----------------------------------------------------------------------------- routing

def test_route_without_model_step_is_auto():
    assert route_finding([], [])[0] == "auto"


def test_route_rules():
    ok = {"question": "mismatch_class", "model": "m", "conf": 0.95, "ok": True, "abstain": False}
    low = {**ok, "conf": 0.70, "ok": False}
    absn = {**ok, "abstain": True}
    assert route_finding([ok], []) == ("auto", "every step cleared its threshold", 0.95)
    r = route_finding([ok, low], [])
    assert r[0] == "review" and r[2] == 0.70
    assert route_finding([absn], [])[0] == "review"
    assert route_finding([ok], ["value 'x' did not parse"])[0] == "review"
    assert route_finding([{**ok, "disagree": True, "second_model": "n"}], [])[0] == "review"


# ----------------------------------------------------------------------------- judge normalisers

def test_printed_step_and_rounding_normaliser():
    assert printed_step("total_length_m", "33", 33.0) == 1.0
    assert printed_step("total_length_m", "33.30", 33.3) == pytest.approx(0.01)
    assert printed_step("deck_width_m", "12500", 12.5) == pytest.approx(0.001)
    assert printed_step("chainage_m", "Km 12.45", 12450.0) == pytest.approx(10.0)
    assert printed_step("chainage_m", "12+450", 12450.0) == 1.0
    fa = SimpleNamespace(value=33.3, raw_text="33.30")
    fb = SimpleNamespace(value=33.0, raw_text="33")
    assert normaliser_class("total_length_m", fa, fb) == "rounding"
    fc = SimpleNamespace(value=35.0, raw_text="35")
    assert normaliser_class("total_length_m", fa, fc) is None
    fd = SimpleNamespace(value=33.0, raw_text="33.00")
    assert normaliser_class("total_length_m", fa, fd) is None      # same precision: not rounding


# ----------------------------------------------------------------------------- end to end

def findings(b):
    return b.store.q("SELECT * FROM finding ORDER BY finding_id")


def test_rule_only_finding_is_auto_and_carries_evidence(b):
    b.structure("schedule.pdf", **BASE)
    b.structure("report.pdf", **{**BASE, "span_arrangement": "2 x 30.0"})
    b.match()
    out = b.check()
    f = findings(b)
    assert out["findings"] == 1 and f[0]["rule_id"] == "C02" and f[0]["route"] == "auto"
    assert f[0]["severity"] == "Critical" and f[0]["min_conf"] is None
    assert "schedule.pdf, page 1, T1: 3 x 20.0" in f[0]["message"]
    assert "report.pdf, page 1, T1: 2 x 30.0" in f[0]["message"]
    assert "{" not in f[0]["message"] and "{" not in f[0]["action"]


def test_rounding_difference_is_logged_and_dropped(b):
    b.structure("schedule.pdf", **{**BASE, "total_length_m": "33.30"})
    b.structure("report.pdf", **{**BASE, "total_length_m": "33"})
    b.match()
    out = b.check()
    assert out["findings"] == 0 and out["dropped"] == 1
    assert b.store.scalar("SELECT judge_class FROM dropped_mismatch") == "rounding"


def test_confident_judge_classes(b):
    b.structure("schedule.pdf", **BASE)
    b.structure("report.pdf", **{**BASE, "span_arrangement": "2 x 30.0"})
    b.match()
    out = b.check(models=SimpleNamespace(judge=StubJudge("real_conflict", 0.97)))
    assert findings(b)[0]["route"] == "auto" and findings(b)[0]["min_conf"] == pytest.approx(0.97)
    out = b.check(models=SimpleNamespace(judge=StubJudge("format_variant", 0.97)))
    assert out["findings"] == 0 and out["dropped"] == 1
    out = b.check(models=SimpleNamespace(judge=StubJudge("extraction_error", 0.97)))
    f = findings(b)
    assert out["downgraded_to_K05"] == 1 and f[0]["rule_id"] == "K05" and f[0]["severity"] == "Advisory"


def test_unsure_judge_never_drops_a_conflict(b):
    b.structure("schedule.pdf", **BASE)
    b.structure("report.pdf", **{**BASE, "span_arrangement": "2 x 30.0"})
    b.match()
    for judge in (StubJudge("format_variant", 0.55), StubJudge("format_variant", 0.99, abstain=True),
                  StubJudge("real_conflict", 0.60)):
        out = b.check(models=SimpleNamespace(judge=judge))
        f = findings(b)
        assert out["findings"] == 1 and out["dropped"] == 0
        assert f[0]["rule_id"] == "C02" and f[0]["route"] == "review"


def test_model_match_below_auto_threshold_routes_to_review(b):
    b.structure("schedule.pdf", **BASE)
    b.structure("report.pdf", **{**BASE, "structure_type": "Box Culvert", "span_arrangement": "1 x 6.0 x 4.0"})
    b.match(models=SimpleNamespace(matcher=StubMatcher("yes", 0.85), judge=None))
    b.check()
    c01 = [f for f in findings(b) if f["rule_id"] == "C01"]
    assert len(c01) == 1 and c01[0]["route"] == "review" and c01[0]["min_conf"] == pytest.approx(0.85)
    b.match(models=SimpleNamespace(matcher=StubMatcher("yes", 0.96), judge=None))
    b.check()
    assert [f["route"] for f in findings(b) if f["rule_id"] == "C01"] == ["auto"]


def test_unparsed_value_and_unread_page_route_to_review(b):
    b.structure("schedule.pdf", **{**BASE, "total_length_m": "as per site"})
    b.store.insert("page", doc_id=b.docs["report.pdf"], page_no=7, page_type="table", has_text=0,
                   route_method="heuristic", route_conf=0.4, status="unread", unread_reason="scan")
    b.match()
    b.check()
    f = findings(b)
    assert sorted(x["rule_id"] for x in f) == ["K05", "K05"]
    assert all(x["route"] == "review" and x["severity"] == "Advisory" for x in f)


def test_officer_decision_survives_a_rerun(b):
    b.structure("schedule.pdf", **BASE)
    b.structure("report.pdf", **{**BASE, "span_arrangement": "2 x 30.0"})
    b.match()
    b.check()
    fid = findings(b)[0]["finding_id"]
    b.store.conn.execute("UPDATE finding SET officer_decision = 'accepted', officer_note = 'ok' WHERE finding_id = ?",
                         (fid,))
    b.store.commit()
    b.check()
    f = findings(b)
    assert len(f) == 1 and f[0]["officer_decision"] == "accepted" and f[0]["officer_note"] == "ok"


def test_missing_values_are_printed_as_not_stated(b):
    from dprcheck.report.templates import render
    from dprcheck.rules.base import Mismatch
    msg, action, req = render(b.cfg, Mismatch("C02", None, [], {}), {"doc_a": "a.pdf"})
    assert "(not stated)" in msg and "a.pdf" in msg
