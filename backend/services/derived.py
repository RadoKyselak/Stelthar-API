"""Computed checks: claims that no single published number answers, worked out
from the agency's whole series. Free, keyless, no model call.

A web search finds sentences other people wrote. These claims need the
numbers themselves, the full series and, for revisions, what the agency
first published:

  direction     "The economy shrank in Q1 2026", "The U.S. lost jobs in July"
  change since  "Prices have risen more than 25% since January 2021"
  record        "Unemployment is the highest in a decade", "lowest since 1969"
  first print   a figure that matched the first report and was revised later
  census count  "The 2020 Census counted 331.4 million people"
  debt measure  "Debt held by the public is $40 trillion" (it is $32.7T)

Every figure comes from FRED's public download (fredgraph.csv), its archive of
earlier releases (ALFRED, alfredgraph.csv with vintage_date), or Treasury's
Fiscal Data API. Each check either recognises the claim's wording exactly and
answers it, or returns None and the normal pipeline runs.
"""
import calendar
import csv
import inspect
import io
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional, Tuple

import httpx

from claims.verdict import (CONTRADICTED, HIGH, MEDIUM, MISLEADING, MOSTLY_ACCURATE, NO_VERDICT, SUPPORTED,
                            Verdict)
from config import logger
from evidence.cache import cached
from evidence.datapoint import (ANNUAL, MONTHLY, POINT_IN_TIME, QUARTERLY, Datapoint, Geography,
                                Period)
from evidence.excerpt import make as make_excerpt, row as ex_row
from evidence.units import INDEX, JOBS, PERCENT, PERSONS, USD, Quantity, humanize

_FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv"
_ALFRED = "https://alfred.stlouisfed.org/graph/alfredgraph.csv"
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December")
_MONTH_RE = "|".join(_MONTHS) + "|" + "|".join(m[:3] + r"\.?" for m in _MONTHS)
_BLS = ("U.S. Bureau of Labor Statistics", "BLS")
_BEA = ("U.S. Bureau of Economic Analysis", "BEA")


@dataclass(frozen=True)
class Series:
    sid: str
    freq: str        # "M" monthly, "Q" quarterly, "A" annual
    family: str
    title: str
    publisher: Tuple[str, str]
    units: str


UNRATE = Series("UNRATE", "M", PERCENT, "Unemployment rate", _BLS, "percent, seasonally adjusted")
PAYEMS = Series("PAYEMS", "M", JOBS, "Total nonfarm payroll employment", _BLS,
                "thousands of jobs, seasonally adjusted")
CPI_SA = Series("CPIAUCSL", "M", INDEX, "Consumer Price Index for All Urban Consumers (CPI-U)",
                _BLS, "index, 1982-84=100, seasonally adjusted")
CPI_NSA = Series("CUUR0000SA0", "M", INDEX, "Consumer Price Index for All Urban Consumers (CPI-U)",
                 _BLS, "index, 1982-84=100, not seasonally adjusted")
GDP = Series("A191RL1Q225SBEA", "Q", PERCENT, "Real gross domestic product, percent change", _BEA,
             "percent change at a seasonally adjusted annual rate")
GDP_ANNUAL = Series("A191RL1A225NBEA", "A", PERCENT, "Real gross domestic product, percent change",
                    _BEA, "percent change from the preceding year")
# GDP in dollars. Its level is restated back through the decades whenever BEA
# changes what counts as output (research spending was added in 2013), so a
# sentence written at the time is off by hundreds of billions today.
GDP_DOLLARS = Series("GDPA", "A", USD, "Gross domestic product", _BEA, "billions of dollars")


def fred_series(sid: str, title: str = "", units: str = "") -> Series:
    """Any FRED series, for the engine. Units are what the interpreter or the
    caller says; the figure itself always comes from FRED."""
    sid = re.sub(r"[^A-Z0-9_]", "", sid.upper())[:30]
    fam = PERCENT if re.search(r"percent|rate", units, re.I) else USD if re.search(r"dollar", units, re.I) \
        else INDEX
    return Series(sid, "M", fam, title or sid, ("Federal Reserve Bank of St. Louis (FRED)", "FRED"),
                  units or "as published by FRED")


# ------------------------------------------------------------------ downloads

async def _rows(s: Series, start: Optional[date] = None, end: Optional[date] = None,
                vintage: Optional[date] = None) -> List[Tuple[date, float]]:
    """[(observation date, value)] from FRED, or from ALFRED as published on
    `vintage`. A blank value (a month with no release) is skipped."""
    params = {"id": s.sid}
    if start:
        params["cosd"] = start.isoformat()
    if end:
        params["coed"] = end.isoformat()
    if vintage:
        params["vintage_date"] = vintage.isoformat()
    url = _ALFRED if vintage else _FRED

    async def load():
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as c:
            r = await c.get(url, params=params)
            r.raise_for_status()
        out = []
        for rec in csv.reader(io.StringIO(r.text)):
            if len(rec) < 2 or not re.match(r"\d{4}-\d{2}-\d{2}$", rec[0]):
                continue
            try:
                out.append([rec[0], float(rec[1])])
            except ValueError:
                continue
        return out

    key = "|".join(f"{k}={v}" for k, v in sorted(params.items()))
    try:
        got = await cached("derived_fred", key, 30 * 86400 if vintage else 6 * 3600, load)
    except httpx.HTTPError as e:
        logger.warning("FRED/ALFRED download failed for %s: %s", s.sid, e)
        return []
    return [(date.fromisoformat(d), v) for d, v in (got or [])]


async def _bls_monthly(series_id: str, start_year: int, end_year: int) -> List[Tuple[date, float]]:
    """A BLS series by month, from the BLS API in the 20-year pieces it allows.
    Used for the CPI-U as BLS headlines it (not seasonally adjusted), which
    FRED does not always serve."""
    from evidence.sources import bls as bls_source
    out = {}
    y = max(start_year, end_year - 60)
    while y <= end_year:
        from config import BLS_API_KEY
        hi = min(end_year, y + (19 if BLS_API_KEY else 9))  # keyless BLS serves 10 years
        for r in await bls_source._fetch_raw(series_id, y, hi):
            p = r.get("period", "")
            if re.fullmatch(r"M(0[1-9]|1[0-2])", p):
                try:
                    out[date(int(r["year"]), int(p[1:]), 1)] = float(r["value"])
                except (KeyError, ValueError):
                    continue
        y = hi + 1
    return sorted(out.items())


def _end_of(obs: date, freq: str) -> date:
    if freq == "A":
        return date(obs.year, 12, 31)
    if freq == "Q":
        m = obs.month + 2
        return date(obs.year, m, calendar.monthrange(obs.year, m)[1])
    return date(obs.year, obs.month, calendar.monthrange(obs.year, obs.month)[1])


async def first_release(s: Series, obs: date) -> Optional[Tuple[float, date]]:
    """The value as the agency first published it, and the archive date read.

    Jobs and unemployment come out about a week after the month ends, GDP's
    advance estimate about a month after the quarter. The first archive date
    that has the observation holds the first print; later revisions come a
    month (jobs) or two (GDP) after it."""
    # A year's first GDP figure comes with the fourth quarter's advance estimate.
    steps = (31, 40, 50, 60, 75) if s.freq in ("Q", "A") else (12, 25, 40)
    today = datetime.now(timezone.utc).date()
    for days in steps:
        vd = _end_of(obs, s.freq) + timedelta(days=days)
        if vd >= today:
            return None
        rows = await _rows(s, obs, obs, vintage=vd)
        hit = [v for d, v in rows if d == obs]
        if hit:
            return hit[0], vd
    return None


# ------------------------------------------------------------------ wording

def _num(s: str) -> float:
    return float(s.replace(",", ""))


def _when(d: date, freq: str) -> str:
    if freq == "A":
        return str(d.year)
    if freq == "Q":
        return f"Q{(d.month - 1) // 3 + 1} {d.year}"
    return f"{_MONTHS[d.month - 1]} {d.year}"


def _month_of(token: str) -> int:
    t = token.strip(". ").lower()[:3]
    return [m[:3].lower() for m in _MONTHS].index(t) + 1


_SINCE_RE = re.compile(rf"\bsince\s+(?:(?:the\s+)?(?:start|beginning)\s+of\s+)?(?:({_MONTH_RE})\s+)?((?:19|20)\d\d)\b",
                       re.I)
_QUARTER_RE = re.compile(r"\b(?:Q([1-4])|(first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter)"
                         r"(?:\s+of)?\s*,?\s*((?:19|20)\d\d)\b", re.I)
_ORD = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}
_MONTH_YEAR_RE = re.compile(rf"\b({_MONTH_RE})\s*,?\s*((?:19|20)\d\d)\b", re.I)


