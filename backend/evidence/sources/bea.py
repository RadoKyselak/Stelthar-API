"""BEA NIPA — GDP, growth and personal income, period read from TimePeriod.

The legacy adapter matched rows on `LineCode`/`SeriesCode`. The NIPA GetData
response carries neither for the line number — it carries `LineNumber` — so a
request for line "1" compared "1" against a series code like "A191RC" and
matched nothing. Every GDP claim fell through to the planner.

Here a row must satisfy all of:
  * `LineNumber` equals the registry's line,
  * `LineDescription` contains the registry's expected text (a guard against a
    table being renumbered underneath us: a wrong line fails closed rather
    than returning a different aggregate under the right label),
  * `TimePeriod` is the year asked for (read from the row, never assumed).

Values are scaled by the row's own `UNIT_MULT` exponent, so "27,720,709" with
UNIT_MULT 6 becomes $27.72 trillion in base dollars before any comparison.
"""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx

from config import BEA_API_KEY, logger
from config.constants import API_TIMEOUTS, RATE_LIMIT_QUOTAS
from evidence.cache import TTL_IMMUTABLE, TTL_VOLATILE, cached
from evidence.datapoint import ANNUAL, QUARTERLY, Datapoint, Geography, Period
from evidence.excerpt import make as make_excerpt, row as ex_row
from evidence.sources import SourceUnavailable
from evidence.units import PERCENT, USD, Quantity, parse_number, scale_from_exponent
from utils.rate_limiter import get_quota_limiter
from utils.urls import public_url

_limiter = get_quota_limiter("BEA", *RATE_LIMIT_QUOTAS.BEA)
_ENDPOINT = "https://apps.bea.gov/api/data"

# Error codes BEA uses for credential problems, as opposed to "no data".
_AUTH_ERROR_HINTS = ("userid", "user id", "not registered", "invalid api", "inactive")


# Reader-facing pages for each table. The API URL carries the key, so it is
# never the citation; it is kept in `extra["api_url"]` (redacted) for audit.
# Each opens BEA's interactive table itself (verified 2026-10-28), not a
# topic page showing only the latest quarter.
_TABLE_PAGES = {
    "T10105": "https://apps.bea.gov/iTable/?reqid=19&step=3&isuri=1&nipa_table_list=5&categories=survey",
    "T10101": "https://apps.bea.gov/iTable/?reqid=19&step=3&isuri=1&nipa_table_list=1&categories=survey",
    "T20100": "https://apps.bea.gov/iTable/?reqid=19&step=3&isuri=1&nipa_table_list=58&categories=survey",
}
# "T10105" -> "1.1.5", the number BEA prints on the table.
TABLE_NUMBERS = {"T10105": "1.1.5", "T10101": "1.1.1", "T20100": "2.1"}


def table_permalink(table: str) -> str:
    return _TABLE_PAGES.get(table, "https://apps.bea.gov/iTable/?reqid=19&step=2&isuri=1&categories=survey")


def _bea_error(payload: Dict[str, Any]) -> Optional[str]:
    api = payload.get("BEAAPI") or {}
    err = api.get("Error") or (api.get("Results") or {}).get("Error")
    if not err:
        return None
    if isinstance(err, list):
        err = err[0] if err else {}
    if isinstance(err, dict):
        return str(err.get("APIErrorDescription") or err.get("ErrorDetail") or err)
    return str(err)


async def _fetch_table(table: str, years: List[int], frequency: str = "A") -> Optional[Dict[str, Any]]:
    if not BEA_API_KEY:
        raise SourceUnavailable("BEA", "BEA_API_KEY not configured")

    year_param = ",".join(str(y) for y in sorted(set(years)))
    params = {
        "UserID": BEA_API_KEY,
        "method": "GetData",
        "DataSetName": "NIPA",
        "TableName": table,
        "Frequency": frequency,
        "Year": year_param,
        "ResultFormat": "json",
    }

    async def _load():
        await _limiter.acquire()
        try:
            async with httpx.AsyncClient(timeout=API_TIMEOUTS.BEA) as client:
                r = await client.get(_ENDPOINT, params=params)
                r.raise_for_status()
                payload = r.json()
        except httpx.HTTPError as e:
            raise SourceUnavailable("BEA", f"request failed: {e}") from e
        except ValueError as e:
            raise SourceUnavailable("BEA", "non-JSON response") from e

        err = _bea_error(payload)
        if err:
            if any(h in err.lower() for h in _AUTH_ERROR_HINTS):
                raise SourceUnavailable("BEA", err[:160])
            # Typically "no data for the parameters requested" — an absence.
            logger.info("BEA %s %s: %s", table, year_param, err[:200])
            return None
        rows = ((payload.get("BEAAPI") or {}).get("Results") or {}).get("Data") or []
        if not rows:
            return None
        return {"rows": rows, "url": public_url(r.url)}

    current = datetime.now(timezone.utc).year
    # Recent years are revised every July and September; older ones rarely.
    ttl = TTL_VOLATILE * 24 if max(years) >= current - 2 else TTL_IMMUTABLE
    return await cached("bea", f"{table}:{frequency}:{year_param}", ttl, _load)


