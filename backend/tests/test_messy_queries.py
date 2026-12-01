"""What people type: questions, chat, typos, vague words (claims/question.py,
services/context.py, the vote record and list in services/votes.py, charts)."""
from datetime import date

import pytest

from claims import question
from claims.parser import parse_claim
from claims.verdict import CONTRADICTED, NO_VALUE_IN_CLAIM, NO_VERDICT, SUPPORTED, WHICH_ONE


@pytest.mark.parametrize("typed,statement", [
    ("did the fda ban red dye", "The FDA banned red dye"),
    ("is ozempic fda approved", "Ozempic is FDA approved"),
    ("was the chips act signed", "The CHIPS Act was signed"),
    ("did congress pass the chips act", "Congress passed the CHIPS Act"),
    ("is the national debt 36 trillion", "The national debt is 36 trillion"),
    ("does a big mac have 1000 calories", "A big mac has 1000 calories"),
    ("has inflation gone down", "Inflation has gone down"),
    ("is it true that crime is up", "crime is up"),
    ("wait is the deficit over 2 trillion??", "The deficit is over 2 trillion"),
    ("are wages keeping up with inflation", "Wages are keeping up with inflation"),
    ("did senator manchin vote for the inflation reduction act", "Senator Manchin voted for the inflation reduction act"),
    ("did the senate confirm ketanji brown jackson", "The Senate confirmed Ketanji Brown Jackson"),
])
def test_a_question_is_read_as_the_claim_it_asks_about(typed, statement):
    got = question.as_statement(typed)
    assert got.statement == statement and got.question and got.changed


def test_a_plain_statement_is_left_exactly_as_written():
    for text in ("The unemployment rate was 3.6% in 2023.", "Inflation hit 9.1% in June 2022, the highest in four "
                 "decades. Unemployment was 3.6% that month."):
        got = question.as_statement(text)
        assert got.statement == text and not got.changed and not got.question


def test_a_negative_question_gets_no_yes_or_no():
    got = question.as_statement("didnt the senate pass the chips act")
    assert got.negative and not got.yes_no and got.statement == "The Senate passed the CHIPS Act"


def test_a_lookup_question_is_not_made_into_a_claim():
    got = question.as_statement("how many calories in a big mac")
    assert got.question and not got.changed


@pytest.mark.parametrize("typed,fixed", [("inflaton rate 2023", "inflation rate 2023"),
                                         ("unemploymnt texas", "unemployment texas"),
                                         ("morgage rates", "mortgage rates"),
                                         ("populaton of ohio", "population of ohio")])
def test_one_slip_in_a_measure_is_corrected(typed, fixed):
    assert question.fix_typos(typed)[0] == fixed


def test_a_real_word_is_never_corrected_into_another():
    for text in ("the president said", "price of eggs", "the residents of the state"):
        assert question.fix_typos(text) == (text, [])


def test_direction_and_judgment_words():
    assert question.direction("Inflation is going down") == "down" and question.direction("Rent is going up") == "up"
    assert question.direction("Inflation is down to 3% this year") == ""      # a figure follows: an ordinary claim
    assert question.judgment("Egg prices are still crazy") == "crazy" and question.judgment("It was 3.6%") == ""


# ------------------------------------------------------------------ context answers

def _series(values, end=(2026, 10)):
    y, m = end
    out = []
    for v in reversed(values):
        out.append((date(y, m, 1), v))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))


async def _context(monkeypatch, text, values):
    from evidence.datapoint import MONTHLY, Datapoint, Geography, Period
    from evidence.units import Quantity
    from services import context, verify_v2

    async def history(spec, geo=None):
        return _series(values)

    async def fetch(parsed):
        return [Datapoint(quantity=Quantity(values[-1], parsed.metric.family), metric=parsed.metric.metric,
                          label=parsed.metric.label, observed=Period(2026, MONTHLY, month=10),
                          geography=Geography.national(), source="BLS", source_url="https://www.bls.gov/")]
    monkeypatch.setattr(context, "history", history)
    monkeypatch.setattr(verify_v2, "fetch_structured", fetch)
    return await context.check(text, parse_claim(text))