def _subject_period(text: str) -> Tuple[Optional[date], str]:
    """The month or quarter the claim is about, ignoring any "since ..." clause.
    (date of the first day, "M" or "Q"), or (None, "") when it names none."""
    body = _SINCE_RE.sub(" ", text)
    q = _QUARTER_RE.search(body)
    if q:
        n = int(q.group(1)) if q.group(1) else _ORD[q.group(2).lower()]
        return date(int(q.group(3)), 3 * n - 2, 1), "Q"
    m = _MONTH_YEAR_RE.search(body)
    if m:
        return date(int(m.group(2)), _month_of(m.group(1)), 1), "M"
    return None, ""


def _topic(text: str) -> str:
    low = text.lower()
    if re.search(r"\bunemploy|\bjobless rate\b", low):
        return "unemployment"
    if re.search(r"\binflation\b", low):
        return "inflation"
    if re.search(r"\b(consumer )?prices\b|\bcost of living\b|\bcpi\b", low):
        return "prices"
    if re.search(r"\b(jobs?|payrolls?)\b", low):
        return "jobs"
    if re.search(r"\b(economy|gdp|economic output)\b", low):
        return "gdp"
    return ""


def _datapoint(s: Series, d: date, value: float, raw: str, excerpt, *, metric: str,
               label: str = "", basis: str = "", vintage: Optional[date] = None) -> Datapoint:
    if s.freq == "A":
        period = Period(year=d.year, kind=ANNUAL, basis=basis)
    elif s.freq == "Q":
        period = Period(year=d.year, kind=QUARTERLY, quarter=(d.month - 1) // 3 + 1, basis=basis)
    else:
        period = Period(year=d.year, kind=MONTHLY, month=d.month, basis=basis)
    url = f"https://fred.stlouisfed.org/series/{s.sid}"
    source = "FRED"
    if vintage:
        url = f"https://alfred.stlouisfed.org/series?seid={s.sid}"
    if s.sid.startswith(("CUUR", "APU")):  # read from the BLS API itself
        url, source = f"https://data.bls.gov/timeseries/{s.sid}", "BLS"
    return Datapoint(
        quantity=Quantity(magnitude=value, family=s.family if s.family != INDEX else PERCENT, raw=raw),
        metric=metric, label=label or s.title, observed=period, geography=Geography.national(),
        source=source, source_url=url, series_id=s.sid,
        as_of=vintage.isoformat() if vintage else None, raw_value=raw,
        extra={"original_source": s.publisher[0], "publisher_short": s.publisher[1],
               "units": s.units, "excerpt": excerpt},
    )


def _verdict(outcome: str, headline: str, claimed: str, official: str, dps, caveats=None,
             comparator: str = "equals") -> Verdict:
    return Verdict(verdict=outcome, confidence=HIGH if not caveats else MEDIUM,
                   headline=headline, claimed_display=claimed, official_display=official,
                   evidence=list(dps), caveats=list(caveats or []), comparator=comparator)


# ------------------------------------------------------------------ direction

_SHRANK_RE = re.compile(r"\b(shr[au]nk|contract(?:ed|s)|declined|fell|shrinks|went into reverse|negative growth|"
                        r"growth (?:was |is )?negative)\b", re.I)
_GREW_RE = re.compile(r"\b(grew|expanded|grows|expands|positive growth|growth (?:was |is )?positive)\b", re.I)
# Words that make "the economy grew in 2023" a claim about how much, or why.
_HOW_MUCH = re.compile(r"\b(faster|slower|more|less|than|record|strong\w*|slow\w*|fast\w*|best|worst|most|least|because|"
                       r"under|since|between|from|by|until|before|after)\b", re.I)
_LOST_JOBS_RE = re.compile(r"\b(lost|shed|cut|eliminated|losing|shedding)\s+(?:\w+\s+)?jobs\b"
                          r"|\bjobs?\s+(?:fell|declined|dropped|shrank)\b"
                          r"|\bpayrolls?\s+(?:fell|declined|dropped|shrank|contracted)\b", re.I)
_ADDED_JOBS_RE = re.compile(r"\b(added|gained|created|adding|gaining|creating)\s+(?:\w+\s+)?jobs\b"
                            r"|\bpayrolls?\s+(?:rose|grew|increased|expanded)\b", re.I)
# A figure, with or without a unit after it. "Payrolls rose by 150,000" names
# no unit; it was taken for a claim about direction only, and "private
# payrolls rose by 150,000" came back Supported because total payrolls rose.
_ANY_NUMBER_RE = re.compile(r"\d[\d,.]*\s*(%|percent|million|billion|thousand|k\b)|\$\s*\d"
                            r"|(?<![\d,.])\d{1,3}(?:,\d{3})+(?![\d,])"
                            r"|(?<![\d,.])(?!(?:19|20)\d\d\b)\d{3,}\b", re.I)


_Q_PAIR = re.compile(r"\bQ([1-4])\s*(?:and|&|,)\s*Q([1-4])\s*(?:of|in)?\s*((?:19|20)\d\d)\b", re.I)
_Q_WORDS = r"first|second|third|fourth|1st|2nd|3rd|4th"
_Q_WORD_PAIR = re.compile(rf"\b({_Q_WORDS})\s+(?:and|&)\s+({_Q_WORDS})\s+quarters?\s+(?:of|in)\s+((?:19|20)\d\d)\b", re.I)
_HALF = re.compile(r"\b(?:(first|second|1st|2nd)\s+half|(first|last)\s+(?:two|2)\s+quarters)\s+(?:of|in)\s+((?:19|20)\d\d)\b",
                   re.I)


def _quarters(text: str) -> List[date]:
    """The quarters a claim names together: "Q1 and Q2 of 2022", "the first half of 2022"."""
    m = _Q_PAIR.search(text)
    if m:
        return [date(int(m.group(3)), 3 * int(q) - 2, 1) for q in (m.group(1), m.group(2))]
    m = _Q_WORD_PAIR.search(text)
    if m:
        return [date(int(m.group(3)), 3 * _ORD[q.lower()] - 2, 1) for q in (m.group(1), m.group(2))]
    m = _HALF.search(text)
    if m:
        early = (m.group(1) or m.group(2)).lower() in ("first", "1st")
        return [date(int(m.group(3)), mth, 1) for mth in ((1, 4) if early else (7, 10))]
    return []


async def _several_quarters(text: str, quarters: List[date]) -> Optional[Verdict]:
    """"GDP shrank in both Q1 and Q2 of 2022": each quarter, then all of them."""
    from claims import logic
    down = bool(_SHRANK_RE.search(text))
    if (not down and not _GREW_RE.search(text)) or re.search(r"\bor\b|\beither\b|\bnot\b|n['’]t\b", text, re.I):
        return None
    parts = [await op_direction("gdp", q, down) for q in quarters]
    if any(p is None for p in parts):
        return None
    outcome = logic.conjunction(p.verdict for p in parts)
    if outcome is None:
        return None
    revised = next((p.revision for p in parts if p.revision), None)
    out = _verdict(outcome, " ".join(p.headline.replace("Claim says the economy ", "The claim: the economy ", 1)
                                     for p in parts),
                   parts[0].claimed_display, "; ".join(p.official_display for p in parts),
                   [d for p in parts for d in p.evidence], [c for p in parts for c in p.caveats])
    if outcome == SUPPORTED and revised:
        out.revision = revised
    return out


async def _direction(text: str) -> Optional[Verdict]:
    """The economy shrank / grew in a quarter; the U.S. lost / added jobs in a
    month. No figure is claimed, only a sign, so no published sentence states
    it in the claim's terms; the series does."""
    if _ANY_NUMBER_RE.search(_SINCE_RE.sub(" ", _QUARTER_RE.sub(" ", _MONTH_YEAR_RE.sub(" ", text)))):
        return None  # it claims a figure: the normal check handles that
    topic = _topic(text)
    several = _quarters(text) if topic == "gdp" else []
    if len(several) >= 2:
        return await _several_quarters(text, several)
    obs, freq = _subject_period(text)
    if obs is None:
        years = re.findall(r"\b((?:19|20)\d\d)\b", text)
        if len(years) != 1 or topic not in ("gdp", "jobs") or _HOW_MUCH.search(text) \
                or re.search(r"\bmonth\b|\bquarter\b|\bhalf\b|\bfiscal\b", text, re.I):
            return None
        obs, freq = date(int(years[0]), 1, 1), "A"
    if topic == "jobs":
        # One industry's jobs, or private payrolls, are not total payrolls.
        from claims.parser import _PRIVATE_PAYROLLS_RE, _SECTOR_RE
        if _SECTOR_RE.search(text) or _PRIVATE_PAYROLLS_RE.search(text) or re.search(r"\bprivate[- ]sector\b", text, re.I):
            return None
    if topic == "gdp" and freq == "Q":
        down = bool(_SHRANK_RE.search(text))
        if not down and not _GREW_RE.search(text):
            return None
        return await op_direction("gdp", obs, down)
    if topic == "jobs" and freq in ("M", "A"):
        lost = bool(_LOST_JOBS_RE.search(text))
        if not lost and not _ADDED_JOBS_RE.search(text):
            return None
        return await (op_direction("jobs", obs, lost) if freq == "M" else _year_of_jobs(obs.year, lost))
    if topic == "gdp" and freq == "A":
        down = bool(_SHRANK_RE.search(text))
        if not down and not _GREW_RE.search(text):
            return None
        return await _year_of_gdp(obs.year, down)
    return None


async def _year_of_gdp(year: int, down: bool) -> Optional[Verdict]:
    """"The economy shrank in 2020": the sign of the year's real GDP growth."""
    rows = await _rows(GDP_ANNUAL, date(year, 1, 1), date(year, 1, 1))
    if not rows:
        return None
    obs, v = rows[0]
    quarters = [(d, q) for d, q in await _rows(GDP, date(year, 1, 1), date(year, 12, 31)) if q < 0]
    said = "shrank" if down else "grew"
    right = (v < 0) if down else (v > 0)
    dp = _datapoint(GDP_ANNUAL, obs, v, f"{v:.1f}",
                    make_excerpt([ex_row(f"{year}", f"{v:.1f}", cited=True)], units=GDP_ANNUAL.units),
                    metric="real_gdp_growth", basis="latest estimate")
    head = (f"BEA reports real GDP {'fell' if v < 0 else 'rose'} {abs(v):.1f}% in {year} from the year before: "
            f"over the year, the economy {'shrank' if v < 0 else 'grew'}.")
    caveats = []
    if quarters and v > 0:
        names = ", ".join(_when(d, "Q") for d, _ in quarters)
        caveats.append(f"It did shrink within the year: real GDP fell in {names}.")
    return _verdict(SUPPORTED if right else CONTRADICTED, head, said, f"{v:+.1f}%", [dp], caveats)


async def _year_of_jobs(year: int, lost: bool) -> Optional[Verdict]:
    """"The U.S. lost jobs in 2020": payrolls in December against the December before."""
    before, after = date(year - 1, 12, 1), date(year, 12, 1)
    vals = dict(await _rows(PAYEMS, before, after))
    if before not in vals or after not in vals:
        return None
    change = round(vals[after] - vals[before])
    right = change < 0 if lost else change > 0
    said = "lost jobs" if lost else "added jobs"
    dp = _datapoint(PAYEMS, after, change * 1000.0, f"{change:+,}",
                    make_excerpt([ex_row(_when(before, "M"), f"{vals[before]:,.0f}"),
                                  ex_row(_when(after, "M"), f"{vals[after]:,.0f}", cited=True)],
                                 units=PAYEMS.units, note=f"Change: {change:+,} thousand."),
                    metric="jobs_added", label="Change in total nonfarm payroll employment",
                    basis=f"December {year - 1} to December {year}")
    head = (f"BLS payrolls went from {vals[before]:,.0f}k in December {year - 1} to {vals[after]:,.0f}k in December "
            f"{year}, a change of {change:+,}k jobs.")
    return _verdict(SUPPORTED if right else CONTRADICTED, head, said, f"{change:+,}k jobs", [dp])


async def op_direction(topic: str, obs: date, down: bool) -> Optional[Verdict]:
    """Engine: did the measure fall (down=True) or rise in the period starting
    `obs`? "gdp" is the sign of real GDP growth that quarter; "jobs" the change
    in payrolls that month."""
    if topic == "gdp":
        rows = await _rows(GDP, obs, obs)
        if not rows:
            return None
        _, v = rows[0]
        said = "shrank" if down else "grew"
        right = (v < 0) if down else (v > 0)
        did = "shrank" if v < 0 else ("grew" if v > 0 else "was flat")
        first = await first_release(GDP, obs)
        when = _when(obs, "Q")
        shown = [ex_row(when, f"{v:.1f}", cited=True)]
        caveats = []
        if first and (first[0] < 0) != (v < 0):
            caveats.append(f"BEA's first estimate ({first[1]:%B %-d, %Y} archive) was {first[0]:+.1f}%, "
                           f"so the economy first looked like it {'shrank' if first[0] < 0 else 'grew'}.")
            shown.append(ex_row(f"{when}, first estimate", f"{first[0]:.1f}"))
        elif first and abs(first[0] - v) >= 0.1:
            shown.append(ex_row(f"{when}, first estimate", f"{first[0]:.1f}"))
        dp = _datapoint(GDP, obs, v, f"{v:.1f}", make_excerpt(shown, units=GDP.units),
                        metric="real_gdp_growth", basis="latest estimate")
        head = (f"Claim says the economy {said} in {when}. BEA reports real GDP "
                f"{'fell' if v < 0 else 'rose'} at a {abs(v):.1f}% annual rate: it {did}.")
        if not right and first and ((first[0] < 0) if down else (first[0] > 0)):
            # True on the figure BEA first published, and for as long as that stood.
            head = (f"Claim says the economy {said} in {when}. BEA first reported that real GDP "
                    f"{'fell' if first[0] < 0 else 'rose'} at a {abs(first[0]):.1f}% annual rate "
                    f"({first[1]:%B %-d, %Y} archive), which the claim matches. It has since revised that "
                    f"to {v:+.1f}%: on today's figures the economy {did}.")
            out = _verdict(SUPPORTED, head, said, f"{v:+.1f}%", [dp])
            out.confidence = MEDIUM
            out.revision = {"first": f"{first[0]:+.1f}%", "current": f"{v:+.1f}%", "period": when,
                            "archive": first[1].isoformat(), "measure": "Real GDP, percent change"}
            return out
        return _verdict(SUPPORTED if right else CONTRADICTED, head, said, f"{v:+.1f}%", [dp], caveats)

    if topic == "jobs":
        lost = down
        prev = date(obs.year - (obs.month == 1), (obs.month - 2) % 12 + 1, 1)
        rows = await _rows(PAYEMS, prev, obs)
        vals = {d: v for d, v in rows}
        if obs not in vals or prev not in vals:
            return None
        change = round(vals[obs] - vals[prev])
        right = change < 0 if lost else change > 0
        said = "lost jobs" if lost else "added jobs"
        when = _when(obs, "M")
        shown = [ex_row(_when(prev, "M"), f"{vals[prev]:,.0f}"),
                 ex_row(when, f"{vals[obs]:,.0f}", cited=True)]
        caveats = []
        f_now = await first_release(PAYEMS, obs)
        f_prev = None
        if f_now:
            rows_then = await _rows(PAYEMS, prev, prev, vintage=f_now[1])
            f_prev = rows_then[0][1] if rows_then else None
        if f_now and f_prev is not None:
            first_change = round(f_now[0] - f_prev)
            if first_change != change:
                caveats.append(f"First reported as {first_change:+,}k jobs "
                               f"({f_now[1]:%B %Y} archive); revised since to {change:+,}k.")
            if (first_change < 0) != (change < 0):
                caveats.append("The first report and the revised figure disagree on direction.")
        dp = _datapoint(PAYEMS, obs, change * 1000.0, f"{change:+,}",
                        make_excerpt(shown, units=PAYEMS.units,
                                     note=f"Change: {change:+,} thousand."),
                        metric="jobs_added", label="Change in total nonfarm payroll employment",
                        basis="change from the month before")
        head = (f"Claim says the U.S. {said} in {when}. BLS payrolls went from "
                f"{vals[prev]:,.0f}k to {vals[obs]:,.0f}k, a change of {change:+,}k jobs.")
        return _verdict(SUPPORTED if right else CONTRADICTED, head, said,
                        f"{change:+,}k jobs", [dp], caveats)
    return None


# ------------------------------------------------------------------ change since

_RISE_RE = re.compile(r"\b(risen|rose|rise|rising|up|increased|gone up|climbed|jumped|soared|grown)\b", re.I)
_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent\b)", re.I)


