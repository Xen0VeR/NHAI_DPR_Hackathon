"""Parser tests on synthetic values. No model and no sample DPR is needed."""
import pytest

from dprcheck.extract import parsers as P

ALIASES = {
    "major bridge": "major_bridge", "minor bridge": "minor_bridge", "mnb": "minor_bridge",
    "box culvert": "box_culvert", "pipe culvert": "pipe_culvert", "hume pipe culvert": "pipe_culvert",
    "vup": "vup", "vehicular underpass": "vup", "lvup": "lvup", "rob": "rob",
    "road over bridge": "rob", "flyover": "flyover",
}
LANES = {"two": 2, "four": 4, "six": 6}


@pytest.mark.parametrize("text,metres", [
    ("12+450", 12450.0),
    ("Km 12+450", 12450.0),
    ("Km 12.450", 12450.0),
    ("12/450", 12450.0),
    ("CH 12450", 12450.0),
    ("Ch. 12+450.500", 12450.5),
    ("km 0+000", 0.0),
    ("12.450", 12450.0),
    ("12450", 12450.0),
    ("Km. 7+005", 7005.0),
    ("Chainage: 3+200", 3200.0),
    ("105+000", 105000.0),
])
def test_chainage_ok(text, metres):
    p = P.parse_chainage(text)
    assert p.ok and p.unit == "m"
    assert p.value == pytest.approx(metres)


@pytest.mark.parametrize("text", ["", "-", "near village", "12+4500", "12+450 and 13+100", "abc", None])
def test_chainage_fail(text):
    assert not P.parse_chainage(text).ok


@pytest.mark.parametrize("text,rng", [
    ("Km 10+000 to Km 12+500", [10000.0, 12500.0]),
    ("10+000 - 12+500", [10000.0, 12500.0]),
    ("0.000 to 5.500", [0.0, 5500.0]),
    ("10+000–12+500", [10000.0, 12500.0]),
    ("CH 1000 to CH 2500", [1000.0, 2500.0]),
])
def test_chainage_range(text, rng):
    p = P.parse_chainage_range(text)
    assert p.ok and p.value == pytest.approx(rng)


def test_chainage_range_fail():
    assert not P.parse_chainage_range("12+450").ok
    assert not P.parse_chainage_range("10+000 to").ok


def test_find_chainages_in_title():
    hits = P.find_chainages("GENERAL ARRANGEMENT OF MINOR BRIDGE AT KM 12+450")
    assert [h[0] for h in hits] == [12450.0]
    assert P.find_chainages("TYPICAL DETAILS OF RAILING, SHEET 2 OF 4") == []
    assert [h[0] for h in P.find_chainages("VUP at Ch. 3+100 and service road")] == [3100.0]


@pytest.mark.parametrize("text,spans", [
    ("3 x 20", [(3, 20.0)]),
    ("3 X 20.0 m", [(3, 20.0)]),
    ("3x20m", [(3, 20.0)]),
    ("1 x 30 + 2 x 20", [(1, 30.0), (2, 20.0)]),
    ("1 × 30.0 + 2 × 20.0 m", [(1, 30.0), (2, 20.0)]),
    ("20 + 20 + 20", [(3, 20.0)]),
    ("2 x 1200 mm dia", [(2, 1.2)]),
    ("2 Nos. x 15.0", [(2, 15.0)]),
])
def test_span_ok(text, spans):
    p = P.parse_span_arrangement(text)
    assert p.ok
    assert [(s["count"], s["length_m"]) for s in p.value] == spans


def test_span_box_opening():
    p = P.parse_span_arrangement("1 x 6.0 x 4.5")
    assert p.ok and p.value == [{"count": 1, "length_m": 6.0, "height_m": 4.5}]


@pytest.mark.parametrize("text", ["", "20", "as per drawing", "3 x", "x 20", "3 x 20 +", "0 x 20"])
def test_span_fail(text):
    assert not P.parse_span_arrangement(text).ok


