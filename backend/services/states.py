"""A measure across the states: "unemployment rate by state", "which state has
the highest unemployment".

One state's figure answers a question about that state. These ask about all
of them at once, so the answer is every state's figure for the same month (or
the same year's annual average), ranked, and drawn as a grid of the country
(services/charts.py `states`).

Only the unemployment rate is read state by state here: BLS's Local Area
Unemployment Statistics, one seasonally adjusted series per state and for
D.C., read from FRED's copy in five downloads (the same copy
services/whole_record.py reads one state from), so it costs none of the day's
BLS requests and no model call.
"""
import asyncio
import csv
import io
import re
from dataclasses import replace
from datetime import date
from typing import Dict, List, Optional, Tuple

import httpx

from claims.geography import _STATE_FIPS, USPS, resolve_geography
from claims.verdict import NO_VALUE_IN_CLAIM, NO_VERDICT, Verdict
from config import logger
from evidence.cache import cached
from services import charts, derived

_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"
_TTL = 6 * 3600
_PER_DOWNLOAD = 12
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")
# Postal code -> the state's name as written ("Texas", "District of Columbia").
NAMES: Dict[str, str] = {ab: " ".join(w if w in ("of",) else w.capitalize() for w in name.split())
                         for ab, name in USPS.items() if ab in charts.STATE_GRID}
_FIPS = {ab: _STATE_FIPS[USPS[ab]] for ab in NAMES if USPS[ab] in _STATE_FIPS}

_UNEMPLOYMENT = re.compile(r"\bunemploy\w*|\bjobless\w*|\bout of work\b", re.I)
# Another group's rate, or another measure, is not this table.
_OTHER = re.compile(r"\b(?:black|white|hispanic|latin\w*|asian|women|men|female|male|teen\w*|youth|veterans?|"
                    r"claims?|benefits?|insurance|county|counties|city|cities|metro\w*|countr(?:y|ies)\s+(?:has|have|had)|"
                    r"nations?\s+(?:has|have|had))\b", re.I)
_ACROSS = re.compile(
    r"\b(?:by|per)\s+state\b|\bstate[- ]by[- ]state\b|\b(?:in|for|across|of)\s+(?:each|every|all)\s+(?:(?:50|fifty)\s+)?(?:u\.?s\.?\s+)?states?\b|"
    r"\bacross\s+(?:the\s+)?(?:(?:50|fifty)\s+)?(?:u\.?s\.?\s+)?states\b|\b(?:all|the)\s+(?:50|fifty)\s+states\b|"
    r"\bamong\s+(?:the\s+)?states\b", re.I)
_TOP = r"highest|worst|most|biggest|largest|greatest|top"
_BOTTOM = r"lowest|best|least|smallest|fewest|bottom"
_WHICH = re.compile(
    rf"\b(?:which|what|whats|what['’]s)\s+(?:(?:u\.?s\.?|american)\s+)?states?\b[^.?!]{{0,60}}?\b(?P<a>{_TOP}|{_BOTTOM})\b|"
    rf"\bstates?\s+(?:with|that\s+ha(?:s|ve|d)|having)\s+(?:the\s+)?(?P<b>{_TOP}|{_BOTTOM})\b|"
    rf"\b(?P<c>{_TOP}|{_BOTTOM})\s+(?:\w+\s+){{0,3}}?(?:by|per|in\s+(?:any|which|what))\s+state\b|"
    rf"\b(?P<d>{_TOP}|{_BOTTOM})\s+(?:unemployment|jobless)(?:\s+rates?)?\s+states?\b", re.I)


def asks(text: str) -> Optional[str]:
    """"all", "highest" or "lowest" when the text asks for unemployment across
    the states; None for anything else (one state, a claim with a figure)."""
    t = " ".join((text or "").split())
    if not t or len(t) > 160 or not _UNEMPLOYMENT.search(t) or _OTHER.search(t):
        return None
    if re.search(r"\d\s*(?:%|percent|per cent)", t, re.I):
        return None             # a claim with a figure in it is checked as a claim
    which = _WHICH.search(t)
    if which:
        word = next(g for g in which.groups() if g).lower()
        return "highest" if re.fullmatch(_TOP, word) else "lowest"
    return "all" if _ACROSS.search(t) else None


async def figures(annual: bool = False) -> Dict[str, List[Tuple[date, float]]]:
    """{postal code: [(month or year, rate)]} for the 50 states and D.C., in
    one download. {} when FRED cannot be reached."""
    ids = {(f"LAUST{_FIPS[ab]}0000000000003A" if annual else f"{ab}UR"): ab for ab in sorted(_FIPS)}

    async def load():
        # FRED serves at most twelve series in one download.
        names = list(ids)
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as c:
            pages = await asyncio.gather(*(c.get(_CSV, params={"id": ",".join(names[i:i + _PER_DOWNLOAD])})
                                           for i in range(0, len(names), _PER_DOWNLOAD)))
        out: Dict[str, List[List]] = {}
        for r in pages:
            r.raise_for_status()
            recs = list(csv.reader(io.StringIO(r.text)))
            head = recs[0] if recs else []
            for rec in recs[1:]:
                if not rec or not re.match(r"\d{4}-\d{2}-\d{2}$", rec[0]):
                    continue
                for col, cell in zip(head[1:], rec[1:]):
                    ab = ids.get(col)
                    if ab is None or not cell:
                        continue
                    try:
                        out.setdefault(ab, []).append([rec[0], float(cell)])
                    except ValueError:
                        continue
        return out

    try:
        got = await cached("states_unemployment", "annual:51" if annual else "monthly:51", _TTL, load)
    except Exception as e:  # noqa: BLE001 — no table, no answer from here
        logger.warning("State unemployment download failed: %s", type(e).__name__)
        return {}
    return {ab: [(date.fromisoformat(d), v) for d, v in rows] for ab, rows in (got or {}).items()}


