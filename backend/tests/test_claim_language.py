"""The claim language: a claim's parts judged by arithmetic over whole series
(services/compute.py), the reader that translates into it with one fake model
call (services/reader.py), and the guard on half-read claims
(claims/coverage.py). No test reaches Anthropic or an agency."""
from datetime import date
from types import SimpleNamespace

import pytest

import config
from claims import coverage
from claims.parser import parse_claim
from claims.verdict import CONTRADICTED, HALF_READ, NO_VERDICT, SUPPORTED, Verdict
from evidence import cache as cache_mod
from services import compute, interpret, reader
from services.verify_v2 import verify

P = compute.Part
YEARS = {2016: 5.0, 2017: 4.0, 2018: 4.0, 2019: 3.0, 2020: 8.0, 2021: 5.0, 2022: 4.0, 2023: 3.5}
MURDERS = {2017: 17000.0, 2018: 16000.0, 2019: 16700.0, 2020: 21600.0, 2021: 22500.0, 2022: 21100.0, 2023: 18800.0}
SEATS = {"Texas": (36, 38), "Florida": (27, 28), "Oregon": (5, 6), "Ohio": (16, 15), "Utah": (4, 4)}


@pytest.fixture
def series(monkeypatch):
    async def rows(m, place):
        if m.places == "states" and place in SEATS:
            a, b = SEATS[place]
            return [(date(2010, 1, 1), float(a)), (date(2020, 1, 1), float(b))]
        if place:
            return []
        if m is compute.MEASURES["unemployment_rate"]:
            return [(date(y, mo, 1), v) for y, v in YEARS.items() for mo in range(1, 13)]
        if m is compute.MEASURES["murders"]:
            return [(date(y, 1, 1), v) for y, v in MURDERS.items()]
        return []
    monkeypatch.setattr(compute, "_rows", rows)


async def outcome(part, text="x"):
    r = await compute.judge(part, text)
    return r and r.outcome


class TestCompute:
    async def test_a_value(self, series):
        assert await outcome(P("value", "unemployment_rate", period="2019", figure="3%"), "It was 3% in 2019") == SUPPORTED
        assert await outcome(P("value", "unemployment_rate", period="2019", figure="6%"), "It was 6% in 2019") == CONTRADICTED

    async def test_a_comparison_and_its_size(self, series):
        up = dict(period="2020", than="2019", relation="higher")
        assert await outcome(P("compare", "murders", **up)) == SUPPORTED
        assert await outcome(P("compare", "murders", **{**up, "relation": "lower"})) == CONTRADICTED
        assert await outcome(P("compare", "murders", figure="nearly 30%", **up), "rose nearly 30%") == SUPPORTED
        assert await outcome(P("compare", "murders", figure="doubled", **up), "murders doubled") == CONTRADICTED

    async def test_a_record_and_its_window(self, series):
        assert await outcome(P("record", "unemployment_rate", period="2020", relation="highest"), "the highest on record") == SUPPORTED
        assert await outcome(P("record", "unemployment_rate", period="2023", relation="lowest")) == CONTRADICTED
        assert await outcome(P("record", "unemployment_rate", period="2023", relation="lowest", since="2020")) == SUPPORTED

    async def test_a_denied_record_is_flipped(self, series):
        assert await outcome(P("record", "unemployment_rate", period="2020", relation="highest", negated=True),
                             "not the highest on record") == CONTRADICTED

    async def test_a_streak(self, series):
        assert await outcome(P("streak", "murders", period="2023", relation="lower", rank=2)) == SUPPORTED
        assert await outcome(P("streak", "murders", period="2023", relation="lower", figure="four"), "four") != SUPPORTED

    async def test_a_window_the_series_does_not_reach_is_not_judged(self, series):
        assert await outcome(P("record", "murders", period="2020", relation="highest", since="1950")) is None
        assert await outcome(P("record", "murders", period="2018", relation="highest", since="1950")) == CONTRADICTED
        assert await outcome(P("ever", "murders", relation="above", figure="30,000", since="1950", negated=True),
                             "never above 30,000 since 1950") is None

    async def test_a_question_gets_the_figure_not_a_verdict(self, series):
        r = await compute.judge(P("value", "unemployment_rate", period="2019"), "unemployment in 2019")
        assert r.outcome == compute.ASKED
        v = compute.combine([r])
        assert v.verdict == NO_VERDICT and "3.0%" in v.headline

    async def test_one_unknown_part_cannot_make_a_claim_true(self, series):
        yes = await compute.judge(P("compare", "murders", period="2020", than="2019", relation="higher"), "x")
        no = await compute.judge(P("compare", "murders", period="2020", than="2019", relation="lower"), "x")
        assert compute.combine([yes, None]) is None
        assert compute.combine([no, None]).verdict == CONTRADICTED
        assert compute.combine([yes, no]).verdict == CONTRADICTED

    @pytest.mark.parametrize("said, start, end", [
        ("early 1980s", 1980, 1984), ("the 80s", 1980, 1990), ("1981-1984", 1981, 1985), ("2023", 2023, 2024)])
    def test_periods(self, said, start, end):
        w = compute.when(said.replace("the ", ""))
        assert w.start.year == start and abs(w.end.year - end) <= 1


