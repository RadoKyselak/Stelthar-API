"""Wrong verdicts an independent claim set turned up on 2026-12-22, each held
here by the general rule that fixed it. No request is made."""
from types import SimpleNamespace

import pytest

from claims import coverage
from services import derived, fda, lookup, reader, register, regulatory


@pytest.mark.parametrize("said,left", [
    ("Never forget: COVID killed more people than cancer in 2020", "COVID killed more people than cancer in 2020"),
    ("No doubt about it, unemployment fell to 3.4% in 2023", "unemployment fell to 3.4% in 2023"),
    ("Believe it or not, eggs hit $6 a dozen in 2025", "eggs hit $6 a dozen in 2025"),
    ("Most people don't know that the debt topped $30 trillion in 2022", "the debt topped $30 trillion in 2022"),
])
def test_words_that_only_sound_like_a_denial_are_dropped(said, left):
    assert coverage.asserted(said).strip().lower() == left.lower()


@pytest.mark.parametrize("said", [
    "I don't believe unemployment is 4%", "The Senate never passed the Equality Act", "Nobody says inflation was 9% in 2022",
    "Unemployment was not below 4% in 2021", "Congress did not make daylight saving time permanent",
])
def test_a_real_denial_is_kept(said):
    assert coverage.asserted(said) == said


@pytest.mark.parametrize("said,place", [
    ("nevadas unemployment was 15% in april 2020", "Nevada's"), ("ohios jobless rate was 4% in may 2023", "Ohio's"),
    ("west virginias poverty rate was 17%", "West Virginia's"),
])
def test_a_state_typed_without_its_apostrophe_is_a_state(said, place):
    assert place in coverage.asserted(said)


def test_kansas_and_texas_are_left_alone():
    for t in ("kansas unemployment was 3% in 2023", "texas unemployment was 4% in 2023"):
        assert coverage.asserted(t) == t


def test_a_nations_figure_never_answers_for_a_state():
    nation = SimpleNamespace(rule="figure", evidence=[SimpleNamespace(geography=SimpleNamespace(level="nation"))])
    state = SimpleNamespace(rule="figure", evidence=[SimpleNamespace(geography=SimpleNamespace(level="state"))])
    vote = SimpleNamespace(rule="votes", evidence=nation.evidence)
    assert coverage.place_missed("Nevada unemployment was 15%", nation) == "Nevada"
    assert coverage.place_missed("Nevada unemployment was 15%", state) is None
    assert coverage.place_missed("The senator from Nevada voted no", vote) is None
    assert coverage.place_missed("Unemployment was 15%", nation) is None


def test_a_denial_belongs_to_its_own_clause():
    t = "It never snowed; COVID killed more people than cancer in 2020."
    at = t.index("COVID")
    assert not coverage.denied_near(t, at, len(t) - 1, regulatory.NEGATION)
    u = "COVID did not kill more people than cancer in 2020."
    assert coverage.denied_near(u, 0, len(u) - 1, regulatory.NEGATION)


# ------------------------------------------------------------- FDA approvals

def _app(no, brand, route, form, approved, extra=()):
    return {"application_number": no, "sponsor_name": "MAKER",
            "products": [{"brand_name": b, "route": route, "dosage_form": form, "marketing_status": "Prescription",
                          "active_ingredients": [{"name": "SEMAGLUTIDE"}]} for b in (brand, *extra)],
            "submissions": [{"submission_type": "ORIG", "submission_status": "AP", "submission_status_date": approved}]}


@pytest.fixture
def drugs(monkeypatch):
    shot, pill = _app("NDA215256", "WEGOVY", "SUBCUTANEOUS", "SOLUTION", "20210604"), \
        _app("NDA218316", "WEGOVY", "ORAL", "TABLET", "20251222")
    ozempic = _app("NDA209637", "OZEMPIC", "SUBCUTANEOUS", "SOLUTION", "20171205")
    shared = _app("NDA213051", "OZEMPIC", "ORAL", "TABLET", "20190920", extra=("RYBELSUS",))

    async def applications(name):
        return [a for a in (shot, pill, ozempic, shared) if any(p["brand_name"] == name.upper() for p in a["products"])]

    async def labels(name):
        uses = {"WEGOVY": "to reduce excess body weight", "OZEMPIC": "to improve glycemic control in type 2 diabetes mellitus"}
        return [{"indications_and_usage": [f"INDICATIONS AND USAGE {uses[name.upper()]}."], "openfda": {}, "set_id": "x"}]
    monkeypatch.setattr(fda.openfda, "applications", applications)
    monkeypatch.setattr(fda, "_labels_for", labels)