def _short(ab: str) -> str:
    return "D.C." if ab == "DC" else NAMES[ab]


def _the(ab: str) -> str:
    return "the District of Columbia" if ab == "DC" else NAMES[ab]


async def check(text: str, parsed) -> Optional[Verdict]:
    kind = asks(text)
    if kind is None or getattr(parsed, "claimed_value", None) is not None:
        return None
    metric = parsed.metric.metric if getattr(parsed, "metric", None) is not None else "unemployment_rate"
    if metric != "unemployment_rate":
        return None
    geo = getattr(parsed, "geography", None)
    if geo is not None and geo.level != "nation":
        return None             # one state named: that state's own figure answers it
    year, month = getattr(parsed, "year", None), getattr(parsed, "month", None)
    if getattr(parsed, "quarter", None) or getattr(parsed, "year_is_future", False):
        return None
    annual = year is not None and month is None
    table = await figures(annual)
    if len(table) < 51:
        return None
    if annual:
        at = date(year, 1, 1)
    elif year is not None:
        at = date(year, month, 1)
    else:
        at = min(rows[-1][0] for rows in table.values())     # the newest month every state has
    values = {ab: v for ab, rows in table.items() for d, v in rows if d == at}
    if len(values) < 51:
        return None             # that period is not published for every state
    when = str(at.year) if annual else f"{_MONTHS[at.month - 1]} {at.year}"
    us = None
    if not annual:
        try:
            us = next((v for d, v in await derived._rows(derived.UNRATE, start=at, end=at) if d == at), None)
        except Exception:  # noqa: BLE001 — the national figure is an aside
            us = None

    fmt = lambda v: f"{v:.1f}%"
    ranked = sorted(values, key=lambda ab: (-values[ab], NAMES[ab]))
    order = ranked if kind != "lowest" else sorted(values, key=lambda ab: (values[ab], NAMES[ab]))
    top, bottom = ranked[0], sorted(values, key=lambda ab: (values[ab], NAMES[ab]))[0]
    what = "annual average unemployment rate" if annual else "unemployment rate"
    aside = f" The U.S. rate was {fmt(us)}." if us is not None else ""
    if kind == "all":
        first = top
        head = (f"Unemployment rate by state, {when}: from {fmt(values[bottom])} in {_the(bottom)} to "
                f"{fmt(values[top])} in {_the(top)}.{aside}")
        pick: List[str] = []
    else:
        first = order[0]
        tied = [ab for ab in order if fmt(values[ab]) == fmt(values[first])]
        states_only = [ab for ab in order if ab != "DC"]
        names = " and ".join(_the(ab) for ab in tied[:4])
        head = (f"{names[0].upper()}{names[1:]} {'has' if len(tied) == 1 else 'have'} the {kind} {what}: "
                f"{fmt(values[first])} in {when}.")
        if "DC" in tied and len(tied) == 1:
            head += f" Among the 50 states, {NAMES[states_only[0]]} is {kind}, at {fmt(values[states_only[0]])}."
            tied = tied + [states_only[0]]          # already said
        after = [ab for ab in order if ab not in tied][:2]
        if after:
            head += " Next: " + ", ".join(f"{_short(ab)} {fmt(values[ab])}" for ab in after) + "."
        other = bottom if kind == "highest" else top
        head += f" The {'lowest' if kind == 'highest' else 'highest'} is {_the(other)}, {fmt(values[other])}.{aside}"
        pick = [ab for ab in tied if fmt(values[ab]) == fmt(values[first])][:4]

    from services import whole_record as w
    m = next(x for x in w.MEASURES if x.series.sid == "UNRATE")
    sid = f"LAUST{_FIPS[first]}0000000000003A" if annual else f"{first}UR"
    m = replace(m, series=replace(m.series, sid=sid, freq="A" if annual else "M",
                                  title=f"Unemployment rate, {NAMES[first]}",
                                  units="percent, annual average" if annual else m.series.units))
    shown = [(NAMES[ab], fmt(values[ab]), ab == first) for ab in order[:5]]
    dp = w._point(m, at, values[first], shown, basis="annual average" if annual else "seasonally adjusted",
                  note=f"The first five of 51, {when}: the 50 states and the District of Columbia.")
    place = resolve_geography(NAMES[first])
    if place is not None:
        dp = replace(dp, geography=place)
    dp.extra["chart"] = charts.states(
        values, NAMES, f"Unemployment rate by state · {when}", "percent",
        f"{when} annual averages" if annual else f"{when}, seasonally adjusted", "BLS", pick=pick, us=us)
    out = derived._verdict(NO_VERDICT, head, "", fmt(values[first]), [dp],
                           ["Read from FRED (Federal Reserve Bank of St. Louis), which republishes BLS's state series. "
                            "State rates come from a model and are revised; states a tenth of a point apart are "
                            "not meaningfully different."])
    out.reason = NO_VALUE_IN_CLAIM
    out.claimed_display = ""
    return out
