"""What a verdict alone leaves out.

A figure claim can usually be read more than one way ("unemployment was 3.5%
in 2023": the year's average, any month of it, its end), and a wrong claim is
usually a right one misremembered (it was 3.5% in July; it averaged 3.6%).
For a claim about a measure whose whole series is held, this works out both:

  stress test   every reasonable reading of a claim about a year against the
                record (the published figure, any month, the year's end, the
                other agency's or survey's measure), and how many it survives.
                A reader sees one sentence, and only when a claim marked
                Supported comes out differently another reasonable way.
  repairs       for a claim that does not hold as stated, the closest
                statements that do: the right figure for that period, the
                period where the figure was right. Each is put back through
                the ordinary check and kept only if that check supports it,
                so every repair offered is a claim this service would mark
                Supported. They are the first "Keep going" buttons.

Nothing here changes a verdict. Rules and the agency's series only: no model.
"""
import asyncio
import re
from dataclasses import replace
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from claims.verdict import (CONTRADICTED, MISLEADING, MOSTLY_ACCURATE, NO_VERDICT, ROUNDING_MAX_RELATIVE, SUPPORTED,
                            _satisfies_comparator, assess)
from config import logger

_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")
_SPAN = re.compile(r"\bsince\b|\b(?:un)?till?\b|\bbetween\b|\bfrom\b[^.;]{0,30}\bto\b|\bcompared\b|\bthan in\b|"
                   r"\bstraight\b|\bconsecutive\b|\bin a row\b|\bever\b|\bnever\b", re.I)
_PATIENCE = 6.0         # seconds: an extra, never worth a slow answer


def _measure(parsed):
    """The measure whose whole series is held for this claim's metric, or None."""
    from services import whole_record as w
    if parsed.metric is None:
        return None
    geo = parsed.geography
    for m in w.MEASURES:
        if parsed.metric.metric not in m.metrics or m.series.freq != "M" or m.loader is not None:
            continue
        if geo is not None and geo.level == "state":
            state = w._state_of(parsed)
            if state is None or m.series.sid != "UNRATE":
                return None
            return replace(m, series=replace(m.series, sid=f"{state[0]}UR")), f" in {state[1]}"
        if geo is not None and geo.level != "nation":
            return None
        return m, ""
    return None


def _agrees(parsed, value: float) -> bool:
    """Whether a figure bears the claim out, by the ordinary check's own rules
    (claims/verdict.py): the claim's written precision, and no round number
    stretched to cover a figure a tenth away."""
    c = parsed.claimed_value
    ok = _satisfies_comparator(c.magnitude, value, parsed.comparator, c.tolerance())
    if ok and parsed.comparator == "equals" and value:
        loose = parsed.metric.family != "percent" or c.approximate
        if loose and abs(value - c.magnitude) / abs(value) > ROUNDING_MAX_RELATIVE:
            return False
    return ok


def _any_agrees(parsed, values: List[float]) -> bool:
    comp, x = parsed.comparator, parsed.claimed_value.magnitude
    if comp in ("greater than", "at least"):
        return _agrees(parsed, max(values))
    if comp in ("less than", "at most"):
        return _agrees(parsed, min(values))
    if comp == "not equal":
        return any(_agrees(parsed, v) for v in values)
    return any(_agrees(parsed, v) for v in values) or min(values) <= x <= max(values) and comp == "between"


def _mean(values: List[float], like: float) -> float:
    places = 3 if abs(like) < 10 and round(like, 1) != like else 1 if abs(like) < 1000 else 0
    return round(sum(values) / len(values), places)