def _comparator(text: str) -> str:
    low = text.lower()
    if re.search(r"\b(more than|over|above|at least|upwards of|in excess of|nearly|almost)\b", low):
        return "less than" if re.search(r"\b(nearly|almost)\b", low) else "greater than"
    if re.search(r"\b(less than|under|below|at most|fewer than)\b", low):
        return "less than"
    return "equals"


async def _change_since(text: str) -> Optional[Verdict]:
    """"Prices have risen more than 25% since January 2021": the CPI-U index
    now against that month, which no agency headline states."""
    m = _SINCE_RE.search(text)
    if not m or _topic(text) not in ("prices", "inflation") or not _RISE_RE.search(text):
        return None
    if _priced_item(text) is not None:
        return None     # "egg prices": one item's price, not consumer prices overall
    pct = _PCT_RE.search(text)
    if not pct:
        return None
    if re.search(r"\b(a|per|each|every)\s+year\b|\bannual(ly)?\b|\byear[- ]over[- ]year\b", text, re.I):
        return None  # a yearly rate, not the total change
    base = date(int(m.group(2)), _month_of(m.group(1)) if m.group(1) else 1, 1)
    near = bool(re.search(r"\b(nearly|almost)\b", text, re.I))
    return await op_change_since("prices", base, float(pct.group(1)), _comparator(text), near)