async def test_going_down_is_judged_against_a_year_ago_and_three_months_ago(monkeypatch):
    falling = [5.0] * 6 + [4.6, 4.5, 4.4, 4.2, 4.1, 4.0, 3.9, 3.8, 3.6, 3.5]
    v = await _context(monkeypatch, "Unemployment is going down", falling)
    assert v.verdict == SUPPORTED and "a year earlier" in v.headline and "three months earlier" in v.headline
    assert (await _context(monkeypatch, "Unemployment is going up", falling)).verdict == CONTRADICTED
    chart = v.evidence[0].extra["chart"]
    assert chart["kind"] == "trend" and chart["points"][-1] == ["2026-10", 3.5]


async def test_a_split_direction_gets_no_verdict(monkeypatch):
    # Down on the year, up over three months: neither direction is settled.
    mixed = [5.0] * 4 + [4.8, 4.6, 4.4, 4.2, 4.0, 3.8, 3.6, 3.4, 3.2, 3.3, 3.5, 3.7]
    v = await _context(monkeypatch, "Unemployment is going down", mixed)
    assert v.verdict == NO_VERDICT and v.reason == NO_VALUE_IN_CLAIM and "different ways" in " ".join(v.caveats)


async def test_a_judgment_gets_the_figures_and_no_verdict(monkeypatch):
    v = await _context(monkeypatch, "Unemployment is high", [4.4] * 13 + [4.2, 4.1, 4.1])
    assert v.verdict == NO_VERDICT and "judgment" in v.caveats[0] and "ranged from" in v.headline


async def test_a_prediction_is_not_answered_from_the_record(monkeypatch):
    v = await _context(monkeypatch, "Unemployment will go up next year", [4.0] * 16)
    assert v.verdict == NO_VERDICT and not v.evidence and "has not happened yet" in v.headline


async def test_a_judgment_about_a_figure_is_declined_not_answered_with_it(monkeypatch):
    v = await _context(monkeypatch, "Is raising the minimum wage a good idea", [7.25] * 16)
    assert v.verdict == NO_VERDICT and not v.evidence and "judgment" in v.headline


async def test_a_stated_figure_is_left_to_the_ordinary_check(monkeypatch):
    assert await _context(monkeypatch, "Unemployment is down to 3.5%", [4.0] * 16) is None


# ------------------------------------------------------------------ votes

def _vote(number=325):
    from evidence.sources import rollcall
    members = ([{"party": "R", "vote": rollcall.NAY, "last": f"R{i}", "first": "", "state": "TX" if i < 2 else "XX"}
                for i in range(50)]
               + [{"party": "D", "vote": rollcall.YEA, "last": f"D{i}", "first": "", "state": "XX"} for i in range(48)]
               + [{"party": "I", "vote": rollcall.YEA, "last": f"I{i}", "first": "", "state": "XX"} for i in range(2)])
    return {"chamber": "Senate", "date": "2022-08-07", "members": members, "url": "https://www.senate.gov/x",
            "number": number, "question": "On Passage of the Bill", "title": "t", "result": "Bill Passed",
            "yea": 50, "nay": 50, "tie_breaker": "Yea"}


def test_a_roll_call_carries_its_chart_by_party():
    from services import votes
    chart = votes.vote_chart(_vote())
    # Every seat, Democrats first, then independents, then Republicans: party, vote, who.
    assert chart["kind"] == "chamber" and chart["total"] == 100 and len(chart["seats"]) == 100
    assert chart["seats"][0][:2] == ["D", "y"] and chart["seats"][48][:2] == ["I", "y"] and chart["seats"][99][:2] == ["R", "n"]
    assert chart["tally"] == {"D": {"y": 48, "n": 0, "o": 0}, "I": {"y": 2, "n": 0, "o": 0}, "R": {"y": 0, "n": 50, "o": 0}}
    assert chart["seats"][50][2].startswith("Sen. ") and chart["seats"][50][2].endswith(")")


