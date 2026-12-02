"""Dataset tier: claims the fixed metric list does not cover, answered from
government datasets instead of a web search.

  1. Candidates come from the agencies' own catalogs: every American
     Community Survey profile estimate (nation, states, counties and cities
     of 65,000+), and FRED's 800,000 series when FRED_API_KEY is set.
  2. One small model call picks the series that measures exactly what the
     claim states, or none. It never handles a number.
  3. The figure is read from the agency's API for the claim's place and
     period, and judged by the same deterministic rules as every other check.

A claim reaches this tier only when it states a figure, no fixed series
covers it, and the paid AI tier is configured. If nothing fits, the caller
moves on to web search.
"""
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import List, Optional, Set

import config
from claims.geography import Geography
from claims.parser import ParsedClaim, income_band
from claims.verdict import CONTRADICTED, HIGH, MEDIUM, MOSTLY_ACCURATE, NO_VERDICT, assess
from config import logger
from evidence import ai_search
from evidence.datasets import Candidate, census_profile, finder, fred, picker
from evidence.sources import bea_regional, cpi_local, laus_local
from evidence.sources import SourceUnavailable

TIER_DATASET = "dataset"
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december")


def _drop_words(parsed: ParsedClaim) -> Set[str]:
    """Words that name the place or period, not the measure."""
    words = set(_MONTHS)
    if parsed.geography and parsed.geography.name:
        words |= {w.lower() for w in parsed.geography.name.replace(",", " ").split()}
    return words


def _model_allowed(text: str) -> bool:
    """The pick is a model call: same switch, gate and limits as the AI tier.
    When the finder is on, it does this job (and more), so the pick is off."""
    if not config.ANTHROPIC_API_KEY or config.AI_SEARCH_PROVIDER != "claude":
        return False
    if finder.available():
        return False
    return not ai_search.gate(text, names_a_metric=True)


async def verify(text: str, parsed: ParsedClaim, client_ip: Optional[str], started: float):
    if parsed.claimed_value is None or parsed.is_trend_claim or parsed.has_unresolved_period:
        return None
    if income_band(text):
        return None  # HUD income limits are not in any Census table offered here
    local = await _local_series(text, parsed, started)
    if local is not None:
        return local
    # Only the label-matched twins below work without a model.
    model_ok = _model_allowed(text)

    geo = parsed.geography
    drop = _drop_words(parsed)
    want = parsed.claimed_value.family
    cands: List[Candidate] = []
    census_year = None
    census_geo = None
    census_survey = "acs1"
    try:
        annual_claim = not parsed.month and not parsed.quarter and parsed.year_basis != "fiscal"
        if census_profile.available() and annual_claim:
            years = [parsed.year] if parsed.year else [datetime.now(timezone.utc).year - y for y in (1, 2)]
            for y in years:
                survey = "acs1"
                if not await census_profile.catalog(y):
                    continue  # that ACS year is not published yet
                if geo is None or geo.level == "nation":
                    g = None
                elif geo.level == "state":
                    g = geo
                elif geo.name:
                    got = await census_profile.locate(geo.name, y, text, geo.level)
                    logger.info("Dataset place %r (%s) -> %s", geo.name, y, got[0].name if got else None)
                    if got is None:
                        break  # a place we cannot pin down: no Census answer
                    g, survey = got
                else:
                    break
                # Same measure as a fixed series, at a county or city: no model needed.
                same = (await census_profile.twin(parsed.metric.metric, y)
                        if parsed.metric is not None and not parsed.structured_blocker else None)
                if same is not None:
                    got = await _answer(text, parsed, same, "value", y, g, started,
                                        model_calls=0, cost=0.0, survey=survey)
                    if got is not None or survey == "acs1" or parsed.year:
                        return got
                    continue  # that 5-year release is not out yet: the year before
                if not model_ok:
                    break
                found = await census_profile.candidates(text, y, drop, want, limit=30)
                if found:
                    cands += found
                    census_year, census_geo, census_survey = y, g, survey
                    break
        # FRED series here are national; a state or city claim is not offered them.
        if model_ok and fred.available() and (geo is None or geo.level == "nation"):
            cands += await fred.candidates(text, drop, limit=12)
    except SourceUnavailable as e:
        logger.warning("Dataset catalog unavailable: %s", e)
    if not cands:
        return None

    where = (census_geo.name if census_geo else (geo.name if geo else "United States"))
    when = (f"{_MONTHS[parsed.month - 1].title()} {parsed.year}" if parsed.month and parsed.year
            else str(parsed.year or census_year or "latest available"))
    choice = await picker.pick(text, where, when, cands, client_ip,
                               figure=parsed.claimed_value.raw or "")
    c = choice.candidate
    if c is None:
        return None

    return await _answer(text, parsed, c, choice.stat, census_year, census_geo, started,
                         model_calls=choice.model_calls, cost=choice.cost_usd, survey=census_survey)


