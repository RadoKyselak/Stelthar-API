"""What the fifth outside set of claims showed: today's figure offered for a
past time, "the only state", a run named by a president, "or better", and
figures asked for without a claim. Every source is faked: no test reaches an
agency or a model."""
from datetime import date

import pytest

from claims import coverage
from claims.parser import parse_claim
from claims.verdict import CONTRADICTED, MOSTLY_ACCURATE, NO_VERDICT, SUPPORTED
from services import compute, reader, verify_v2, worldbank
from tests.test_worldbank import wb  # noqa: F401 — a fixture

LETTER = {SUPPORTED: "S", MOSTLY_ACCURATE: "M", CONTRADICTED: "C"}
STATES = {"Texas": (36, 38), "Florida": (27, 28), "Ohio": (16, 15), "Oregon": (5, 6), "Maine": (2, 2), "Utah": (4, 4)}


def _years(first, *values):
    return [(date(first + i, 1, 1), float(v)) for i, v in enumerate(values)]


SERIES = {
    "deficit": _years(2020, 3.13e12, 2.77e12, 1.38e12, 1.70e12, 1.83e12),
    "real_gdp_growth": _years(2000, 4.1, 1.0, 1.7, 2.8, 3.9, 3.5, 2.8, 2.0, 0.1, -2.6, 2.7),
    "trade_deficit": [(date(y, m, 1), v) for y, v in ((2024, 80e9), (2025, 75e9)) for m in range(1, 13)] + [(date(2026, m, 1), 60e9) for m in (1, 2, 3)],
    "inflation": [(date(1980, m, 1), v) for m, v in enumerate((13.9, 14.2, 14.8, 14.7, 14.4, 14.4, 13.1, 12.9, 12.6, 12.8, 12.6, 12.5), 1)],
}
PEOPLE = {"Florida": _years(2012, 19.3e6, 19.6e6, 19.85e6, 20.2e6), "New York": _years(2012, 19.6e6, 19.7e6, 19.65e6, 19.6e6)}


@pytest.fixture
def series(monkeypatch):
    by = {id(compute.MEASURES[k]): v for k, v in SERIES.items()}
    seats, people = compute.MEASURES["house_seats"], compute.MEASURES["population"]

    async def rows(m, place):
        if m is seats:
            a, b = STATES.get(place, (1, 1))
            return [(date(2010, 1, 1), float(a)), (date(2020, 1, 1), float(b))]
        if m is people:
            return PEOPLE.get(place, [])
        return [] if place else by.get(id(m), [])
    monkeypatch.setattr(compute, "_rows", rows)


def _part(op, measure, **k):
    return dict(kind="series", op=op, measure=measure, **k)


async def _verdict(text, *raw):
    r = await reader.validate({"parts": list(raw), "left_out": ""}, text)
    return await reader.judge(r, text, parse_claim(text)) if r else None


async def _letter(text, *raw):
    v = await _verdict(text, *raw)
    return LETTER.get(v.verdict, "-") if v else "-"


@pytest.mark.parametrize("text", [
    "Unemployment never dipped under 7 percent in his first term", "gas was cheap in the Reagan years",
    "Gas was under a dollar the week the House impeached Clinton", "W went eight years without raising the minimum wage",
    "Inflation went up under Biden", "President Ford was in office when prices jumped", "jobs grew in Trump's first term"])
def test_a_past_time_is_seen(text):
    assert coverage.past_time(text)


@pytest.mark.parametrize("text", [
    "Unemployment is falling", "Ford was the best selling truck brand", "Trump says gas is under $3",
    "the national debt now compared to when Obama left office", "Inflation was 3% this week", "Gas is up under Trump"])
def test_the_present_is_not_a_past_time(text):
    assert not coverage.past_time(text)


