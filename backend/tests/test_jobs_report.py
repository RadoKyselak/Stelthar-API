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
