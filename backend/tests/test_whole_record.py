"""Questions one period's figure cannot answer: ever, records, comparisons with
an earlier time, two states, the Fed's direction, jobs asked for. And the
question reading and roll-call wording that goes with them. All offline."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from claims import question
from claims.parser import parse_claim
from claims.verdict import CONTRADICTED, NO_VERDICT, SUPPORTED
from services import bills, derived, votes, whole_record


def _months(first: date, values):
    out = []
    y, m = first.year, first.month
    for v in values:
        out.append((date(y, m, 1), v))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _series(monkeypatch, **by_id):
    async def rows(s, start=None, end=None, vintage=None):
        got = by_id.get(s.sid, [])
        return [(d, v) for d, v in got if (start is None or d >= start) and (end is None or d <= end)]
    monkeypatch.setattr(derived, "_rows", rows)


# 2023-01 .. 2025-12: a spike to 11 in 2023, 5.0 on average in 2024, 4.0 at the end.
UNEMPLOYMENT = _months(date(2023, 1, 1), [3.5, 3.6, 11.0, 10.5] + [6.0] * 8 + [5.0] * 12 + [4.5] * 11 + [4.0])


async def _check(q: str):
    s = question.as_statement(q).statement
    return await whole_record.check(s, parse_claim(s))


@pytest.mark.parametrize("q,verdict,says", [
    ("has unemployment ever been above 10 percent", SUPPORTED, "in 2 months since January 2023"),
    ("unemployment has never been above 10%", CONTRADICTED, "most recently 10.5% in April 2023"),
    ("has unemployment ever been below 3%", NO_VERDICT, "has not been below 3%"),
    ("has unemployment ever hit 25%", NO_VERDICT, "1930s"),
    ("is unemployment higher than last year", CONTRADICTED, "lower than the 5.0% a year earlier"),
    ("is unemployment lower than in 2024", SUPPORTED, "on average in 2024"),
    ("is unemployment at an all time low", CONTRADICTED, "The lowest since January 2023 was 3.5%"),
])
async def test_the_whole_series_answers(monkeypatch, q, verdict, says):
    _series(monkeypatch, UNRATE=UNEMPLOYMENT)
    v = await _check(q)
    assert v is not None and v.verdict == verdict, v and v.headline
    assert says in v.headline, v.headline
    assert v.evidence and v.evidence[0].extra.get("chart")


@pytest.mark.parametrize("q", [
    "are teacher wages higher than in 2024",          # another measure
    "is student debt higher than in 2020",
    "has natural gas ever been over $5",
    "is black unemployment higher than last year",
    "will unemployment ever be above 10% again",      # not on any record
    "unemployment was higher under trump than biden",
])
async def test_wording_it_cannot_read_is_left_alone(monkeypatch, q):
    _series(monkeypatch, UNRATE=UNEMPLOYMENT, CES0500000003=_months(date(2020, 1, 1), [30.0] * 72))
    assert await _check(q) is None


async def test_since_a_year_that_swung_there_is_no_verdict(monkeypatch):
    # 3.5 in January, a spike, 4.0 now: higher than January, lower than the year's average.
    _series(monkeypatch, UNRATE=UNEMPLOYMENT)
    v = await _check("unemployment has fallen since 2023")
    assert v.verdict == NO_VERDICT and "depends on where in the year you start" in v.headline, v.headline


@pytest.mark.parametrize("q", ["unemployment rose more in texas than california since 2020",
                               "is unemployment higher in california than texas for teachers"])
async def test_two_states_decline_what_two_figures_cannot_settle(q):
    s = question.as_statement(q).statement
    assert await whole_record._two_places(s, parse_claim(s)) is None


async def test_ever_is_never_answered_from_one_year():
    assert "whole record" in parse_claim("Unemployment has ever been above 10 percent").structured_blocker
    assert not parse_claim("Unemployment hit an all-time high of 14.8% in April 2020").structured_blocker


async def test_pay_is_compared_after_inflation_too(monkeypatch):
    _series(monkeypatch, CES0500000003=_months(date(2020, 1, 1), [30.0] * 12 + [33.0] * 12),
            CPIAUCSL=_months(date(2020, 1, 1), [100.0] * 12 + [120.0] * 12))
    v = await _check("are wages higher than they were in 2020")
    assert v.verdict == SUPPORTED
    assert "After inflation, an hour's pay buys 8.3% less" in v.headline, v.headline


async def test_the_debt_ever_includes_todays_figure(monkeypatch):
    quarters = [(date(2023 + i // 4, 1 + 3 * (i % 4), 1), 30e6 + i * 1e5) for i in range(12)]   # millions
    _series(monkeypatch, GFDEBTN=quarters)

    async def today(year=None, month=None):
        return SimpleNamespace(observed=SimpleNamespace(record_date="2026-11-27"),
                               quantity=SimpleNamespace(magnitude=40.8e12))
    monkeypatch.setattr(whole_record, "_debt", today)
    v = await _check("has the national debt ever been over 40 trillion")
    assert v.verdict == SUPPORTED, v.headline
    assert "on November 27, 2026" in v.headline
    assert v.evidence[0].source == "TREASURY"


async def test_the_fed_is_read_from_its_last_change(monkeypatch):
    today = date.today()
    days = [today - timedelta(days=n) for n in range(500, 0, -1)]
    upper = [(d, 4.50 if d < today - timedelta(days=200) else 4.25 if d < today - timedelta(days=40) else 4.00)
             for d in days]
    _series(monkeypatch, DFEDTARU=upper, DFEDTARL=[(d, v - 0.25) for d, v in upper])
    cutting = await _check("is the fed cutting rates")
    raising = await _check("is the fed raising rates")
    assert (cutting.verdict, raising.verdict) == (SUPPORTED, CONTRADICTED)
    assert "most recent change was a cut" in cutting.headline and "3.75% to 4.00%" in cutting.headline
    assert await _check("will the fed be raising rates") is None


async def test_jobs_asked_for_gives_the_newest_month(monkeypatch):
    today = date.today()
    first = date(today.year - 2, 1, 1)
    _series(monkeypatch, PAYEMS=_months(first, [150000 + 100 * i for i in range(18)]))
    v = await _check("how many jobs did the economy add last month")
    assert v.verdict == NO_VERDICT and "added 100,000 jobs" in v.headline, v.headline
    yes = await _check("did the economy add jobs last month")
    assert yes.verdict == SUPPORTED
    assert await _check("how many jobs did manufacturing add last month") is None


async def test_a_year_of_growth_or_decline(monkeypatch):
    _series(monkeypatch, A191RL1A225NBEA=[(date(2022, 1, 1), 2.5)],
            A191RL1Q225SBEA=[(date(2022, 1, 1), -1.0), (date(2022, 4, 1), 0.3)])
    s = question.as_statement("did the economy shrink in 2022").statement
    v = await derived.check(s, parse_claim(s))
    assert v.verdict == CONTRADICTED
    assert "It did shrink within the year: real GDP fell in Q1 2022." in v.caveats[0]
    faster = "The economy grew faster in 2022 than in 2021"
    assert await derived._direction(faster) is None


def test_two_states_are_two_states():
    assert whole_record.two_states("unemployment rate in california vs texas") == ("california", "texas")
    assert whole_record.two_states("west virginia vs virginia unemployment") == ("west virginia", "virginia")
    assert whole_record.two_states("unemployment rate in texas") is None


@pytest.mark.parametrize("typed,statement", [
    ("has unemployment ever been above 10 percent", "Unemployment has ever been above 10 percent"),
    ("did ted cruz vote for the infrastructure bill", "Ted Cruz voted for the infrastructure bill"),
    ("is it true aoc voted against the infrastructure bill",
     "Alexandria Ocasio-Cortez voted against the infrastructure bill"),
    ("mitt romney voted for the infrastructure bill", "Mitt Romney voted for the infrastructure bill"),
    ("has joe manchin voted for the chips act", "Joe Manchin has voted for the CHIPS Act"),
    ("was real gdp growth negative in 2020", "Real gdp growth was negative in 2020"),
])
def test_questions_become_the_claims_they_ask(typed, statement):
    assert question.as_statement(typed).statement == statement


def test_people_in_general_are_not_a_member():
    for text in ("Most Americans voted for the bill", "Nobody I know voted for it"):
        assert question.as_statement(text).statement == text


def test_any_and_nobody_count_every_member():
    def read(text):
        return votes.read(text, bills._ref(text).span)
    r = read("Anyone voted against the Epstein files act")
    assert (r.kind, r.party, r.quantity, r.op, r.number) == ("party", votes.EVERYONE, votes.COUNT, "ge", 1)
    r = read("Nobody voted against the CHIPS Act")
    assert (r.party, r.quantity) == (votes.EVERYONE, votes.NONE)
    r = read("Any Republicans voted for the CHIPS Act")
    assert (r.party, r.quantity, r.op, r.number) == ("R", votes.COUNT, "ge", 1)
    assert read("Senator Jane Nobody voted for the CHIPS Act") is None      # a surname, not "nobody voted"


def test_a_law_with_jobs_in_its_name_is_not_a_jobs_count():
    assert derived._JOBS_ASKED.search("Was the Tax Cuts and Jobs Act signed by Obama") is None
    assert derived._JOBS_ASKED.search("How many jobs were added under Obama")


# ------------------------------------------------------------------ what real fact-checked claims say

async def test_a_stretch_of_time_limits_the_record(monkeypatch):
    _series(monkeypatch, UNRATE=UNEMPLOYMENT)        # the spike is in March and April 2023
    during = await _check("unemployment never went above 10 percent under biden")
    assert during.verdict == CONTRADICTED and "under Biden (January 2021 to January 2025)" in during.headline
    since = await _check("has unemployment ever been above 10 percent since 2024")
    assert since.verdict == CONTRADICTED and "in any month since 2024" in since.headline, since.headline
    w = whole_record.window("was inflation ever above 10% in the 1980s")
    assert w.said == "in the 1980s" and w.spans == [(date(1980, 1, 1), date(1990, 1, 1))]
    assert whole_record.window("gas has been over $5 during covid").said.startswith("during the COVID-19")


async def test_a_past_year_against_another_is_not_now_against_then(monkeypatch):
    _series(monkeypatch, UNRATE=UNEMPLOYMENT)
    s = "Unemployment rose in 2024 compared to 2023"
    assert await whole_record._compare_time(s, parse_claim(s)) is None


async def test_below_zero_is_a_threshold(monkeypatch):
    index = _months(date(2020, 1, 1), [100.0] * 12 + [99.0] * 12 + [103.0] * 12)       # -1%, then +4%
    _series(monkeypatch, CPIAUCNS=index)
    v = await _check("has inflation ever been negative")
    assert v.verdict == SUPPORTED and "below zero in 12 months" in v.headline, v.headline


async def test_a_run_of_months_is_counted(monkeypatch):
    _series(monkeypatch, UNRATE=_months(date(2024, 1, 1), [4.0, 4.5, 4.4, 4.3, 4.2, 4.1, 4.0, 3.9]))
    yes = await _check("unemployment has fallen for six straight months")
    no = await _check("unemployment has fallen for 9 months in a row")
    assert yes.verdict == SUPPORTED and "fallen for 6 straight months" in yes.headline, yes.headline
    assert no.verdict == CONTRADICTED


async def test_the_month_a_president_took_office(monkeypatch):
    today = date.today()
    index = _months(date(today.year - 12, 1, 1), [100.0 * 1.002 ** i for i in range(12 * 13)])
    _series(monkeypatch, CPIAUCNS=index)
    v = await _check('Trump said he "inherited the worst inflation in American history."')
    assert v is not None and "when Trump took office" in v.headline and "January 2025" in v.headline, v and v.headline


async def test_a_count_that_grows_with_the_population_says_so(monkeypatch):
    _series(monkeypatch, PAYEMS=_months(date(2010, 1, 1), [130000 + 100 * i for i in range(190)]))
    v = await _check('"More Americans are working today than at any time in the history of our country."')
    assert v.verdict == SUPPORTED and "usual state" in v.caveats[0], v.caveats


def test_a_quotation_is_checked_as_what_was_said():
    assert question.unquoted('Trump said he "inherited the worst inflation in American history."') == \
        "Trump inherited the worst inflation in American history."
    assert question.unquoted("The unemployment rate was 3.6% in 2023.") == "The unemployment rate was 3.6% in 2023."
    assert question.as_statement("Sen. jon husted voted for it").statement.startswith("Sen. Jon")


@pytest.mark.parametrize("text,metric,value,blocked", [
    ("The poverty rate is under 15 percent", "poverty_rate", 15.0, False),
    ("The deficit was over a trillion dollars in 2022", "federal_deficit", 1e12, False),
    ("He inherited the worst inflation in history", "inflation_rate", None, False),
    ("Tuition inflation was 10% in 2022", "inflation_rate", 10.0, True),
    ("500,000 jobs were added in March 2025", "jobs_added", 500000.0, False),
])
def test_wording_that_was_misread(text, metric, value, blocked):
    p = parse_claim(text)
    assert p.metric is not None and p.metric.metric.startswith(metric.split("_")[0]), p.metric
    assert (p.claimed_value.magnitude if p.claimed_value else None) == value
    assert not p.has_unresolved_period and bool(p.structured_blocker) == blocked, p.structured_blocker


@pytest.mark.parametrize("text,verdict", [
    ("Unemployment was around 5 percent in 2023", CONTRADICTED),       # 3.6: "around" is not 0 to 10
    ("Unemployment was around 4 percent in 2023", "Mostly accurate"),
    ("Unemployment was about 3.6% in 2023", SUPPORTED),
    ("Unemployment was roughly 3.9% in 2023", CONTRADICTED),
])
def test_a_hedged_rate_is_still_held_to_its_digits(text, verdict):
    from claims.verdict import assess
    from evidence.datapoint import Datapoint, Geography, Period
    from evidence.units import PERCENT, Quantity
    dp = Datapoint(quantity=Quantity(magnitude=3.6, family=PERCENT, raw="3.6"), metric="unemployment_rate",
                   label="Unemployment rate", observed=Period(year=2023, basis="annual average"),
                   geography=Geography.national(), source="BLS", source_url="https://data.bls.gov/",
                   series_id="LNU04000000", raw_value="3.6", extra={})
    assert assess(parse_claim(text), [dp]).verdict == verdict


async def test_when_a_level_was_first_reached(monkeypatch):
    quarters = [(date(2021, 1, 1), 28.1e6), (date(2021, 4, 1), 28.5e6), (date(2021, 7, 1), 28.4e6),
                (date(2021, 10, 1), 29.6e6), (date(2022, 1, 1), 30.4e6), (date(2022, 4, 1), 30.6e6)]
    _series(monkeypatch, GFDEBTN=quarters)

    async def today(year=None, month=None):
        return SimpleNamespace(observed=SimpleNamespace(record_date="2026-11-27"),
                               quantity=SimpleNamespace(magnitude=40.8e12))
    monkeypatch.setattr(whole_record, "_debt", today)
    late = await _check("national debt didnt hit 30 trillion til 2024")
    right = await _check("The national debt first passed $30 trillion in 2022")
    assert late.verdict == CONTRADICTED and "first reached $30.00 trillion in Q1 2022" in late.headline, late.headline
    assert right.verdict == SUPPORTED
    # ... and the ordinary check no longer reads it as "was not $30 trillion in 2024"
    assert "first reached" in parse_claim("The national debt didn't hit $30 trillion until 2024").structured_blocker


async def test_a_daily_price_keeps_its_peak(monkeypatch):
    days = [(date(2008, 7, 1) + timedelta(days=i), v) for i, v in enumerate([140.0, 141.0, 145.3, 139.0, 120.0, 95.0, 60.0])]
    _series(monkeypatch, DCOILWTICO=days)
    v = await _check("has oil ever been over $140 a barrel")
    assert v.verdict == SUPPORTED and "$145.30, on July 3, 2008" in v.headline, v.headline
