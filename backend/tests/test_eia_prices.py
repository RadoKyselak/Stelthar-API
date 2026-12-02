"""A state's gasoline and electricity prices, from EIA
(evidence/sources/eia_prices.py).

"gas prices in california" was refused ("not available for California.
Available for: the U.S.") because the wired BLS series is national. EIA
publishes both by state. The network is replaced throughout.
"""
import asyncio

import pytest

from claims.geography import resolve_geography
from claims.metrics import BY_METRIC
from claims.verdict import GEOGRAPHY_UNSUPPORTED, NO_VERDICT, SUPPORTED
from evidence.datasets import eia
from evidence.sources import SourceUnavailable, eia_prices

GAS, POWER = BY_METRIC["gas_price"], BY_METRIC["electricity_price"]
SERIES = [
    {"id": "EMM_EPMR_PTE_SCA_DPG", "name": "California Regular All Formulations Retail Gasoline Prices (Dollars per Gallon)"},
    {"id": "EMM_EPMR_PTE_SNY_DPG", "name": "New York Regular All Formulations Retail Gasoline Prices (Dollars per Gallon)"},
    {"id": "EMM_EPMR_PTE_Y35NY_DPG", "name": "New York City Regular All Formulations Retail Gasoline Prices (Dollars per Gallon)"},
    {"id": "EMM_EPMR_PTE_R5XCA_DPG",
     "name": "West Coast (PADD 5) Except California Regular All Formulations Retail Gasoline Prices (Dollars per Gallon)"},
    {"id": "EMM_EPMR_PTE_NUS_DPG", "name": "U.S. Regular All Formulations Retail Gasoline Prices (Dollars per Gallon)"},
    {"id": "EMM_EPMP_PTE_STX_DPG", "name": "Texas Premium All Formulations Retail Gasoline Prices (Dollars per Gallon)"},
]


@pytest.fixture
def api(monkeypatch):
    asked = []
    answers = {"petroleum/pri/gnd/facet/series": {"facets": SERIES}}

    async def get(path, params, timeout=20.0):
        asked.append((path, params))
        got = answers.get(path, [])
        return got if isinstance(got, dict) else {"data": got}

    async def straight(kind, key, ttl, load):
        return await load()
    monkeypatch.setattr(eia, "_get", get)
    monkeypatch.setattr(eia, "cached", straight)
    monkeypatch.setattr(eia_prices, "cached", straight)
    return asked, answers


def state(name):
    return resolve_geography(name)


class TestGasoline:
    async def test_the_states_surveyed_are_read_from_eias_list(self, api):
        """States only: not New York City, a region, the nation, or premium."""
        assert sorted(await eia_prices.gasoline_states()) == ["CA", "NY"]

    async def test_the_newest_week_when_no_period_is_named(self, api):
        asked, answers = api
        answers["petroleum/pri/gnd/data/"] = [{"period": "2026-11-30", "value": "5.187", "units": "$/GAL",
                                               "series-description": SERIES[0]["name"]}]
        dp, = await eia_prices.fetch(GAS, state("California"), None, None)
        path, params = asked[-1]
        assert path == "petroleum/pri/gnd/data/" and params["frequency"] == "weekly"
        assert params["facets[series][]"] == "EMM_EPMR_PTE_SCA_DPG"
        assert dp.metric == "gas_price" and dp.source == "EIA" and dp.geography.name == "California"
        assert dp.display_value() == "$5.187" and dp.observed.record_date == "2026-11-30"

    async def test_a_years_average(self, api):
        asked, answers = api
        answers["petroleum/pri/gnd/data/"] = [{"period": "2023", "value": "4.773", "units": "$/GAL"}]
        dp, = await eia_prices.fetch(GAS, state("California"), 2023, None)
        assert asked[-1][1]["frequency"] == "annual" and asked[-1][1]["start"] == "2023"
        assert dp.quantity.magnitude == 4.773 and dp.observed.year == 2023

    async def test_a_state_eia_does_not_survey_gets_no_figure_and_is_told_so(self, api):
        """Oregon is in EIA's West Coast average. That is not Oregon's price."""
        asked, _ = api
        assert await eia_prices.fetch(GAS, state("Oregon"), None, None) == []
        assert not [p for p, _ in asked if p.endswith("/data/")]
        why = await eia_prices.no_series(GAS, state("Oregon"))
        assert "no gasoline price for Oregon" in why and "California and New York" in why
        assert await eia_prices.no_series(GAS, state("California")) == ""


