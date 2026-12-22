"""Ranks of causes of death (services/causes.py), on CDC's final counts for
2022-2024, which are held in evidence/sources/cdc.py and need no request."""
import pytest

from claims.parser import parse_claim
from claims.verdict import CONTRADICTED, SUPPORTED
from evidence.sources import cdc
from services import causes


async def _check(text):
    return await causes.check(text, parse_claim(text))


@pytest.mark.parametrize("claim,want", [
    ("Heart disease was the leading cause of death in 2023.", SUPPORTED),
    ("Cancer was the leading cause of death in the United States in 2022.", CONTRADICTED),
    ("Stroke was the fourth leading cause of death in 2023.", SUPPORTED),
    ("Stroke was the fifth leading cause of death in 2023.", CONTRADICTED),
    ("COVID was still a top-three killer in America in 2023.", CONTRADICTED),
    ("COVID-19 was the fourth leading cause of death in 2022.", SUPPORTED),
    ("Suicide was a leading cause of death in 2024.", SUPPORTED),
    ("Alzheimer's was not among the top five causes of death in 2024.", SUPPORTED),
    ("In 2022 only heart disease, cancer and accidents killed more Americans than COVID.", SUPPORTED),
    ("In 2022 only heart disease killed more Americans than COVID.", CONTRADICTED),
    ("Cancer killed more Americans in 2022 than COVID or strokes did.", SUPPORTED),
    ("COVID killed more Americans in 2022 than heart disease or cancer did.", CONTRADICTED),
    ("Heart disease killed more Americans in 2022 than cancer and COVID combined.", CONTRADICTED),
])
async def test_ranks(claim, want):
    v = await _check(claim)
    assert v is not None and v.verdict == want, claim


async def test_a_claim_with_no_year_says_which_year_it_used():
    v = await _check("Heart disease is the leading cause of death in America.")
    assert v.verdict == SUPPORTED and "in 2024" in v.headline and "newest year" in v.caveats[0]


@pytest.mark.parametrize("claim", [
    "Lung cancer is the leading cause of cancer death in 2023.",
    "Suicide was the second leading cause of death among young people in 2022.",
    "Heart disease was the leading cause of death in Texas in 2022.",
    "Car accidents were the leading cause of death in 2022.",
    "Heart disease has been the leading cause of death since 1950.",
    "Heart disease is the leading cause of death worldwide.",
])
async def test_left_to_other_checks(claim):
    assert await _check(claim) is None


async def test_a_partly_ranked_year_ranks_only_what_it_settles(monkeypatch):
    async def of(year):
        return {"heart": 696773.0, "cancer": 606030.0, "covid": 417869.0}, 3, 0
    monkeypatch.setattr(cdc, "causes_of", of)
    assert (await _check("COVID was the third leading cause of death in 2021.")).verdict == SUPPORTED
    assert await _check("COVID was a top-ten cause of death in 2021.") is None
