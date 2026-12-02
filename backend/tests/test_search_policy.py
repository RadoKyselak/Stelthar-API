"""The web search's policy, found on a real page 2026-12-01.

"Proposition 22 ... guarantees a courier 120% of the local minimum wage, and
only for time spent on an order" is true. It came back "Supported, with a
catch", a paragraph long, resting on an advocacy group's summary, with the
federal minimum wage (Department of Labor, via FRED) listed as its source and
two buttons about that series. Each part has a cause, checked here.
"""
from types import SimpleNamespace

from claims.verdict import SUPPORTED
from evidence.grounded import GroundedAnswer, _build_prompt, _parse_fields, build_question_prompt
from services.presentation import build_display
from services.verify_v2 import VerificationV2, _reported, _rests_on

PROP22 = ("Proposition 22, the 2020 ballot measure that keeps app couriers classified as independent "
          "contractors, guarantees a courier 120% of the local minimum wage, and only for time spent on an order.")
LEGINFO = "https://leginfo.legislature.ca.gov/faces/codes_displaySection.xhtml?sectionNum=7453.&lawCode=BPC"


def minimum_wage():
    return SimpleNamespace(source="FRED", extra={"original_source": "U.S. Department of Labor, Wage and Hour Division"})


def answer(**kw):
    base = dict(ok=True, verdict="SUPPORTED", source_org="California Legislative Information",
                source_url=LEGINFO, source_tier="official", span_attribution=False,
                explanation="Business and Professions Code section 7453 sets the floor at 120% of the "
                            "applicable minimum wage for engaged time only.", catch="")
    base.update(kw)
    return GroundedAnswer(**base)


class TestPolicy:
    def test_a_law_is_checked_against_the_government_that_owns_it(self):
        p = _build_prompt("x")
        assert "ballot measure" in p and "leginfo.legislature.ca.gov" in p
        assert "state, county or city" in p
        assert "only when no government page gives the provision" in " ".join(p.split())

    def test_a_true_claim_gets_one_sentence(self):
        p = " ".join(_build_prompt("x").split())
        assert "A SUPPORTED claim gets one plain sentence" in p
        assert "A condition or limit the claim itself states is never a catch" in p

    def test_a_local_question_goes_to_the_local_government(self):
        assert "not a federal one" in build_question_prompt("x")


class TestCatch:
    def test_the_answer_says_whether_there_is_one(self):
        said = ("VERDICT: SUPPORTED\nOFFICIAL_VALUE: NONE\nPERIOD: NONE\nSOURCE_ORG: California\n"
                f"SOURCE_URL: {LEGINFO}\nCATCH: NO\nEXPLANATION: The code says so.")
        f = _parse_fields(said)
        assert f["catch"] == "" and f["explanation"] == "The code says so."
        assert _parse_fields(said.replace("CATCH: NO", "CATCH: YES"))["catch"] == "yes"
        # only a yes or a no is kept, never a sentence the model wrote
        assert _parse_fields(said.replace("CATCH: NO", "CATCH: He switched parties in 1962."))["catch"] == ""
        assert "catch" not in _parse_fields(said.replace("CATCH: NO\n", ""))

    def test_a_limit_the_claim_states_is_not_a_catch(self):
        # "only for" is in the explanation because it is in the claim.
        g = answer()
        v = VerificationV2(claim=PROP22, verdict=SUPPORTED, confidence="High", headline=g.explanation,
                           tier="grounded", model_calls=1, reported=_reported(g))
        assert build_display(v)["verdict"]["label"] == "Supported"

    def test_a_real_catch_is_still_said(self):
        g = answer(catch="yes", explanation="Yes, until 1962.")
        v = VerificationV2(claim="Was Reagan a Democrat?", verdict=SUPPORTED, confidence="High",
                           headline=g.explanation, tier="grounded", model_calls=1, reported=_reported(g))
        assert build_display(v)["verdict"]["label"] == "Supported, with a catch"

    def test_an_answer_from_before_the_question_was_asked_keeps_the_old_reading(self):
        assert "catch" not in _reported(answer(catch=None))


class TestTheFigureFetchedFirst:
    def test_it_is_not_the_source_of_an_answer_read_elsewhere(self):
        assert not _rests_on(answer(), minimum_wage())
        assert not _rests_on(answer(source_org="National Equity Atlas",
                                    source_url="https://nationalequityatlas.org/prop22"), minimum_wage())

    def test_it_is_when_the_search_read_the_same_publisher(self):
        assert _rests_on(answer(source_org="U.S. Department of Labor",
                                source_url="https://www.dol.gov/agencies/whd/minimum-wage"), minimum_wage())
        bls = SimpleNamespace(source="BLS", extra={})
        assert _rests_on(answer(source_org="Bureau of Labor Statistics", source_url="https://www.bls.gov/cps/"), bls)
        assert _rests_on(answer(source_org="", source_url="https://data.bls.gov/x"), bls)


def test_an_answer_shows_one_visual():
    # A ruler and a trend line under it crowded the side panel: the first, the
    # one drawn for the question itself, is the one shown.
    from services import charts
    a = charts.steps([("Introduced", "July 1, 2021", True), ("Signed", "August 9, 2022", True)])
    b = charts.steps([("Passed the House", "July 28, 2022", True), ("Public Law", "August 9, 2022", True)])
    v = VerificationV2(claim="x", verdict=SUPPORTED, confidence="High", headline="y", tier="structured",
                       model_calls=0, charts=[a, b])
    shown = build_display(v)["charts"]
    assert len(shown) == 1 and "Introduced" in str(shown[0]) and "Passed the House" not in str(shown[0])
