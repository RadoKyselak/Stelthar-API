"""Sentences written the way releases write them (services/releases.py).

Of 43 claims pasted from eight official releases of November and December
2026, the engine answered one; CPI, job openings, income, trade and housing
were all "Can't verify". These hold the reading and the verdict rules. The
series here are stand-ins: no network.
"""
import asyncio
from datetime import date

import pytest

from claims import splitter
from claims.verdict import CONTRADICTED, MOSTLY_ACCURATE, NO_VERDICT, SUPPORTED
from services import releases


def _read(text):
    return [(f.measure.key, f.form, round(f.value, 2), f.month) for f in releases.read(text).figures]


@pytest.mark.parametrize("text,want", [
    ("The index for gasoline fell 8.6 percent in November", [("cpi_gas_idx", "mom", -8.6, 11)]),
    ("The all items index rose 3.7 percent for the 12 months ending November", [("cpi_all", "yoy", 3.7, 11)]),
    ("The index for all items less food and energy rose 0.2 percent in November after rising 0.3 percent in "
     "October", [("cpi_core", "mom", 0.2, 11), ("cpi_core", "mom", 0.3, 10)]),
    ("Hires and total separations changed little at 5.4 million and 5.2 million, respectively",
     [("hires", "level", 5400000, None), ("separations", "level", 5200000, None)]),
    ("The number and rate of job openings were little changed at 7.7 million and 4.6 percent, respectively, in "
     "October", [("openings", "level", 7700000, 10), ("openings", "rate", 4.6, 10)]),
    ("The goods and services deficit was $120.3 billion in October, up $15.7 billion from $104.5 billion in "
     "September", [("trade_balance", "level", 120.3e9, 10), ("trade_balance", "change", 15.7e9, 10),
                   ("trade_balance", "level", 104.5e9, 9)]),
    ("Personal income increased $201.8 billion (0.7 percent at a monthly rate) in October",
     [("income", "change", 201.8e9, 10), ("income", "mom", 0.7, 10)]),
    ("From the same month one year ago, the PCE price index for October increased 3.8 percent",
     [("pce_price", "yoy", 3.8, 10)]),
    ("Privately-owned housing starts in November were at a seasonally adjusted annual rate of 1,191,000",
     [("starts", "level", 1191000, 11)]),
    ("The jobless rates for adult men (3.7 percent) and teenagers (13.5 percent) changed little",
     [("unemployment_adult_men", "rate", 3.7, None), ("unemployment_teenagers", "rate", 13.5, None)]),
])
def test_reads_release_wording(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", [
    # A part of the whole, a narrowed measure, a hedge, another unit.
    "Job openings increased in finance and insurance (+162,000) and in federal government (+28,000)",
    "Construction job openings fell to 250,000 in October",
    "There were more than 7 million job openings in October",
    "The average workweek for all employees on private nonfarm payrolls remained at 34.4 hours in October",
    "The unemployment rate for Black women was 6.4 percent in November",
    "The U.S. exported crude oil worth $10 billion to China in October",
    "Job openings in Texas were 600,000 in October",
    "The food index is expected to rise 0.5 percent in November",
    "Food prices rose 3 percent",
])
def test_leaves_what_it_cannot_place(text):
    assert not releases.read(text).figures


def test_a_release_sentence_is_a_statistic():
    spans, _ = splitter.split_claims("The index for gasoline fell 8.6 percent in November.")
    assert [s.kind for s in spans] == [splitter.STATISTIC]


def _fake(monkeypatch, series, first=None):
    async def rows(sid, vintage=None):
        if vintage:
            return (first or {}).get(sid, {})
        return series.get(sid, {})
    monkeypatch.setattr(releases, "_series", rows)

    async def published(f, day):
        got = (first or {}).get(releases._sid(f))
        return releases._value(f, got, day) if got else None
    monkeypatch.setattr(releases, "_first_published", published)


JOLTS = {"JTSJOL": {date(2026, 9, 1): 7600.0, date(2026, 10, 1): 7700.0},
         "JTSJOR": {date(2026, 9, 1): 4.5, date(2026, 10, 1): 4.6}}