async def op_change_since(topic: str, base: date, claimed: float, comp: str = "equals",
                          near: bool = False) -> Optional[Verdict]:
    """Engine: the percent change in a series from `base` to its latest value.
    "prices" is the CPI-U as BLS publishes it; "fred:<ID>" any monthly FRED series."""
    from evidence.sources import SourceUnavailable
    if topic == "prices":
        # The index BLS publishes and its CPI calculator uses: not seasonally
        # adjusted. FRED's adjusted copy only if BLS cannot be reached.
        series = CPI_NSA
        try:
            rows = await _bls_monthly("CUUR0000SA0", base.year, datetime.now(timezone.utc).year)
            rows = [r for r in rows if r[0] >= base]
        except SourceUnavailable:
            rows = []
        if len(rows) < 2 or rows[0][0] != base:
            series = CPI_SA
            rows = await _rows(CPI_SA, base)
        what, label = "prices", "Change in consumer prices (CPI-U)"
    elif topic.startswith("fred:"):
        series = fred_series(topic[5:])
        rows = await _rows(series, base)
        what, label = series.title, f"Change in {series.title}"
    else:
        return None
    if len(rows) < 2 or rows[0][0] != base:
        return None
    (d0, v0), (d1, v1) = rows[0], rows[-1]
    if v0 == 0:
        return None
    change = (v1 / v0 - 1) * 100
    if comp == "greater than":
        right = change > claimed
    elif comp == "less than":
        right = change < claimed and (not near or change >= claimed * 0.9)
    else:
        right = abs(change - claimed) <= max(0.5, abs(claimed) * 0.05)
    shown = [ex_row(_when(d0, "M"), f"{v0:,.3f}"), ex_row(_when(d1, "M"), f"{v1:,.3f}", cited=True)]
    dp = _datapoint(series, d1, change, f"{change:.1f}",
                    make_excerpt(shown, units=series.units,
                                 note=f"Change: {v1:,.3f} / {v0:,.3f} - 1 = {change:.1f}%."),
                    metric="price_change" if topic == "prices" else f"change:{series.sid}",
                    label=label, basis=f"{_when(d0, 'M')} to {_when(d1, 'M')}")
    dp = replace(dp, quantity=Quantity(magnitude=change, family=PERCENT, raw=f"{change:.1f}"))
    phrase = {"greater than": "more than ", "less than": "nearly " if near else "less than "}.get(comp, "")
    head = (f"Claim says {what} rose {phrase}{claimed:g}% since {_when(d0, 'M')}. "
            f"{'The CPI-U' if topic == 'prices' else series.sid} went from "
            f"{v0:,.3f} to {v1:,.3f} by {_when(d1, 'M')}: {'up' if change >= 0 else 'down'} "
            f"{abs(change):.1f}%.")
    outcome = SUPPORTED if right else CONTRADICTED
    if not right and comp == "equals" and abs(change - claimed) <= abs(claimed) * 0.15:
        outcome = MOSTLY_ACCURATE
    return _verdict(outcome, head, f"{phrase}{claimed:g}%", f"{change:.1f}%", [dp], comparator=comp)


# "Egg prices are up 50% from a year ago", "gas prices fell 10% since
# January 2025": one item's BLS average price, latest month against the
# month the claim counts from.
_YEAR_AGO_RE = re.compile(r"\b(?:since|from|over|in|compared (?:to|with))\s+(?:a year ago|last year|the (?:past|last) year|"
                          r"the (?:past|last) 12 months|this time last year)\b|\b(?:in|over) (?:a|one) year\b|"
                          r"\byear[- ]over[- ]year\b", re.I)
_FALL_RE = re.compile(r"\b(down|fell|fallen|dropped|declined|decreased|lower|cheaper|plunged|tumbled)\b", re.I)


def _priced_item(text: str):
    """The one item whose BLS average price a claim names ("egg prices"), or None."""
    from claims.metrics import match_metrics
    items = [m for m in match_metrics(text) if (m.series_id or "").startswith("APU")]
    return items[0] if items else None


async def _item_change(text: str, parsed=None) -> Optional[Verdict]:
    spec = _priced_item(text)
    if spec is None:
        return None
    pct = _PCT_RE.search(text)
    if not pct:
        return None
    fell = bool(_FALL_RE.search(text))
    if not fell and not _RISE_RE.search(text):
        return None
    since = _SINCE_RE.search(text)
    year_ago = _YEAR_AGO_RE.search(text)
    if not since and not year_ago:
        return None
    now = datetime.now(timezone.utc).date()
    rows = await _bls_monthly(spec.series_id, (int(since.group(2)) if since else now.year - 2), now.year)
    if len(rows) < 13:
        return None
    d1, v1 = rows[-1]
    if since:
        base = date(int(since.group(2)), _month_of(since.group(1)) if since.group(1) else 1, 1)
        older = [r for r in rows if r[0] == base]
        how = f"since {_when(base, 'M')}"
    else:
        base = date(d1.year - 1, d1.month, 1)
        # A month BLS did not publish (October 2025, in the shutdown): the
        # nearest earlier month, up to two back, named in the answer.
        floor = date(base.year - (1 if base.month <= 2 else 0), (base.month - 3) % 12 + 1, 1)
        older = [r for r in rows if floor <= r[0] <= base][-1:]
        how = "over the past year"
    if not older or older[0][1] == 0:
        return None
    d0, v0 = older[0]
    change = (v1 / v0 - 1) * 100
    claimed = float(pct.group(1)) * (-1 if fell else 1)
    # "over the past year" names the period; it is not "over 20%".
    comp = _comparator(_YEAR_AGO_RE.sub(" ", _SINCE_RE.sub(" ", text)))
    if fell and comp != "equals":
        comp = {"greater than": "less than", "less than": "greater than"}[comp]   # "down more than 10%"
    if comp == "greater than":
        right = change > claimed
    elif comp == "less than":
        right = change < claimed
    else:
        right = abs(change - claimed) <= max(1.0, abs(claimed) * 0.05)
    item = spec.label[0].lower() + spec.label[1:]
    series = Series(spec.series_id, "M", USD, spec.label, _BLS, "dollars, U.S. city average")
    shown = [ex_row(_when(d0, "M"), f"${v0:,.3f}"), ex_row(_when(d1, "M"), f"${v1:,.3f}", cited=True)]
    dp = _datapoint(series, d1, change, f"{change:.1f}",
                    make_excerpt(shown, units=series.units,
                                 note=f"Change: {v1:,.3f} / {v0:,.3f} - 1 = {change:.1f}%."),
                    metric=f"change:{spec.series_id}", label=f"Change in the {item}",
                    basis=f"{_when(d0, 'M')} to {_when(d1, 'M')}")
    dp = replace(dp, quantity=Quantity(magnitude=change, family=PERCENT, raw=f"{change:.1f}"))
    from services import charts
    dp.extra["chart"] = charts.trend(
        rows, spec.label, USD, "BLS", last=40,
        marks=[(d0, f"{d0:%b %Y} \u00b7 ${v0:,.2f}", "dot"), (d1, f"{d1:%b %Y} \u00b7 ${v1:,.2f}", "mark")],
        delta=(f"{'+' if change >= 0 else '\u2212'}{abs(change):.1f}%",
               f"the claim said {'\u2212' if fell else '+'}{abs(float(pct.group(1))):g}%"))
    bound = {"greater than": "more than ", "less than": "less than "}.get(comp, "")
    if fell and bound:
        bound = {"more than ": "less than ", "less than ": "more than "}[bound]   # back to the claim's words
    said = f"{'down' if fell else 'up'} {bound}{abs(claimed):g}%"
    head = (f"Claim says {said} {how}. BLS's {item} went from ${v0:,.2f} in {_when(d0, 'M')} to "
            f"${v1:,.2f} in {_when(d1, 'M')}: {'up' if change >= 0 else 'down'} {abs(change):.1f}%.")
    outcome = SUPPORTED if right else CONTRADICTED
    if not right and comp == "equals" and abs(change - claimed) <= abs(claimed) * 0.15 \
            and (change >= 0) == (claimed >= 0):
        outcome = MOSTLY_ACCURATE
    return _verdict(outcome, head, said, f"{change:+.1f}%", [dp], comparator=comp)


# "Biden created 15 million jobs", "16 million jobs were added under Biden":
# the change in nonfarm payrolls from the month a term began to the month it
# ended (or the newest month, for a sitting president).
_TERM = {"biden": ((2021, 2025),), "obama": ((2009, 2017),), "bush": ((2001, 2009),), "clinton": ((1993, 2001),),
         "reagan": ((1981, 1989),), "trump": ((2017, 2021), (2025, None))}
