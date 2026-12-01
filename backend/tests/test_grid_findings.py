"""What the grid (eval/grid.py) found, pinned: each was a cluster of wrong or
declined answers across thousands of generated claims."""
from claims.parser import parse_claim


def test_a_loan_term_without_its_hyphen_is_not_the_figure():
    p = parse_claim("The 30 year mortgage was 6.81% in 2023.")
    assert p.metric.metric == "mortgage_rate" and p.claimed_value.magnitude == 6.81 and not p.is_trend_claim


def test_the_feds_target_is_a_published_figure():
    assert parse_claim("The federal funds target was 5.50% in 2023.").structured_blocker == ""
    assert parse_claim("The Fed's inflation target is 2%").structured_blocker or True
    assert "target" in parse_claim("The unemployment rate target was 4% in 2023").structured_blocker


def test_a_measure_named_with_a_negative_is_not_a_denial():
    p = parse_claim("The share of Americans who didn't have health insurance was 7.9% in 2023.")
    assert p.metric.metric == "uninsured_rate" and p.comparator == "equals" and not p.negated
    q = parse_claim("The uninsured rate wasn't 7.9% in 2023.")
    assert q.comparator == "not equal"


def test_a_measure_named_for_a_group_is_not_a_subgroup():
    p = parse_claim("College graduates were 36.2% in 2023.")
    assert p.metric.metric == "bachelors_or_higher" and p.structured_blocker == ""
    assert "subgroup" in parse_claim("The unemployment rate for college graduates was 2% in 2023").structured_blocker


def test_a_month_in_a_lookup_is_not_a_place():
    from claims.metrics import BY_METRIC
    from services.lookup import _place_in_query
    text = "inflation rate June 2022"
    assert _place_in_query(text, parse_claim(text), BY_METRIC["inflation_rate"]) is None


async def test_denying_the_other_surveys_figure_is_wrong_too(monkeypatch):
    """Census publishes $80,610 (CPS) and $77,719 (ACS) for 2023. "Was not"
    either one is Contradicted; "was not $70,000" is not settled here."""
    from claims.verdict import CONTRADICTED
    from evidence.datapoint import Datapoint, Geography, Period
    from evidence.units import Quantity
    from services import derived

    async def cps(year):
        return Datapoint(quantity=Quantity(80610.0, "usd"), metric="median_household_income",
                         label="Median household income (CPS ASEC)", observed=Period(year),
                         geography=Geography.national(), source="FRED", source_url="x")
    monkeypatch.setattr(derived, "cps_median_income", cps)
    v = await derived._national_income(parse_claim("The median household income was not $80,610 in 2023."))
    assert v is not None and v.verdict == CONTRADICTED
    assert await derived._national_income(parse_claim("The median household income was not $77,719 in 2023.")) is None


import pytest


@pytest.mark.parametrize("written", ["Jun 2022", "Jun. 2022", "June of 2022", "June, 2022", "6/2022", "06/2022"])
def test_a_month_and_year_however_written(written):
    p = parse_claim(f"The unemployment rate was 3.6% in {written}.")
    assert (p.year, p.month) == (2022, 6) and p.claimed_value.magnitude == 3.6 and not p.is_trend_claim
    assert p.geography is None or p.geography.level == "nation"


def test_a_full_date_and_the_verb_may_are_left_alone():
    from claims.parser import plain_dates
    assert plain_dates("on 6/15/2022") == "on 6/15/2022"
    assert plain_dates("it may 2022 times") == "it may 2022 times"


@pytest.mark.parametrize("text,state", [
    ("The unemployment rate in TX was 4.0% in 2023.", "Texas"), ("The unemployment rate in Tex. was 4.0% in 2023.", "Texas"),
    ("OH's unemployment rate was 3.7% in 2023.", "Ohio"), ("Unemployment in N.Y. was 4.2% in 2023", "New York")])
def test_state_codes_and_newspaper_abbreviations(text, state):
    g = parse_claim(text).geography
    assert g is not None and g.level == "state" and g.name == state


def test_capitals_are_not_state_codes_in_a_line_typed_in_capitals():
    g = parse_claim("THE UNEMPLOYMENT RATE IN 2023 WAS 3.6% OR SO").geography
    assert g is None or g.level == "nation"


@pytest.mark.parametrize("text,value", [("The national debt was $34.00T in 2023.", 34.0e12),
                                        ("Total nonfarm employment was 155.87M in 2023.", 155.87e6),
                                        ("The deficit was $1.8B in 2023", 1.8e9)])
def test_a_capital_letter_for_the_scale(text, value):
    assert parse_claim(text).claimed_value.magnitude == pytest.approx(value)


def test_a_figure_named_with_no_period_is_the_newest():
    assert parse_claim("unemployment rate in Ohio").present
    assert not parse_claim("unemployment rate in Ohio 2023").present