def test_the_record_itself_is_an_answer_with_a_states_members():
    from services import votes
    v = votes._record([_vote()], "the Inflation Reduction Act", state="TX")
    assert v.verdict == NO_VERDICT and v.reason == NO_VALUE_IN_CLAIM
    assert "Republicans 0 for and 50 against" in v.headline and "(R-TX) voted against" in v.headline
    chart = v.evidence[0].extra["chart"]
    # The state's two senators are the seats picked out.
    assert chart["kind"] == "chamber" and len(chart["pick"]) == 2
    assert all("(R-TX)" in chart["seats"][i][2] for i in chart["pick"])


async def test_no_bill_named_lists_the_days_votes(monkeypatch):
    from evidence.sources import rollcall
    from services import votes
    day = date.today().isoformat()

    async def menu(congress, session):
        return [{"congress": congress, "session": session, "number": n, "date": day, "issue": issue,
                 "question": "On Passage of the Bill", "result": "Passed", "yea": 60, "nay": 40, "title": "t"}
                for n, issue in ((281, "S. 100"), (280, "H.R. 5"))]
    monkeypatch.setattr(rollcall, "senate_menu", menu)
    v = await votes.check("The Senate voted on the bill today")
    assert v.verdict == NO_VERDICT and v.reason == WHICH_ONE and "2 recorded votes" in v.headline
    picks = v.evidence[0].extra["choices"]
    assert [p["query"] for p in picks] == [f"Senate roll call vote 281 in {day[:4]}", f"Senate roll call vote 280 in {day[:4]}"]
    assert await votes._recent("The House passed the bill today") is None      # no House list is read yet


def test_what_asks_for_a_record_is_never_looked_up_as_a_statistic():
    from services.lookup import _asks_for_a_record
    assert _asks_for_a_record("how did the senate vote on the inflation reduction act")
    assert _asks_for_a_record("how many calories in a big mac") and _asks_for_a_record("who voted against the chips act")
    assert not _asks_for_a_record("inflation rate 2023") and not _asks_for_a_record("unemployment texas")


def test_how_many_calories_names_a_food_and_a_nutrient():
    from services import nutrition
    r = nutrition.asks("how many calories in a big mac")
    assert r is not None and r.food == "big mac" and r.nutrient == "calories"
    assert nutrition.asks("how much protein should i eat a day") is None
    assert nutrition.read("A big mac is 1,000 calories").food == "big mac"


# ------------------------------------------------------------------ jobs in a term

async def test_jobs_created_in_a_presidents_term(monkeypatch):
    from services import derived

    async def rows(series, start=None, end=None, vintage=None):
        # Asked four years wide on each side, so the term can be drawn in its setting.
        assert series.sid == "PAYEMS" and start == date(2017, 1, 1)
        return ([(date(y, m, 1), 140_000.0) for y in (2017, 2018, 2019, 2020) for m in (1, 7)]
                + [(date(2021, 1, 1), 143_000.0), (date(2023, 1, 1), 152_000.0), (date(2025, 1, 1), 158_400.0),
                   (date(2026, 1, 1), 159_000.0)])
    monkeypatch.setattr(derived, "_rows", rows)
    v = await derived._jobs_in_term("Biden created 15 million jobs")
    assert v.verdict == SUPPORTED and "15.40 million" in v.headline and "January 2021 to January 2025" in v.headline
    chart = v.evidence[0].extra["chart"]
    assert chart["kind"] == "trend" and chart["shade"] == ["2021-01", "2025-01"] and chart["delta"]["big"] == "+15.4 million"
    asked = await derived._jobs_in_term("how many jobs were added under Biden")
    assert asked.verdict == NO_VERDICT and asked.reason == NO_VALUE_IN_CLAIM and "15.40 million" in asked.headline
    assert (await derived._jobs_in_term("30 million jobs were created under Biden")).verdict == CONTRADICTED
    assert await derived._jobs_in_term("Biden created 15 million jobs in 2023") is None     # a period: the usual check


# ------------------------------------------------------------------ what a client draws