_SUBSTATE = ("place", "county", "metro", "zcta", "unknown")


async def _find(geo, text: str, levels=("place", "county", "metro")):
    """A city, county or metro area named in a claim, with its Census codes."""
    if not census_profile.available() or not geo or not geo.name:
        return None
    hint = geo.level if geo.level in levels else None
    for back in (1, 2):
        y = datetime.now(timezone.utc).year - back
        # An outage propagates: "Census is down" must not read as "no such place".
        got = await census_profile.locate(geo.name, y, text, hint)
        if got is not None:
            return got[0] if got[0].level in levels else None
    return None


async def _neighborhood(name: str):
    """(ZIP Code area, survey, note) for "Northridge, California": a part of a
    city the Census Bureau does not publish on its own. Needs the state.
    For a median or a rate only: a ZIP Code area's population is not a neighborhood's."""
    from claims.geography import USPS, _state_from
    from evidence.sources import neighborhood
    head, _, tail = (name or "").rpartition(", ")
    state = _state_from(tail) if head else ""
    usps = next((k for k, v in USPS.items() if v.lower() == state), "") if state else ""
    found = await neighborhood.zip_area(head, usps) if usps else None
    if found is None:
        return None
    z, city = found
    part = f", part of {city}," if city and city.lower() != head.lower() else ""
    return (Geography(name=f"ZIP Code {z}", level="zcta", fips=z), "acs5",
            f"Census publishes no figure for {head}{part} itself. This is ZIP Code {z}, where the USGS map "
            f"places it; {head} may reach into others.")


# Why local_datapoints found nothing. Each needs a different message.
NO_LOCAL_SERIES = "no_local_series"   # not published below national/state level
PLACE_NOT_FOUND = "place_not_found"   # no Census place by that name
NOT_PUBLISHED = "not_published"       # the place exists; that period does not


