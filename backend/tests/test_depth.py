"""What a verdict leaves out: the stress test, the closest true statements, the
survey's own margin of error, and what to try after a decline. Offline."""
from datetime import date
from types import SimpleNamespace

import pytest

from claims.parser import parse_claim
from claims.verdict import NO_VERDICT, SUPPORTED
from services import depth, derived, journey, whole_record


def _months(first: date, values):
    out, y, m = [], first.year, first.month
    for v in values:
        out.append((date(y, m, 1), v))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


# 2023: 3.4 in January, 3.9 at the peak, 3.8 in December; the year averages 3.6.
YEAR = [3.4, 3.6, 3.5, 3.4, 3.7, 3.6, 3.5, 3.8, 3.8, 3.9, 3.7, 3.8]


def _unemployment(monkeypatch):
    async def rows(s, start=None, end=None, vintage=None):
        return _months(date(2022, 1, 1), [3.7] * 12 + YEAR) if s.sid == "UNRATE" else []
    monkeypatch.setattr(derived, "_rows", rows)


def _stress(text):
    p = parse_claim(text)
    m, _ = depth._measure(p)
    rows = _months(date(2022, 1, 1), [3.7] * 12 + YEAR)
    primary = {"metric": "unemployment_rate", "value": 3.6, "value_display": "3.6%", "source": "BLS"}
    return depth._stress(p, m, rows, primary)


def test_a_claim_is_read_every_reasonable_way():
    s = _stress("The unemployment rate was 3.5% in 2023")
    by = {r["reading"]: r["holds"] for r in s["readings"]}
    assert by == {"The figure published for 2023": False, "Any single month of 2023": True, "The end of 2023": False}
    assert (s["holds"], s["of"], s["robust"]) == (1, 3, False) and s["summary"].startswith("Depends on the reading")


@pytest.mark.parametrize("text,summary", [
    ("The unemployment rate was 9% in 2023", "Fails however it is read"),
    ("The unemployment rate was under 5% in 2023", "Holds however it is read"),
    ("The unemployment rate was above 3.7% in 2023", "Depends on the reading: holds under 2 of 3"),
])
def test_how_many_readings_it_survives(text, summary):
    assert _stress(text)["summary"] == summary


def test_a_measure_with_no_series_gets_no_stress_test():
    assert depth._measure(parse_claim("The population of Texas was 30 million in 2023")) is None


async def test_a_repair_is_offered_only_if_the_check_supports_it(monkeypatch):
    _unemployment(monkeypatch)
    asked = []

    async def confirmed(parsed, year, month):
        asked.append((year, month))
        return (year, month) != (2023, 3)          # the check does not bear March out
    monkeypatch.setattr(depth, "_confirmed", confirmed)
    v = SimpleNamespace(verdict="Mostly accurate", tier="structured", evidence=[
        {"metric": "unemployment_rate", "value": 3.6, "value_display": "3.6%", "period_label": "2023", "source": "BLS"}])
    out = await depth.analyse("The unemployment rate was 3.5% in 2023", v)
    said = [r["statement"] for r in out["repairs"]]
    assert said[0] == "The unemployment rate was 3.6% in 2023."            # the right figure for that period
    assert "The unemployment rate was 3.5% in July 2023." in said and (2023, 3) in asked
    assert not any("March" in x for x in said)


async def test_a_supported_claim_gets_no_repairs(monkeypatch):
    _unemployment(monkeypatch)
    v = SimpleNamespace(verdict=SUPPORTED, tier="structured", evidence=[
        {"metric": "unemployment_rate", "value": 3.6, "value_display": "3.6%", "period_label": "2023", "source": "BLS"}])
    out = await depth.analyse("The unemployment rate was 3.6% in 2023", v)
    assert "repairs" not in out and out["stress"]["holds"] >= 1


def _acs(value, moe):
    return SimpleNamespace(quantity=SimpleNamespace(magnitude=value), extra={"margin_of_error": moe})


def test_a_gap_inside_the_margin_of_error_is_not_a_difference():
    inside, moe = whole_record._within_error(_acs(11.8, 1.2), _acs(11.3, 1.2))
    assert inside and round(moe, 2) == 1.70                 # root of the sum of squares, as Census tests it
    outside, _ = whole_record._within_error(_acs(18.0, 0.9), _acs(6.2, 0.8))
    assert not outside
    assert whole_record._within_error(_acs(4.0, None), _acs(5.0, 0.3)) is None      # no published error: no test


def test_a_decline_offers_what_can_be_checked():
    steps = dict((q, label) for label, q in journey.rescue("30 yr mortgage avg reached 7.79% in late october 2023 is that real"))
    assert any("mortgage" in q for q in steps)
    assert journey.rescue("overdose deaths fell in 2024 compared to 2023")[0][1] == "Are overdose deaths lower than last year?"
    assert [q for _, q in journey.rescue("how bad was the shutdown")][0] == "How long did the 2025 shutdown last?"
    assert journey.rescue("hello there") == []


def test_a_note_only_where_it_tells_the_reader_something():
    stress = {"robust": False, "readings": [
        {"reading": "The figure published for 2023", "figure": "$3.519", "holds": True, "say": ""},
        {"reading": "The average of 2023's months (BLS's series)", "figure": "$3.66", "holds": False,
         "say": "BLS's own average for 2023 was $3.66."}]}
    supported = SimpleNamespace(verdict=SUPPORTED, revision=None, caveats=[])
    assert depth.reading_note(stress, supported) == "Measured another way, the figure differs. BLS's own average for 2023 was $3.66."
    wrong = SimpleNamespace(verdict="Contradicted", revision=None, caveats=[])
    assert depth.reading_note(stress, wrong) == ""          # its first "Keep going" button is the true version
    revised = SimpleNamespace(verdict=SUPPORTED, revision={"first": "2.5%"}, caveats=[])
    assert depth.reading_note(stress, revised) == ""        # the summary already says what changed
    said = {"robust": False, "readings": [{"reading": "x", "figure": "11.1%", "holds": False,
                                           "say": "The official poverty rate, from the Current Population Survey, was 11.1% for 2023."}]}
    already = SimpleNamespace(verdict=SUPPORTED, revision=None, caveats=["Census also publishes a CPS ASEC estimate."])
    assert depth.reading_note(said, already) == ""          # never a repeat
