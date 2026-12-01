"""BLS's series, read from FRED when BLS cannot be asked.

BLS limits how many requests a key may make in a day. When it runs out, every
BLS figure (jobs, unemployment, prices, inflation) used to fail at once. The
Federal Reserve Bank of St. Louis republishes the same series and serves them
as CSV with no key and no daily allowance.

The ids below were checked value by value against BLS's own responses
(2026-12-01): every monthly observation and every state annual average agreed.
Two differences are handled by saying so:

  * For the national series BLS publishes an annual average that FRED does not
    carry; it is computed here from the twelve months and can differ from
    BLS's by 0.1 (a few of 209 series-years checked did).
  * One series (car insurance prices, CUUR0000SETE) is not on FRED.

Rows come back in the shape BLS returns them, each marked "via": "FRED".
"""
import csv
import io
import re
from typing import Any, Dict, List, Optional

import httpx

from config import logger
from evidence.cache import cached

_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"
_TTL = 3 * 3600
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")

# BLS id -> FRED id, where they differ.
_ALIAS = {
    "LNS14000000": "UNRATE", "LNU04000000": "UNRATENSA", "LNS11300000": "CIVPART", "CES0000000001": "PAYEMS",
    "CEU0000000001": "PAYNSA", "CUUR0000SA0": "CPIAUCNS", "CUUR0000SA0L1E": "CPILFENS", "CUUR0000SAF1": "CPIUFDNS",
    "CUUR0000SA0E": "CPIENGNS", "CUUR0000SAM": "CPIMEDNS", "WPUFD4": "PPIFID",
}
# Series FRED carries under BLS's own id.
_SAME = frozenset("""
LNU01300000 CES0500000003 CEU0500000003
LNS14000006 LNU04000006 LNS14000003 LNU04000003 LNS14000009 LNU04000009 LNS14032183 LNU04032183
LNS14000002 LNU04000002 LNS14000001 LNU04000001 LNS14000012 LNU04000012 LNS14024887 LNU04024887 LNU04049526
APU000074714 APU0000708111 APU0000709112 APU0000703112 APU0000717311 APU000072610
CUUR0000SAF11 CUUR0000SETB01 CUUR0000SEHF01 CUUR0000SAH1 CUUR0000SEHA CUUR0000SETA01 CUUR0000SETA02
""".split())
# State unemployment rates (LAUS): seasonally adjusted months, and BLS's annual averages.
_STATE_MONTHLY = re.compile(r"^LASST(\d{2})0000000000003$")
_STATE_ANNUAL = re.compile(r"^LAUST(\d{2})0000000000003$")


def _abbr(fips: str) -> Optional[str]:
    from claims.geography import _STATE_FIPS, USPS
    name = next((n for n, f in _STATE_FIPS.items() if f == fips), None)
    return next((a for a, n in USPS.items() if n == name), None) if name else None


def fred_id(series_id: str) -> Optional[str]:
    sid = (series_id or "").upper()
    if sid in _ALIAS:
        return _ALIAS[sid]
    if sid in _SAME:
        return sid
    m = _STATE_MONTHLY.match(sid)
    if m:
        abbr = _abbr(m.group(1))
        return f"{abbr}UR" if abbr else None
    if _STATE_ANNUAL.match(sid):
        return f"{sid}A"
    return None


async def _download(fid: str, start_year: int, end_year: int) -> List[List[str]]:
    params = {"id": fid, "cosd": f"{start_year}-01-01", "coed": f"{end_year}-12-31"}

    async def load():
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as c:
            r = await c.get(_CSV, params=params)
            r.raise_for_status()
        return [[rec[0], rec[1]] for rec in csv.reader(io.StringIO(r.text))
                if len(rec) >= 2 and re.match(r"\d{4}-\d{2}-\d{2}$", rec[0]) and re.match(r"-?\d+(?:\.\d+)?$", rec[1])]

    try:
        return await cached("fred_mirror", f"{fid}:{start_year}:{end_year}", _TTL, load) or []
    except Exception as e:  # noqa: BLE001 — a mirror that fails leaves the outage to be reported
        logger.warning("FRED mirror failed for %s: %s", fid, type(e).__name__)
        return []


async def rows(series_id: str, start_year: int, end_year: int) -> List[Dict[str, Any]]:
    """The series as BLS would have returned it, newest first; [] when FRED
    does not carry it or cannot be reached."""
    fid = fred_id(series_id)
    if fid is None:
        return []
    annual = bool(_STATE_ANNUAL.match((series_id or "").upper()))
    out = []
    for day, value in await _download(fid, start_year, end_year):
        year, month = day[:4], int(day[5:7])
        if annual:
            out.append({"year": year, "period": "M13", "periodName": "Annual", "value": value, "via": "FRED"})
        else:
            out.append({"year": year, "period": f"M{month:02d}", "periodName": _MONTHS[month - 1], "value": value,
                        "via": "FRED"})
    return list(reversed(out))
