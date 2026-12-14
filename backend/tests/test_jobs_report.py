"""A jobs report pasted whole: the heading, the release line and the asides.

The summary of the November 2026 Employment Situation came back with its one
wrong-looking answer wrong and two right ones unchecked:

  * "Average hourly earnings rose 8 cents to $38.10" was Contradicted against
    2025's annual average ($36.45). The heading named November 2026, and the
    figure was November's exactly.
  * "Total nonfarm payroll employment was essentially unchanged (-6,000 jobs)"
    was not read as the change in payrolls, and "Released on December 4, 2026"
    lent it the wrong period.
  * "The unemployment rate held steady at 4.0% (6.9 million unemployed)" was
    read as a trend between two figures.
"""
import pytest

from claims import splitter
from claims.parser import parse_claim

REPORT = ("November 2026 Employment Situation. Released on December 4, 2026, by the U.S. Bureau of Labor "
          "Statistics (BLS), total nonfarm payroll employment was essentially unchanged (-6,000 jobs). The "
          "unemployment rate held steady at 4.0% (6.9 million unemployed), while average hourly earnings "
          "rose 8 cents to $38.10.")


def _claims(text):
    spans, _ = splitter.split_claims(text)
    return spans


class TestTheHeading:
    def test_every_figure_under_it_is_for_its_month(self):
        spans = _claims(REPORT)
        assert len(spans) == 3
        for span in spans:
            assert span.kind == splitter.STATISTIC
            assert span.claim.endswith("in November 2026"), span.claim
            assert span.inherited == ["period (November 2026) from the heading"]

    def test_the_release_date_is_not_the_period_and_is_not_highlighted(self):
        first = _claims(REPORT)[0]
        assert "Released" not in first.claim and "December" not in first.claim
        assert REPORT[first.start:first.end].startswith("total nonfarm payroll")

    def test_a_sentence_that_names_its_own_period_keeps_it(self):
        spans = _claims("November 2026 Employment Situation. The unemployment rate was 4.2% in October 2026.")
        assert [s.claim for s in spans] == ["The unemployment rate was 4.2% in October 2026"]

    def test_a_present_tense_sentence_is_not_dated_by_the_heading(self):
        spans = _claims("November 2026 Employment Situation. The unemployment rate is 4.0%.")
        assert spans[0].inherited == []

    def test_a_sentence_with_a_figure_is_not_a_heading(self):
        assert not splitter._is_heading("Unemployment hit 4% in November 2026")
        assert not splitter._is_heading("Inflation rose in November 2026")


class TestTheReportsWording:
    @pytest.mark.parametrize("claim, value", [
        ("total nonfarm payroll employment was essentially unchanged (-6,000 jobs) in November 2026", -6000),
        ("Payroll employment changed little (+22,000) in August 2025", 22000),
        ("Nonfarm payrolls were little changed (−13,000) in June 2025", -13000),
    ])
    def test_little_changed_with_the_change_in_brackets(self, claim, value):
        got = parse_claim(claim)
        assert got.metric.metric == "jobs_added" and got.claimed_value.magnitude == value
        assert not got.structured_blocker

    def test_a_second_measure_in_brackets_is_an_aside_not_a_trend(self):
        got = parse_claim("The unemployment rate held steady at 4.0% (6.9 million unemployed) in November 2026")
        assert got.claimed_value.magnitude == 4.0 and not got.is_trend_claim
        assert "6.9 million unemployed" in got.aside

    def test_two_figures_outside_brackets_are_still_a_trend(self):
        assert parse_claim("Unemployment rose from 3.5% in 2023 to 4.0% in 2024").is_trend_claim


# ---- How the level moved: "held steady", "rose 8 cents to" ---------------
#
# The level was right in all three sentences, but "held steady at 4.0%" was
# not: October was 4.1%. The move is now held to the month before, read from
# the same series.

from evidence.datapoint import Datapoint, Period, MONTHLY  # noqa: E402
from evidence.units import Quantity  # noqa: E402
from services import verify_v2  # noqa: E402
from services.verify_v2 import VerificationV2, TIER_STRUCTURED, _check_move, _said_move  # noqa: E402
from claims.verdict import SUPPORTED, MOSTLY_ACCURATE, CONTRADICTED  # noqa: E402
from claims.geography import Geography  # noqa: E402


def _result(metric, label, value, shown, unit, verdict=SUPPORTED):
    return VerificationV2(
        claim="", verdict=verdict, confidence="high", headline=f"Claim says {shown}.",
        tier=TIER_STRUCTURED,
        evidence=[{"metric": metric, "label": label, "value": value, "value_display": shown, "unit": unit,
                   "period_label": "November 2026", "period_kind": "monthly", "period_year": 2026}])