def _parse_time_period(period: str):
    """(year, quarter) from BEA's TimePeriod: "2023" or "2026Q2"."""
    period = (period or "").strip().upper()
    if len(period) == 4 and period.isdigit():
        return int(period), None
    if len(period) == 6 and period[:4].isdigit() and period[4] == "Q" and period[5] in "1234":
        return int(period[:4]), int(period[5])
    return None, None


def _row_to_datapoint(spec, row: Dict[str, Any], api_url: str) -> Optional[Datapoint]:
    year, quarter = _parse_time_period(str(row.get("TimePeriod") or ""))
    if year is None:
        return None
    raw = row.get("DataValue")
    value = parse_number(raw)
    if value is None:
        return None
    if spec.family != PERCENT:
        value *= scale_from_exponent(row.get("UNIT_MULT"))

    desc = str(row.get("LineDescription") or "").strip()
    mult = {"3": "thousands of ", "6": "millions of ", "9": "billions of "}.get(
        str(row.get("UNIT_MULT") or "").strip(), "")
    units = "percent" if spec.family == PERCENT else f"{mult}{'dollars' if spec.family == USD else ''}".strip()
    excerpt = make_excerpt(
        [ex_row(f"Line {spec.bea_line} · {desc or spec.label} · {row.get('TimePeriod')}", raw, cited=True)],
        units=units.removesuffix(" of"))
    return Datapoint(
        quantity=Quantity(magnitude=value, family=spec.family, raw=str(raw)),
        metric=spec.metric,
        label=spec.label,
        observed=(
            Period(year=year, kind=QUARTERLY, quarter=quarter,
                   basis="seasonally adjusted annual rate")
            if quarter else
            Period(year=year, kind=ANNUAL,
                   basis="annual" if spec.family != PERCENT else "annual, vs prior year")
        ),
        geography=Geography.national(),
        source="BEA",
        source_url=table_permalink(spec.bea_table),
        series_id=str(row.get("SeriesCode") or f"{spec.bea_table} line {spec.bea_line}"),
        as_of=None,
        raw_value=str(raw),
        extra={"table": spec.bea_table, "line": spec.bea_line,
               "line_description": desc, "api_url": api_url,
               "metric_name": row.get("METRIC_NAME"), "excerpt": excerpt,
               **({"caveat": "Latest estimate. BEA revises quarterly GDP several times."}
                  if quarter else {})},
    )


def _matches_line(spec, row: Dict[str, Any]) -> bool:
    if str(row.get("LineNumber") or "").strip() != str(spec.bea_line):
        return False
    expect = (spec.bea_expect or "").lower()
    return not expect or expect in str(row.get("LineDescription") or "").lower()


async def fetch(spec, year: Optional[int]) -> List[Datapoint]:
    """Annual figure for `year`, or the latest published when year is None."""
    current = datetime.now(timezone.utc).year
    years = [year] if year is not None else [current - k for k in range(0, 4)]
    blob = await _fetch_table(spec.bea_table, years)
    if not blob:
        return []

    candidates = [r for r in blob["rows"] if _matches_line(spec, r)]
    if not candidates and blob["rows"]:
        logger.warning(
            "BEA %s returned rows but none matched line %s (%r) — refusing to guess",
            spec.bea_table, spec.bea_line, spec.bea_expect,
        )
    points = [dp for dp in (_row_to_datapoint(spec, r, blob["url"]) for r in candidates) if dp]
    if year is not None:
        points = [p for p in points if p.observed.year == year]
    # Latest first: for "latest" requests that is the answer, and for a named
    # year there is only one.
    points.sort(key=lambda p: p.observed.year or 0, reverse=True)
    return points[:1]