_JOBS_BY = re.compile(
    r"\b(?P<who>biden|trump|obama|bush|clinton|reagan)\b[^.;]{0,60}?\b(?P<verb>created|added|gained|lost|"
    r"produced|generated)\s+(?P<hedge>about|nearly|almost|roughly|around|more than|over|at least|fewer than|"
    r"less than|under)?\s*(?P<n>\d[\d,.]*)\s*(?P<scale>million|thousand|k|m)?\s+(?:new\s+|net\s+)?jobs\b"
    r"|\b(?P<hedge2>about|nearly|almost|roughly|around|more than|over|at least|fewer than|less than|under)?\s*"
    r"(?P<n2>\d[\d,.]*)\s*(?P<scale2>million|thousand|k|m)?\s+(?:new\s+|net\s+)?jobs\s+(?:were\s+|was\s+)?"
    r"(?P<verb2>created|added|gained|lost)\s+(?:under|during|by)\s+(?:president\s+)?"
    r"(?P<who2>biden|trump|obama|bush|clinton|reagan)\b", re.I)


# "the Tax Cuts and Jobs Act" is a law, not a count of jobs.
_JOBS_ASKED = re.compile(r"\bjobs\b(?!\s+(?:act|bill|law|plan)\b).{0,40}?\b(?:under|during|by)\s+(?:president\s+)?"
                         r"(biden|trump|obama|bush|clinton|reagan)\b"
                         r"|\b(biden|trump|obama|bush|clinton|reagan)\b.{0,30}?\b(?:creat|add)\w*\b.{0,20}?"
                         r"\bjobs\b(?!\s+(?:act|bill|law|plan)\b)", re.I)


async def _jobs_in_term(text: str) -> Optional[Verdict]:
    m = _JOBS_BY.search(text)
    asked = None if m else _JOBS_ASKED.search(text)
    if asked and not re.search(r"\d", text) and not re.search(r"\bsign(?:ed|s)?\b|\bveto|\bvot(?:e|ed|es)\b|\bpass(?:ed|es)?\b", text, re.I):
        return await _jobs_asked((asked.group(1) or asked.group(2)).lower())
    if not m or re.search(r"\b(?:19|20)\d\d\b|\bsince\b|\bmonth\b|\bquarter\b|\blast year\b|\bthis year\b",
                          text, re.I):
        return None             # a period is named: the ordinary jobs check reads it
    who = (m.group("who") or m.group("who2")).lower()
    verb = (m.group("verb") or m.group("verb2")).lower()
    hedge = (m.group("hedge") or m.group("hedge2") or "").lower()
    scale = (m.group("scale") or m.group("scale2") or "").lower()
    try:
        n = float((m.group("n") or m.group("n2")).replace(",", ""))
    except ValueError:
        return None
    claimed = n * {"million": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}.get(scale, 1.0)
    if verb == "lost":
        claimed = -claimed
    if abs(claimed) < 1e5:
        return None
    best = None
    for start_year, end_year in _TERM[who]:
        start = date(start_year, 1, 1)
        # Four years either side as well, so the term can be seen in its setting.
        wide = await _rows(PAYEMS, date(start_year - 4, 1, 1), date(end_year + 4, 1, 31) if end_year else None)
        rows = [r for r in wide if r[0] >= start and (end_year is None or r[0] <= date(end_year, 1, 31))]
        if len(rows) < 2 or rows[0][0] != start:
            continue
        (d0, v0), (d1, v1) = rows[0], rows[-1]
        change = (v1 - v0) * 1000.0
        if best is None or abs(change - claimed) < abs(best[0] - claimed):
            best = (change, d0, v0, d1, v1, end_year is None, wide)
    if best is None:
        return None
    change, d0, v0, d1, v1, sitting, wide = best
    comp = "greater than" if hedge in ("more than", "over", "at least") else \
        "less than" if hedge in ("fewer than", "less than", "under", "nearly", "almost") else "equals"
    rel = abs(change - claimed) / max(abs(change), 1.0)
    if comp == "greater than":
        right, close = change > claimed, False
    elif comp == "less than":
        right, close = change < claimed and (hedge not in ("nearly", "almost") or change >= claimed * 0.9), False
    else:
        digits = (m.group("n") or m.group("n2")).replace(",", "")
        decimals = len(digits.split(".")[1]) if "." in digits else 0
        step = {"million": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}.get(scale, 1.0) * 10 ** (-decimals)
        right = rel <= 0.05 or abs(change - claimed) <= step / 2
        close = not right and rel <= 0.15
    shown = [ex_row(_when(d0, "M"), f"{v0:,.0f} thousand"), ex_row(_when(d1, "M"), f"{v1:,.0f} thousand", cited=True)]
    dp = _datapoint(PAYEMS, d1, change, f"{change:+,.0f}",
                    make_excerpt(shown, units=PAYEMS.units,
                                 note=f"Change: {v1:,.0f} - {v0:,.0f} = {v1 - v0:+,.0f} thousand jobs."),
                    metric="jobs_in_term", label=f"Change in nonfarm payrolls, {_when(d0, 'M')} to {_when(d1, 'M')}",
                    basis=f"{_when(d0, 'M')} to {_when(d1, 'M')}")
    name = who.capitalize()
    official = humanize(abs(change), JOBS)
    from services import charts
    dp.extra["chart"] = charts.trend(
        [(d, v * 1000.0) for d, v in wide], "Jobs on nonfarm payrolls", JOBS, "BLS", last=240, shade=(d0, d1),
        marks=[(d0, f"{d0:%b %Y} \u00b7 {v0 / 1000:.1f}M", "dot"), (d1, f"{d1:%b %Y} \u00b7 {v1 / 1000:.1f}M", "dot")],
        delta=(f"{'+' if change >= 0 else '\u2212'}{abs(change) / 1e6:.1f} million", f"jobs on payrolls {'so far in' if sitting else 'over'} the term"))
    head = (f"Nonfarm payrolls {'rose' if change >= 0 else 'fell'} by {official} from {_when(d0, 'M')} to "
            f"{_when(d1, 'M')}, {'so far in' if sitting else 'over'} {name}'s term. "
            f"The claim says {humanize(abs(claimed), JOBS)} {'lost' if claimed < 0 else 'added'}.")
    outcome = SUPPORTED if right else MOSTLY_ACCURATE if close else CONTRADICTED
    caveats = ["This is the change in payroll employment during the term, which is what such claims count. "
               "It does not show what caused it."]
    if who == "trump":
        caveats.append("Trump has served two terms; the one whose figure is nearer the claim is shown.")
    return _verdict(outcome, head, humanize(abs(claimed), JOBS), official, [dp], caveats, comparator=comp)


async def _jobs_asked(who: str) -> Optional[Verdict]:
    """"How many jobs were added under Biden": the figure, with no claim to judge."""
    from claims.verdict import NO_VALUE_IN_CLAIM
    from services import charts
    start_year, end_year = _TERM[who][-1]
    start = date(start_year, 1, 1)
    wide = await _rows(PAYEMS, date(start_year - 4, 1, 1), date(end_year + 4, 1, 31) if end_year else None)
    rows = [r for r in wide if r[0] >= start and (end_year is None or r[0] <= date(end_year, 1, 31))]
    if len(rows) < 2 or rows[0][0] != start:
        return None
    (d0, v0), (d1, v1) = rows[0], rows[-1]
    change = (v1 - v0) * 1000.0
    official = humanize(abs(change), JOBS)
    shown = [ex_row(_when(d0, "M"), f"{v0:,.0f} thousand"), ex_row(_when(d1, "M"), f"{v1:,.0f} thousand", cited=True)]
    dp = _datapoint(PAYEMS, d1, change, f"{change:+,.0f}",
                    make_excerpt(shown, units=PAYEMS.units, note=f"Change: {v1:,.0f} - {v0:,.0f} = {v1 - v0:+,.0f} thousand jobs."),
                    metric="jobs_in_term", label=f"Change in nonfarm payrolls, {_when(d0, 'M')} to {_when(d1, 'M')}",
                    basis=f"{_when(d0, 'M')} to {_when(d1, 'M')}")
    dp.extra["chart"] = charts.trend(
        [(d, v * 1000.0) for d, v in wide], "Jobs on nonfarm payrolls", JOBS, "BLS", last=240, shade=(d0, d1),
        marks=[(d0, f"{d0:%b %Y} \u00b7 {v0 / 1000:.1f}M", "dot"), (d1, f"{d1:%b %Y} \u00b7 {v1 / 1000:.1f}M", "dot")],
        delta=(f"{'+' if change >= 0 else '\u2212'}{abs(change) / 1e6:.1f} million", "jobs on payrolls " + ("so far in" if end_year is None else "over") + " the term"))
    head = (f"Nonfarm payrolls {'rose' if change >= 0 else 'fell'} by {official} from {_when(d0, 'M')} to {_when(d1, 'M')}, "
            f"{'so far in' if end_year is None else 'over'} {who.capitalize()}'s {'second ' if who == 'trump' else ''}term.")
    out = _verdict(NO_VERDICT, head, "", official, [dp],
                   ["This is the change in payroll employment during the term. It does not show what caused it."])
    out.reason = NO_VALUE_IN_CLAIM
    return out


# ------------------------------------------------------------------ records