@pytest.mark.asyncio
class TestVerdicts:
    async def test_all_figures_match(self, monkeypatch):
        _fake(monkeypatch, JOLTS)
        v = await releases.check("The number and rate of job openings were 7.7 million and 4.6 percent, "
                                 "respectively, in October 2026")
        assert v.verdict == SUPPORTED and len(v.evidence) == 2

    async def test_a_wrong_figure_with_its_year_is_contradicted(self, monkeypatch):
        _fake(monkeypatch, JOLTS)
        v = await releases.check("Job openings were 9.0 million in October 2026")
        assert v.verdict == CONTRADICTED and "7,700,000" in v.headline

    async def test_without_a_year_a_mismatch_is_not_a_finding(self, monkeypatch):
        _fake(monkeypatch, JOLTS)
        v = await releases.check("Job openings were 9.0 million in October")
        assert v.verdict == NO_VERDICT and "which year" in v.headline

    async def test_one_step_off_is_mostly_accurate(self, monkeypatch):
        _fake(monkeypatch, JOLTS)
        v = await releases.check("Job openings were 7.8 million in October 2026")
        assert v.verdict == MOSTLY_ACCURATE

    async def test_a_revised_figure_is_held_to_what_was_first_published(self, monkeypatch):
        _fake(monkeypatch, {"JTSJOL": {date(2026, 10, 1): 7500.0}}, first={"JTSJOL": {date(2026, 10, 1): 7700.0}})
        v = await releases.check("Job openings were 7.7 million in October 2026")
        assert v.verdict == SUPPORTED and any("first published" in c for c in v.caveats)

    async def test_percent_change_and_deficit_sign(self, monkeypatch):
        _fake(monkeypatch, {"BOPGSTB": {date(2026, 9, 1): -104500.0, date(2026, 10, 1): -120300.0},
                            "CUSR0000SETB01": {date(2026, 10, 1): 300.0, date(2026, 11, 1): 274.2}})
        v = await releases.check("The trade deficit was $120.3 billion in October 2026, up $15.8 billion")
        assert v.verdict == SUPPORTED
        v = await releases.check("The index for gasoline fell 8.6 percent in November 2026")
        assert v.verdict == SUPPORTED and v.official_display == "-8.6%"

    async def test_no_series_means_no_answer(self, monkeypatch):
        _fake(monkeypatch, {})
        assert await releases.check("Job openings were 7.7 million in October 2026") is None

    async def test_the_engine_uses_it_only_without_an_answer(self, monkeypatch):
        _fake(monkeypatch, JOLTS)
        from services.verify_v2 import verify
        v = await verify("Job openings were 7.7 million in October 2026", allow_grounding=False)
        assert v.verdict == SUPPORTED and v.model_calls == 0
        assert v.evidence[0]["series_id"] == "JTSJOL"


# ---- Found on releases the reader had not seen ----------------------------

def test_the_month_compared_with_is_not_the_month_of_the_claim():
    got = releases.read("The national unemployment rate, 4.0 percent, changed little over the month but was 0.5 "
                        "percentage point lower than in November 2025")
    assert [(f.value, f.month, f.year) for f in got.figures if f.form == "rate"] == [(4.0, None, None)]


@pytest.mark.parametrize("text", [
    "Prices for U.S. exports decreased 0.7 percent in November",
    "From November 2025 to November 2026, prices for U.S. imports increased 9.7 percent",
])
def test_the_price_of_a_thing_is_not_the_thing(text):
    assert not releases.read(text).figures


@pytest.mark.parametrize("text,want", [
    ("Inflation stays high at 3.7% in November even as gas prices fall", [("inflation", "yoy", 3.7, 11)]),
    ("Consumer prices in November were up 3.7% from a year ago", [("cpi_all", "yoy", 3.7, 11)]),
    ("The CPI fell 0.1% from October", [("cpi_all", "mom", -0.1, None)]),
    ("Gasoline prices fell 8.6 percent in November", [("cpi_gas_idx", "mom", -8.6, 11)]),
    ("There was a 1.6 percent drop in used-vehicle prices in November", [("cpi_used", "mom", -1.6, 11)]),
    ("US economy unexpectedly shed 6,000 jobs in November", [("payrolls", "change", -6000, 11)]),
])
def test_reads_news_wording(text, want):
    assert _read(text) == want