def _stress(parsed, m, rows: List[Tuple[date, float]], primary: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Each reasonable reading of the claim, and whether the record bears it out."""
    shows = m.fmt
    out: List[Dict[str, Any]] = []

    def add(reading: str, figure: str, holds: bool, say: str = "") -> None:
        out.append({"reading": reading, "figure": figure, "holds": bool(holds), "say": say})

    year, month = parsed.year, parsed.month
    noun = _noun(parsed)
    noun = noun[:1].upper() + noun[1:]
    if year is not None and month is None and parsed.quarter is None:
        mine = [(d, v) for d, v in rows if d.year == year]
        if len(mine) < 11:
            return {}
        values = [v for _, v in mine]
        if primary and primary.get("value") is not None:
            add(f"The figure published for {year}", primary.get("value_display") or shows(primary["value"]),
                _agrees(parsed, primary["value"]))
        # A second agency's measure is named: EIA's gasoline average and BLS's are different surveys.
        other = m.series.publisher[1] if primary and (primary.get("source") or "").upper() not in (
            m.series.publisher[1].upper(), "FRED") else ""
        by = f" ({other}'s series)" if other else ""
        avg = _mean(values, values[0])
        same = primary and primary.get("value") and abs(avg - primary["value"]) <= abs(primary["value"]) * 0.005
        if not same:            # the published figure usually is that average: one reading, not two
            add(f"The average of {year}'s months{by}", shows(avg), _agrees(parsed, avg),
                f"{other + chr(39) + 's own' if other else 'The'} average for {year} was {shows(avg)}.")
        lo, hi = min(mine, key=lambda r: r[1]), max(mine, key=lambda r: r[1])
        add(f"Any single month of {year}{by}", f"{shows(lo[1])} ({_MONTHS[lo[0].month - 1]}) to {shows(hi[1])} "
            f"({_MONTHS[hi[0].month - 1]})", _any_agrees(parsed, values),
            f"Month by month in {year} it ran from {shows(lo[1])} to {shows(hi[1])}.")
        add(f"The end of {year}{by}", f"{shows(mine[-1][1])} ({_MONTHS[mine[-1][0].month - 1]})", _agrees(parsed, mine[-1][1]),
            f"By {_MONTHS[mine[-1][0].month - 1]} {year} it was {shows(mine[-1][1])}.")
    if len(out) < 2:
        return {}
    # Two readings that are the same figure are one reading.
    seen, kept = set(), []
    for r in out:
        if r["figure"] not in seen:
            seen.add(r["figure"])
            kept.append(r)
    if len(kept) < 2:
        return {}
    holds = sum(r["holds"] for r in kept)
    n = len(kept)
    summary = ("Holds however it is read" if holds == n else "Fails however it is read" if holds == 0
               else f"Depends on the reading: holds under {holds} of {n}")
    return {"holds": holds, "of": n, "summary": summary, "robust": holds in (0, n), "readings": kept}


async def _other_measures(parsed, primary: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A year's figure for a measure the government publishes more than one
    way: the survey behind the wired series against the one the agency
    headlines, or the three ways a year's growth is quoted."""
    from services import derived
    year, metric = parsed.year, parsed.metric.metric
    if year is None or parsed.month is not None or parsed.quarter is not None or not primary:
        return {}
    if parsed.geography is not None and parsed.geography.level != "nation":
        return {}
    out: List[Dict[str, Any]] = []

    def add(reading: str, value: float, shown: str, say: str = "") -> None:
        out.append({"reading": reading, "figure": shown, "holds": bool(_agrees(parsed, value)), "say": say})

    if primary.get("value") is not None:
        add(f"The figure this check used ({primary.get('label') or 'published figure'}, {year})", primary["value"],
            primary.get("value_display") or str(primary["value"]))
    used_cps = primary.get("series_id") == "histpov2" or "CPS" in (primary.get("label") or "")
    if metric in ("poverty_rate", "median_household_income") and used_cps:
        # The check used the headline survey: the other is the American Community Survey's estimate.
        from services.verify_v2 import fetch_structured
        acs = await fetch_structured(replace(parsed, present=False, structured_blocker=""))
        if acs:
            add(f"The American Community Survey's estimate for {year}", acs[0].quantity.magnitude, acs[0].display_value(),
                f"The Census Bureau's other survey, the American Community Survey, puts it at {acs[0].display_value()} "
                f"for {year}.")
    elif metric == "poverty_rate":
        from evidence.sources import census
        dp = await census.official_poverty(year)
        if dp is not None:
            add(f"The official poverty rate for {year} (Current Population Survey)", dp.quantity.magnitude, dp.display_value(),
                f"The official poverty rate, from the Current Population Survey, was {dp.display_value()} for {year}.")
    elif metric == "median_household_income":
        dp = await derived.cps_median_income(year)
        if dp is not None:
            add(f"The Census Bureau's headline figure for {year} (Current Population Survey)", dp.quantity.magnitude,
                dp.display_value(), f"The Census Bureau's headline figure, from the Current Population Survey, was "
                                    f"{dp.display_value()} for {year}.")
    elif metric == "real_gdp_growth":
        level = derived.Series("GDPC1", "Q", "usd", "Real gross domestic product", derived._BEA, "chained dollars")
        rows = dict(await derived._rows(level, date(year - 1, 10, 1), date(year, 10, 1)))
        a, b = rows.get(date(year - 1, 10, 1)), rows.get(date(year, 10, 1))
        if a and b:
            q4 = round((b / a - 1) * 100, 1)
            add(f"Fourth quarter of {year} against a year earlier", q4, f"{q4:.1f}%",
                f"Measured from the end of {year - 1} to the end of {year}, growth was {q4:.1f}%.")
        first = await derived.first_release(derived.GDP_ANNUAL, date(year, 1, 1))
        if first is not None:
            add(f"As first published ({first[1]:%B %Y})", first[0], f"{first[0]:.1f}%",
                f"As BEA first published it ({first[1]:%B %Y}), growth was {first[0]:.1f}%.")
    seen, kept = set(), []
    for r in out:
        if r["figure"] not in seen:
            seen.add(r["figure"])
            kept.append(r)
    if len(kept) < 2:
        return {}
    holds, n = sum(r["holds"] for r in kept), len(kept)
    summary = ("Holds however it is read" if holds == n else "Fails however it is read" if holds == 0
               else f"Depends on the reading: holds under {holds} of {n}")
    return {"holds": holds, "of": n, "summary": summary, "robust": holds in (0, n), "readings": kept}


def _said(parsed) -> str:
    from evidence.units import humanize_claim
    c = parsed.claimed_value
    family = parsed.metric.family if c.family == "unknown" else c.family
    return humanize_claim(c.magnitude, family, c.precision)


def _noun(parsed) -> str:
    phrase = parsed.metric.phrases[0]
    return ("" if phrase.lower().startswith(("the ", "a ")) else "the ") + phrase


async def _confirmed(parsed, year: int, month: Optional[int]) -> bool:
    """Whether the ordinary check supports the claim's own figure for this period."""
    from services.verify_v2 import fetch_structured
    asked = replace(parsed, year=year, month=month, quarter=None, present=False, all_years=[year],
                    has_unresolved_period=False, structured_blocker="")
    try:
        evidence = await fetch_structured(asked)
    except Exception:  # noqa: BLE001 — a repair that cannot be confirmed is not offered
        return False
    return bool(evidence) and assess(asked, evidence).verdict == SUPPORTED


async def _repairs(parsed, m, where: str, rows, primary: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
    """The closest statements the record does support, nearest first."""
    out: List[Dict[str, str]] = []
    noun, said = _noun(parsed), _said(parsed)
    cap = lambda s: s[:1].upper() + s[1:]
    year = parsed.year
    comp = {"greater than": "above ", "less than": "below ", "at least": "at least ", "at most": "at most "}.get(
        parsed.comparator, "")
    if primary and primary.get("value_display") and primary.get("period_label") and parsed.comparator == "equals":
        out.append({"kind": "figure", "statement": cap(f"{noun}{where} was {primary['value_display']} "
                                                       f"{_in(primary['period_label'])}.")})
    candidates: List[Tuple[int, Optional[int]]] = []
    if year is not None and parsed.month is None:
        candidates += [(d.year, d.month) for d, v in rows if d.year == year and _agrees(parsed, v)][:2]
        by_year: Dict[int, List[float]] = {}
        for d, v in rows:
            by_year.setdefault(d.year, []).append(v)
        near = sorted((y for y, vs in by_year.items() if y != year and len(vs) >= 11
                       and _agrees(parsed, _mean(vs, vs[0]))), key=lambda y: (abs(y - year), -y))
        candidates += [(y, None) for y in near[:2]]
    elif year is not None and parsed.month is not None:
        same_year = [(d.year, d.month) for d, v in rows if d.year == year and d.month != parsed.month and _agrees(parsed, v)]
        candidates += sorted(same_year, key=lambda ym: abs(ym[1] - parsed.month))[:2]
    elif parsed.present:
        recent = [(d.year, d.month) for d, v in rows[-37:-1] if _agrees(parsed, v)]
        candidates += recent[-2:][::-1]
    for y, mth in candidates[:4]:
        if len(out) >= 3:
            break
        if await _confirmed(parsed, y, mth):
            when = f"{_MONTHS[mth - 1]} {y}" if mth else str(y)
            out.append({"kind": "month" if mth else "year",
                        "statement": cap(f"{noun}{where} was {comp}{said} in {when}.")})
    return out


def _in(period_label: str) -> str:
    p = period_label.strip()
    return p if p.lower().startswith(("as of", "in ", "for ", "on ")) else f"in {p}"


def reading_note(stress: Optional[Dict[str, Any]], v) -> str:
    """One sentence for the answer's notes, only when a claim marked Supported
    fails under another reasonable reading, and the notes do not say so already.
    A wrong claim needs none: its first "Keep going" button is the true version."""
    if not stress or stress.get("robust") or v.verdict != SUPPORTED or getattr(v, "revision", None):
        return ""
    misses = [r for r in stress["readings"] if not r["holds"] and r.get("say")]
    if not misses:
        return ""
    said = " ".join(v.caveats or []).lower()
    for r in misses:
        if "current population survey" in r["say"].lower() and ("cps" in said or "current population" in said):
            continue
        if "american community survey" in r["say"].lower() and "american community survey" in said:
            continue
        return f"Measured another way, the figure differs. {r['say']}"
    return ""


async def analyse(text: str, v) -> Dict[str, Any]:
    """{"stress": {...}, "repairs": [...]} for an answer, or {} when the claim
    is not a figure about a measure whose series is held."""
    from claims.parser import parse_claim
    from services import whole_record as w
    if not v.evidence or v.tier == "grounded":
        return {}
    parsed = parse_claim(text)
    if parsed.claimed_value is None or parsed.metric is None or parsed.structured_blocker \
            or parsed.comparator == "between" or v.verdict == NO_VERDICT:
        return {}
    # A year that only marks a span ("since 2009", "from 2019 to 2023") is not the period claimed.
    if _SPAN.search(text) or len(set(parsed.all_years or [])) > 1:
        return {}
    got = _measure(parsed)
    if got is None:
        primary = v.evidence[0] if v.evidence[0].get("metric") == parsed.metric.metric else None
        try:
            other = await asyncio.wait_for(_other_measures(parsed, primary), _PATIENCE)
        except Exception:  # noqa: BLE001
            other = {}
        return {"stress": other} if other else {}
    m, where = got
    try:
        rows = await asyncio.wait_for(w._series(m), _PATIENCE)
    except Exception:  # noqa: BLE001
        return {}
    if len(rows) < 13:
        return {}
    primary = v.evidence[0] if v.evidence[0].get("metric") == parsed.metric.metric else None
    out: Dict[str, Any] = {}
    stress = _stress(parsed, m, rows, primary)
    if stress:
        out["stress"] = stress
    if v.verdict in (CONTRADICTED, MOSTLY_ACCURATE, MISLEADING):
        try:
            repairs = await asyncio.wait_for(_repairs(parsed, m, where, rows, primary), _PATIENCE)
        except asyncio.TimeoutError:
            repairs = []            # the sources were slow: the answer goes out without them
        except Exception:  # noqa: BLE001
            logger.exception("Repairs failed for %r", text[:80])
            repairs = []
        if repairs:
            out["repairs"] = repairs
    return out