async def local_datapoints(text: str, parsed: ParsedClaim, census: bool = True,
                           forgiving: bool = False):
    """(datapoints, why) for a fixed measure at a place finer than its own
    series: GDP for a state, county or metro (BEA Regional); unemployment for
    a city, county or metro (BLS LAUS); inflation for a BLS price area; and,
    with `census`, the Census profile twin (population, median income, ...)
    for any city, county, metro or ZIP code. Read from the agency, no model
    call. Raises SourceUnavailable on an outage.

    `forgiving` (lookups only): a mistyped place or the wrong state still
    finds the place, and `why` then carries the note saying so."""
    spec, geo = parsed.metric, parsed.geography
    now = datetime.now(timezone.utc).year
    if spec is None or geo is None or not geo.name:
        return [], NO_LOCAL_SERIES
    if geo.level in _SUBSTATE and not census_profile.available():
        # Cities, counties and metros are found through Census's place lists;
        # without its key that is "not available here", not "no such place".
        if not (spec.metric in ("inflation_rate", "core_inflation_rate") and cpi_local.area_for(geo)):
            return [], NO_LOCAL_SERIES
    if spec.metric in ("gdp", "real_gdp_growth"):
        if parsed.quarter or parsed.month or not bea_regional.available():
            return [], NO_LOCAL_SERIES
        if geo.level == "state" and geo.fips:
            g = geo
        elif geo.level in _SUBSTATE:
            g = await _find(geo, text, ("county", "metro"))
        else:
            return [], NO_LOCAL_SERIES
        if g is None:
            return [], PLACE_NOT_FOUND
        for y in ([parsed.year] if parsed.year else [now - 1, now - 2]):
            dps = await bea_regional.fetch_gdp(spec.metric, spec.label, g, y)
            if dps:
                return dps, ""
        return [], NOT_PUBLISHED
    if spec.metric in ("inflation_rate", "core_inflation_rate") and geo.level in _SUBSTATE:
        if cpi_local.area_for(geo) is None:
            return [], NO_LOCAL_SERIES  # BLS prices only 23 metro areas
        dps = await cpi_local.fetch(spec.metric, spec.label, geo, parsed.year, parsed.month,
                                    parsed.present)
        return (dps, "") if dps else ([], NOT_PUBLISHED)
    if spec.metric == "unemployment_rate" and geo.level in _SUBSTATE:
        g = await _find(geo, text)
        if g is None:
            return [], PLACE_NOT_FOUND
        dps = await laus_local.fetch(spec.metric, spec.label, spec.family, g, parsed.year,
                                     parsed.month, parsed.present)
        return (dps, "") if dps else ([], NOT_PUBLISHED)
    if census and census_profile.available() and geo.level in _SUBSTATE + ("state",) \
            and not parsed.month and not parsed.quarter:
        for y in ([parsed.year] if parsed.year else [now - 1, now - 2]):
            if not await census_profile.catalog(y):
                continue  # that ACS year is not published yet
            c = await census_profile.twin(spec.metric, y)
            if c is None:
                return [], NO_LOCAL_SERIES
            note = ""
            if geo.level == "state":
                g, survey = geo, "acs1"
            else:
                lv = geo.level if geo.level != "unknown" else None
                if forgiving:
                    got = (await census_profile.locate_forgiving(geo.name, y, text, lv)
                           or (await _neighborhood(geo.name) if c.units != "count" else None))
                    if got is not None:
                        g, survey, note = got
                else:
                    got = await census_profile.locate(geo.name, y, text, lv)
                    if got is not None:
                        g, survey = got
                if got is None:
                    return [], PLACE_NOT_FOUND
            dp = await census_profile.fetch(c, y, g, survey)
            if dp is not None:
                return [dp], note
        return [], NOT_PUBLISHED
    return [], NO_LOCAL_SERIES


_LOCAL_NOTE = {"gdp": "BEA Regional", "real_gdp_growth": "BEA Regional",
               "inflation_rate": "BLS CPI", "core_inflation_rate": "BLS CPI",
               "unemployment_rate": "BLS LAUS"}


async def _local_series(text: str, parsed: ParsedClaim, started: float):
    """A claim about GDP, unemployment or inflation at a place finer than the
    national series, judged from local_datapoints. The Census twins are
    handled by verify() itself."""
    spec, geo = parsed.metric, parsed.geography
    if spec is None or parsed.structured_blocker or geo is None or geo.level == "nation":
        return None
    try:
        dps, _ = await local_datapoints(text, parsed, census=False)
    except SourceUnavailable as e:
        logger.warning("Local series unavailable: %s", e)
        return None
    if not dps:
        return None
    return _finish(text, parsed, dps, started,
                   f"dataset: {_LOCAL_NOTE.get(spec.metric, 'local')} {dps[0].series_id}")


def _finish(text, parsed, dps, started, note: str):
    from services.verify_v2 import _verdict_to_result  # avoid an import cycle
    judged = replace(parsed, geography=dps[0].geography)
    result = _verdict_to_result(text, judged, assess(judged, dps), started)
    if result.verdict == NO_VERDICT:
        return None
    result.tier = TIER_DATASET
    result.model_calls = 0
    result.notes.append(note + ", matched by name, no model call")
    return result