@pytest.mark.parametrize("claim,want", [
    ("The FDA approved a pill version of Wegovy in December 2025.", "Supported"),
    ("The FDA approved the Wegovy pill in 2021.", "Contradicted"),
    ("The FDA approved Wegovy in 2021.", "Supported"),
    ("The FDA approved Ozempic in 2017 as a weight-loss drug.", "Contradicted"),
    ("The FDA approved Ozempic in 2017 for weight loss.", "Contradicted"),
    ("The FDA approved the Ozempic pill in 2019.", None),        # one file for two brands dates neither
])
async def test_the_form_and_the_use_are_part_of_an_approval(drugs, claim, want):
    from claims.parser import parse_claim
    v = await fda.check(claim, parse_claim(claim))
    assert (v.verdict if v else None) == want, v and v.headline


# ------------------------------------------------------------- the reader

def _series(**kw):
    return {"kind": "series", "measure": "unemployment_rate", **kw}


async def test_a_peak_in_one_year_is_not_a_record():
    text = "Unemployment peaked at 10 percent in 2009."
    r = await reader.validate({"parts": [_series(op="record", relation="highest", period="2009"),
                                         _series(op="value", figure="10 percent", period="2009")], "left_out": ""}, text)
    assert [p.op for p in r.parts] == ["value"] and r.dropped == 0


async def test_a_record_the_claim_does_state_is_kept():
    text = "Unemployment hit 14.8% in April 2020, the highest ever recorded."
    r = await reader.validate({"parts": [_series(op="record", relation="highest", period="2020-04")], "left_out": ""}, text)
    assert [p.op for p in r.parts] == ["record"]


async def test_a_run_not_seen_since_is_not_a_level_not_seen_since():
    text = "Unemployment stayed under 4 percent for two years straight from 2022, a run not seen since the 1960s."
    assert await reader.validate({"parts": [_series(op="first", relation="below", figure="4 percent", period="2022",
                                                    since="1969")], "left_out": ""}, text) is None


# ------------------------------------------------------------- orders and dates

@pytest.fixture
def order_counts(monkeypatch):
    async def order_count(president, year=None, since="", until=""):
        if since and since == until:
            return {"2025-01-20": 26, "2021-01-20": 9, "2017-01-20": 1}.get(since)
        return {"joe-biden": 162, "donald-trump": 220 if until else 298}[president]
    monkeypatch.setattr(register.fr, "order_count", order_count)


@pytest.mark.parametrize("claim,want", [
    ("Joe Biden signed 9 executive orders on day one.", "Supported"),
    ("Joe Biden signed 17 executive orders on his first day.", "Contradicted"),
    ("Trump signed 26 executive orders on the first day of his second term.", "Supported"),
    ("Trump signed 26 executive orders on his first day.", None),               # which first day?
    ("Joe Biden signed 30 executive orders in his first month.", None),          # not a window that is counted
    ("Trump signed 220 executive orders in his first term, more than the 162 Biden issued.", "Supported"),
    ("Trump signed 220 executive orders in his first term, fewer than the 162 Biden issued.", "Contradicted"),
    ("Trump signed 26 executive orders on the first day of his second term, nearly three times the nine Biden signed on his first day.",
     "Supported"),
])
async def test_orders_are_counted_over_the_time_the_claim_names(order_counts, claim, want):
    v = await register.check(claim)
    assert (v.verdict if v else None) == want, v and v.headline


@pytest.mark.parametrize("asked,read", [
    ("jobless rate the month Obama was sworn in the first time", "jobless rate in January 2009"),
    ("unemployment when trump took office the second time", "unemployment in January 2025"),
    ("gas prices when biden left office", "gas prices in January 2025"),
    ("inflation the year carter took office", "inflation in 1977"),
    ("jobless rate the day trump was inaugurated", "jobless rate the day trump was inaugurated"),    # he was twice
])
def test_a_day_in_office_is_a_date(asked, read):
    assert derived.that_day(asked) == read


@pytest.mark.parametrize("asked,unread", [
    ("jobless rate the day trump was inaugurated", True), ("unemployment at the height of the great recession", True),
    ("price of eggs right before the election", True), ("mortgage rates when obama was reelected", True),
    ("unemployment rate", False), ("unemployment when reagan took office", False),
    ("median household income after inflation", False), ("inflation during the pandemic in 2021", False),
])
def test_a_time_that_was_not_read_is_noticed(asked, unread):
    assert lookup._names_unread_time(asked) is unread


async def test_an_old_label_cannot_disprove_a_newer_approval(drugs, monkeypatch):
    from claims.parser import parse_claim
    claim = "The FDA approved Ozempic in 2017 for weight loss."

    async def old(name):
        return [{"indications_and_usage": ["INDICATIONS AND USAGE to improve glycemic control."], "openfda": {}, "set_id": "x",
                 "effective_time": "20170301"}]
    monkeypatch.setattr(fda, "_labels_for", old)
    assert await fda.check(claim, parse_claim(claim)) is None