async def fetch_quarter(spec, year: int, quarter: int) -> List[Datapoint]:
    """One quarter's figure (for T10101 line 1: real GDP growth at a
    seasonally adjusted annual rate). Matched on the row's own TimePeriod."""
    blob = await _fetch_table(spec.bea_table, [year], frequency="Q")
    if not blob:
        return []
    for r in blob["rows"]:
        if not _matches_line(spec, r):
            continue
        if _parse_time_period(str(r.get("TimePeriod") or "")) != (year, quarter):
            continue
        dp = _row_to_datapoint(spec, r, blob["url"])
        return [dp] if dp else []
    return []


# ------------------------------------------------------------------ FRED's copy

# When BEA's service does not answer, the same series from FRED (Federal
# Reserve Bank of St. Louis), which republishes them and needs no key.
# (FRED id, the series' unit in dollars, how the rows are labelled.) The three
# annual series were compared with BEA's own replies on 2026-12-01: every year
# agreed. Spending by function (T31600) has no copy this reads.
_FRED_COPY = {
    ("gdp", "A"): ("GDPA", 1e9, "billions of dollars"),
    ("gdp", "Q"): ("GDP", 1e9, "billions of dollars, seasonally adjusted annual rate"),
    ("real_gdp_growth", "A"): ("A191RL1A225NBEA", 1.0, "percent change from the preceding year"),
    ("real_gdp_growth", "Q"): ("A191RL1Q225SBEA", 1.0, "percent change, seasonally adjusted annual rate"),
    ("personal_income", "A"): ("A065RC1A027NBEA", 1e9, "billions of dollars"),
}
MIRROR_NOTE = ("BEA's own service didn't answer, so this was read from FRED (Federal Reserve Bank of St. Louis), "
               "which republishes BEA's series.")


async def from_fred(spec, year: Optional[int], quarter: Optional[int] = None) -> List[Datapoint]:
    """The figure `fetch` or `fetch_quarter` would return, from FRED's copy.
    Empty when FRED has no copy of the measure or of the period."""
    from datetime import date
    from services import derived
    copy = _FRED_COPY.get((spec.metric, "Q" if quarter else "A"))
    if copy is None:
        return []
    fid, unit, units = copy
    series = derived.Series(fid, "Q" if quarter else "A", spec.family, spec.label,
                            ("U.S. Bureau of Economic Analysis", "BEA"), units)
    if year is not None:
        obs = date(year, 3 * quarter - 2 if quarter else 1, 1)
        rows = [r for r in await derived._rows(series, obs, obs) if r[0] == obs]
    else:
        rows = (await derived._rows(series, date(datetime.now(timezone.utc).year - 4, 1, 1)))[-1:]
    if not rows:
        return []
    obs, v = rows[0]
    percent = spec.family == PERCENT
    raw = f"{v:.1f}" if percent else f"{v:,.3f}"
    when = f"{obs.year}Q{(obs.month - 1) // 3 + 1}" if quarter else str(obs.year)
    return [Datapoint(
        quantity=Quantity(magnitude=v if percent else v * unit, family=spec.family, raw=raw),
        metric=spec.metric, label=spec.label,
        observed=(Period(year=obs.year, kind=QUARTERLY, quarter=quarter, basis="seasonally adjusted annual rate")
                  if quarter else
                  Period(year=obs.year, kind=ANNUAL, basis="annual, vs prior year" if percent else "annual")),
        geography=Geography.national(), source="BEA", source_url=table_permalink(spec.bea_table),
        series_id=fid, as_of=None, raw_value=raw,
        extra={"table": spec.bea_table, "line": spec.bea_line, "via": "FRED", "mirror_note": MIRROR_NOTE,
               "api_url": f"https://fred.stlouisfed.org/series/{fid}",
               "excerpt": make_excerpt([ex_row(f"{spec.label} \u00b7 {when}", raw, cited=True)], units=units),
               **({"caveat": "Latest estimate. BEA revises quarterly GDP several times."} if quarter else {})},
    )]


async def fetch_or_copy(spec, year: Optional[int], quarter: Optional[int] = None) -> List[Datapoint]:
    """BEA's figure; FRED's copy of it when BEA does not answer."""
    from evidence.sources import recovered
    try:
        return await (fetch_quarter(spec, year, quarter) if quarter and year is not None else fetch(spec, year))
    except SourceUnavailable:
        got = await from_fred(spec, year, quarter if year is not None else None)
        if not got:
            raise
        logger.warning("BEA unavailable; %s read from FRED", got[0].series_id)
        recovered("BEA")
        return got