def _october(value, family):
    async def fetch(parsed):
        assert (parsed.year, parsed.month) == (2026, 10)
        return [Datapoint(quantity=Quantity(magnitude=value, family=family), metric="m", label="l",
                          observed=Period(year=2026, kind=MONTHLY, month=10),
                          geography=Geography.national(), source="BLS", source_url="")]
    return fetch


class TestSaidMove:
    @pytest.mark.parametrize("text,want", [
        ("the unemployment rate held steady at 4.0%", ("flat", None)),
        ("the rate was unchanged at 4.0%", ("flat", None)),
        ("average hourly earnings rose 8 cents to $38.10", ("up", 0.08)),
        ("the unemployment rate rose 0.2 percentage point to 4.3%", ("up", 0.2)),
        ("the unemployment rate fell to 4.0%", ("down", None)),
    ])
    def test_reads_the_move(self, text, want):
        unit = "usd" if "$" in text else "percent"
        assert _said_move(text, unit)[:2] == want

    @pytest.mark.parametrize("text", [
        "the unemployment rate was 4.0%",
        "unemployment is at 4.0%",
        "the unemployment rate rose 0.3%",          # a move with no level: not this check
    ])
    def test_no_move_said(self, text):
        assert _said_move(text, "percent") is None


@pytest.mark.asyncio
class TestCheckMove:
    async def test_rose_8_cents_matches(self, monkeypatch):
        monkeypatch.setattr(verify_v2, "fetch_structured", _october(38.02, "usd"))
        v = await _check_move("average hourly earnings rose 8 cents to $38.10 in November 2026",
                              _result("avg_hourly_earnings", "Average hourly earnings", 38.10, "$38.10", "usd"))
        assert v.verdict == SUPPORTED
        assert "up 8 cents from $38.02 in October 2026" in v.caveats[0]

    async def test_held_steady_when_it_moved_a_tenth(self, monkeypatch):
        monkeypatch.setattr(verify_v2, "fetch_structured", _october(4.1, "percent"))
        v = await _check_move("The unemployment rate held steady at 4.0% in November 2026",
                              _result("unemployment_rate", "Unemployment rate", 4.0, "4.0%", "percent"))
        assert v.verdict == MOSTLY_ACCURATE
        assert "down 0.1 point from 4.1% in October 2026" in v.headline

    async def test_held_steady_when_unchanged(self, monkeypatch):
        monkeypatch.setattr(verify_v2, "fetch_structured", _october(4.0, "percent"))
        v = await _check_move("The unemployment rate held steady at 4.0% in November 2026",
                              _result("unemployment_rate", "Unemployment rate", 4.0, "4.0%", "percent"))
        assert v.verdict == SUPPORTED

    async def test_wrong_direction_is_contradicted(self, monkeypatch):
        monkeypatch.setattr(verify_v2, "fetch_structured", _october(38.02, "usd"))
        v = await _check_move("average hourly earnings fell 8 cents to $38.10 in November 2026",
                              _result("avg_hourly_earnings", "Average hourly earnings", 38.10, "$38.10", "usd"))
        assert v.verdict == CONTRADICTED
        assert "up 8 cents" in v.headline

    async def test_wrong_amount_is_mostly_accurate(self, monkeypatch):
        monkeypatch.setattr(verify_v2, "fetch_structured", _october(38.02, "usd"))
        v = await _check_move("average hourly earnings rose 20 cents to $38.10 in November 2026",
                              _result("avg_hourly_earnings", "Average hourly earnings", 38.10, "$38.10", "usd"))
        assert v.verdict == MOSTLY_ACCURATE

    async def test_a_wrong_level_is_left_alone(self, monkeypatch):
        async def never(parsed):
            raise AssertionError("no second read for a level already wrong")
        monkeypatch.setattr(verify_v2, "fetch_structured", never)
        r = _result("unemployment_rate", "Unemployment rate", 4.0, "4.0%", "percent", verdict=CONTRADICTED)
        v = await _check_move("the unemployment rate rose to 4.5% in November 2026", r)
        assert v.verdict == CONTRADICTED and not v.caveats


class TestUndatedCaveat:
    def test_names_the_month(self):
        r = _result("unemployment_rate", "Unemployment rate", 4.0, "4.0%", "percent")
        assert "the newest month, November 2026" in verify_v2._undated_caveat(r)

    def test_names_the_year_for_an_average(self):
        r = _result("unemployment_rate", "Unemployment rate", 4.3, "4.3%", "percent")
        r.evidence[0].update(period_kind="annual", period_label="2025")
        assert "2025, the newest full year" in verify_v2._undated_caveat(r)