async def _answer(text, parsed, c: Candidate, stat: str, census_year, census_geo, started,
                  *, model_calls: int, cost: float, survey: str = "acs1"):
    from services.verify_v2 import _verdict_to_result  # avoid an import cycle
    try:
        if c.provider == "census_profile":
            dp = await census_profile.fetch(c, census_year, census_geo, survey)
        else:
            dp = await fred.fetch(c, parsed.year, parsed.month, stat)
    except SourceUnavailable as e:
        logger.warning("Dataset fetch failed for %s: %s", c.id, e)
        return None
    if dp is None:
        return None

    # A resolved city or county replaces the unresolved name the parser saw.
    judged = parsed
    if dp.geography.level in ("place", "county", "metro", "zcta"):
        judged = replace(parsed, geography=dp.geography)
    v = assess(judged, [dp])
    result = _verdict_to_result(text, judged, v, started)
    result.tier = TIER_DATASET
    result.model_calls = model_calls
    # A model chose the series, so the answer is never rated above Medium.
    # A twin of a fixed series was matched by its label, not by a model.
    if model_calls and result.confidence == HIGH:
        result.confidence = MEDIUM
    result.notes.append(f"dataset: {c.provider} {c.id} ({stat}); "
                        + (f"pick cost ${cost:.5f}" if model_calls else "matched by label, no model call"))
    if result.verdict == NO_VERDICT:
        return None
    return result


async def verify_found(text: str, parsed: ParsedClaim, client_ip: Optional[str], started: float,
                       said_on: str = ""):
    """The claim's figure found by Claude in the government datasets, judged
    by the usual rules. None when nothing fits, so web search can try."""
    import re
    if not re.search(r"\d", text):
        return None      # nothing to compare a figure with
    if income_band(text) or not finder.available():
        return None
    if ai_search.gate(text, names_a_metric=True):
        return None
    found = await finder.find(text, "check", client_ip=client_ip,
                              figure=(parsed.claimed_value.raw or "") if parsed.claimed_value else "",
                              said_on=said_on)
    return judge_found(text, parsed, found, started)


# A computed figure this close to the claim's is not called wrong.
_COMPUTED_CLOSE = 0.05
# Measures with a second official total, and how far apart the two run.
_SECOND_MEASURE = {"national_debt": 0.45}
_OP_WORDS = {"difference": "less", "percent_change": "percent change from", "ratio": "divided by",
             "percent_of": "as a percent of"}


def combine(found) -> Optional["Datapoint"]:
    """The figure two fetched figures give, computed here: a difference, a
    percent change, one divided by the other, or one as a percent of the
    other. None when the two cannot honestly be combined that way (unlike
    units for a difference, a zero divisor, different places)."""
    from evidence.datapoint import Datapoint
    from evidence.excerpt import make as make_excerpt, row as ex_row
    from evidence.units import JOBS, PERCENT, PERSONS, USD, Quantity
    a, b, op = found.datapoint, found.second, found.operation
    if a is None or b is None or op not in _OP_WORDS:
        return None
    if a.geography.name != b.geography.name:
        return None
    x, y = a.quantity.magnitude, b.quantity.magnitude
    fa, fb = a.quantity.family, b.quantity.family
    if op == "difference":
        if fa != fb:
            return None
        value, family = x - y, fa
    elif op in ("percent_change", "percent_of"):
        if fa != fb or fa == PERCENT or not y:
            return None      # a percent of a percent is points, which is another claim
        value, family = ((x - y) / abs(y) * 100.0 if op == "percent_change" else x / y * 100.0), PERCENT
    else:
        if not y or fa != USD or fb not in (PERSONS, JOBS):
            return None      # dollars per person is the one ratio with a unit a claim states
        value, family = x / y, USD
    q = Quantity(magnitude=value, family=family)
    rows = [ex_row(f"{a.label}, {a.observed.describe()}", a.display_value(), cited=True),
            ex_row(f"{b.label}, {b.observed.describe()}", b.display_value())]
    label = f"{a.label} {_OP_WORDS[op]} {b.label.lower() if b.label != a.label else 'the earlier figure'}"
    return Datapoint(
        quantity=q, metric=a.metric, label=label[:140], observed=a.observed, geography=a.geography,
        source=a.source, source_url=a.source_url, series_id=a.series_id, as_of=a.as_of,
        raw_value=f"{value:.6g}",
        extra={"excerpt": make_excerpt(rows, units="", note=f"Computed: {a.display_value()} "
                                       f"{_OP_WORDS[op]} {b.display_value()}."),
               "computed": op})


def _claims_figure(text: str, found):
    """The claim's own number as the finder copied it, if it is in the text
    word for word; a model never supplies a figure."""
    from evidence.units import parse_quantity
    fig = " ".join((found.claim_figure or "").split())
    if not fig or fig.lower() not in " ".join(text.split()).lower():
        return None
    return parse_quantity(fig)