class TestValidate:
    async def read(self, parts, text, left=""):
        return await reader.validate({"parts": parts, "left_out": left}, text)

    async def test_a_figure_the_claim_does_not_state_is_refused(self):
        part = {"kind": "series", "op": "value", "measure": "unemployment_rate", "period": "2019", "figure": "3.7%"}
        assert await self.read([part], "Unemployment was 3.5% in 2019") is None

    async def test_an_unknown_measure_is_refused(self):
        assert await self.read([{"kind": "series", "op": "value", "measure": "vibes", "figure": "5%"}], "vibes are 5%") is None

    async def test_a_restated_sentence_may_not_add_a_number(self):
        ok = {"kind": "sentence", "sentence": "The FDA approved Comirnaty for COVID-19 in 2021."}
        assert await self.read([ok], "FDA approved Comirnaty in 2021 against COVID") is not None
        bad = {"kind": "sentence", "sentence": "The FDA approved Comirnaty in 2022."}
        assert await self.read([bad], "FDA approved Comirnaty in 2021") is None

    async def test_a_percentage_move_is_not_how_many_there_were(self):
        r = await self.read([{"kind": "series", "op": "value", "measure": "murders", "period": "2020",
                              "figure": "nearly 30 percent"}], "Murders surged by nearly 30 percent in 2020")
        assert (r.parts[0].op, r.parts[0].relation) == ("compare", "higher")

    async def test_a_record_without_its_year_takes_the_claims_one_year(self):
        text = "Murders surged in 2020, the biggest jump on record"
        r = await self.read([{"kind": "series", "op": "record", "measure": "murders", "relation": "highest",
                              "of": "change"}], text)
        assert r.parts[0].period == "2020"

    async def test_a_record_happening_now_keeps_no_year(self):
        r = await self.read([{"kind": "series", "op": "record", "measure": "unemployment_rate", "relation": "lowest"}],
                            "Unemployment is now lower than anything seen in 2019, a record low")
        assert r.parts[0].period == ""

    @pytest.mark.parametrize("text, since", [
        ("the lowest since 1969", "1969"), ("the worst in four decades", "four decades"),
        ("the highest since Harry Truman was president", "1945-1952"),
        ("the highest since Reagan's second term", "1985-1988"), ("the highest ever", "")])
    def test_the_window_in_the_claims_own_words(self, text, since):
        assert reader._since_said(text) == since

    async def test_dozens_is_a_number(self):
        r = await self.read([{"kind": "vote", "about": "bill", "subject": "Laken Riley Act", "check": "party",
                              "who": "Democrats", "position": "for", "how_many": "some", "figure": "dozens"}],
                            "The Laken Riley Act drew dozens of Democrats")
        assert (r.parts[0].how_many, r.parts[0].number) == ("at_least", 24)


