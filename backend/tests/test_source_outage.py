"""When a data source stops answering (its key's daily requests used up, or an
outage): no key ever shows, BLS is read from FRED's copy, anything else goes to
a published fact-check and then the web search, and the reader is told plainly."""
import json

import httpx
import pytest

import config
from claims.verdict import NO_VERDICT, SUPPORTED
from evidence.sources import SourceUnavailable, bls, fred_mirror
from services.derived import _bls_monthly as real_bls_monthly      # before conftest stubs it
from utils.redact import redact, scrub

BLS_KEY = "0123456789abcdef0123456789abcdef"
BEA_KEY = "ABCDEF12-3456-7890-ABCD-EF1234567890"
BLS_LIMIT = ("Request could not be serviced, as the daily threshold for total number of requests allocated to the "
             f"user with registration key {BLS_KEY} has been reached.")


@pytest.fixture(autouse=True)
def keys(monkeypatch, tmp_path):
    from evidence import cache
    monkeypatch.setattr(config, "BLS_API_KEY", BLS_KEY)
    monkeypatch.setattr(config, "BEA_API_KEY", BEA_KEY)
    monkeypatch.setattr(cache, "_CACHE_DIR", tmp_path)
    monkeypatch.delenv("BLS_VIA_MIRROR", raising=False)


def _limit_reached(monkeypatch):
    calls = []

    async def refused(series_id, start, end):
        calls.append(series_id)
        raise SourceUnavailable("BLS", BLS_LIMIT)
    monkeypatch.setattr(bls, "_fetch_raw_uncached", refused)
    return calls


def _mirror(monkeypatch, months):
    async def download(fid, start_year, end_year):
        return [[d, v] for d, v in months if start_year <= int(d[:4]) <= end_year]
    monkeypatch.setattr(fred_mirror, "_download", download)


# ------------------------------------------------------------------ no key shows

def test_an_error_never_carries_a_key():
    url = f"https://apps.bea.gov/api/data?UserID={BEA_KEY}&method=GetData"
    for reason in (BLS_LIMIT, f"request failed: Server error '503' for url '{url}'",
                   "for url 'https://api.census.gov/data?get=NAME&key=whatever-not-configured'"):
        e = SourceUnavailable("X", reason)
        for text in (e.reason, str(e)):
            assert BLS_KEY not in text and BEA_KEY not in text and "whatever-not-configured" not in text
    assert redact(url) == "https://apps.bea.gov/api/data"


def test_an_answer_keeps_its_citation_links():
    link = "https://data.bls.gov/timeseries/LNS14000000?output_view=pct_12mths"
    assert scrub({"a": [link]}) == {"a": [link]}
    assert BLS_KEY not in json.dumps(scrub({"x": f"oops {BLS_KEY}", "y": [f"?registrationkey={BLS_KEY}"]}))


def test_no_response_carries_a_configured_key(test_client, monkeypatch):
    from routes import check as route

    async def checked(*a, **k):
        return {"claims": [], "count": 0, "mode": "text", "model_calls": 0, "elapsed_seconds": 0.0, "tally": {},
                "oops": f"{BLS_KEY} and {BEA_KEY}"}
    monkeypatch.setattr(route, "check_text", checked)
    r = test_client.post("/v2/check", json={"text": "The unemployment rate was 3.6% in 2017"})
    assert r.status_code == 200 and BLS_KEY not in r.text and BEA_KEY not in r.text and "[hidden]" in r.text


async def test_the_answer_says_who_did_not_answer_and_nothing_else(monkeypatch):
    from services import verify_v2
    _limit_reached(monkeypatch)
    v = await verify_v2.verify("The unemployment rate was 3.6% in 2017", allow_grounding=False)
    d = verify_v2.to_response_dict(v)
    assert v.verdict == NO_VERDICT and v.reason == "source_unavailable"
    assert v.headline.startswith("BLS didn't answer just now") and BLS_KEY not in json.dumps(d)
    assert "threshold" not in json.dumps(d) and d["display"]["verdict"]["label"] == "Couldn't check"


async def test_a_lookup_never_shows_the_error_either(monkeypatch):
    from services import lookup
    _limit_reached(monkeypatch)
    r = await lookup.lookup("unemployment rate 2017")
    d = lookup.to_response_dict(r)
    assert not r.ok and "didn't answer just now" in r.headline and BLS_KEY not in json.dumps(d)


# ------------------------------------------------------------------ the mirror