_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30,
          "forty": 40, "fifty": 50}
_RECORD_RE = re.compile(
    r"\b(highest|lowest|biggest|largest|smallest|worst|best)\b[^.]*?\b(?:"
    r"in\s+(?:(?:more\s+than|over|nearly|almost)\s+)?(?P<n>\d+|a|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"fifteen|twenty|thirty|forty|fifty)\s+(?P<unit>decades?|years?)"
    r"|since\s+(?P<since>(?:19|20)\d\d))\b"
    r"|\b(?P<n2>\d+|two|three|four|five|ten|twenty|thirty|forty|fifty)[- ]year\s+(?P<hl>high|low)\b",
    re.I)


async def _record(text: str) -> Optional[Verdict]:
    """"The highest in a decade", "the lowest since 1969", "a 40-year high", for
    unemployment and inflation: the claim's month against every month in the
    window, current and as first published."""
    m = _RECORD_RE.search(text)
    topic = _topic(text)
    if not m or topic not in ("unemployment", "inflation"):
        return None
    word = (m.group(1) or m.group("hl") or "").lower()
    high = word in ("highest", "biggest", "largest", "high") or (
        word == "worst" and topic in ("unemployment", "inflation"))
    if word == "best":
        high = False
    obs, freq = _subject_period(_RECORD_RE.sub(" ", text))
    if freq == "Q":
        return None
    # Window start.
    if m.group("since"):
        since_year = int(m.group("since"))
        span = None
    else:
        raw = (m.group("n") or m.group("n2")).lower()
        n = int(raw) if raw.isdigit() else _WORDS[raw]
        if (m.group("unit") or "").lower().startswith("decade"):
            n *= 10
        span, since_year = n, None
    return await op_record(topic, obs, high, span, since_year)


async def op_record(topic: str, obs: Optional[date], high: bool, span: Optional[int],
                    since_year: Optional[int]) -> Optional[Verdict]:
    """Engine: was the value in month `obs` (latest when None) the highest (or
    lowest) in `span` years, or since `since_year`? "unemployment",
    "inflation" (CPI-U, 12-month change) or "fred:<ID>" (any monthly series)."""
    if topic == "unemployment":
        rows = await _rows(UNRATE)
        series, metric, fmt = UNRATE, "unemployment_rate", "{:.1f}"
    elif topic.startswith("fred:"):
        series = fred_series(topic[5:])
        rows = await _rows(series)
        metric, fmt = f"fred:{series.sid}", "{:,.3g}"
    elif topic == "inflation":
        now = datetime.now(timezone.utc).year
        first = (since_year if span is None else now - span - 1) - 1
        idx = await _bls_monthly("CUUR0000SA0", first, now)
        by = {d: v for d, v in idx}
        rows = [(d, round((v / by[date(d.year - 1, d.month, 1)] - 1) * 100, 1))
                for d, v in idx if date(d.year - 1, d.month, 1) in by]
        series, metric, fmt = replace(CPI_NSA, family=PERCENT, units="percent change from a year earlier"), \
            "inflation_rate", "{:.1f}"
    else:
        return None
    if not rows:
        return None
    unit = "%" if series.family == PERCENT else ""

    def fv(x: float) -> str:
        return fmt.format(x) + unit
    vals = dict(rows)
    if obs is None:
        obs = rows[-1][0]
    if obs not in vals:
        return None
    value = vals[obs]
    if span is not None:
        start = date(obs.year - span, obs.month, 1)
        window = [(d, v) for d, v in rows if start <= d < obs]
        span_text = f"the {span} years before"
        no_month = f"no month in the {span} years before"
    else:
        window = [(d, v) for d, v in rows if d.year > since_year and d < obs]
        span_text = f"since {since_year}"
        no_month = f"no month since {since_year}"
    if not window:
        return None
    beat = [(d, v) for d, v in window if (v >= value if high else v <= value)]
    right = not beat

    caveats = []
    first = None
    if topic == "unemployment" and not right:
        first = await first_release(UNRATE, obs)
        if first:
            fbeat = [(d, v) for d, v in window if (v >= first[0] if high else v <= first[0])]
            if not fbeat:
                caveats.append(f"True as first reported: BLS published {fv(first[0])} for "
                               f"{_when(obs, 'M')} ({first[1]:%B %-d, %Y} archive), since revised to "
                               f"{fv(value)}.")
                right = True
    best = (max if high else min)(window, key=lambda r: r[1])
    shown = [ex_row(_when(obs, "M"), fmt.format(value), cited=True),
             ex_row(f"{'Highest' if high else 'Lowest'}, {span_text}: {_when(best[0], 'M')}",
                    fmt.format(best[1]))]
    if first:
        shown.insert(1, ex_row(f"{_when(obs, 'M')}, first published", fmt.format(first[0])))
    dp = _datapoint(series, obs, value, fmt.format(value),
                    make_excerpt(shown, units=series.units), metric=metric,
                    label=("Unemployment rate" if topic == "unemployment"
                           else "Inflation (CPI-U, change from a year earlier)" if topic == "inflation"
                           else series.title))
    what = {"unemployment": "unemployment", "inflation": "inflation"}.get(topic, series.title)
    kind = "highest" if high else "lowest"
    window_text = f"in {span} years" if span else f"since {since_year}"
    if right and not caveats:
        head = (f"{what.title()} was {fv(value)} in {_when(obs, 'M')}; {no_month} "
                f"was as {'high' if high else 'low'} "
                f"({'highest' if high else 'lowest'}: {fv(best[1])} in {_when(best[0], 'M')}).")
    elif right:
        head = (f"{what.title()} was first published at {fv(first[0])} for {_when(obs, 'M')}, "
                f"the {kind} {window_text}; it is now {fv(value)}.")
    else:
        d, v = (max if high else min)(beat, key=lambda r: r[1])
        head = (f"Claim says {what} was the {kind} {window_text}. It was {fv(value)} in "
                f"{_when(obs, 'M')}, but it was {fv(v)} in {_when(d, 'M')}.")
    return _verdict(SUPPORTED if right else CONTRADICTED, head, f"{kind} {window_text}",
                    f"{fv(value)} ({_when(obs, 'M')})", [dp], caveats)


async def record_aside(text: str) -> Optional[Verdict]:
    """The record part of a claim that also states a figure ("fell to 3.4% in
    January 2023, the lowest since 1969"), checked on its own."""
    if not _RECORD_RE.search(text):
        return None
    try:
        return await _record(text)
    except Exception:  # noqa: BLE001 — an aside never breaks the main check
        logger.exception("Record aside failed for %r", text[:120])
        return None


# ------------------------------------------------------------------ first print

# By metric, then by how often the figure is published.
_FIRST_PRINT = {
    "unemployment_rate": {"M": UNRATE},
    "real_gdp_growth": {"Q": GDP, "A": GDP_ANNUAL},
    # The jobs report's count for a month is revised in each of the next two
    # reports, often by more than the count itself. A story written on the day
    # quotes the first one.
    "jobs_added": {"M": PAYEMS},
    "gdp": {"A": GDP_DOLLARS},
}


async def _as_published(metric: str, s: Series, obs: date, vd: date) -> Optional[float]:
    """The figure for `obs` as the archive of `vd` has it. For jobs added that
    is a difference: the month's level less the month before's, both read
    from the same archive, since both are revised together."""
    rows = await _rows(s, obs, obs, vintage=vd)
    hit = [v for d, v in rows if d == obs]
    if not hit:
        return None
    if metric == "gdp":
        return hit[0] * 1e9                                   # the series is in billions
    if metric != "jobs_added":
        return hit[0]
    prev = date(obs.year - (obs.month == 1), (obs.month - 2) % 12 + 1, 1)
    before = await _rows(s, prev, prev, vintage=vd)
    if not before:
        return None
    return round(hit[0] - before[0][1]) * 1000.0          # the series is in thousands


# Days after the first release at which the next ones are in the archive: the
# jobs report revises a month in each of the next two reports, and GDP gets a
# second and a third estimate a month apart.
_LATER_RELEASES = (0, 35, 70)