class TestFoods:
    @pytest.mark.parametrize("text, food, portion", [
        ("100g of raw almonds gets you about 21 grams of protein", "almonds, raw", "100g"),
        ("a banana has 105 calories", "banana", "a"), ("almonds have 21 g of protein", "almonds", ""),
        ("A single 12-ounce can of Coke has 39 g of sugar", "Coke", "A single 12-ounce can")])
    async def test_the_portion_is_the_claims_own(self, text, food, portion):
        raw = {"kind": "food", "food": food, "nutrient": "protein", "portion": "100 grams of" if "100" in portion else ""}
        r = await reader.validate({"parts": [raw], "left_out": ""}, text)
        assert r.parts[0].portion == portion

    async def test_an_amount_with_no_portion_is_not_called_false(self, monkeypatch):
        from services import nutrition, parts

        async def run(r):
            return Verdict(verdict=CONTRADICTED, confidence="High", headline="One almond (1 g) has 0.3 g of protein.")
        monkeypatch.setattr(nutrition, "run", run)
        assert (await parts._one_food(parts.Foods("almonds", "", "protein", figure="21 grams"))).outcome is None
        assert (await parts._one_food(parts.Foods("almonds", "", "protein", figure="21 grams",
                                                  portion="100 g of"))).outcome == CONTRADICTED


class TestShareInWords:
    @pytest.mark.parametrize("text, share", [("One in twelve Americans was uninsured in 2023", 8.3),
                                             ("3 out of every 10 people were uninsured in 2023", 30.0)])
    def test_read_as_a_percentage(self, text, share):
        from services.verify_v2 import _share_in_words
        got = _share_in_words(parse_claim(text), text)
        assert got.claimed_value.magnitude == pytest.approx(share, abs=0.1)

    def test_not_for_a_measure_that_is_not_a_share(self):
        from services.verify_v2 import _share_in_words
        text = "One in twelve dollars of the national debt was added in 2023"
        assert _share_in_words(parse_claim(text), text).claimed_value is None


class TestTrust:
    """A "false" that rests on a date the reader supplied is not given."""

    async def verdict(self, raw, text):
        r = await reader.validate(raw, text)
        return await reader.judge(r, text, parse_claim(text))

    async def test_a_lost_window_is_not_false(self, series):
        text = "Unemployment in 2023 was the lowest it has been in several generations"
        raw = {"parts": [{"kind": "series", "op": "record", "measure": "unemployment_rate", "period": "2023",
                          "relation": "lowest"}], "left_out": ""}
        assert await self.verdict(raw, text) is None

    async def test_the_year_before_is_the_readers_to_supply(self, series):
        text = "Unemployment fell again in 2020"
        raw = {"parts": [{"kind": "series", "op": "compare", "measure": "unemployment_rate", "period": "2020",
                          "than": "2019", "relation": "lower"}], "left_out": "again"}
        assert (await self.verdict(raw, text)).verdict == CONTRADICTED

    async def test_a_limit_left_out_withholds_supported(self, series):
        text = "Murders rose in 2020, except in cities"
        raw = {"parts": [{"kind": "series", "op": "compare", "measure": "murders", "period": "2020", "than": "2019",
                          "relation": "higher"}], "left_out": "except in cities"}
        assert await self.verdict(raw, text) is None