@pytest.mark.parametrize("text", [
    "The Fed raised rates to combat inflation in March 2022, when the average savings account paid 0.15%",
    "Inflation is still above the Fed's 2% target",
    "Inflation was 8% in 2022",
    "Inflation rose 0.4% in October",           # a month's move or a year's rate: it does not say
])
def test_leaves_news_it_cannot_place(text):
    assert not releases.read(text).figures


def test_news_with_no_year_means_the_latest_release():
    assert releases.dated_by_release("Core CPI increased 2.9% year-over-year")
    assert releases.dated_by_release("US economy shed 6,000 jobs in November")
    assert not releases.dated_by_release("Core CPI increased 2.9% in 2024")
    assert not releases.dated_by_release("Inflation is 3.7%")


@pytest.mark.asyncio
async def test_each_figure_gets_its_own_comparison(monkeypatch):
    from services.verify_v2 import verify

    async def rows(sid):
        return {date(2026, 9, 1): 7_600.0, date(2026, 10, 1): 7_739.0} if sid == "JTSJOL" \
            else {date(2026, 9, 1): 4.5, date(2026, 10, 1): 4.6}

    monkeypatch.setattr(releases, "_series", rows)
    out = await verify("The number and rate of job openings were little changed at 7.7 million and 4.6 percent, "
                       "respectively, in October", allow_grounding=False)
    assert out.verdict == "Supported"
    assert [(p["claim"], p["official"]) for p in out.points] == [("7,700,000", "7,739,000"), ("4.6%", "4.6%")]


# ---- A second figure must not ride along unchecked --------------------------

def test_reads_the_figure_a_move_started_from():
    got = releases.read("The unemployment rate edged down from 4.1% to 4.0%").figures
    assert [(f.value, f.back) for f in got] == [(4.1, True), (4.0, False)]


def test_reads_a_move_in_percentage_points():
    got = releases.read("The national unemployment rate, 4.0 percent, was 0.5 percentage point lower than in "
                        "November 2025").figures
    assert [(f.form, f.value) for f in got] == [("rate", 4.0), ("pp", -0.5)]
    assert got[1].against == date(2025, 11, 1)


def test_reads_the_labor_force():
    got = releases.read("The labor force contracted by 178,000 in November").figures
    assert [(f.measure.key, f.form, f.value) for f in got] == [("labor_force", "change", -178_000)]


@pytest.mark.parametrize("claim,verdict", [
    ("The unemployment rate edged down from 4.1% to 4.0%.", SUPPORTED),
    ("The unemployment rate edged down from 5.9% to 4.0%.", NO_VERDICT),
])
def test_a_false_starting_figure_is_not_supported(monkeypatch, claim, verdict):
    async def rows(sid):
        return {date(2026, 10, 1): 4.1, date(2026, 11, 1): 4.0}

    monkeypatch.setattr(releases, "_series", rows)
    assert asyncio.run(releases.check(claim)).verdict == verdict


def test_an_unchecked_figure_keeps_the_verdict_open(monkeypatch):
    async def rows(sid):
        return {date(2026, 10, 1): 16_500.0, date(2026, 11, 1): 16_517.0}

    monkeypatch.setattr(releases, "_series", rows)
    got = asyncio.run(releases.check("Health care employment rose by 17,000 in November, slower than the average "
                                     "gain over the prior 12 months (+30,000)"))
    assert (got.verdict, got.reason) == (NO_VERDICT, "claim_only_partly_checked")


def test_a_move_in_points_to_a_level_is_since_the_last_reading():
    got = releases.read("The participation rate slipped 0.1 percentage point to 61.8%").figures
    assert [(f.form, f.value) for f in got] == [("pp", -0.1), ("rate", 61.8)]