def test_only_a_well_formed_chart_reaches_the_client():
    from services import charts, votes
    from services.presentation import _clean_chart
    seats = _clean_chart(votes.vote_chart(_vote()))
    assert seats["kind"] == "chamber" and len(seats["seats"]) == 100 and seats["pick"] == []
    assert _clean_chart({"kind": "chamber", "seats": [["D", "y", "x"]] * 3}) is None           # not a chamber
    assert _clean_chart({"kind": "trend", "points": [["2026-01", 1.0]] * 3}) is None            # too short to be a line
    assert _clean_chart({"kind": "pie"}) is None and _clean_chart("x") is None
    assert _clean_chart({"kind": "ruler", "lo": 2, "hi": 1, "markers": []}) is None
    scale = _clean_chart(charts.ruler("usd", 40.82e12, "Treasury \u00b7 $40.82 trillion", claim=36e12,
                                      claim_label="The claim \u00b7 $36 trillion", gap="$4.82 trillion"))
    assert scale["lo"] < 36e12 < 40.82e12 < scale["hi"] and scale["gap"]["label"] == "$4.82 trillion apart"
    assert [m["kind"] for m in scale["markers"]] == ["claim", "official"] and scale["ticks"][0][1].endswith("T")
    over = charts.ruler("usd", 40.82e12, "Treasury", claim=35e12, claim_label="over $35 trillion", comparator="greater than")
    assert over["band"][0] == 35e12 and over["band"][2] == "claim" and over["markers"][0]["kind"] == "line"
    assert _clean_chart(charts.steps([("Introduced", "June 4, 2021", True), ("Signed", "November 15, 2021", True)]))["steps"][1]["done"]
    assert _clean_chart(charts.label("Ozempic", "FDA label", ["blood sugar control"], ["weight loss"]))["off"] == ["weight loss"]
    assert _clean_chart(charts.document("Federal Register", "Executive Order 14155", "Withdrawing…", "Signed"))["marked"]
    assert _clean_chart(charts.nutrition("Big Mac", "one Big Mac (205 g)", "calories", 535, "535 calories", 1000, "1000 calories"))["claim"] == 1000.0


def test_a_ruler_is_drawn_only_where_claim_and_record_differ(monkeypatch):
    from services import charts
    assert charts.ruler("percent", 3.6, "BLS") is None                                           # one point: nothing to compare
    near = charts.ruler("percent", 4.0, "BLS \u00b7 4.0%", claim=4.1, claim_label="The claim \u00b7 4.1%", tolerance=0.05)
    assert near["band"] == [3.95, 4.05, "match"] and near["lo"] < 3.95 and near["hi"] > 4.1


async def test_a_question_is_answered_yes_or_no_and_keeps_its_wording(monkeypatch):
    from evidence.datapoint import POINT_IN_TIME, Datapoint, Geography, Period
    from evidence.units import Quantity
    from services import verify_v2

    async def fetch(parsed):
        return [Datapoint(quantity=Quantity(40.82e12, "usd"), metric="national_debt", label="Total public debt outstanding",
                          observed=Period(2026, POINT_IN_TIME, record_date="2026-11-27"),
                          geography=Geography.national(), source="TREASURY", source_url="https://fiscaldata.treasury.gov/")]
    monkeypatch.setattr(verify_v2, "fetch_structured", fetch)
    monkeypatch.setattr(verify_v2, "has_structured_adapter", lambda spec: True)
    v = await verify_v2.verify("is the national debt 36 trillion", allow_grounding=False)
    assert v.verdict == CONTRADICTED and v.headline.startswith("No. ") and v.claim == "is the national debt 36 trillion"
    assert [c["kind"] for c in v.charts] == ["ruler"]
    d = verify_v2.to_response_dict(v)["display"]
    assert d["charts"][0]["gap"]["label"].endswith("apart") and d["choices"] == []
    assert [n["label"] for n in d["next"]]                       # somewhere to go from here


# ------------------------------------------------------------------ general knowledge