async def test_bls_down_the_figure_comes_from_fred_and_says_so(monkeypatch):
    from services import verify_v2
    _limit_reached(monkeypatch)
    _mirror(monkeypatch, [(f"2017-{m:02d}-01", "4.4") for m in range(1, 13)])
    v = await verify_v2.verify("The unemployment rate was 4.4% in 2017", allow_grounding=False)
    assert v.verdict == SUPPORTED and v.model_calls == 0
    assert any("read from FRED" in c for c in v.caveats)
    assert not any("did not publish one" in c for c in v.caveats)


async def test_a_state_annual_average_is_bls_own_from_fred(monkeypatch):
    seen = []

    async def download(fid, start_year, end_year):
        seen.append(fid)
        return [["2017-01-01", "4.4"]]
    monkeypatch.setattr(fred_mirror, "_download", download)
    rows = await fred_mirror.rows("LAUST480000000000003", 2017, 2017)
    assert seen == ["LAUST480000000000003A"] and rows == [
        {"year": "2017", "period": "M13", "periodName": "Annual", "value": "4.4", "via": "FRED"}]
    assert fred_mirror.fred_id("LASST480000000000003") == "TXUR" and fred_mirror.fred_id("LNS14000000") == "UNRATE"
    assert fred_mirror.fred_id("CUUR0000SETE") is None          # not on FRED: reported as an outage


async def test_after_the_daily_limit_bls_is_not_asked_again_for_a_while(monkeypatch):
    calls = _limit_reached(monkeypatch)

    async def raw(series_id, start, end):
        calls.append(series_id)
        raise SourceUnavailable("BLS", BLS_LIMIT)
    monkeypatch.setattr(bls, "_fetch_raw_uncached", raw)
    for year in (2011, 2012, 2013):
        with pytest.raises(SourceUnavailable):
            await bls._fetch_raw("LNS14000000", year, year)
    assert len(calls) == 1


async def test_a_test_run_spends_no_bls_requests(monkeypatch):
    calls = _limit_reached(monkeypatch)
    _mirror(monkeypatch, [("2017-01-01", "4.7")])
    monkeypatch.setenv("BLS_VIA_MIRROR", "1")
    rows = await bls._fetch_raw("LNS14000000", 2017, 2017)
    assert rows[0]["via"] == "FRED" and calls == []


# ------------------------------------------------------------------ the other routes

class _Answer:
    def __init__(self, ok, **kw):
        self.ok, self.model_calls, self.limited, self.skipped, self.error = ok, 1 if ok else 0, False, False, ""
        for k, v in kw.items():
            setattr(self, k, v)


async def test_bls_and_fred_down_a_published_check_answers_first(monkeypatch):
    from evidence import fact_checks
    from services import verify_v2
    _limit_reached(monkeypatch)
    item = {"claim": "The unemployment rate was 3.6% in 2017", "rating": "False", "publisher": "Example Check",
            "title": "No, it was not", "url": "https://example.org/a", "date": "2018-01-01"}

    async def found(claim):
        return [item]

    async def paid(*a, **k):
        raise AssertionError("no paid search when a published check settles it")
    monkeypatch.setattr(fact_checks, "available", lambda: True)
    monkeypatch.setattr(fact_checks, "search", found)
    monkeypatch.setattr(verify_v2, "_safe_ground", paid)
    v = await verify_v2.verify("The unemployment rate was 3.6% in 2017")
    assert v.tier == "fact_check" and "didn't answer just now" in v.caveats[0]


async def test_then_the_web_search_is_asked(monkeypatch):
    from services import verify_v2
    _limit_reached(monkeypatch)
    asked = []

    async def ground(text, hint, *a, **k):
        asked.append(hint)
        return _Answer(True)

    def result(text, parsed, g, started):
        return verify_v2.VerificationV2(claim=text, verdict=SUPPORTED, confidence="Medium", headline="found", tier="grounded",
                                        model_calls=1)
    monkeypatch.setattr(verify_v2, "_safe_ground", ground)
    monkeypatch.setattr(verify_v2, "_grounded_to_result", result)
    v = await verify_v2.verify("The unemployment rate was 3.6% in 2017")
    assert v.verdict == SUPPORTED and v.model_calls == 1 and "BLS didn't answer" in v.caveats[0]
    assert "did not answer just now" in asked[0] and BLS_KEY not in asked[0]


async def test_with_the_search_limit_reached_it_says_so(monkeypatch):
    from services import verify_v2
    _limit_reached(monkeypatch)

    async def capped(*a, **k):
        g = _Answer(False)
        g.limited = True
        return g
    monkeypatch.setattr(verify_v2, "_safe_ground", capped)
    v = await verify_v2.verify("The unemployment rate was 3.6% in 2017")
    assert v.verdict == NO_VERDICT and "reached its limit for today" in v.headline