async def test_todays_figure_does_not_answer_for_a_past_time(monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("the newest figure was fetched for a claim about the past")
    monkeypatch.setattr(verify_v2, "fetch_structured", boom)
    monkeypatch.setattr(reader, "available", lambda: False)
    from services import context
    monkeypatch.setattr(context, "check", boom)
    r = await verify_v2.verify("Unemployment stayed under 7 percent in the Reagan years", allow_grounding=False)
    assert r.verdict == NO_VERDICT and "past time" in r.headline


async def test_the_only_state(series):
    seats = lambda place, n: _part("compare", "house_seats", place=place, period="2020", than="2010", relation="higher", figure=n)
    assert await _letter("Texas was the only state to gain two House seats after the 2020 census.", seats("Texas", "two")) == "S"
    v = await _verdict("Florida was the only state to gain one House seat after the 2020 census.", seats("Florida", "one"))
    assert v.verdict == CONTRADICTED and "gained one House seat " in v.headline


async def test_only_about_something_else_is_not_read_as_the_move(series):
    text = "Texas is the only state without an income tax and it gained two House seats after 2020."
    part = _part("compare", "house_seats", place="Texas", period="2020", than="2010", relation="higher", figure="two")
    assert await _letter(text, part) == "-"


async def test_only_that_nothing_reads_is_never_supported(series):
    text = "Real GDP growth of 4.1% in 2000 was the only good news that year."
    assert await _letter(text, _part("value", "real_gdp_growth", period="2000", figure="4.1%")) != "S"


async def test_passing_a_state_means_it_was_behind_before(series):
    part = lambda y: _part("compare", "population", place="Florida", than_place="New York", period=y, relation="higher")
    assert await _letter("Florida passed New York in population in 2014.", part("2014")) == "S"
    assert await _letter("Florida had more people than New York in 2015.", part("2015")) == "S"


async def test_every_year_of_a_presidency(series):
    run = lambda m, rel: _part("streak", m, relation=rel, figure="every single year")
    assert await _letter("The deficit went down every single year Biden was in the White House", run("deficit", "lower")) == "C"
    # The economy growing is growth above zero, not growth that rose.
    assert await _letter("The economy grew every single year Bush was in office", run("real_gdp_growth", "higher")) == "S"
    # Two terms four years apart: which one is not said.
    assert await _letter("The deficit went down every single year Trump was in office", run("deficit", "lower")) == "-"


async def test_every_month_of_a_year(series):
    part = _part("streak", "inflation", period="1980", relation="higher", figure="every month")
    assert await _letter("Inflation rose every month in 1980.", part) == "C"


async def test_a_running_total_is_compared_with_the_same_months(series):
    part = _part("compare", "trade_deficit", than="2024", relation="lower")
    v = await _verdict("The trade deficit has fallen since 2024.", part)
    assert v.verdict == SUPPORTED and "January to March 2026" in v.headline and "January to March 2024" in v.headline


async def test_shrank_and_grew_are_judged_by_the_sign(series):
    year = lambda y: _part("value", "real_gdp_growth", period=y)
    assert await _letter("The economy actually shrank in 2001.", year("2001")) == "C"
    assert await _letter("The economy shrank in 2009.", year("2009")) == "S"


async def test_or_better(series):
    text = "The economy managed 3 percent growth or better in 2004."
    assert await _letter(text, _part("value", "real_gdp_growth", period="2004", figure="3 percent or better")) == "S"
    text = "The economy managed 3 percent growth or better in 2007."
    assert await _letter(text, _part("value", "real_gdp_growth", period="2007", figure="3 percent or better")) == "C"


async def test_the_highest_in_a_year_is_that_month(series):
    v = await _verdict("Highest 12 month inflation rate during 1980?", _part("value", "inflation", period="1980"))
    assert v.verdict == NO_VERDICT and "14.8%" in v.headline and "March 1980" in v.headline


def test_alone_after_a_year_limits_nothing():
    assert "only" not in coverage.kinds("Trump signed more executive orders in 2025 alone than Biden did in four years")
    assert "only" in coverage.kinds("The Senate alone confirmed 12 judges in 2025")


async def test_a_country_figure_asked_for_is_given(wb):  # noqa: F811
    v = await worldbank.check("south korea fertility rate 2023", parse_claim("south korea fertility rate 2023"))
    assert v is not None and v.verdict == NO_VERDICT and "South Korea's fertility rate was 0.72" in v.headline
    # Said, not asked, with no figure: nothing to answer.
    assert await worldbank.check("Japan has a fertility rate problem", parse_claim("Japan has a fertility rate problem")) is None