REAGAN_REVIEWS = [
    {"text": "Did Ronald Reagan Say 'Keep Voting Democrat' If You Want Higher Taxes?",
     "claimReview": [{"url": "https://www.snopes.com/x", "textualRating": "False", "title": "Did Ronald Reagan Say…",
                      "publisher": {"name": "Snopes.com"}, "reviewDate": "2020-01-01"}]},
    {"text": "Video shows Ronald Reagan criticizing Democrats",
     "claimReview": [{"url": "https://www.snopes.com/y", "textualRating": "Fake", "title": "Don't fall for video…",
                      "publisher": {"name": "Snopes"}, "reviewDate": "2021-01-01"}]},
]


def test_a_fact_check_about_something_else_is_not_shown():
    from evidence import fact_checks
    assert fact_checks.pick("Was Ronald Reagan a Democrat?", REAGAN_REVIEWS) == []
    same = [{"text": "Ronald Reagan was a Democrat before he was a Republican",
             "claimReview": [{"url": "https://example.org/z", "textualRating": "True", "title": "Reagan's parties",
                              "publisher": {"name": "Example Check"}, "reviewDate": "2022-01-01"}]}]
    assert [f["publisher"] for f in fact_checks.pick("Ronald Reagan was a Democrat before he was a Republican", same)] == ["Example Check"]


def test_only_a_check_of_the_same_claim_can_answer_it():
    from evidence import fact_checks
    item = {"claim": "Vaccines cause autism in children", "rating": "False", "publisher": "Example Check",
            "title": "No, vaccines do not cause autism", "url": "https://example.org/a", "date": "2023-05-01"}
    assert fact_checks.settles("Vaccines cause autism in children", [item])["stance"] == "CONTRADICTED"
    assert fact_checks.settles("Vaccines do not cause autism in children", [item]) is None      # the opposite claim
    assert fact_checks.settles("Vaccines cause fever in some children", [item]) is None         # a related claim
    assert fact_checks.settles("Vaccines cause autism in children", [dict(item, rating="Satire")]) is None


async def test_a_published_check_answers_before_a_paid_search(monkeypatch):
    from evidence import fact_checks
    from services import verify_v2
    item = {"claim": "Vaccines cause autism in children", "rating": "False", "publisher": "Example Check",
            "title": "No, vaccines do not cause autism", "url": "https://example.org/a", "date": "2023-05-01"}

    async def found(claim):
        return [item]

    async def paid(*a, **k):
        raise AssertionError("no paid search when a published check settles the claim")
    monkeypatch.setattr(fact_checks, "available", lambda: True)
    monkeypatch.setattr(fact_checks, "search", found)
    monkeypatch.setattr(verify_v2, "_safe_ground", paid)
    v = await verify_v2.verify("Vaccines cause autism in children")
    assert v.verdict == CONTRADICTED and v.tier == "fact_check" and v.model_calls == 0
    d = verify_v2.to_response_dict(v)["display"]
    assert d["method"]["kind"] == "fact_check" and "Example Check" in d["summary"]


def test_supported_with_a_catch_is_said_on_the_label():
    from services.presentation import build_display
    from services.verify_v2 import VerificationV2
    said = ("The Miller Center says he remained a Democrat until after he turned 50, when he switched his registration "
            "to Republican in 1962. The claim's yes holds for his earlier life, but he was not a Democrat when he "
            "held the presidency.")
    v = VerificationV2(claim="Was Ronald Reagan a Democrat?", verdict=SUPPORTED, confidence="Medium", headline=said,
                       tier="grounded", model_calls=1, reported={"explanation": said})
    assert build_display(v)["verdict"] == {"key": "supported", "label": "Supported, with a catch",
                                           "meaning": "True as far as it goes. Read the explanation for what it leaves out."}
    plain = VerificationV2(claim="x", verdict=SUPPORTED, confidence="High", headline="BLS reports 3.6% for 2023.",
                           tier="grounded", model_calls=1, reported={"explanation": "BLS reports 3.6% for 2023."})
    assert build_display(plain)["verdict"]["label"] == "Supported"
