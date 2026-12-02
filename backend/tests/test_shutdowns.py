"""Funding gaps and shutdowns, read live from the House Historian's table.

The table is fetched when the question is asked; these tests read a saved copy
of the page's table (tests/fixtures/house_shutdowns.html) so they need no network.
"""
import pathlib

import pytest

from claims.verdict import CONTRADICTED, NO_VERDICT, SUPPORTED
from services import shutdowns

TABLE = shutdowns.parse((pathlib.Path(__file__).parent / "fixtures" / "house_shutdowns.html").read_text())


def test_the_page_is_read_as_published():
    assert len(TABLE) == 23
    by_start = {g.start.isoformat(): g for g in TABLE}
    assert (by_start["2013-09-30"].days, by_start["2018-12-21"].days, by_start["2025-09-30"].days) == (16, 34, 43)
    assert by_start["2025-09-30"].scope == "" and by_start["2018-12-21"].scope == "part of the government"
    assert not by_start["1976-09-30"].shutdown and by_start["2013-09-30"].shutdown


def test_nothing_is_typed_in():
    assert not hasattr(shutdowns, "GAPS")                 # no stored table to go stale
    assert shutdowns.parse("<table><tr><td>changed</td></tr></table>") == []


@pytest.mark.parametrize("text,verdict,says", [
    ("The 2025 shutdown was the longest ever at 43 days", SUPPORTED, "longest shutdown of the whole government"),
    ("The 2025 shutdown lasted 42 days", SUPPORTED, "43 days in the House"),     # either count is right
    ("The 2025 shutdown only lasted about 2 weeks", CONTRADICTED, "43 days"),
    ("The 2018 shutdown lasted 35 days", SUPPORTED, "December 21, 2018 to January 25, 2019"),
    ("The 2018 shutdown was the longest in history", CONTRADICTED, "September 30 to November 12, 2025"),
    ("The 2013 shutdown lasted more than two weeks", SUPPORTED, "16 days"),
    ("How long did the 2013 shutdown last", NO_VERDICT, "September 30 to October 17, 2013"),
    ("How many government shutdowns have there been", NO_VERDICT, "23 funding gaps"),
])
def test_claims_about_shutdowns(text, verdict, says):
    v = shutdowns.check_sync(text, TABLE)
    assert v is not None and v.verdict == verdict and says in v.headline, v and v.headline
    assert v.evidence[0].source_url.startswith("https://history.house.gov/")


def test_a_longer_partial_lapse_is_named():
    v = shutdowns.check_sync("The 2025 government shutdown was the longest ever", TABLE)
    assert "part of the government" in v.caveats[0] and "76 days" in v.caveats[0]


@pytest.mark.parametrize("text", ["Will there be a shutdown in January", "The shutdown cost the economy $11 billion",
                                  "Who is to blame for the 2025 shutdown", "Unemployment was 4% in 2019"])
def test_what_the_table_cannot_answer_is_left_alone(text):
    assert shutdowns.check_sync(text, TABLE) is None


async def test_an_unreadable_page_answers_nothing(monkeypatch):
    async def none():
        return []
    monkeypatch.setattr(shutdowns, "gaps", none)
    assert await shutdowns.check("The 2025 shutdown lasted 42 days") is None
