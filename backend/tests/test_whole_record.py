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
