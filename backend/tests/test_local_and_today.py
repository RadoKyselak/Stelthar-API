"""Found 2026-12-01: an answer checked that evening in California said "Checked
Dec 2", and "median household income in Northridge CA" had no answer."""
from datetime import datetime, timezone

import pytest

import config
from evidence.sources import neighborhood
from services import dataset_tier
from utils import spend_guard, today as today_mod


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 2, 4, 34, tzinfo=timezone.utc).astimezone(tz)


@pytest.mark.parametrize("zone,day", [("America/Los_Angeles", 1), ("", 1), ("Europe/Bucharest", 2),
                                      ("../etc/passwd", 1), ("Not/AZone", 1)])
def test_the_date_is_the_readers(monkeypatch, zone, day):
    monkeypatch.setattr(today_mod, "datetime", _Clock)
    token = today_mod.ZONE.set(zone)
    try:
        assert today_mod.today().day == day
    finally:
        today_mod.ZONE.reset(token)


@pytest.mark.parametrize("day,cap", [("2026-12-01", 1.0), ("2026-12-02", 3.0), ("2026-12-04", 3.0),
                                     ("2026-12-05", 1.0)])
def test_the_raised_cap_ends_by_itself(monkeypatch, day, cap):
    monkeypatch.setattr(config, "AI_MAX_SPEND_USD_PER_DAY", 1.0)
    monkeypatch.setattr(spend_guard, "_day", lambda: day)
    assert spend_guard.daily_cap() == cap


def test_the_off_switch_is_never_raised(monkeypatch):
    monkeypatch.setattr(config, "AI_MAX_SPEND_USD_PER_DAY", 0.0)
    monkeypatch.setattr(spend_guard, "_day", lambda: "2026-12-03")
    assert spend_guard.daily_cap() == 0.0


async def _fake(monkeypatch, points):
    async def through(ns, key, ttl, load):
        return await load()

    async def get(url, params):
        if "geonames" in url:
            return {"features": [{"geometry": {"points": points}}] if points else []}
        return {"result": {"geographies": {"2020 Census ZIP Code Tabulation Areas": [{"NAME": "ZCTA5 91324"}],
                                           "Incorporated Places": [{"NAME": "Los Angeles city"}]}}}
    monkeypatch.setattr(neighborhood, "cached", through)
    monkeypatch.setattr(neighborhood, "_json", get)


async def test_a_neighborhood_is_its_zip_area_and_says_so(monkeypatch):
    await _fake(monkeypatch, [[-118.53, 34.22]])
    g, survey, note = await dataset_tier._neighborhood("Northridge, California")
    assert (g.level, g.fips, survey) == ("zcta", "91324", "acs5")
    assert "publishes no figure for Northridge, part of Los Angeles" in note and "ZIP Code 91324" in note
    assert await dataset_tier._neighborhood("Northridge") is None          # which state's?


async def test_two_places_of_one_name_are_not_guessed_between(monkeypatch):
    await _fake(monkeypatch, [[-118.5, 34.2], [-121.0, 38.0]])
    assert await neighborhood.zip_area("Northridge", "CA") is None


async def test_an_unreachable_map_is_just_not_found(monkeypatch):
    async def down(ns, key, ttl, load):
        raise RuntimeError("x")
    monkeypatch.setattr(neighborhood, "cached", down)
    assert await neighborhood.zip_area("Northridge", "CA") is None