async def first_print_match(parsed, v: Verdict) -> Optional[Verdict]:
    """A near miss or a contradiction that matches what the agency published
    at the time. Claims quote the release they read; BLS and BEA revise later.
    Returns the claim judged against that release, with the revision named.
    The first release is tried, then the two that followed it."""
    spec = parsed.metric
    by_freq = _FIRST_PRINT.get(spec.metric if spec else "")
    if not by_freq or not v.evidence or parsed.claimed_value is None:
        return None
    if parsed.geography is not None and parsed.geography.level != "nation":
        return None
    dp = v.evidence[0]
    obs_p = dp.observed
    if not obs_p.year:
        return None
    if obs_p.month and "M" in by_freq:
        s, obs = by_freq["M"], date(obs_p.year, obs_p.month, 1)
    elif obs_p.quarter and "Q" in by_freq:
        s, obs = by_freq["Q"], date(obs_p.year, 3 * obs_p.quarter - 2, 1)
    elif not obs_p.month and not obs_p.quarter and "A" in by_freq:
        s, obs = by_freq["A"], date(obs_p.year, 1, 1)
    else:
        return None
    first = await first_release(s, obs)
    if not first:
        return None
    jobs = spec.metric == "jobs_added"
    now = dp.quantity.magnitude
    claimed = parsed.claimed_value.magnitude
    tol = parsed.claimed_value.tolerance() or (500.0 if jobs else 0.05)
    if spec.metric == "gdp":
        # A level in the trillions is quoted to a tenth of a trillion at best.
        # Never more than 2% of it: a hedge ("about $20 trillion") does not make a
        # figure a trillion off a match for an old release.
        tol = min(max(tol, 0.005 * abs(now)), 0.02 * abs(now))
    today = datetime.now(timezone.utc).date()

    dollars = dp.quantity.family == USD

    def shown(x: float) -> str:
        if jobs:
            return f"{x:+,.0f}"
        return humanize(x, USD) if dollars else f"{x:g}%"

    for later in _LATER_RELEASES:
        vd = first[1] + timedelta(days=later)
        if vd >= today:
            break
        value = await _as_published(spec.metric, s, obs, vd)
        if value is None or abs(value - now) < 1e-6 or abs(value - claimed) > tol + 1e-6:
            continue
        when = _when(obs, s.freq)
        what = f"The change in payrolls for {when}" if jobs else f"{dp.label} for {when}"
        note = (f"{what} was {'first ' if later == 0 else ''}published as {shown(value)} "
                f"({vd:%B %-d, %Y} archive), which the claim matches; it has since been revised to "
                f"{shown(now)}.")
        return replace(v, verdict=SUPPORTED, confidence=MEDIUM,
                       headline=f"{v.headline.split(': close')[0].rstrip('.')}. {note}",
                       revision={"first": shown(value), "current": shown(now), "period": when,
                                 "archive": vd.isoformat(), "measure": dp.label})
    return None


# ------------------------------------------------------------------ fixed facts

# Decennial census resident population of the United States, as counted.
_DECENNIAL = {2020: 331_449_281, 2010: 308_745_538, 2000: 281_421_906}
_DECENNIAL_RE = re.compile(r"\b(2020|2010|2000)\s+(?:decennial\s+)?census\b|\bcensus\s+(?:of|in)\s+(2020|2010|2000)\b",
                           re.I)


def _census_count(text: str, parsed) -> Optional[Verdict]:
    m = _DECENNIAL_RE.search(text)
    if not m or parsed.claimed_value is None or parsed.claimed_value.family not in (PERSONS, "unknown"):
        return None
    if parsed.geography is not None and parsed.geography.level != "nation":
        return None
    if not re.search(r"\b(counted|population|people|residents|americans|enumerated)\b", text, re.I):
        return None
    year = int(m.group(1) or m.group(2))
    count = _DECENNIAL[year]
    from claims.verdict import assess
    dp = Datapoint(
        quantity=Quantity(magnitude=float(count), family=PERSONS, raw=f"{count:,}"),
        metric="population", label="Resident population of the United States",
        observed=Period(year=year, kind=POINT_IN_TIME, basis=f"{year} Census, April 1, {year}",
                        record_date=f"{year}-04-01"),
        geography=Geography.national(), source="CENSUS",
        source_url=f"https://www.census.gov/programs-surveys/decennial-census/decade.{year}.html",
        raw_value=str(count),
        extra={"excerpt": make_excerpt([ex_row(f"{year} Census, resident population", f"{count:,}",
                                               cited=True)], units="persons")},
    )
    pc = replace(parsed, year=year, month=None)
    return assess(pc, [dp])


async def _debt_held_by_public(text: str, parsed) -> Optional[Verdict]:
    """"Debt held by the public" is a part of the debt ($32.7T in October 2026),
    not the $40T total that the headline figure is."""
    if not re.search(r"\bheld by the public\b|\bpublicly held\b|\bpublic(?:ly)?[- ]held\b", text, re.I):
        return None
    if parsed.claimed_value is None or parsed.claimed_value.family not in (USD, "unknown"):
        return None
    from config import TREASURY_FISCAL_BASE_URL
    from claims.verdict import assess
    params = {"fields": "record_date,debt_held_public_amt,intragov_hold_amt,tot_pub_debt_out_amt",
              "sort": "-record_date", "page[size]": "1", "format": "json"}
    if parsed.year:
        params["filter"] = f"record_date:lte:{parsed.year}-12-31"

    async def load():
        async with httpx.AsyncClient(timeout=15.0) as c:
            r = await c.get(f"{TREASURY_FISCAL_BASE_URL}/v2/accounting/od/debt_to_penny", params=params)
            r.raise_for_status()
            return r.json().get("data") or []
    try:
        rows = await cached("derived_debt_public", str(parsed.year), 6 * 3600, load)
    except httpx.HTTPError as e:
        logger.warning("Treasury debt held by the public failed: %s", e)
        return None
    if not rows:
        return None
    r0 = rows[0]
    public, total = float(r0["debt_held_public_amt"]), float(r0["tot_pub_debt_out_amt"])
    d = r0["record_date"]
    dp = Datapoint(
        quantity=Quantity(magnitude=public, family=USD, raw=r0["debt_held_public_amt"]),
        metric="national_debt", label="Debt held by the public",
        observed=Period(year=int(d[:4]), kind=POINT_IN_TIME, basis="Debt to the Penny", record_date=d),
        geography=Geography.national(), source="TREASURY",
        source_url="https://fiscaldata.treasury.gov/datasets/debt-to-the-penny/",
        raw_value=r0["debt_held_public_amt"],
        extra={"excerpt": make_excerpt([
            ex_row("Debt held by the public", f"{public:,.2f}", cited=True),
            ex_row("Intragovernmental holdings", f"{float(r0['intragov_hold_amt']):,.2f}"),
            ex_row("Total public debt outstanding", f"{total:,.2f}")], units="dollars",
            note=f"Record date {d}.")},
    )
    pc = replace(parsed, year=None, month=None)
    v = assess(pc, [dp])
    claimed = parsed.claimed_value.magnitude
    if v.verdict != SUPPORTED and abs(claimed - total) <= max(abs(total) * 0.03, 5e11):
        note = (f"{humanize(claimed, USD)} is the total debt ({humanize(total, USD)}), which includes "
                f"debt the government owes its own trust funds; debt held by the public is "
                f"{humanize(public, USD)}.")
        v = replace(v, verdict=MISLEADING, headline=f"{v.headline} {note}", caveats=v.caveats + [note])
    return v


# ------------------------------------------------------------------ took office

_TOOK_OFFICE = {"biden": (2021, 1, "January 20, 2021"), "obama": (2009, 1, "January 20, 2009")}
_OFFICE_RE = re.compile(
    r"\b(Biden|Obama|Trump)\b(?=[^.]*\b(inherited|took office|came (?:in|into office)|"
    r"was (?:sworn in|inaugurated)|first day|day one|entered office)\b)", re.I)


def took_office(text: str) -> Tuple[str, str]:
    """"Biden inherited 9% inflation when he took office" names a month without
    saying it: January 2021. Returns (the text with the month written in, a
    caveat), or the text unchanged when no month can be pinned down (Trump took
    office twice; the claim must say which)."""
    if _MONTH_YEAR_RE.search(text) or re.search(r"\b(19|20)\d\d\b", text):
        return text, ""
    m = _OFFICE_RE.search(text)
    if not m:
        return text, ""
    who = m.group(1).lower()
    if who not in _TOOK_OFFICE:
        return text, ""
    y, mo, day = _TOOK_OFFICE[who]
    note = (f"{m.group(1).title()} took office on {day}; this checks {_MONTHS[mo - 1]} {y}, "
            f"the month he took office.")
    since = re.compile(rf"\bsince\s+(?:President\s+)?{m.group(1)}\s+(?:took office|came into office|"
                       rf"was (?:sworn in|inaugurated)|entered office)\b", re.I)
    if since.search(text):
        return since.sub(f"since {_MONTHS[mo - 1]} {y}", text), note
    out = re.sub(r"\s*\bwhen (?:he|she) (?:took office|came into office|was sworn in)\b", "", text,
                 flags=re.I).rstrip(" .") + f" in {_MONTHS[mo - 1]} {y}."
    return out, note


# (year, month) each presidency began and ended.
_PRESIDENCIES = {
    "truman": (((1945, 4), (1953, 1)),), "eisenhower": (((1953, 1), (1961, 1)),), "kennedy": (((1961, 1), (1963, 11)),),
    "johnson": (((1963, 11), (1969, 1)),), "nixon": (((1969, 1), (1974, 8)),), "ford": (((1974, 8), (1977, 1)),),
    "carter": (((1977, 1), (1981, 1)),), "reagan": (((1981, 1), (1989, 1)),), "clinton": (((1993, 1), (2001, 1)),),
    "obama": (((2009, 1), (2017, 1)),), "biden": (((2021, 1), (2025, 1)),),
    "trump": (((2017, 1), (2021, 1)), ((2025, 1), None))}
