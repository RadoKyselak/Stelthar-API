"""Claims two independent reviews of the rules and the reader got a wrong
verdict on, each kept as a test. S, M and C are the verdicts; "-" is no verdict.
Every source is faked: no test reaches an agency or a model."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from claims import coverage
from claims.parser import parse_claim
from claims.verdict import CONTRADICTED, MOSTLY_ACCURATE, SUPPORTED, Verdict
from services import bills, causes, compute, derived, nutrition, parts, reader, regulatory, verify_v2, votes, whole_record
from tests.test_register import AI, _order, register_api  # noqa: F401 — a fixture
from tests.test_votes import jackson  # noqa: F401 — a fixture

LETTER = {SUPPORTED: "S", MOSTLY_ACCURATE: "M", CONTRADICTED: "C"}


def _months(start, values):
    out, d = [], start
    for v in values:
        out.append((d, v))
        d = compute._add_months(d, 1)
    return out


def _years(first, *values):
    return [(date(first + i, 1, 1), float(v)) for i, v in enumerate(values)]


UNEMPLOYMENT = _months(date(2019, 1, 1), [4.0, 3.8, 3.8, 3.6, 3.6, 3.6, 3.7, 3.6, 3.5, 3.6, 3.6, 3.6,
                                          3.6, 3.5, 4.4, 14.8, 13.2, 11.0, 10.2, 8.4, 7.8, 6.8, 6.7, 6.7,
                                          6.4, 6.2, 6.1, 6.1, 5.8, 5.9, 5.4, 5.1, 4.7, 4.5, 4.2, 3.9,
                                          4.0, 3.8, 3.7, 3.7, 3.6, 3.6, 3.5, 3.6, 3.5, 3.6, 3.6, 3.5,
                                          3.5, 3.6, 3.5, 3.4, 3.6, 3.6, 3.5, 3.7, 3.8, 3.9, 3.7, 3.8])
JOBS = _months(date(2019, 11, 1), [151.8e6, 152.0e6, 152.3e6, 152.5e6, 151.1e6, 130.4e6, 133.0e6, 137.6e6])
AUGUST = _months(date(2023, 6, 1), [156.02e6, 156.04e6, 156.26e6, 156.51e6])
GAS = [(date(2008, 5, 5) + timedelta(days=7 * i), 3.5) for i in range(5)] + [(date(2008, 6, 9), 4.04), (date(2008, 6, 16), 4.08)] + \
      [(date(2008, 6, 23) + timedelta(days=7 * i), 3.0) for i in range(710)] + [(date(2022, 2, 7) + timedelta(days=7 * i), v)
                                                                                for i, v in enumerate((3.4, 3.5, 3.5, 3.6, 4.1, 4.3, 4.2))]
DEBT = [(date(2015, 1, 1), 18.1e12), (date(2017, 9, 8), 20.1e12), (date(2017, 12, 29), 20.49e12), (date(2022, 1, 31), 30.01e12),
        (date(2022, 2, 1), 29.99e12), (date(2022, 2, 2), 30.02e12), (date(2026, 12, 18), 40.86e12)]
SERIES = {
    "unemployment_rate": UNEMPLOYMENT, "jobs": JOBS, "gas_price": GAS, "national_debt": DEBT,
    "uninsured_rate": _years(2013, 13.3, 10.4, 9.1, 8.8, 7.9), "coal_production": _years(2008, 1172e6, 1075e6, 578e6),
    "violent_crime_rate": _years(2010, 404.5, 387.1, 387.8, 369.1, 361.6),
    "infant_mortality": [(date(y, 1, 1), v) for y, v in ((2015, 5.9), (2016, 5.87), (2017, 5.79), (2018, 5.67), (2023, 5.6))],
    "poverty_rate": _years(2021, 11.6, 11.5, 11.1), "quarterly_gdp_growth": [(date(2020, 1, 1), -5.5), (date(2020, 4, 1), -28.0)],
    "trade_deficit": _months(date(2025, 1, 1), [80e9] * 12 + [70e9] * 10),
}


@pytest.fixture
def series(monkeypatch):
    by = {id(compute.MEASURES[k]): v for k, v in SERIES.items()}

    async def rows(m, place):
        return [] if place else by.get(id(m), [])
    monkeypatch.setattr(compute, "_rows", rows)
    return by


def s(op, measure, **k):
    return dict(kind="series", op=op, measure=measure, **k)


async def judged(claim, *given, left=""):
    r = await reader.validate({"parts": list(given), "left_out": left}, claim)
    v = await reader.judge(r, claim, parse_claim(claim)) if r else None
    return LETTER.get(v.verdict, "-") if v else "-"


UP, DOWN = dict(relation="above"), dict(relation="below")


@pytest.mark.parametrize("claim,given,want", [
    # A part about now is not given the year another part names.
    ("The national debt is over $38 trillion, up from $20 trillion in 2017.",
     [s("value", "national_debt", figure="$38 trillion"), s("value", "national_debt", period="2017", figure="$20 trillion")], "S"),
    # One good month is not the year, unless the claim says it was reached.
    ("Unemployment was 3.5% in 2020.", [s("value", "unemployment_rate", period="2020", figure="3.5%")], "-"),
    ("Unemployment was below 4% in 2020.", [s("value", "unemployment_rate", period="2020", figure="4%")], "-"),
    ("Unemployment hit 14.8% in 2020.", [s("value", "unemployment_rate", period="2020", figure="14.8%")], "S"),
    ("Unemployment ended 2020 at 6.7%.", [s("value", "unemployment_rate", period="2020", figure="6.7%")], "S"),
    # A level passed again, and "not until".
    ("Gas prices passed $4 a gallon in March 2022.", [s("crossed", "gas_price", period="2022-03", figure="$4", timing="in", **UP)], "S"),
    ("The debt didn't hit $30 trillion until 2015.",
     [s("crossed", "national_debt", period="2015", figure="$30 trillion", timing="not_before", **UP)], "C"),
    ("The debt didn't hit $30 trillion until 2022.",
     [s("crossed", "national_debt", period="2022", figure="$30 trillion", timing="not_before", **UP, **{"not": True})], "S"),
    ("The debt didn't hit $50 trillion until 2024.",
     [s("crossed", "national_debt", period="2024", figure="$50 trillion", timing="not_before", **UP)], "C"),
    # "Never" about the changes, not the level.
    ("The U.S. has never lost more than 1 million jobs in a single month.",
     [s("ever", "jobs", figure="1 million", of="change", **DOWN, **{"not": True})], "C"),
    # A series that begins late, or has years missing, is not all of history.
    ("Unemployment has never been above 20%.", [s("ever", "unemployment_rate", figure="20%", **UP, **{"not": True})], "-"),
    ("Unemployment has never been above 10%.", [s("ever", "unemployment_rate", figure="10%", **UP, **{"not": True})], "C"),
    ("The uninsured rate has never topped 15%.", [s("ever", "uninsured_rate", figure="15%", **UP, **{"not": True})], "-"),
    ("The violent crime rate in 2014 was the lowest on record.", [s("record", "violent_crime_rate", period="2014", relation="lowest")], "-"),
    ("The infant mortality rate fell to a record low in 2023.", [s("record", "infant_mortality", period="2023", relation="lowest")], "-"),
    # A number or a period the reader added or passed over.
    ("Unemployment is 3.4%.", [s("value", "unemployment_rate", period="2023-04", figure="3.4%")], "-"),
    ("Unemployment is down two points since 2021.", [s("compare", "unemployment_rate", than="2021", relation="lower")], "-"),
    ("Coal output fell 24% in 2010, though not by 2009.", [s("compare", "coal_production", period="2010", than="2008", relation="lower")], "-"),
    # Fractions in words.
    ("Coal output in 2010 was less than half the 2008 level.",
     [s("compare", "coal_production", period="2010", than="2008", relation="lower", figure="less than half")], "S"),
    ("Coal output in 2010 was 49 percent of its 2008 level.",
     [s("compare", "coal_production", period="2010", than="2008", relation="lower", figure="49 percent")], "S"),
    # A count is not a rate, points are not percent, and "about 5%" is not 3.6%.
    ("There were 37 million people in poverty in 2023.", [s("value", "poverty_rate", period="2023", figure="37 million")], "-"),
    ("Unemployment fell 60 percentage points from April 2020 to April 2021.",
     [s("compare", "unemployment_rate", period="2021-04", than="2020-04", relation="lower", figure="60 percentage points")], "C"),
    ("Unemployment was about 5% in 2023.", [s("value", "unemployment_rate", period="2023", figure="about 5%")], "C"),
    # Growth of minus 28%.
    ("Real GDP shrank 28% in the second quarter of 2020.",
     [s("value", "quarterly_gdp_growth", period="2020-Q2", figure="28%")], "S"),
    # Ten months against the same ten.
    ("The trade deficit shrank in 2026.", [s("compare", "trade_deficit", period="2026", relation="lower")], "S"),
    # "Not 3.7%", when it was 3.6%, is not settled either way.
    ("Unemployment wasn't 3.7% in 2022.", [s("value", "unemployment_rate", period="2022", figure="3.7%", **{"not": True})], "-"),
    # A run of levels is not a run of falls.
    ("Unemployment was below 4% for 24 straight months in 2023.",
     [s("streak", "unemployment_rate", period="2023", relation="lower", figure="24")], "-"),
])
async def test_a_reading_is_judged_as_the_claim_says_it(series, claim, given, want):
    assert await judged(claim, *given) == want


async def test_words_left_out_that_state_something_hold_the_verdict(series):
    part = s("value", "unemployment_rate", period="2023-04", figure="3.4%")
    assert await judged("Unemployment fell to 3.4% in April 2023, and wages fell that month.", part, left="wages fell that month") == "-"
    assert await judged("Unemployment fell to 3.4% in April 2023, a shattering number.", part, left="a shattering number") == "S"


async def test_the_nations_figure_is_not_a_states(series):
    claim = "Texas had an unemployment rate of 3.6% in 2022."
    assert await judged(claim, s("value", "unemployment_rate", period="2022", figure="3.6%")) == "-"
    assert await reader.validate({"parts": [s("value", "unemployment_rate", place="Texas", figure="3.6%")], "left_out": ""},
                                 "Unemployment is 3.6%.") is None


async def test_a_first_report_since_revised_is_not_called_wrong(series, monkeypatch):
    series[id(compute.MEASURES["jobs"])] = AUGUST
    part = lambda f: s("compare", "jobs", period="2023-08", relation="higher", figure=f)
    assert await judged("Employers added 187,000 jobs in August 2023.", part("187,000")) == "-"
    assert await judged("Employers added 487,000 jobs in August 2023.", part("487,000")) == "C"


async def test_a_total_is_not_turned_into_a_change(series, monkeypatch):
    text = "The economy had 158 million jobs in 2024 after gaining 2 million."
    r = await reader.validate({"parts": [s("value", "jobs", period="2024", figure="158 million")], "left_out": ""}, text)
    assert r.parts[0].op == "value"
    text = "20 million jobs vanished in April 2020."
    r = await reader.validate({"parts": [s("value", "jobs", period="2020-04", figure="20 million")], "left_out": ""}, text)
    assert (r.parts[0].op, r.parts[0].relation) == ("compare", "lower")


@pytest.mark.parametrize("said,magnitude", [("half a million", 5e5), ("two and a half million", 2.5e6), ("a quarter point", 0.25),
                                            ("half a point", 0.5), ("a quarter", 25.0), ("half", 50.0), ("one in five", 20.0)])
def test_fractions_in_words(said, magnitude):
    assert compute.amount(said).magnitude == pytest.approx(magnitude)


@pytest.mark.parametrize("claim,left", [("Murders fell 24% in 2024.", ["24"]), ("Prices rose in the '80s.", []), ("Down two points in 2024.", ["2"])])
def test_a_figure_is_not_excused_by_a_year(claim, left):
    part = compute.Part("compare", "murders", period="2024" if "2024" in claim else "1980s", relation="lower")
    assert reader.unread([part], claim) == left


def _vote(**k):
    return reader._vote_part(dict(kind="vote", about="bill", subject="Inflation Reduction Act", check="party", who="Republicans",
                                  position="for", **k), k.pop("text"))


def test_a_vote_count_and_a_denial_are_read_once():
    v = _vote(how_many="some", figure="40", text="40 Republicans voted for the Inflation Reduction Act.")
    assert (v.how_many, v.number) == ("exactly", 40)
    v = _vote(how_many="none", text="Not one Republican voted for the Inflation Reduction Act.", **{"not": True})
    assert v.how_many == "none" and not v.negated


async def test_a_denied_sentence_is_flipped(monkeypatch):
    async def said(text):
        return compute.Result(SUPPORTED, "FDA approved Leqembi on July 6, 2023.")
    monkeypatch.setattr(reader, "_sentence", said)
    claim, part = "The FDA did not approve Leqembi in 2023.", dict(kind="sentence", sentence="The FDA approved Leqembi in 2023.")
    assert await judged(claim, {**part, "not": True}) == "C"
    assert await reader.validate({"parts": [{**part, "not": True}], "left_out": ""}, "The FDA approved Leqembi in 2023.") is None


async def test_a_source_that_was_down_does_not_leave_no_reading_for_a_week(monkeypatch):
    kept = {}

    async def store(key, data):
        kept.update(data)

    async def nothing(*a, **k):
        return None

    async def allowed(*a, **k):
        return SimpleNamespace(allowed=True)

    async def create(**k):
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input={"parts": [], "left_out": ""})], stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=1, output_tokens=1))
    monkeypatch.setattr(reader, "available", lambda: True)
    monkeypatch.setattr(reader, "_store", store)
    monkeypatch.setattr(reader, "_cached", nothing)
    monkeypatch.setattr(reader.spend_guard, "reserve_finder", allowed)
    monkeypatch.setattr(reader.spend_guard, "record_spend", nothing)
    monkeypatch.setattr(reader.interpret, "_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    assert await reader.read("Unemployment was 3.6% last month.") is None
    assert kept["raw"] == {"parts": [], "left_out": ""}


async def test_a_missing_over_the_counter_listing_proves_nothing_for_an_old_drug(monkeypatch):
    app = lambda no, brand, day: {"application_number": no, "products": [{"brand_name": brand, "marketing_status": "Prescription"}],
                                  "submissions": [{"submission_type": "ORIG", "submission_status": "AP", "submission_status_date": day}]}

    async def applications(name):
        return [app("NDA005845", "BENADRYL", "19460415")] if name == "Benadryl" else [app("NDA209637", "OZEMPIC", "20171205")]
    monkeypatch.setattr(parts.openfda, "applications", applications)
    assert await parts.judge_drug(parts.Drug("over_the_counter", "Benadryl")) is None
    assert (await parts.judge_drug(parts.Drug("over_the_counter", "Ozempic"))).outcome == CONTRADICTED


# ---------------------------------------------------------------- the rules

@pytest.mark.parametrize("text,out", [
    ("The CHIPS Act did not become law until 2022", "The CHIPS Act became law in 2022"),
    ("The national debt did not top $20 trillion until 2022", None),
    ("Unemployment did not fall below 5% until 2018", None),
])
def test_not_until_is_rewritten_only_for_what_happens_once(text, out):
    assert coverage.not_until(text) == (out or text)


@pytest.mark.parametrize("claim,want", [
    ("The Senate confirmed Ketanji Brown Jackson with 47 Republicans opposed.", SUPPORTED),
    ("The Senate confirmed Ketanji Brown Jackson with 47 Republicans voting no.", SUPPORTED),
    ("The Senate confirmed Ketanji Brown Jackson with three Republicans opposed.", CONTRADICTED),
    ("The Senate confirmed Ketanji Brown Jackson by 53 votes to 47.", SUPPORTED),
    ("The Senate confirmed Ketanji Brown Jackson by 53 votes.", SUPPORTED),
])
async def test_which_side_a_party_was_on_and_a_count_that_is_not_a_margin(jackson, claim, want):  # noqa: F811
    v = await regulatory.check(claim, None)
    assert v is not None and v.verdict == want and coverage.overlooked(claim, v.rule, want == CONTRADICTED) is None


def test_a_margin_on_a_bill_is_not_called_wrong_from_one_of_two_passages():
    v = Verdict(verdict=SUPPORTED, confidence="High", headline="The House passed H.R. 1319, 220–211.", rule="votes_outcome")
    out = regulatory._with_margin("The House passed the American Rescue Plan by seven votes", v)
    assert out.verdict == SUPPORTED and coverage.overlooked("The House passed the American Rescue Plan by seven votes", out.rule)


def test_by_the_end_of_a_year_is_not_its_last_months():
    assert not bills._SEASON.search("became law by the end of 2022")
    assert bills._SEASON.search("became law at the end of 2022") and bills._SEASON.search("in late 2022")


@pytest.mark.parametrize("claim,want", [
    ("Cancer and heart disease are the leading causes of death", SUPPORTED),
    ("Heart disease and stroke are the two leading causes of death", CONTRADICTED),
    ("Heart disease kills more Americans than cancer", SUPPORTED),
    *((c, None) for c in (
        "Motorcycle accidents are the third leading cause of death", "COVID vaccines killed more Americans than stroke in 2022",
        "Cancer is the leading cause of death among Hispanics", "Cancer is the leading cause of death among firefighters",
        "Cancer is the leading cause of death in dogs", "Accidents are the leading cause of death for Americans 1 to 44",
        "Cancer kills more Canadians than heart disease", "Diabetes causes more amputations than accidents",
        "Heart disease was overtaken by cancer as the leading cause of death in 2023",
        "Heart disease lost its place as the leading cause of death", "COVID was never the third leading cause of death",
        "It is a myth that heart disease is the leading cause of death")),
])
async def test_causes_of_death_in_words_the_rule_knows(claim, want):
    v = await causes.check(claim, parse_claim(claim))
    assert (v and v.verdict) == want


@pytest.mark.parametrize("claim,want", [
    ("Barack Obama did not sign more executive orders than Joe Biden.", CONTRADICTED),
    ("Barack Obama signed 114 more executive orders than Joe Biden.", SUPPORTED),
    ("Barack Obama signed 300 more executive orders than Joe Biden.", CONTRADICTED),
    ("Barack Obama signed more executive orders on immigration than Joe Biden.", None),
    ("Barack Obama signed more executive orders in his first 100 days than Donald Trump.", None),
])
async def test_what_a_count_of_orders_does_and_does_not_say(register_api, claim, want):  # noqa: F811
    from services import register
    v = await register.check(claim)
    assert (v and v.verdict) == want, v and v.headline


@pytest.mark.parametrize("claim,want", [
    ("Trump revoked Executive Order 14110 in 2025.", SUPPORTED),
    ("Trump revoked Executive Order 14110 in 2021.", CONTRADICTED),
    ("Biden's executive order on artificial intelligence was revoked by Trump in January 2025.", SUPPORTED),
    ("Biden's executive order on artificial intelligence was revoked by Trump in February 2025.", CONTRADICTED),
    ("Executive Order 14110 was revoked by Biden.", CONTRADICTED),
])
async def test_when_and_by_whom_an_order_was_undone(register_api, monkeypatch, claim, want):  # noqa: F811
    from services import register
    revoked = dict(AI, executive_order_notes="Revoked by: EO 14148, January 20, 2025")
    by = _order(14148, "Initial Rescissions of Harmful Executive Orders and Actions", "2025-01-20", "donald-trump", "Donald Trump")
    monkeypatch.setattr("tests.test_register.ORDERS", [revoked, by])
    v = await register._order_status(claim)
    assert v is not None and v.verdict == want, v and v.headline


async def test_an_order_said_never_signed_is_left_alone(register_api):  # noqa: F811
    from services import register
    v = await register.check("Biden never signed an executive order on artificial intelligence.")
    assert v is None or v.verdict != SUPPORTED


@pytest.mark.parametrize("claim,read", [
    ("One in twelve Americans had no health insurance in 2023", True),
    ("Two in three uninsured Americans in 2023 had a job", False),
    ("One in four unemployed Americans has been out of work for six months", False),
    ("Unemployment rose in three out of four states in 2024", False),
])
def test_a_share_of_something_else_is_not_the_rate(claim, read):
    p = verify_v2._share_in_words(parse_claim(claim), claim)
    assert (p.metric is not None and p.claimed_value is not None) == read


def test_only_a_drinks_ounces_are_fluid():
    assert nutrition.read("A 12 oz can of soda has 39 grams of sugar").grams == pytest.approx(366)
    assert nutrition.read("A 15 oz can of corn has 300 calories").grams == pytest.approx(425.2, abs=0.5)
    ask = "a 12 oz bottle of beer has 150 calories"
    assert nutrition._score("Beer", "beer", ask) > nutrition._score("Root beer", "beer", ask)
    ask = "a 5 oz glass of wine has 125 calories"
    assert nutrition._score("Wine, table, white", "wine", ask) > nutrition._score("Wine, light", "wine", ask)
    assert nutrition._score("Wine, table, white", "wine", ask) > nutrition._score("Wine, non-alcoholic", "wine", ask)


@pytest.mark.parametrize("text,out", [
    ("unemployment rate the month Obama was sworn in", "in January 2009"),
    ("unemployment rate when Obama was sworn in for a second term", "in January 2013"),
    ("unemployment rate the year after Reagan took office", None),
    ("unemployment rate the year before Obama took office", None),
    ("unemployment rate when Boris Johnson resigned", None),
])
def test_the_day_named_by_a_president(text, out):
    got = derived.that_day(text)
    assert got.endswith(out) if out else got == text


@pytest.mark.parametrize("claim,rule", [
    ("Heart disease killed 680,981 women in 2023", "health"),
    ("Unemployment was 4.0% in January 2025, the lowest ever", "figure"),
    ("It's a lie that the Senate confirmed Ketanji Brown Jackson", "votes"),
    ("It is false that inflation was 8% in 2022", "figure"),
])
def test_the_guard_sees_what_a_rule_does_not_read(claim, rule):
    assert coverage.overlooked(claim, rule)


def test_not_just_a_figure_means_more_than_it():
    assert coverage.asserted("Inflation was not just 3% in 2022") == "Inflation was more than 3% in 2022"
    assert parse_claim("Inflation without food and energy was 5.9% in June 2022").metric.metric == "core_inflation_rate"


def test_a_states_own_answer_is_not_held_back():
    dp = SimpleNamespace(geography=SimpleNamespace(level="nation"), label="Unemployment rate, California")
    v = SimpleNamespace(rule="change_since", evidence=[dp], headline="California's unemployment rate fell to 5.3%.")
    assert coverage.place_missed("Unemployment in California fell since January 2025", v) is None


def test_under_a_president_is_not_under_a_figure():
    assert not whole_record._BELOW.search(whole_record._UNDER_WHOM.sub(" ", "Unemployment never hit 15% under Trump"))
    assert whole_record._BELOW.search(whole_record._UNDER_WHOM.sub(" ", "Unemployment stayed under 4% under Biden"))
