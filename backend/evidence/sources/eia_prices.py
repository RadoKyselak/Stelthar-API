"""A state's gasoline and electricity prices, read from EIA when asked.

BLS's average prices (the wired series) are for the U.S. only. EIA publishes
both by state, through the API evidence/datasets/eia.py already reads:

  gasoline     petroleum/pri/gnd, regular, all formulations, by the week,
               month and year. EIA surveys only some states (nine today);
               the rest are covered by regional averages, which are not a
               state's price, so those states get no figure and are told so.
               Which states have a series is read from EIA's own list.
  electricity  electricity/retail-sales, the average residential price, by
               the month and year, every state, in cents per kilowatt-hour.

Nothing here is a table of figures. EIA can take half a minute or more: a
question waits a short while, and the answer is cached once it comes, so a
slow first try is an outage message and the next one is the figure.
"""
import asyncio
import re
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from claims.geography import USPS
from evidence.cache import cached
from evidence.datapoint import ANNUAL, MONTHLY, Datapoint, Geography, Period
from evidence.datasets import Candidate, eia
from evidence.excerpt import make as make_excerpt, row as ex_row
from evidence.sources import SourceUnavailable
from evidence.units import USD, Quantity

METRICS = ("gas_price", "electricity_price")
GAS_LABEL = "Average retail price of regular gasoline (per gallon)"
POWER_LABEL = "Average residential price of electricity (per kWh)"
_GAS_ROUTE = "petroleum/pri/gnd"
_POWER_ROUTE = "electricity/retail-sales"
# A state's regular-gasoline series, all formulations: "EMM_EPMR_PTE_SCA_DPG".
_GAS_STATE = re.compile(r"^EMM_EPMR_PTE_S([A-Z]{2})_DPG$")
_DAY = 24 * 3600
# How long a question waits for EIA. The request itself is given longer, so
# its answer is cached for the next question.
_WAIT = 20.0
_SLOW = 60.0


def serves(spec, geo: Optional[Geography]) -> bool:
    """Whether this is a state's gasoline or electricity price."""
    return spec is not None and spec.metric in METRICS and geo is not None and geo.level == "state"


def _usps(geo: Geography) -> str:
    return next((k for k, name in USPS.items() if name == geo.name.lower()), "")


async def _soon(coro):
    try:
        return await asyncio.wait_for(asyncio.shield(coro), _WAIT)
    except asyncio.TimeoutError:
        raise SourceUnavailable("EIA", f"no answer within {_WAIT:.0f}s") from None


async def gasoline_states() -> Dict[str, Dict[str, str]]:
    """{USPS code: {"id", "title"}} for each state EIA surveys, from its own
    list of series."""
    async def load():
        data = await eia._get(f"{_GAS_ROUTE}/facet/series", {}, timeout=_SLOW)
        out = {}
        for f in (data or {}).get("facets") or []:
            m = _GAS_STATE.match(str(f.get("id") or ""))
            if m and m.group(1) in USPS and f.get("name"):
                out[m.group(1)] = {"id": f["id"], "title": str(f["name"])}
        return out
    return await cached("eia_gas_states", "v1", 30 * _DAY, load) or {}


async def no_series(spec, geo: Optional[Geography]) -> str:
    """Why a state has no figure, in a sentence, or "" when it should have
    one. EIA's regional average is not offered in a state's place."""
    if not serves(spec, geo) or spec.metric != "gas_price":
        return ""
    try:
        states = await _soon(gasoline_states())
    except SourceUnavailable:
        return ""
    if not states or _usps(geo) in states:
        return ""
    have = sorted(USPS[k].title() for k in states)
    listed = ", ".join(have[:-1]) + (" and " if len(have) > 1 else "") + have[-1]
    return (f"EIA publishes no gasoline price for {geo.name}. It surveys {len(have)} states ({listed}); "
            f"other states are covered only by regional averages, which are not {geo.name}'s price.")


async def _gasoline(spec, geo: Geography, year: Optional[int], month: Optional[int]) -> List[Datapoint]:
    series = (await gasoline_states()).get(_usps(geo))
    if series is None:
        return []
    c = Candidate(provider="eia", id=f"PET.{series['id']}", title=series["title"], units="Dollars per Gallon",
                  frequency="weekly, monthly, annual", meta={"route": _GAS_ROUTE})
    dp = await eia.fetch(c, year, month)
    if dp is None:
        return []
    return [replace(dp, metric=spec.metric, label=GAS_LABEL, geography=geo)]


async def _electricity(spec, geo: Geography, year: Optional[int], month: Optional[int]) -> List[Datapoint]:
    code = _usps(geo)
    if not code:
        return []
    params: Dict[str, str] = {"data[0]": "price", "facets[stateid][]": code, "facets[sectorid][]": "RES",
                              "sort[0][column]": "period", "sort[0][direction]": "desc", "length": "1"}
    if year and month:
        freq, want = "monthly", f"{year}-{month:02d}"
    elif year:
        freq, want = "annual", str(year)
    else:
        freq, want = "monthly", ""
    params["frequency"] = freq
    if want:
        params.update(start=want, end=want)

    async def load():
        data = await eia._get(f"{_POWER_ROUTE}/data/", params, timeout=_SLOW)
        return (data or {}).get("data") or []

    key = "|".join(f"{k}={v}" for k, v in sorted(params.items()))
    ttl = _DAY if not year or year >= datetime.now(timezone.utc).year - 1 else 30 * _DAY
    rows: List[Dict[str, Any]] = await cached("eia_power_price", key, ttl, load) or []
    if not rows:
        return []
    row = rows[0]
    when = str(row.get("period") or "")
    # The figure must be for the period and the state asked.
    if (want and when != want) or str(row.get("stateid") or code) != code:
        return []
    raw = row.get("price")
    units = str(row.get("price-units") or "cents per kilowatt-hour")
    try:
        cents = float(raw)
        y, m = int(when[:4]), (int(when[5:7]) if len(when) >= 7 else None)
    except (TypeError, ValueError):
        return []
    if "cent" not in units.lower():
        return []
    if m:
        period = Period(year=y, kind=MONTHLY, month=m, basis="" if want else "latest monthly observation")
    else:
        period = Period(year=y, kind=ANNUAL)
    sid = f"ELEC.PRICE.{code}-RES.{'M' if m else 'A'}"
    return [Datapoint(
        quantity=Quantity(magnitude=round(cents / 100, 6), family=USD, raw=str(raw)),
        metric=spec.metric, label=POWER_LABEL, observed=period, geography=geo,
        source="EIA", source_url=f"https://www.eia.gov/opendata/browser/electricity/retail-sales?frequency={freq}"
                                 f"&data=price;&facets=stateid;sectorid;&stateid={code};&sectorid=RES;"
                                 f"&sortColumn=period;&sortDirection=desc;",
        series_id=sid, as_of=when, raw_value=str(raw),
        # Shown as EIA publishes it: "$0.141" would drop a digit of 14.15 cents.
        extra={"units": units, "display": f"{raw} cents",
               "excerpt": make_excerpt([ex_row(when, str(raw), cited=True)], units=units)},
    )]


async def fetch(spec, geo: Geography, year: Optional[int], month: Optional[int]) -> List[Datapoint]:
    """The state's figure for a year, a month, or (neither named) the newest
    week of gasoline or month of electricity. [] when EIA has none; raises
    SourceUnavailable when EIA does not answer in time."""
    read = _gasoline if spec.metric == "gas_price" else _electricity
    return await _soon(read(spec, geo, year, month))