@pytest.mark.parametrize("text", [
    "Food prices at restaurants rose 0.5% in November 2026",
    "Retail sales at clothing stores rose 2.1% in November 2026",
])
def test_one_kind_of_outlet_is_not_the_whole(text):
    assert not releases.read(text).figures


@pytest.mark.parametrize("text,monthly", [
    ("Gasoline prices fell 8.6 percent in November 2026", True),
    ("Consumer prices fell 0.1% in November 2026", True),
    ("Gasoline prices rose 22.2 percent over the past year", False),
    ("Inflation was 3.7% in November 2026", False),
])
def test_knows_a_monthly_move_from_a_years(text, monthly):
    assert releases.monthly_move(text) is monthly


@pytest.mark.asyncio
async def test_a_true_monthly_move_is_not_contradicted_by_the_12_month_rate(monkeypatch):
    from services import verify_v2

    async def engine(claim, *a, **k):
        return verify_v2.VerificationV2(claim=claim, verdict=CONTRADICTED, confidence="High", headline="3.7%")

    async def rows(sid):
        return {date(2026, 10, 1): 200.0, date(2026, 11, 1): 182.8}

    monkeypatch.setattr(verify_v2, "_verify_one", engine)
    monkeypatch.setattr(releases, "_series", rows)
    true = await verify_v2.verify("Gasoline prices fell 8.6 percent in November 2026", allow_grounding=False)
    false = await verify_v2.verify("Gasoline prices fell 2 percent in November 2026", allow_grounding=False)
    assert (true.verdict, false.verdict) == (SUPPORTED, CONTRADICTED)


# ---- A fall is not a rise ----------------------------------------------------
# Live on 2026-12-21: "Gas prices fell 22% in November 2026" came back
# Supported, although they had risen 22.2% over that year.

@pytest.mark.parametrize("text,value,comparator", [
    ("Gas prices fell 22% in November 2026", -22.0, "equals"),
    ("Consumer prices fell 3.7% in November 2026", -3.7, "equals"),
    ("Gas prices fell more than 20% in November 2026", -20.0, "less than"),
    ("Gas prices rose more than 20% in November 2026", 20.0, "greater than"),
    ("Gas prices fell by at least 5% in 2023", -5.0, "at most"),
])
def test_a_fall_is_read_as_a_fall(text, value, comparator):
    from claims.parser import parse_claim
    p = parse_claim(text)
    assert (p.claimed_value.magnitude, p.comparator) == (value, comparator)


def test_a_move_in_points_is_not_a_negative_rate():
    from claims.parser import parse_claim
    value = parse_claim("Inflation fell 3 points in 2023").claimed_value
    assert value is None or value.magnitude > 0


# ---- A part is not the total --------------------------------------------------

@pytest.mark.parametrize("text", [
    "Federal spending on Medicare was $900 billion in fiscal year 2025",
    "Federal spending on Social Security was $1.5 trillion in fiscal year 2025",
    "The government spent $900 billion on Medicare in 2025",
    "Federal revenue from tariffs was $195 billion in fiscal year 2025",
    "Income tax revenue was $2.6 trillion in fiscal year 2025",
    "The debt held by China was $800 billion",
])
def test_a_part_is_not_checked_against_the_total(text):
    from claims.parser import parse_claim
    assert parse_claim(text).metric is None


@pytest.mark.parametrize("text", [
    "Federal spending was $7 trillion in fiscal year 2025",
    "Federal spending for fiscal year 2025 was $7 trillion",
    "The government spent $7 trillion in fiscal year 2025",
    "The national debt rose from $27 trillion to $36 trillion",
    "The federal deficit was $1.8 trillion for the year",
    "Federal spending was $6.1 trillion for all of 2023",
    "The federal deficit was $1.7 trillion for the 2023 fiscal year",
    "Federal revenue was $4.4 trillion for calendar year 2023",
])
def test_the_total_is_still_the_total(text):
    from claims.parser import parse_claim
    assert parse_claim(text).metric is not None