async def test_free_callers_never_reach_the_paid_search(monkeypatch):
    from services import verify_v2
    _limit_reached(monkeypatch)

    async def paid(*a, **k):
        raise AssertionError("a passage or a tool call never spends")
    monkeypatch.setattr(verify_v2, "_safe_ground", paid)
    v = await verify_v2.verify("The unemployment rate was 3.6% in 2017", allow_grounding=False)
    assert v.model_calls == 0 and v.reason == "source_unavailable"


async def test_a_checker_whose_source_is_down_reports_an_outage_not_a_gap(monkeypatch):
    """Egg prices from a year ago are worked out from BLS. With BLS down the
    answer used to be "none of the official data covers this": untrue."""
    from services import derived, verify_v2
    _limit_reached(monkeypatch)
    monkeypatch.setattr(derived, "_bls_monthly", real_bls_monthly)
    v = await verify_v2.verify("Egg prices are up 50% since last year", allow_grounding=False)
    assert v.reason == "source_unavailable" and "didn't answer" in v.headline
    assert "None of the official data" not in v.headline


async def test_a_lookup_falls_back_to_the_web_when_asked_outright(monkeypatch):
    from services import lookup
    _limit_reached(monkeypatch)

    async def web(text, client_ip):
        return lookup.LookupResult(query=text, ok=True, label="Answer", value="4.4%", headline="4.4%", model_calls=1)
    monkeypatch.setattr(lookup, "_web_answer", web)
    typed = await lookup.lookup("unemployment rate 2017")                  # while typing: never spends
    assert not typed.ok
    asked = await lookup.lookup("unemployment rate 2017", deep=True)
    assert asked.ok and asked.value == "4.4%" and asked.note.startswith("BLS didn't answer just now")


def test_computed_annual_mean_rounds_half_up_as_bls_does():
    """Rates averaging 4.35 are 4.3499... in binary; BLS publishes 4.4."""
    months = ["4.7", "4.7", "4.5", "4.4", "4.3", "4.4", "4.3", "4.4", "4.2", "4.1", "4.1", "4.1"]
    rows = [{"year": "2017", "period": f"M{i:02d}", "value": v} for i, v in enumerate(months, 1)]
    value, how, count = bls._annual_value(rows, 2017)
    assert (value, count) == (4.4, 12) and "to 1 dp" in how


async def test_bea_down_the_figure_comes_from_fred_and_says_so(monkeypatch):
    from datetime import date
    from evidence.sources import bea
    from services import derived
    from services.lookup import lookup

    async def down(*a, **k):
        raise SourceUnavailable("BEA", "request failed: 503")

    async def fred(s, start=None, end=None, vintage=None):
        return [(date(2012, 1, 1), 16253.97)] if s.sid == "GDPA" else []
    monkeypatch.setattr(bea, "_fetch_table", down)
    monkeypatch.setattr(derived, "_rows", fred)
    r = await lookup("gdp 2012")
    assert r.ok and r.value == "$16.25 trillion" and "read from FRED" in r.note, (r.headline, r.note)
    nothing = await lookup("national defense spending 2012")       # no copy of this one
    assert not nothing.ok


async def test_the_official_poverty_rate_is_the_one_census_headlines(monkeypatch):
    from evidence.sources import census
    from services.verify_v2 import verify

    async def acs(*a, **k):
        from claims.parser import parse_claim
        from evidence.datapoint import Datapoint, Geography, Period
        from evidence.units import PERCENT, Quantity
        return [Datapoint(quantity=Quantity(magnitude=12.5, family=PERCENT, raw="12.5"), metric="poverty_rate",
                          label="Poverty rate", observed=Period(year=2023, basis="ACS 1-year estimate"),
                          geography=Geography.national(), source="CENSUS", source_url="https://data.census.gov/",
                          series_id="S1701_C03_001E", raw_value="12.5", extra={})]

    async def cps(year):
        dp = (await acs())[0]
        from dataclasses import replace
        from evidence.units import PERCENT, Quantity
        return replace(dp, quantity=Quantity(magnitude=11.1, family=PERCENT, raw="11.1"),
                       label="Official poverty rate (CPS ASEC)", series_id="histpov2", raw_value="11.1")
    monkeypatch.setattr(config, "CENSUS_API_KEY", "set")
    monkeypatch.setattr(census, "fetch", acs)
    monkeypatch.setattr(census, "official_poverty", cps)
    v = await verify("The official poverty rate was 11.1% in 2023", allow_grounding=False)
    assert v.verdict == SUPPORTED and v.evidence[0]["series_id"] == "histpov2", v.headline