_THAT_DAY = re.compile(
    r"\b(?:(?:in|on|during|for|as of|at)\s+)?(?:the\s+(?P<unit>month|day|moment|time|year)\s+(?:that\s+|when\s+)?|(?:right\s+|back\s+)?when\s+)"
    r"(?:president\s+)?(?:(?:barack|donald|joe|joseph|bill|ronald|jimmy|gerald|richard|lyndon|john|jack|harry|dwight)\s+(?:[a-z]\.?\s+)?)?"
    r"(?P<who>" + "|".join(_PRESIDENCIES) + r")\s+(?:was\s+)?(?:first\s+)?"
    r"(?:(?P<end>left(?:\s+(?:office|the white house))?|stepped down|resigned)|sworn in|inaugurated|took\s+(?:over|office|the oath(?:\s+of office)?)|"
    r"entered\s+office|came\s+(?:into\s+office|in|to power)|became\s+president|started)\b"
    r"(?:\s+(?:for\s+)?(?:the\s+|his\s+|a\s+)?(?P<nth>first|second)\s+(?:time|term))?", re.I)


def that_day(text: str) -> str:
    """"The jobless rate the month Obama was sworn in", with the month written
    in. Unchanged when it can't be told which: Trump was sworn in twice."""
    m = _THAT_DAY.search(text or "")
    if not m:
        return text
    terms, nth = _PRESIDENCIES[m.group("who").lower()], (m.group("nth") or "").lower()
    if len(terms) > 1 and not nth:
        return text
    if (m.group("end") or "").lower() in ("resigned", "stepped down") and m.group("who").lower() != "nixon":
        return text                     # another Johnson
    if nth == "second" and len(terms) == 1:
        if m.group("end") or terms[0][1][0] - terms[0][0][0] != 8:
            return text
        when = (terms[0][0][0] + 4, 1)
    else:
        term = terms[1] if nth == "second" else terms[0]
        when = term[1] if m.group("end") else term[0]
    if when is None:
        return text
    said = f"in {when[0]}" if (m.group("unit") or "").lower() == "year" else f"in {_MONTHS[when[1] - 1]} {when[0]}"
    return " ".join((text[:m.start()] + f" {said} " + text[m.end():]).split())


async def _national_income(parsed) -> Optional[Verdict]:
    """U.S. median household income for a year, against the CPS figure Census
    headlines. Only a match is returned; otherwise the ACS check runs."""
    spec = parsed.metric
    if spec is None or spec.metric != "median_household_income" or parsed.claimed_value is None:
        return None
    if parsed.geography is not None and parsed.geography.level != "nation":
        return None
    if not parsed.year or parsed.month or parsed.is_trend_claim:
        return None
    from claims.verdict import assess
    dp = await cps_median_income(parsed.year)
    if dp is None:
        return None
    v = assess(parsed, [dp])
    if parsed.comparator == "not equal":
        # "Was not $80,610": wrong if this headline figure is $80,610; if it
        # is not, the other survey's figure still has to be ruled out.
        return v if v.verdict == CONTRADICTED else None
    return v if v.verdict in (SUPPORTED, MOSTLY_ACCURATE) else None


# ------------------------------------------------------------------ entry point

def reads_as_computed(text: str) -> bool:
    """Whether a claim that states no figure is one this module settles: a
    direction ("the economy shrank in Q1 2022") or a record ("the lowest
    unemployment in 50 years"). Fetches nothing. The splitter asks, so that it
    keeps such a sentence when it picks the claims out of a passage."""
    topic = _topic(text)
    if _RECORD_RE.search(text) and topic in ("unemployment", "inflation"):
        return True
    if _ANY_NUMBER_RE.search(_SINCE_RE.sub(" ", _QUARTER_RE.sub(" ", _MONTH_YEAR_RE.sub(" ", text)))):
        return False
    obs, freq = _subject_period(text)
    if topic == "gdp" and len(_quarters(text)) >= 2:
        freq = "Q"
    elif obs is None:
        years = re.findall(r"\b((?:19|20)\d\d)\b", text)
        if len(years) != 1 or _HOW_MUCH.search(text) or re.search(r"\bmonth\b|\bquarter\b|\bhalf\b|\bfiscal\b", text, re.I):
            return False
        freq = "A"
    if topic == "gdp" and freq in ("Q", "A"):
        return bool(_SHRANK_RE.search(text) or _GREW_RE.search(text))
    if topic == "jobs" and freq in ("M", "A"):
        return bool(_LOST_JOBS_RE.search(text) or _ADDED_JOBS_RE.search(text))
    return False


async def check(text: str, parsed) -> Optional[Verdict]:
    """A computed answer for the claim, or None to run the normal pipeline."""
    try:
        from services import whole_record
        steps = [("whole_record", lambda: whole_record.check(text, parsed))]
        steps += [(step.__name__.strip("_"), lambda step=step: step(text))
                  for step in (_item_change, _jobs_in_term, _direction, _change_since)]
        if _RECORD_RE.search(text) and parsed.claimed_value is None:
            steps.append(("record", lambda: _record(text)))
        steps += [("census_count", lambda: _census_count(text, parsed)),
                  ("national_income", lambda: _national_income(parsed)),
                  ("public_debt", lambda: _debt_held_by_public(text, parsed))]
        for name, step in steps:
            v = step()
            v = await v if inspect.isawaitable(v) else v
            if v is not None:
                return replace(v, rule=name)
        return None
    except Exception:  # noqa: BLE001 — never block the normal pipeline
        logger.exception("Computed check failed for %r", text[:120])
        return None


# ------------------------------------------------------------------ CPS income

async def cps_median_income(year: int) -> Optional[Datapoint]:
    """Census's headline median household income (CPS ASEC, current dollars),
    the figure its September report and the news quote. The wired series is
    the ACS estimate, a different survey that runs several percent lower."""
    s = Series("MEHOINUSA646N", "A", USD, "Median household income (CPS ASEC)",
               ("U.S. Census Bureau, Current Population Survey", "Census"), "current dollars")
    rows = await _rows(s, date(year, 1, 1), date(year, 12, 31))
    if not rows:
        return None
    _, v = rows[0]
    return Datapoint(
        quantity=Quantity(magnitude=v, family=USD, raw=f"{v:.0f}"),
        metric="median_household_income", label="Median household income (CPS ASEC)",
        observed=Period(year=year, basis="Current Population Survey, Annual Social and Economic Supplement"),
        geography=Geography.national(), source="FRED",
        source_url=f"https://fred.stlouisfed.org/series/{s.sid}", series_id=s.sid, raw_value=f"{v:.0f}",
        extra={"original_source": s.publisher[0], "publisher_short": "Census", "units": s.units,
               "excerpt": make_excerpt([ex_row(f"{year}", f"{v:,.0f}", cited=True)], units=s.units)},
    )


async def latest_gdp_growth() -> List[Datapoint]:
    """The latest quarter's real GDP growth, for "GDP growth" asked with no
    period: the current figure, not last year's annual rate."""
    today = datetime.now(timezone.utc).date()
    rows = await _rows(GDP, date(today.year - 2, 1, 1))
    if not rows:
        return []
    d, v = rows[-1]
    shown = [ex_row(_when(d, "Q"), f"{v:.1f}", cited=True)]
    return [_datapoint(GDP, d, v, f"{v:.1f}", make_excerpt(shown, units=GDP.units),
                       metric="real_gdp_growth", label="Real GDP, percent change",
                       basis="latest quarter, seasonally adjusted annual rate")]


async def gdp_quarter(year: int, quarter: int) -> List[Datapoint]:
    """Real GDP growth for one quarter, from FRED's copy of BEA's series. Used
    when no BEA key is set."""
    obs = date(year, 3 * quarter - 2, 1)
    rows = await _rows(GDP, obs, obs)
    if not rows:
        return []
    _, v = rows[0]
    when = _when(obs, "Q")
    return [_datapoint(GDP, obs, v, f"{v:.1f}",
                       make_excerpt([ex_row(when, f"{v:.1f}", cited=True)], units=GDP.units),
                       metric="real_gdp_growth", label="Real GDP, percent change",
                       basis="seasonally adjusted annual rate")]


async def gdp_year(year: int) -> List[Datapoint]:
    """Real GDP growth for one year, from FRED's copy of BEA's series. Used
    when no BEA key is set, so a missing key is not an outage."""
    obs = date(year, 1, 1)
    rows = await _rows(GDP_ANNUAL, obs, obs)
    if not rows:
        return []
    _, v = rows[0]
    return [_datapoint(GDP_ANNUAL, obs, v, f"{v:.1f}",
                       make_excerpt([ex_row(str(year), f"{v:.1f}", cited=True)], units=GDP_ANNUAL.units),
                       metric="real_gdp_growth", label="Real GDP, percent change",
                       basis="percent change from the preceding year")]