def test_spans_equal_order_matters():
    a = P.parse_span_arrangement("1 x 30 + 2 x 20").value
    b = P.parse_span_arrangement("2 x 20 + 1 x 30").value
    c = P.parse_span_arrangement("1 X 30.0 m + 2 X 20.0 m").value
    assert not P.spans_equal(a, b)
    assert P.spans_equal(a, c)
    assert P.spans_total_length(a) == pytest.approx(70.0)
    assert P.format_spans(a) == "1 x 30 + 2 x 20 m"


@pytest.mark.parametrize("text,unit,metres", [
    ("12.5 m", "m", 12.5),
    ("12500 mm", "m", 12.5),
    ("12.5", "m", 12.5),
    ("12500", "mm", 12.5),
    ("12,500 mm", "m", 12.5),
    ("60.0m", "m", 60.0),
    ("8.5 metres", "m", 8.5),
])
def test_length(text, unit, metres):
    p = P.parse_length(text, default_unit=unit)
    assert p.ok and p.unit == "m" and p.value == pytest.approx(metres)


def test_length_fail_and_header_unit():
    assert not P.parse_length("wide").ok
    assert not P.parse_length("").ok
    assert P.unit_from_header("Deck Width (mm)") == "mm"
    assert P.unit_from_header("Total Length (m)") == "m"
    assert P.unit_from_header("Type of Structure") is None


@pytest.mark.parametrize("text,canon", [
    ("Minor Bridge", "minor_bridge"),
    ("MINOR  BRIDGE", "minor_bridge"),
    ("MNB", "minor_bridge"),
    ("Box Culvert (RCC)", "box_culvert"),
    ("Hume Pipe Culvert", "pipe_culvert"),
    ("Vehicular Underpass (VUP)", "vup"),
    ("LVUP", "lvup"),
    ("Road Over Bridge", "rob"),
])
def test_structure_type(text, canon):
    p = P.parse_structure_type(text, ALIASES)
    assert p.ok and p.value == canon


def test_structure_type_fail_and_no_fuzzy_guess():
    assert not P.parse_structure_type("Causeway", ALIASES).ok
    assert not P.parse_structure_type("", ALIASES).ok
    # two different types in one cell are refused, not guessed
    assert not P.parse_structure_type("Minor Bridge / Box Culvert", ALIASES).ok
    # a near miss is not mapped: major and minor must never be confused
    assert not P.parse_structure_type("Mjnor Bridge", ALIASES).ok


@pytest.mark.parametrize("text,canon", [
    ("4L", "4L"), ("four lane", "4L"), ("4 lane divided", "4L"), ("4-Lane with paved shoulder", "4L"),
    ("Six Lane", "6L"), ("2L+PS", "2L"), ("2 Lanes", "2L"),
])
def test_lane(text, canon):
    p = P.parse_lane_configuration(text, LANES)
    assert p.ok and p.value == canon


def test_lane_fail():
    assert not P.parse_lane_configuration("divided carriageway", LANES).ok
    assert not P.parse_lane_configuration("", LANES).ok


@pytest.mark.parametrize("text,value", [
    ("1,23,45,678.50", 12345678.5),
    ("Rs. 12,34,567", 1234567.0),
    ("₹ 4,500.00", 4500.0),
    ("1250", 1250.0),
    ("12.5 Lakh", 1250000.0),
    ("1.2 Cr", 12000000.0),
    ("2,500/-", 2500.0),
    ("(1,000)", -1000.0),
    (1234.5, 1234.5),
])
def test_number(text, value):
    p = P.parse_number(text)
    assert p.ok and p.value == pytest.approx(value)


@pytest.mark.parametrize("text", ["", "abc", "12 x 3", "L.S.", None])
def test_number_fail(text):
    assert not P.parse_number(text).ok


def test_count():
    assert P.parse_count("12").value == 12
    assert P.parse_count("02 Nos.").value == 2          # a count printed with its unit
    assert not P.parse_count("12.5").ok


def test_format_chainage_and_empty():
    assert P.format_chainage(12450.0) == "Km 12+450"
    assert P.format_chainage(5.0) == "Km 0+005"
    assert P.is_empty(" - ") and P.is_empty(None) and not P.is_empty("0")
    assert P.decimals_in("60.40 m") == 2 and P.decimals_in("60") == 0