class TestElectricity:
    async def test_a_years_residential_price_in_dollars(self, api):
        asked, answers = api
        answers["electricity/retail-sales/data/"] = [{"period": "2023", "stateid": "TX", "sectorid": "RES",
                                                      "price": "14.46", "price-units": "cents per kilowatt-hour"}]
        dp, = await eia_prices.fetch(POWER, state("Texas"), 2023, None)
        path, params = asked[-1]
        assert path == "electricity/retail-sales/data/" and params["frequency"] == "annual"
        assert params["facets[stateid][]"] == "TX" and params["facets[sectorid][]"] == "RES"
        assert params["data[0]"] == "price" and params["start"] == params["end"] == "2023"
        assert dp.quantity.magnitude == pytest.approx(0.1446) and dp.quantity.family == "usd"
        assert dp.metric == "electricity_price" and dp.geography.name == "Texas" and dp.source == "EIA"
        assert dp.raw_value == "14.46" and dp.display_value() == "14.46 cents"

    async def test_the_newest_month_when_no_period_is_named(self, api):
        asked, answers = api
        answers["electricity/retail-sales/data/"] = [{"period": "2026-09", "stateid": "TX", "price": "15.91",
                                                      "price-units": "cents per kilowatt-hour"}]
        dp, = await eia_prices.fetch(POWER, state("Texas"), None, None)
        assert asked[-1][1]["frequency"] == "monthly" and "start" not in asked[-1][1]
        assert (dp.observed.year, dp.observed.month) == (2026, 9)

    async def test_another_periods_figure_is_no_answer(self, api):
        _, answers = api
        answers["electricity/retail-sales/data/"] = [{"period": "2022", "stateid": "TX", "price": "13.76",
                                                      "price-units": "cents per kilowatt-hour"}]
        assert await eia_prices.fetch(POWER, state("Texas"), 2023, None) == []

    async def test_a_slow_eia_is_an_outage_not_a_missing_figure(self, api, monkeypatch):
        async def slow(path, params, timeout=20.0):
            await asyncio.sleep(0.05)
        monkeypatch.setattr(eia, "_get", slow)
        monkeypatch.setattr(eia_prices, "_WAIT", 0.01)
        with pytest.raises(SourceUnavailable):
            await eia_prices.fetch(POWER, state("Texas"), 2023, None)
        await asyncio.sleep(0.1)     # the request is left to finish, for the cache


class TestTheCheck:
    """Through verify(): the state's figure, never the U.S. average."""

    async def test_a_claimed_state_gas_price(self, api):
        from services import verify_v2
        api[1]["petroleum/pri/gnd/data/"] = [{"period": "2023", "value": "4.773", "units": "$/GAL"}]
        v = await verify_v2.verify("Gas in California averaged $4.77 in 2023", allow_grounding=False)
        assert v.verdict == SUPPORTED and v.model_calls == 0
        assert v.evidence[0]["source"] == "EIA" and v.evidence[0]["geography"] == "California"
        assert "EIA reports $4.773 for 2023" in v.headline

    async def test_a_named_state_electricity_price_is_the_official_figure(self, api):
        from services import verify_v2
        api[1]["electricity/retail-sales/data/"] = [{"period": "2026-09", "stateid": "TX", "price": "15.91",
                                                     "price-units": "cents per kilowatt-hour"}]
        v = await verify_v2.verify("electricity price in texas", allow_grounding=False)
        d = verify_v2.to_response_dict(v)["display"]
        assert d["verdict"]["label"] == "Official figure"
        assert "Texas" in v.headline and "15.91 cents" in v.headline and "EIA" in v.headline

    async def test_a_state_without_a_gasoline_series_is_said_plainly(self, api):
        from services import verify_v2
        v = await verify_v2.verify("gas prices in oregon", allow_grounding=False)
        assert v.verdict == NO_VERDICT and v.reason == GEOGRAPHY_UNSUPPORTED
        assert "EIA publishes no gasoline price for Oregon" in v.headline and not v.evidence

    async def test_the_lookup_answers_too(self, api):
        from services.lookup import lookup
        api[1]["petroleum/pri/gnd/data/"] = [{"period": "2026-11-30", "value": "5.187", "units": "$/GAL"}]
        got = await lookup("gas prices in california")
        assert got.ok and "California" in got.headline and "5.187" in got.headline
        no = await lookup("gas prices in oregon")
        assert not no.ok and "no gasoline price for Oregon" in no.headline

    async def test_a_figure_claimed_for_such_a_state_still_reaches_the_search(self, api, monkeypatch):
        """EIA has no Oregon series, but another source may: the claim is not
        stopped short of the search it reached before."""
        from services import verify_v2
        from evidence.grounded import GroundedAnswer
        calls = []

        async def ground(*a, **k):
            calls.append(a)
            return GroundedAnswer(ok=False, model_calls=0)
        monkeypatch.setattr(verify_v2, "_safe_ground", ground)
        v = await verify_v2.verify("Gas in Oregon averaged $4.50 in 2023")
        assert calls and v.verdict == NO_VERDICT

    async def test_a_price_denied_to_the_digit_eia_published_is_contradicted(self, api):
        """14.15 cents shown as "$0.141" made "was not $0.141" come back Supported."""
        from claims.verdict import CONTRADICTED
        from services import verify_v2
        api[1]["electricity/retail-sales/data/"] = [{"period": "2022-06", "stateid": "OH", "price": "14.15",
                                                     "price-units": "cents per kilowatt-hour"}]
        v = await verify_v2.verify("The price of electricity in Ohio was not 14.15 cents in June 2022.",
                                   allow_grounding=False)
        assert v.verdict == CONTRADICTED and "14.15 cents" in v.headline