@pytest.fixture
def reader_on(monkeypatch, tmp_path):
    monkeypatch.setattr(cache_mod, "_CACHE_DIR", tmp_path)
    monkeypatch.setattr(config, "AI_READER", True)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(config, "AI_SEARCH_PROVIDER", "claude")

    def use(raw, stop="tool_use"):
        calls = []

        async def create(**kw):
            calls.append(kw)
            return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name="read_claim", input=raw, id="t")],
                                   stop_reason=stop, usage=SimpleNamespace(input_tokens=5000, output_tokens=120))
        monkeypatch.setattr(interpret, "_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
        return calls
    return use


JUMP = {"parts": [{"kind": "series", "op": "compare", "measure": "murders", "period": "2020", "than": "2019",
                   "relation": "higher"}], "left_out": ""}


class TestRead:
    TEXT = "Homicides nationwide climbed between 2019 and 2020"

    async def test_one_call_then_the_cache(self, reader_on, series):
        calls = reader_on(JUMP)
        first = await reader.read(self.TEXT)
        again = await reader.read(self.TEXT)
        assert len(calls) == 1 and first.model_calls == 1 and again.cached and again.model_calls == 0
        assert 0 < first.cost_usd < 0.002

    async def test_the_claim_is_sent_as_data(self, reader_on):
        calls = reader_on(JUMP)
        await reader.read(self.TEXT)
        assert self.TEXT in calls[0]["messages"][0]["content"] and self.TEXT not in calls[0]["system"]

    async def test_a_cut_off_answer_is_not_used(self, reader_on):
        reader_on(JUMP, stop="max_tokens")
        assert await reader.read(self.TEXT) is None

    async def test_switched_off_it_makes_no_call(self, reader_on, monkeypatch):
        calls = reader_on(JUMP)
        monkeypatch.setattr(config, "AI_READER", False)
        assert await reader.read(self.TEXT) is None and calls == []

    def test_no_measure_is_in_both_menus(self):
        both = [l for l in reader._figures_menu().splitlines() if l.split(":")[0] in compute.MEASURES]
        assert all("states and their cities only" in l for l in both)


class TestCoverage:
    @pytest.mark.parametrize("rule, text", [
        ("votes", "Jackson was confirmed strictly along party lines"),
        ("votes", "She was confirmed without a single Republican in her corner"),
        ("bills", "Obamacare cleared the House with the help of a handful of Republicans"),
        ("bills", "The CARES Act did not become law until the summer of 2020"),
        ("fda", "Zepbound got FDA approval for weight loss before Wegovy did"),
        ("fda", "Ozempic was the first GLP-1 drug the FDA approved"),
        ("figure", "June 2022 inflation was the steepest jump since the early 80s"),
        ("figure", "Unemployment was 3.6% in 2022 for the third straight year"),
        ("census_count", "Texas is the second-largest state with 29 million people")])
    def test_what_a_rule_does_not_read_is_noticed(self, rule, text):
        assert coverage.overlooked(text, rule)

    @pytest.mark.parametrize("rule, text", [
        ("votes", "Every Senate Democrat voted for the Inflation Reduction Act"),
        ("votes", "The CARES Act passed the Senate without a single no vote"),
        ("fda", "Zoloft has a black box warning"), ("fda", "Semaglutide was first approved by the FDA in 2017"),
        ("figure", "Unemployment was only 3.6% in 2022"), ("figure", "Unemployment was 3.6% in 2022"),
        ("figure", "Is inflation lower than 9.1% now?"), ("direction", "The economy shrank in the first quarter of 2026"),
        ("record", "Unemployment is the highest it has been in a decade")])
    def test_what_a_rule_does_read_is_let_through(self, rule, text):
        assert coverage.overlooked(text, rule) is None

    def test_a_false_claim_stays_false_whatever_it_adds(self):
        text = "The 2025 shutdown lasted two weeks, far short of the record set in Trump's first term"
        assert coverage.overlooked(text, "shutdowns") and coverage.overlooked(text, "shutdowns", false=True) is None
        # "Without", "until" and the like can turn the part that was read around.
        assert coverage.overlooked("She was confirmed without a Republican vote", "votes", false=True)

    @pytest.mark.parametrize("said, meant", [
        ("The CARES Act didnt become law until the summer of 2020", "The CARES Act became law in the summer of 2020"),
        ("Leqembi wasn't approved until 2023", "Leqembi was approved in 2023"),
        ("It did not become law", "It did not become law"),
        ("He did not sign it until after the vote", "He did not sign it until after the vote")])
    def test_not_until(self, said, meant):
        assert coverage.not_until(said) == meant

    def test_a_rule_with_no_entry_is_not_held_back(self):
        assert coverage.overlooked("the only one ever, strictly", "ami") is None

    def test_every_kind_a_rule_claims_to_read_exists(self):
        assert not {k for ks in coverage.READS.values() for k in ks} - set(coverage.KINDS)


class TestHalfRead:
    TEXT = "The SAVE Act was signed into law with the help of a handful of Democrats"

    @pytest.fixture(autouse=True)
    def rule(self, monkeypatch):
        from services import regulatory

        async def check(text, parsed):
            return Verdict(verdict=SUPPORTED, confidence="High", headline="It was signed into law.", rule="bills")
        monkeypatch.setattr(regulatory, "check", check)

    async def test_on_free_data_the_record_is_shown_without_a_verdict(self):
        r = await verify(self.TEXT, allow_grounding=False)
        assert r.verdict == NO_VERDICT and r.reason == HALF_READ
        assert r.headline == "It was signed into law." and "which this check does not read" in r.caveats[0]

    async def test_the_reader_takes_the_whole_claim(self, reader_on, monkeypatch):
        reader_on({"parts": [{"kind": "sentence", "sentence": "The SAVE Act became law."}], "left_out": ""})

        async def judged(r, text, parsed):
            return Verdict(verdict=CONTRADICTED, confidence="Medium", headline="No Democrat voted for it.")
        monkeypatch.setattr(reader, "judge", judged)
        r = await verify(self.TEXT, allow_grounding=True)
        assert r.verdict == CONTRADICTED and r.model_calls == 1


async def read_parts(raw, text):
    return await reader.validate({"parts": [raw], "left_out": ""}, text)


class TestReadingsHeldToTheWords:
    """What a reading may add, and what it may not."""
    IRA = dict(kind="vote", about="bill", subject="Inflation Reduction Act", chamber="House", check="outcome", result="passed")

    async def test_a_denial_the_claim_does_not_make_is_dropped(self):
        assert await read_parts({**self.IRA, "not": True}, "The Inflation Reduction Act got through the House") is None
        r = await read_parts({**self.IRA, "not": True}, "The Inflation Reduction Act never got through the House")
        assert r is not None and r.parts[0].negated

    async def test_a_nominee_may_be_named_by_initials(self):
        raw = dict(kind="vote", about="nominee", subject="Robert F. Kennedy Jr.", check="member", who="Mitch McConnell",
                   position="against")
        assert await read_parts(raw, "McConnell voted against RFK Jr for health secretary") is not None
        assert await read_parts(raw, "McConnell voted against the health secretary") is None

    async def test_a_tally_may_be_in_words(self):
        raw = dict(kind="vote", about="nominee", subject="Marco Rubio", chamber="Senate", check="outcome", result="passed",
                   yes=99, no=0)
        assert await read_parts(raw, "Rubio was confirmed 99 to nothing") is not None
        assert await read_parts(raw, "Rubio was confirmed overwhelmingly, 99 for") is None

    async def test_jobs_that_vanished_are_a_change(self):
        raw = dict(kind="series", op="value", measure="jobs", period="2020-04", figure="20 million")
        r = await read_parts(raw, "20 million jobs vanished in April 2020")
        assert (r.parts[0].op, r.parts[0].relation) == ("compare", "lower")
        r = await read_parts({**raw, "figure": "130 million"}, "There were 130 million jobs in April 2020")
        assert r.parts[0].op == "value"

    @pytest.mark.parametrize("words,quantity", [("nearly a full year", 1.0), ("a percentage point", 1.0)])
    def test_one_in_words(self, words, quantity):
        assert compute.amount(words).magnitude == quantity


class TestFiguresAsReported:
    def test_up_to_is_a_new_level_after_a_raise_and_a_ceiling_otherwise(self):
        assert compute.how("Congress raised the minimum wage up to $15", "$15") == "equals"
        assert compute.how("Fines run up to $15", "$15") != "equals"

    async def test_a_measure_with_missing_years_holds_no_record(self):
        assert await compute.judge(P("record", "covid_deaths", period="2021", relation="highest"), "x") is None

    async def test_every_measure_with_gaps_says_so(self):
        assert all(compute.MEASURES[k].gaps for k in compute.MEASURES if k.endswith("_deaths") and
                   compute.MEASURES[k].source == "CDC" and k.split("_")[0] in ("heart", "cancer", "covid", "stroke"))


class TestMoveInTheFirstReport:
    """January 2023: first reported at 3.4%, down from 3.5%, since revised to
    3.5%. The move is held to the report the claim quotes."""
    @pytest.fixture
    def check(self, monkeypatch):
        from services import derived, verify_v2

        async def published(metric, s, obs, vd):
            return {date(2023, 1, 1): 3.4, date(2022, 12, 1): 3.5}[obs]

        async def december(parsed):
            return [SimpleNamespace(quantity=SimpleNamespace(magnitude=3.5), display_value=lambda: "3.5%")]
        monkeypatch.setattr(derived, "_as_published", published)
        monkeypatch.setattr(verify_v2, "fetch_structured", december)

        async def run(text):
            v = verify_v2.VerificationV2(
                claim=text, verdict=SUPPORTED, confidence="High", headline="", tier=verify_v2.TIER_STRUCTURED,
                revision={"archive": "2023-02-12"},
                evidence=[{"period_kind": "monthly", "period_year": 2023, "period_label": "January 2023", "unit": "percent",
                           "value": 3.5, "value_display": "3.5%", "label": "Unemployment rate"}])
            return await verify_v2._check_move(text, v)
        return run

    async def test_a_true_move(self, check):
        v = await check("The unemployment rate dropped to 3.4% in January 2023")
        assert v.verdict == SUPPORTED and "from 3.5% in December 2022" in v.caveats[-1]

    async def test_a_false_move(self, check):
        v = await check("The unemployment rate rose to 3.4% in January 2023")
        assert v.verdict == CONTRADICTED and "first reported as 3.4%" in v.headline and "was 3.5%, as claimed" not in v.headline


class TestMoveSinceLastMonth:
    @pytest.mark.parametrize("text,read", [
        ("Unemployment rose 0.2 points to 4.1%", True),
        ("Hourly earnings rose 4.1% over the year to December 2023", False),
        ("Prices rose 3.4 percent to December 2023", False),
        ("Prices climbed 20% since 2020 to $4.10", False),
    ])
    def test_only_a_move_said_of_the_month(self, text, read):
        from services import verify_v2
        assert (verify_v2._said_move(text, "percent") is not None) == read


class TestWhoseWarningCounts:
    def _label(self, app, day, warned):
        return {"openfda": {"application_number": [app]}, "effective_time": day,
                **({"boxed_warning": ["WARNING: SERIOUS EVENTS Text."]} if warned else {})}

    def test_the_makers_newest_label_beats_an_old_copy(self):
        from services import fda
        own, old, copy = (self._label("NDA021928", "20240101", False), self._label("NDA021928", "20150101", True),
                          self._label("ANDA200001", "20250101", True))
        assert fda._current([old, copy, own]) == [own]

    def test_a_generic_is_read_from_its_newest_labels(self):
        from services import fda
        labs = [self._label(f"ANDA{i}", f"202{i}0101", True) for i in range(5)]
        assert [l["effective_time"] for l in fda._current(labs)] == ["20240101", "20230101", "20220101"]


class TestNewKinds:
    @pytest.mark.parametrize("kind,text", [
        ("act", "Trump scrapped the order that set a $15 minimum wage"),
        ("covered", "The minimum wage for federal contractors is $15"),
        ("mind", "Most Americans secretly want the minimum wage abolished"),
        ("origin", "The recall started with products from a factory in Indiana"),
    ])
    def test_noticed(self, kind, text):
        assert kind in coverage.kinds(text)

    @pytest.mark.parametrize("text", [
        "Unemployment fell significantly after the law passed",
        "Unemployment was 3.7 percent of the government's count",
        "Inflation excluding food and energy was 4.8% in 2023",
        "Heart disease is the leading cause of death",
    ])
    def test_not_read_into_other_words(self, text):
        assert not {"act", "negation", "except", "cause"} & set(coverage.kinds(text))
