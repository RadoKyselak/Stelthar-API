"""Highlighting a figure's name ("unemployment rate in Ohio") and choosing
Fact-check answers with the official figure, free, instead of a paid search
that can only say there is nothing to judge."""
from evidence.datapoint import ANNUAL, Datapoint, Geography, Period
from evidence.units import Quantity
from claims.verdict import NO_VALUE_IN_CLAIM, NO_VERDICT


async def _run(monkeypatch, claim):
    from services import verify_v2
    calls = []

    async def fetch(parsed):
        return [Datapoint(quantity=Quantity(4.6, "percent"), metric="unemployment_rate",
                          label="Unemployment rate", observed=Period(2025, ANNUAL),
                          geography=Geography("Ohio", "state", "39"), source="BLS",
                          source_url="https://www.bls.gov/lau/", series_id="LAUST390000000000003")]

    class _NotFound:
        ok, model_calls = False, 0

    async def ground(*a, **k):
        calls.append(a)          # the paid search, stubbed: it finds nothing
        return _NotFound()
    monkeypatch.setattr(verify_v2, "fetch_structured", fetch)
    monkeypatch.setattr(verify_v2, "has_structured_adapter", lambda spec: True)
    monkeypatch.setattr(verify_v2, "_safe_ground", ground)
    return await verify_v2.verify(claim), calls


async def test_a_named_figure_gets_the_figure_and_no_model_call(monkeypatch):
    from services.verify_v2 import to_response_dict
    v, calls = await _run(monkeypatch, "unemployment rate in Ohio")
    assert not calls, "a named figure must not reach the paid search"
    assert v.verdict == NO_VERDICT and v.reason == NO_VALUE_IN_CLAIM and v.model_calls == 0
    d = to_response_dict(v)["display"]
    assert d["verdict"]["label"] == "Official figure"
    assert "4.6%" in d["summary"]


async def test_a_sentence_without_a_number_still_goes_on(monkeypatch):
    # "is high" makes a claim: the free figure alone does not answer it.
    v, calls = await _run(monkeypatch, "Ohio's unemployment rate is high")
    assert calls  # handed on, not answered as a named figure


async def test_gas_near_miss_settled_by_eia(monkeypatch):
    """BLS averages $3.658 for 2023; EIA, the figure news quotes, $3.519.
    "$3.52" matches EIA exactly and is Supported, not "Can't verify"."""
    from evidence.datasets import eia
    from services import verify_v2
    from claims.verdict import SUPPORTED

    async def bls(parsed):
        return [Datapoint(quantity=Quantity(3.658, "usd"), metric="gas_price",
                          label="Average price of regular unleaded gasoline (per gallon)",
                          observed=Period(2023, ANNUAL), geography=Geography.national(),
                          source="BLS", source_url="https://www.bls.gov/")]

    async def eia_fetch(c, year, month, day=None):
        assert c.id == "PET.EMM_EPMR_PTE_NUS_DPG" and year == 2023
        return Datapoint(quantity=Quantity(3.519, "usd"), metric="eia:PET.EMM_EPMR_PTE_NUS_DPG",
                         label="U.S. Regular All Formulations Retail Gasoline Prices", observed=Period(2023, ANNUAL),
                         geography=Geography.national(), source="EIA", source_url="https://www.eia.gov/")
    monkeypatch.setattr(verify_v2, "fetch_structured", bls)
    monkeypatch.setattr(verify_v2, "has_structured_adapter", lambda spec: True)
    monkeypatch.setattr(eia, "fetch", eia_fetch)
    v = await verify_v2.verify("Gas prices averaged $3.52 a gallon in 2023", allow_grounding=False)
    assert v.verdict == SUPPORTED and "EIA" in v.headline


async def test_an_opinion_spends_nothing(monkeypatch):
    from services import verify_v2, dataset_tier
    from claims.verdict import NOT_EMPIRICAL

    async def boom(*a, **k):
        raise AssertionError("no paid step for an opinion")
    monkeypatch.setattr(dataset_tier, "verify", boom)
    monkeypatch.setattr(verify_v2, "_interpreted", boom)
    for t in ("Taxes are bad", "hello"):
        v = await verify_v2.verify(t)
        assert v.reason == NOT_EMPIRICAL and v.model_calls == 0


def test_that_month_takes_the_period_before():
    from claims.splitter import split_claims
    spans, _ = split_claims("Inflation hit 9.1% in June 2022. Unemployment was 3.6% that month, "
                            "and the economy added 372,000 jobs.")
    assert [s.claim for s in spans][1:] == ["Unemployment was 3.6% in June 2022",
                                            "the economy added 372,000 jobs in June 2022"]
    alone, _ = split_claims("Unemployment was 3.6% that month.")
    assert alone[0].claim == "Unemployment was 3.6% that month"     # nothing before it to point to


class TestItemPriceChange:
    """One item's price over a year, from its BLS average price; never the
    overall CPI standing in for eggs."""

    @staticmethod
    def _rows(monkeypatch):
        from datetime import date
        from services import derived
        # Eggs: $3.49 in September 2025, no October 2025 (shutdown), $2.32 in October 2026.
        data = [(date(2025, m, 1), 3.49 if m == 9 else 3.0) for m in range(1, 10)] + \
               [(date(2025, 11, 1), 3.1), (date(2025, 12, 1), 3.0)] + \
               [(date(2026, m, 1), 2.32 if m == 10 else 2.5) for m in range(1, 11)]

        async def monthly(sid, a, b):
            assert sid == "APU0000708111"
            return data
        monkeypatch.setattr(derived, "_bls_monthly", monthly)

    async def run(self, monkeypatch, text):
        from services import derived
        self._rows(monkeypatch)
        return await derived._item_change(text)

    async def test_a_year_ago_with_a_missing_month(self, monkeypatch):
        from claims.verdict import CONTRADICTED, SUPPORTED
        v = await self.run(monkeypatch, "Egg prices are up 50% since last year")
        assert v.verdict == CONTRADICTED and "September 2025" in v.headline and "down 33.5%" in v.headline
        assert (await self.run(monkeypatch, "Egg prices fell 33% over the past year")).verdict == SUPPORTED

    async def test_over_the_past_year_is_not_over_a_number(self, monkeypatch):
        from claims.verdict import CONTRADICTED, SUPPORTED
        assert (await self.run(monkeypatch, "Egg prices fell 20% over the past year")).verdict == CONTRADICTED
        assert (await self.run(monkeypatch, "Egg prices fell more than 30% over the past year")).verdict == SUPPORTED

    async def test_overall_prices_never_answer_for_eggs(self):
        from services import derived
        assert await derived._change_since("Egg prices have risen 30% since January 2021") is None