def judge_found(text: str, parsed: ParsedClaim, found, started: float):
    """What the engine makes of a figure the finder chose: the same checks and
    verdict rules whoever drove the tools (the model in production, a test
    harness in eval/agent_harness.py). None when the figure cannot stand."""
    dp = found.datapoint
    if dp is None or not found.exact:
        return None
    from claims.parser import not_a_published_figure
    if not_a_published_figure(text):
        # "On the promise of keeping unemployment under 8 percent": a right
        # lookup of the unemployment rate still judges a sentence that is not
        # about the unemployment rate.
        return None
    computed = found.operation != "value"
    if computed:
        dp = combine(found)
        if dp is None:
            return None
    # The claim's figure: the finder's reading of it when it gave one that is
    # in the text, else the rules'. With the finder's reading, the claim's
    # period is the figure's (the finder matched it), not what the rules made
    # of a sentence they could not read.
    quoted = _claims_figure(text, found)
    if quoted is not None:
        from evidence.units import UNKNOWN
        if quoted.family == UNKNOWN:
            quoted = replace(quoted, family=dp.quantity.family)
        parsed = replace(parsed, claimed_value=quoted, all_values=[quoted],
                         # ("More than $13 trillion" elsewhere in the sentence is not how
                         # the sentence holds this figure.)
                         comparator=found.comparator or "equals",
                         year=None if computed else parsed.year, month=None if computed else parsed.month,
                         all_years=[] if computed else parsed.all_years, has_unresolved_period=False,
                         structured_blocker="",
                         # The place too: the finder matched it (and a national figure for a
                         # local question was already refused); the rules, on a sentence they
                         # could not read, make "President Obama" a place.
                         geography=dp.geography)
    elif computed or parsed.claimed_value is None or parsed.is_trend_claim or parsed.has_unresolved_period:
        return None
    # The figure must be for the claim's place and year: Claude chose the
    # series, and a national number must never stand in for a city's.
    asked = parsed.geography
    if asked is not None and asked.level != "nation" and dp.geography.level == "nation":
        return None
    if asked is not None and asked.level == "nation" and dp.geography.level != "nation":
        return None
    if parsed.year and dp.observed.year and dp.observed.year != parsed.year:
        return None
    from services.verify_v2 import _verdict_to_result  # avoid an import cycle
    judged = replace(parsed, geography=dp.geography,
                     metric=parsed.metric if parsed.metric and parsed.metric.metric == dp.metric else None)
    verdict = assess(judged, [dp])
    if computed and verdict.verdict == CONTRADICTED and verdict.relative_delta is not None:
        gap = abs(verdict.relative_delta)
        if gap <= _COMPUTED_CLOSE:
            # $47,900 a person against $48,495: the speaker divided one day's
            # debt by one population estimate, the engine another day's by
            # another. Arithmetic on two figures cannot be held to the dollar.
            verdict = replace(verdict, verdict=MOSTLY_ACCURATE,
                              headline=f"{verdict.headline.rstrip('.')}: close, for a figure worked out from two others.")
        elif gap <= _SECOND_MEASURE.get(found.datapoint.metric, 0.0):
            # The debt has two official totals a third apart (all of it, and
            # the part held by the public). A share of "the debt" that misses
            # one may be a share of the other, and which was meant is not said.
            return None
    result = _verdict_to_result(text, judged, verdict, started)
    if result.verdict == NO_VERDICT:
        return None
    result.tier = TIER_DATASET
    result.model_calls = found.model_calls
    if computed:
        # Say that the official figure shown is arithmetic on two published ones.
        note = ((dp.extra or {}).get("excerpt") or {}).get("note") or ""
        result.caveats = [f"No agency publishes this figure as such. {note}"] + list(result.caveats)
    # A model chose the series, so the answer is never rated above Medium.
    if result.confidence == HIGH:
        result.confidence = MEDIUM
    result.notes.append(
        f"dataset: found by Claude in {dp.source} {dp.series_id}"
        + (" (cached, no model call)" if found.cached else f", {found.model_calls} round(s), "
                                                            f"${found.cost_usd:.4f}"))
    return result
