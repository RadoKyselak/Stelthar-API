"""The tiered verification pipeline.

    Tier 1  deterministic parse -> free government API   0 model calls, ~1s
    Tier 2  grounded Google Search via Gemini            1 model call,  ~4s

The old pipeline ran a model-planned agentic loop for every claim: plan,
retrieve, critique, re-plan, synthesise, embed — four to eight Gemini calls
before answering anything, with a p95 of 10-40 seconds. On a free tier of a few
hundred requests a day that is roughly sixty claims before the quota is gone,
and the planner was a single point of total failure: it had to guess a source,
table, line code, year and geography before any evidence existed, and returned
"Inconclusive" whenever it guessed wrong.

Inverting the order fixes both problems at once. Structured lookups are exact
but narrow, so they run first and cost nothing when a deterministic matcher
recognises the metric. Search is broad but approximate, so it catches everything
else in a single call. Neither is a fallback for a failure of the other; they
answer different kinds of question.

`model_calls` is reported on every response. A pipeline whose cost is invisible
is one whose cost grows.
"""
import asyncio
import re
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Dict, List, Optional, Tuple

from claims.metrics import MetricSpec
from claims.parser import ParsedClaim, parse_claim
from claims.verdict import (
    ALTERNATE_MEASURE, GEOGRAPHY_UNSUPPORTED, HIGH, LOW, MEDIUM, MISLEADING, MOSTLY_ACCURATE,
    NO_SERIES, NO_VALUE_IN_CLAIM, NO_VERDICT, NOT_EMPIRICAL, PERIOD_UNAVAILABLE, SUPPORTED, CONTRADICTED, UNSURE_READING, HALF_READ, PERIOD_NOT_STATED, TREND_CLAIM,
    UNRESOLVED_PERIOD, Verdict,
    assess,
    _phrase_for,
)
import config
from utils.redact import scrub
from config import logger
from evidence.datapoint import ANNUAL, Datapoint
from evidence import ai_search
from evidence.grounded import GroundedAnswer, ground_claim  # noqa: F401 (tests patch it)
from evidence.sources import (OUTAGES, SourceUnavailable, agency_names, down_message)
from evidence.sources import bea as bea_source
from evidence.sources import bls as bls_source
from evidence.sources import census as census_source
from evidence.sources import eia_prices
from evidence.units import PERCENT
from evidence.sources import treasury as treasury_source
from evidence.sources import usaspending as usaspending_source

TIER_STRUCTURED = "structured"
TIER_GROUNDED = "grounded"
TIER_NONE = "none"


@dataclass
class VerificationV2:
    claim: str
    verdict: str
    confidence: str
    headline: str
    reason: Optional[str] = None
    claim_value: Optional[str] = None
    official_value: Optional[str] = None
    delta: Optional[str] = None
    relative_delta: Optional[float] = None
    caveats: List[str] = field(default_factory=list)
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    citations: List[Dict[str, Any]] = field(default_factory=list)
    # Operational transparency.
    tier: str = TIER_NONE
    model_calls: int = 0
    elapsed_seconds: float = 0.0
    parsed: Dict[str, Any] = field(default_factory=dict)
    # Required by the Gemini grounding Terms of Service when citations are shown.
    search_suggestions_html: Optional[str] = None
    notes: List[str] = field(default_factory=list)
    # One entry per figure compared: the claim's number beside the official
    # one, with period, place and the size of any gap. Two for a two-point claim.
    points: List[Dict[str, Any]] = field(default_factory=list)
    # Web-search answers: the figure the search reported, kept apart from the
    # explanation so a client can show each once.
    reported: Dict[str, str] = field(default_factory=dict)
    # Other outlets' published fact-checks of similarly worded claims (Google
    # Fact Check Tools). Shown beside the verdict; never used to reach it.
    fact_checks: List[Dict[str, str]] = field(default_factory=list)
    # The claim matches the agency's first release, revised since: {"first",
    # "current", "period", "archive", "measure"}. See derived.first_print_match.
    revision: Optional[Dict[str, str]] = None
    # What a client can draw for this answer (services/charts.py), most telling first.
    charts: List[Dict[str, Any]] = field(default_factory=list)
    # Where to go from here: [{"label", "query"}], each a check of its own.
    next: List[Dict[str, str]] = field(default_factory=list)
    # When the words fit several records: [{"label", "query"}], each a check of its own.
    choices: List[Dict[str, str]] = field(default_factory=list)
    # One thing to ask the reader first: {"kind": "state", "query"} for "my senators".
    ask: Optional[Dict[str, str]] = None


async def fetch_structured(parsed: ParsedClaim) -> List[Datapoint]:
    """Dispatch to the right free government API. No model call."""
    spec: MetricSpec = parsed.metric
    year = parsed.year

    if eia_prices.serves(spec, parsed.geography):
        # A state's gasoline or electricity price: EIA's, not BLS's U.S. average.
        return await eia_prices.fetch(spec, parsed.geography, year, parsed.month)

    if spec.source == "TREASURY":
        if spec.treasury_metric in ("deficit", "receipts", "outlays"):
            return await treasury_source.fetch_budget_total(spec.treasury_metric, year)
        return await treasury_source.fetch_national_debt(
            year=year, year_basis=parsed.year_basis, month=parsed.month
        )

    if spec.source == "BLS":
        series_id = spec.series_id
        geo = parsed.geography
        if geo is not None and geo.level == "state" and geo.fips and spec.state_series_annual:
            template = spec.state_series_monthly if parsed.month else spec.state_series_annual
            series_id = template.format(fips=geo.fips)
        if spec.bls_kind == "price" and year is None:
            # "Gas is $3 a gallon" is about now: the latest monthly price.
            return await bls_source.fetch_latest_monthly(
                spec.metric, spec.label, series_id, spec.family
            )
        spec = replace(spec, series_id=series_id)
        if spec.bls_kind == "change":
            if year is None:
                return []  # "added jobs" with no period: nothing to subtract
            return await bls_source.fetch_jobs_change(
                spec.metric, spec.label, spec.series_id, year, parsed.month)
        # "Hourly earnings rose 8 cents to $38.10", no period named: the latest
        # month too, as the answer then says ("held to the newest figure").
        # Last year's average stays the reading for "averaged".
        undated_level = year is None and parsed.month is None and spec.bls_kind == "rate" \
            and not re.search(r"\baverag(?:ed|ing)\b|\bannual\b|\bfor the year\b", parsed.text or "", re.I)
        if year is None and (parsed.present or undated_level) and parsed.month is None:
            # "Unemployment is 4%" is about the latest month, not last year's average.
            if spec.bls_kind == "cpi_yoy":
                latest = await bls_source.fetch_latest_monthly(
                    spec.metric, spec.label, spec.series_id, spec.family)
                if latest:
                    obs = latest[0].observed
                    got = await bls_source.fetch_latest_inflation(
                        spec.metric, spec.label, spec.series_id, obs.year, obs.month,
                        noun=spec.yoy_noun, adjustment=spec.yoy_adjustment)
                    if got:
                        return got
            elif spec.bls_kind == "rate":
                if geo is not None and geo.level == "state" and geo.fips and spec.state_series_monthly:
                    spec = replace(spec, series_id=spec.state_series_monthly.format(fips=geo.fips))
                got = await bls_source.fetch_latest_monthly(
                    spec.metric, spec.label, spec.series_id, spec.family)
                if got:
                    return got
        if year is None:
            # A present-tense claim wants the most recent complete year.
            from datetime import datetime, timezone
            year = datetime.now(timezone.utc).year - 1
        if spec.bls_kind == "cpi_yoy":
            return await bls_source.fetch_inflation(
                spec.metric, spec.label, spec.series_id, year, month=parsed.month,
                noun=spec.yoy_noun, adjustment=spec.yoy_adjustment,
            )
        if parsed.month is not None:
            return await bls_source.fetch_monthly(
                spec.metric, spec.label, spec.series_id, spec.family, year, parsed.month
            )
        got = await bls_source.fetch_annual(
            spec.metric, spec.label, spec.series_id, spec.family, year
        )
        if not got and parsed.year is None:
            # Latest complete year is not out yet; step back one.
            got = await bls_source.fetch_annual(
                spec.metric, spec.label, spec.series_id, spec.family, year - 1
            )
        return got

    if spec.source == "CENSUS":
        geo = parsed.geography
        if geo is not None and geo.level != "state":
            geo = None  # national; finer levels are blocked before this point
        return await census_source.fetch(spec, year, geo)

    if spec.source == "FRED":
        from evidence.sources import fred_free
        claimed = parsed.claimed_value.magnitude if parsed.claimed_value else None
        return await fred_free.fetch(spec.metric, parsed.text, claimed, year, parsed.month,
                                     parsed.present or year is None)

    if spec.source == "BEA":
        if spec.metric == "real_gdp_growth" and year is None and parsed.present and (
                parsed.geography is None or parsed.geography.level == "nation"):
            from services import derived
            got = await derived.latest_gdp_growth()
            if got:
                return got
        if parsed.quarter is not None and year is not None:
            if spec.metric == "real_gdp_growth" and not config.BEA_API_KEY and (
                    parsed.geography is None or parsed.geography.level == "nation"):
                from services import derived
                return await derived.gdp_quarter(year, parsed.quarter)
            return await bea_source.fetch_or_copy(spec, year, parsed.quarter)
        if spec.metric == "real_gdp_growth" and year is not None and not config.BEA_API_KEY and (
                parsed.geography is None or parsed.geography.level == "nation"):
            from services import derived
            return await derived.gdp_year(year)
        return await bea_source.fetch_or_copy(spec, year)

    return []


def has_structured_adapter(spec: Optional[MetricSpec]) -> bool:
    """True when a typed adapter can fetch this metric today."""
    if spec is None or not spec.structured:
        return False
    if spec.source in ("BLS", "TREASURY", "FRED"):
        return True
    # Census and BEA refuse keyless requests. Without a key the claim goes to
    # grounded search, as it did before these adapters existed, rather than
    # every such claim reporting an outage.
    if spec.source == "CENSUS":
        return bool(spec.census_variable and config.CENSUS_API_KEY)
    if spec.source == "BEA":
        if spec.metric == "real_gdp_growth" or (spec.metric, "A") in bea_source._FRED_COPY:
            return True  # FRED republishes it keyless when there is no BEA key
        return bool(spec.bea_table and spec.bea_line and config.BEA_API_KEY)
    return False


def _structured_is_applicable(parsed: ParsedClaim) -> Optional[str]:
    """Why Tier 1 cannot handle this claim, or None if it can."""
    if parsed.metric is None:
        return NO_SERIES
    if parsed.geography is not None:
        if parsed.geography.level not in parsed.metric.geo_levels:
            return GEOGRAPHY_UNSUPPORTED
    if parsed.year_is_future:
        return PERIOD_UNAVAILABLE
    if not has_structured_adapter(parsed.metric):
        return NO_SERIES
    if parsed.structured_blocker:
        return NO_SERIES
    if parsed.year is not None and parsed.metric.min_year and parsed.year < parsed.metric.min_year:
        return NO_SERIES
    return None


def _alternate_measure_applies(parsed: ParsedClaim, v: Verdict) -> bool:
    """Only a near-miss can be explained by a different official survey.

    Census's CPS and ACS medians differ by a few percent; a claim of $10 gas
    against $3.30 is not a survey difference, it is wrong."""
    spec = parsed.metric
    if not (spec and spec.alternate_measure and v.verdict in (CONTRADICTED, MOSTLY_ACCURATE)):
        return False
    if parsed.comparator == "not equal":
        return False        # the claim denies the very figure the agency reports
    if eia_prices.serves(spec, parsed.geography):
        return False        # a state's price has one official measure, EIA's
    if v.relative_delta is None:
        return False
    return abs(v.relative_delta) <= spec.alternate_band


def _soften_for_alternate_measure(parsed: ParsedClaim, v: Verdict) -> Verdict:
    """A near-miss against one of several official measures is not a
    contradiction. Census headlines median household income and the poverty
    rate from CPS ASEC while the wired series is ACS ($80,610 vs $77,719 for
    2023 median income); EIA and BLS publish different gas price averages."""
    if not _alternate_measure_applies(parsed, v):
        return v
    alt = parsed.metric.alternate_measure
    source = v.evidence[0].source if v.evidence else "the agency"
    return Verdict(
        verdict=NO_VERDICT, confidence=LOW, reason=ALTERNATE_MEASURE,
        headline=(
            f"{v.headline} Another official measure also exists ({alt}); it differs "
            f"from the {source} figure by design, and the claim may be quoting it."
        ),
        claimed_display=v.claimed_display, official_display=v.official_display,
        delta_display=v.delta_display, relative_delta=v.relative_delta,
        evidence=v.evidence,
        caveats=v.caveats + [f"Not marked wrong on the {source} figure alone: another "
                             f"official measure exists ({alt})."],
    )


def said_on_hint(said_on: str) -> str:
    """What the web search is told when the claim's date is known: a claim is
    held to what was true when it was made, not to what has changed since."""
    if not said_on:
        return ""
    try:
        from datetime import date as _date
        d = _date.fromisoformat(said_on[:10])
    except ValueError:
        return ""
    return (f"The claim was made on {_SAID_MONTHS[d.month - 1]} {d.day}, {d.year}. Judge it by what was "
            f"true then; a record, ranking or count that changed later does not make it wrong.")


async def _safe_ground(text: str, hint: str, client_ip: Optional[str] = None,
                       names_a_metric: bool = False, said_on: str = "") -> GroundedAnswer:
    """The paid AI tier, behind its gate and spend limits. Never raises."""
    hint = f"{hint} {said_on_hint(said_on)}".strip()
    try:
        # Published fact-checks of the claim, already being fetched by the
        # endpoint: leads for the search, and a second opinion on its answer.
        from evidence import fact_checks
        leads = await fact_checks.peek(fact_checks.CURRENT.get())
        lead_text = fact_checks.as_leads(leads)
        if lead_text:
            hint = f"{hint} {lead_text}".strip()
        return await ai_search.search(text, hint, client_ip=client_ip,
                                      names_a_metric=names_a_metric, leads=leads)
    except Exception as e:  # noqa: BLE001 — verify() promises never to raise
        logger.exception("Grounded search raised for %r", text[:120])
        return GroundedAnswer(ok=False, error=f"internal error: {type(e).__name__}")


NO_SOURCE = "no_source_found"


def _grounded_to_result(
    claim: str, parsed: ParsedClaim, g: GroundedAnswer, started: float
) -> VerificationV2:
    # A government-data fact checker does not hand down a verdict it cannot
    # source. An AI answer with no retrieved page behind it is not shown as
    # Supported / Contradicted, however plausible it sounds.
    if not g.citations and g.verdict in ("SUPPORTED", "MOSTLY_ACCURATE", "CONTRADICTED",
                                         "MISLEADING"):
        return VerificationV2(
            claim=claim, verdict=NO_VERDICT, confidence=LOW,
            headline=("No source could be found to check this claim against, so no "
                      "verdict is given."),
            reason=NO_SOURCE, tier=TIER_GROUNDED, model_calls=g.model_calls,
            elapsed_seconds=round(time.monotonic() - started, 2),
            parsed=_parsed_summary(parsed),
        )
    verdict_map = {
        "SUPPORTED": SUPPORTED,
        "MOSTLY_ACCURATE": MOSTLY_ACCURATE,
        "CONTRADICTED": CONTRADICTED,
        "MISLEADING": MISLEADING,
        "NO_EVIDENCE": NO_VERDICT,
        "NOT_EMPIRICAL": NO_VERDICT,
    }
    verdict = verdict_map.get(g.verdict, NO_VERDICT)
    reason = None
    if g.verdict == "NOT_EMPIRICAL":
        reason = NOT_EMPIRICAL
    elif g.verdict == "NO_EVIDENCE":
        reason = NO_SERIES

    if not g.span_attribution:
        return _graded_result(claim, parsed, g, verdict, reason, started)

    # Confidence from what the grounding actually returned, not from how
    # decisive the model sounded.
    grounded_share = g.grounded_fraction if g.span_attribution else 1.0
    if g.has_official_source and grounded_share >= 0.5:
        confidence = MEDIUM
    else:
        confidence = LOW
    if verdict == NO_VERDICT:
        confidence = LOW

    caveats: List[str] = []
    if not g.has_official_source and g.citations:
        caveats.append(
            "No primary government source was found; this rests on secondary reporting."
        )
    if g.citations and g.span_attribution and grounded_share < 0.5:
        caveats.append(
            f"Only {grounded_share:.0%} of the answer text is backed by a retrieved source."
        )
    if not g.citations:
        caveats.append("The model returned no citations for this answer.")

    headline = g.explanation or g.answer_text.strip()[:400]
    if g.official_value:
        period = f" ({g.period})" if g.period else ""
        org = f" — {g.source_org}" if g.source_org else ""
        headline = f"Reported figure: {g.official_value}{period}{org}. {headline}"

    return VerificationV2(
        claim=claim,
        verdict=verdict,
        confidence=confidence,
        headline=headline,
        reason=reason,
        official_value=g.official_value or None,
        caveats=caveats,
        citations=[
            {
                "title": c.title, "url": c.uri, "domain": c.domain,
                "is_official_source": c.official,
                "quote": getattr(c, "quote", "") or "",
            }
            for c in g.citations
        ],
        tier=TIER_GROUNDED,
        model_calls=g.model_calls,
        elapsed_seconds=round(time.monotonic() - started, 2),
        parsed=_parsed_summary(parsed),
        search_suggestions_html=g.search_suggestions_html or None,
        notes=[f"search queries: {', '.join(g.search_queries)}"] if g.search_queries else [],
        reported=_reported(g),
    )


def _reported(g: GroundedAnswer) -> Dict[str, str]:
    out = {"value": g.official_value or "", "period": g.period or "",
           "source_org": g.source_org or "", "explanation": g.explanation or ""}
    if g.catch is not None:         # the search was asked, and said whether there is one
        out["catch"] = g.catch
    return out


def _rests_on(g: GroundedAnswer, dp) -> bool:
    """Whether the search's answer came from the publisher of this figure. A
    figure the rules fetched first is shown beside a search answer only then:
    the federal minimum wage is not the source of an answer read from
    California's code, however alike the words."""
    from evidence.citation import agency_name, agency_short
    extra = dp.extra or {}
    names = set()
    for whole in (agency_name(dp.source), agency_short(dp.source), extra.get("original_source"),
                  extra.get("publisher"), extra.get("publisher_short")):
        for part in re.split(r",| and (?=U\.S\.)", whole or ""):      # "U.S. Department of Labor, Wage and Hour Division"
            names.add(re.sub(r"^\s*(?:the\s+)?(?:U\.S\.|US|United States)\s+", "", part))
    said = f"{g.source_org} {g.source_title}".lower()
    host = _host_of(g.source_url)
    for n in names:
        n = (n or "").strip().lower()
        if len(n) < 3 or n in ("fred", "unknown", "unknown source"):
            continue
        if n in said or (" " not in n and n in host.split(".")):
            return True
    return False


# Which way a verdict points, for comparing with a published fact-check's
# rating (evidence.fact_checks.stance gives the model's labels).
_SIDE = {"SUPPORTED": "true", "MOSTLY_ACCURATE": "true", "CONTRADICTED": "false",
         "MISLEADING": "mixed"}


def _graded_result(claim: str, parsed: ParsedClaim, g: GroundedAnswer, verdict: str,
                   reason: Optional[str], started: float) -> VerificationV2:
    """A web-search answer judged by the one page it says it relied on.

    The verdict stands only if that page was really returned by the search and
    is official (the agency that publishes the figure) or reliable (a
    professional fact-checker, research institute, journal or newspaper of
    record). Confidence then follows the page, not the model's tone:
      High    the publisher of the figure, giving the figure and its period;
              or a reliable page that a published fact-check agrees with
      Medium  a reliable page alone; an official page without the claim's
              figure or period; or a published fact-check that disagrees
    """
    from evidence import fact_checks, source_quality as sq
    elapsed = round(time.monotonic() - started, 2)
    decisive = verdict in (SUPPORTED, MOSTLY_ACCURATE, CONTRADICTED, MISLEADING)
    tier = g.source_tier
    pages = [f.get("url", "") for f in g.leads]
    shown = [c for c in g.citations if sq.tier(c.uri, pages, claim) in (sq.OFFICIAL, sq.RELIABLE)]

    def cite(c) -> Dict[str, Any]:
        t = sq.tier(c.uri, pages, claim)
        return {"title": c.title, "url": c.uri, "domain": c.domain,
                "is_official_source": t == sq.OFFICIAL,
                "reliability": t, "quote": getattr(c, "quote", "") or ""}

    if decisive and tier not in (sq.OFFICIAL, sq.RELIABLE):
        return VerificationV2(
            claim=claim, verdict=NO_VERDICT, confidence=LOW,
            headline=("No official or reliable source could be found for this claim, so no "
                      "verdict is given."),
            reason=NO_SOURCE, tier=TIER_GROUNDED, model_calls=g.model_calls,
            elapsed_seconds=elapsed, parsed=_parsed_summary(parsed),
            citations=[cite(c) for c in shown],
            notes=[f"search queries: {', '.join(g.search_queries)}"] if g.search_queries else [],
        )

    caveats: List[str] = []
    confidence = LOW
    if decisive:
        side = _SIDE[g.verdict]
        rated = [(f, _SIDE.get(fact_checks.stance(f.get("rating", "")) or "")) for f in g.leads]
        agree = [f for f, s in rated if s == side]
        disagree = [f for f, s in rated if s and s != side]
        states_figure = parsed.claimed_value is not None
        if tier == sq.OFFICIAL:
            confidence = HIGH
            if states_figure and not g.official_value:
                confidence = MEDIUM
                caveats.append("The official page did not give a figure to compare with the claim's.")
            elif parsed.year and not g.period:
                confidence = MEDIUM
                caveats.append("The official page does not say which period its figure covers.")
        else:
            confidence = HIGH if agree else MEDIUM
            who = g.source_org or (_host_of(g.source_url))
            if sq.own_site(g.source_url, claim):
                caveats.append(f"This rests on {_host_of(g.source_url)}, the subject's own site; "
                               f"no government record of it was found.")
            else:
                caveats.append(f"Checked against {who}, not the agency that publishes the figure."
                               if states_figure else
                               f"Checked against {who}, not the government's own record.")
        if disagree:
            f = disagree[0]
            confidence = MEDIUM if confidence == HIGH else confidence
            caveats.append(f"{f['publisher']} rated a similar claim “{f['rating']}”.")
        elif agree and tier == sq.OFFICIAL:
            f = agree[0]
            caveats.append(f"{f['publisher']} reached the same conclusion (“{f['rating']}”).")

    headline = g.explanation or g.answer_text.strip()[:400]
    if g.official_value:
        period = f" ({g.period})" if g.period else ""
        org = f" — {g.source_org}" if g.source_org else ""
        headline = f"Reported figure: {g.official_value}{period}{org}. {headline}"

    source = next((c for c in shown if g.source_url and c.uri == g.source_url), None)
    ordered = ([source] if source else []) + [c for c in shown if c is not source]
    return VerificationV2(
        claim=claim, verdict=verdict, confidence=confidence, headline=headline, reason=reason,
        official_value=g.official_value or None, caveats=caveats,
        citations=[cite(c) for c in ordered],
        tier=TIER_GROUNDED, model_calls=g.model_calls, elapsed_seconds=elapsed,
        parsed=_parsed_summary(parsed),
        search_suggestions_html=g.search_suggestions_html or None,
        notes=[f"search queries: {', '.join(g.search_queries)}"] if g.search_queries else [],
        reported=_reported(g),
    )


def _host_of(url: str) -> str:
    from urllib.parse import urlparse
    h = (urlparse(url or "").netloc or "").lower()
    return h.removeprefix("www.") or "a secondary source"


def _parsed_summary(parsed: ParsedClaim) -> Dict[str, Any]:
    return {
        "metric": parsed.metric.metric if parsed.metric else None,
        "metric_label": parsed.metric.label if parsed.metric else None,
        "year": parsed.year,
        "year_basis": parsed.year_basis,
        "month": parsed.month,
        "geography": parsed.geography.name if parsed.geography else None,
        "geography_level": parsed.geography.level if parsed.geography else None,
        "claimed_value": parsed.claimed_value.magnitude if parsed.claimed_value else None,
        "comparator": parsed.comparator,
        "is_trend_claim": parsed.is_trend_claim,
    }


def _point(v: Verdict, label: Optional[str] = None) -> Dict[str, Any]:
    """The claim's figure beside the official one, for display."""
    from evidence.citation import clean_basis, render as render_citation, when
    dp = v.evidence[0]
    phrase = _phrase_for(v.comparator)
    claim = f"{phrase} {v.claimed_display}".strip() if v.claimed_display else ""
    cite = render_citation(dp)
    return {
        "label": label,
        "verdict": v.verdict,
        "claim": claim,
        "official": dp.display_value(),
        "period": when(dp.observed),
        "basis": clean_basis(dp.observed.basis or ""),
        "place": dp.geography.name,
        "source": dp.source,
        "gap": v.gap_display,
        "comparator": v.comparator,
        "measure": dp.label,
        "citation": cite["note"],
        "citation_html": cite["note_html"],
        "citation_inline": cite["inline"],
        "url": cite["url"],
        "excerpt": _excerpt(dp),
    }


def _excerpt(dp) -> Optional[Dict[str, Any]]:
    """The published rows the figure was read from, headed the way the agency
    labels them: "Local Area Unemployment Statistics · series LAUST48… · Texas"."""
    from evidence.citation import clean_basis, dataset_name, identifier
    ex = (dp.extra or {}).get("excerpt")
    if not ex:
        return None
    sid = dp.series_id or ""
    head = [dataset_name(dp.source, sid, clean_basis(dp.observed.basis or "")),
            identifier(dp.source, sid, table=(dp.extra or {}).get("table"), as_of=dp.as_of)]
    if dp.geography.name and dp.geography.name != "United States":
        head.append(dp.geography.name)
    return {**ex, "heading": " · ".join(h for h in head if h)}


def _verdict_to_result(
    claim: str, parsed: ParsedClaim, v: Verdict, started: float
) -> VerificationV2:
    first = v.evidence[0] if v.evidence else None
    extra = (first.extra or {}) if first is not None else {}
    mirrored = next((n for d in v.evidence
                     if (n := bls_source.mirror_note(d.series_id, d.observed.kind == ANNUAL) or (d.extra or {}).get("mirror_note"))), "")
    caveats_ = list(v.caveats or [])
    if mirrored:        # the "agency did not publish one" note would be wrong: FRED's copy lacks it
        caveats_ = [c for c in caveats_ if not c.startswith("Annual average computed")] + [mirrored]
    drawn = list(extra.get("charts") or ([extra["chart"]] if extra.get("chart") else []))
    scale = _ruler_for(parsed, v, first) if first is not None else None
    if scale is not None and not drawn:
        drawn.append(scale)        # an answer that brought its own drawing keeps it
    return VerificationV2(
        charts=[c for c in drawn if c],
        choices=list(extra.get("choices") or []),
        claim=claim,
        verdict=v.verdict,
        confidence=v.confidence,
        headline=v.headline,
        reason=v.reason or None,
        claim_value=v.claimed_display or None,
        official_value=v.official_display or None,
        delta=v.delta_display or None,
        relative_delta=v.relative_delta,
        caveats=caveats_ + ([parsed.aside] if parsed.aside and v.evidence else []),
        evidence=[d.to_dict() for d in v.evidence],
        tier=TIER_STRUCTURED,
        model_calls=0,
        elapsed_seconds=round(time.monotonic() - started, 2),
        parsed=_parsed_summary(parsed),
        points=[_point(v)] if v.evidence else [],
        revision=v.revision,
    )


async def _source_down(text: str, parsed: ParsedClaim, sources: List[str], allow_grounding: bool,
                       client_ip: Optional[str], started: float, said_on: str = "") -> VerificationV2:
    """A data source did not answer (its key's daily requests used up, or an
    outage). In order: a published fact-check of the same claim (free), then
    the web search (Claude, within the daily limits), then an honest "could
    not check". The error itself is never shown."""
    who = agency_names(sources)
    note = f"{who} didn't answer just now"
    published = await _published_check(text, parsed, started)
    if published is not None:
        published.caveats = [f"{note}, so this rests on a published fact-check."] + list(published.caveats)
        published.notes.append(f"fallback: {', '.join(sources)} unavailable; published fact-check")
        return published
    spent, limited = 0, False
    if allow_grounding:
        hint = (f"The data service of {who} did not answer just now. Find the figure or record on the agency's own "
                f"published pages, or another official source.")
        g = await _safe_ground(text, hint, client_ip, True, said_on)
        if g.ok:
            result = _grounded_to_result(text, parsed, g, started)
            result.caveats = [f"{note}, so this was checked by web search."] + list(result.caveats)
            result.notes.append(f"fallback: {', '.join(sources)} unavailable; web search")
            return result
        spent, limited = g.model_calls, bool(g.limited)
    headline = down_message(sources)
    if limited:
        headline += " The web search that would fill in has reached its limit for today."
    return VerificationV2(
        claim=text, verdict=NO_VERDICT, confidence=LOW, headline=headline, reason="source_unavailable",
        tier=TIER_NONE, model_calls=spent, elapsed_seconds=round(time.monotonic() - started, 2),
        parsed=_parsed_summary(parsed), notes=[f"degraded: {s}" for s in sources])


TIER_FACT_CHECK = "fact_check"


async def _published_check(text: str, parsed: ParsedClaim, started: float) -> Optional[VerificationV2]:
    from evidence import fact_checks
    try:
        if not fact_checks.available():
            return None
        hit = fact_checks.settles(text, await fact_checks.search(text))
    except Exception:  # noqa: BLE001 — a shortcut, never a point of failure
        logger.exception("Published fact-check lookup failed for %r", text[:80])
        return None
    if hit is None:
        return None
    outcome = {"SUPPORTED": SUPPORTED, "MOSTLY_ACCURATE": MOSTLY_ACCURATE, "MISLEADING": MISLEADING,
               "CONTRADICTED": CONTRADICTED}[hit["stance"]]
    when = f" ({hit['date']})" if hit.get("date") else ""
    return VerificationV2(
        claim=text, verdict=outcome, confidence=MEDIUM,
        headline=f"{hit['publisher']} checked this claim{when} and rated it \u201c{hit['rating']}\u201d: {hit['title']}",
        caveats=[f"This is {hit['publisher']}'s published rating of the same claim, not a reading of official data "
                 f"by this service. Open it for their evidence."],
        citations=[{"url": hit["url"], "title": hit["title"], "publisher": hit["publisher"]}],
        tier=TIER_FACT_CHECK, model_calls=0, elapsed_seconds=round(time.monotonic() - started, 2),
        parsed=_parsed_summary(parsed), notes=["answered from a published fact-check of the same claim; no model call"],
        fact_checks=[{k: v for k, v in hit.items() if k != "stance"}])


async def _with_trend(result: VerificationV2, parsed: ParsedClaim, v: Verdict) -> VerificationV2:
    """The series the figure sits in, with the claim's own period marked:
    one month as a dot, a year as a shaded span, "now" as the newest point.
    Only for series read month by month (BLS, FRED), and never at the cost of
    the answer: a slow or failed series leaves the answer as it was."""
    from datetime import date as _date
    from services import charts, context
    spec = parsed.metric
    try:
        if (spec is None or not v.evidence or any(c.get("kind") == "trend" for c in result.charts)
                or v.evidence[0].metric != spec.metric):
            return result
        dp = v.evidence[0]
        rows = await asyncio.wait_for(context.history(spec, parsed.geography), 6.0)
        if len(rows) < 14:
            return result
        obs = dp.observed
        marks, shade, newest = [], None, rows[-1][0]
        if obs.year and obs.month:
            at = _date(obs.year, obs.month, 1)
            marks = [(at, f"{charts.month(at)} \u00b7 {dp.display_value()}", "mark")]
        elif obs.year and obs.kind == ANNUAL:
            at = _date(obs.year, 1, 1)
            shade = (at, _date(obs.year, 12, 1))
        else:
            at = newest
            marks = [(at, f"now \u00b7 {dp.display_value()}", "mark")]
        back = (newest.year - at.year) * 12 + newest.month - at.month + 25
        place = "" if dp.geography.level == "nation" else f" in {dp.geography.name}"
        drawn = charts.trend(rows, f"{dp.label}{place}", "percent" if spec.bls_kind == "cpi_yoy" else spec.family,
                             dp.source, last=max(121, min(back, 241)), marks=marks, shade=shade)
        if drawn is not None and (marks or shade):
            result.charts.append(drawn)
    except Exception as e:  # noqa: BLE001 — a chart is never worth a failed answer
        logger.info("No trend for %r: %s", parsed.text[:80], type(e).__name__)
    return result


def _ruler_for(parsed: ParsedClaim, v: Verdict, dp) -> Optional[Dict[str, Any]]:
    """The claim and the official figure on one scale, for a claim that
    states a number the agency publishes."""
    from evidence.units import parse_quantity
    from services import charts
    claimed = parsed.claimed_value
    if (claimed is None or v.verdict == NO_VERDICT or dp.metric == "regulatory_record" or not v.claimed_display
            or (dp.extra or {}).get("display")):
        return None
    official = dp.quantity.magnitude
    family = dp.quantity.family
    upper = getattr(parsed, "claimed_upper", None)
    comp = v.comparator or parsed.comparator
    if comp == "equals" and v.verdict == SUPPORTED and not v.revision:
        return None             # the claim and the record are the same point: nothing to show apart
    words = {"greater than": "more than", "at least": "at least", "less than": "less than", "at most": "at most"}
    said = v.claimed_display
    if comp in words:
        claim_label = f"\u201c{words[comp]} {said}\u201d"
    elif comp == "between":
        claim_label = ""
    else:
        claim_label = f"The claim \u00b7 {'not ' if comp == 'not equal' else ''}{said}"
    first = None
    rev = v.revision or {}
    if rev.get("first"):
        q = parse_quantity(str(rev["first"]))
        if q is not None:
            first, claim_label = (q.magnitude, f"First published \u00b7 {rev['first']}"), ""
    try:
        return charts.ruler(
            family, official, f"{agency_short_(dp)} \u00b7 {dp.display_value()}",
            claim=None if first else claimed.magnitude, claim_label=claim_label, comparator=comp,
            upper=upper.magnitude if upper is not None else None,
            tolerance=claimed.tolerance() if v.verdict == MOSTLY_ACCURATE else None,
            gap=v.gap_display if v.verdict in (CONTRADICTED, MOSTLY_ACCURATE) else "", first=first)
    except Exception:  # noqa: BLE001 — a chart is never worth a failed answer
        logger.exception("Ruler failed for %r", parsed.text[:80])
        return None


def agency_short_(dp) -> str:
    from evidence.citation import agency_short
    return (dp.extra or {}).get("publisher_short") or agency_short(dp.source)


_TIER_RANK = {LOW: 0, MEDIUM: 1, HIGH: 2}


def _is_two_point(parsed: ParsedClaim) -> bool:
    """"Unemployment fell from 8.1% in 2020 to 3.6% in 2023": two years, two
    values, each checkable on its own. Pairing is by order of appearance,
    which matches how these claims are written ("from X in A to Y in B",
    "X in B, down from Y in A")."""
    return (
        parsed.metric is not None
        and len(parsed.all_years or []) == 2
        and len(parsed.all_values or []) == 2
        and parsed.comparator == "equals"
        and parsed.month is None and parsed.quarter is None
        and not parsed.has_unresolved_period
    )


async def _verify_two_points(text: str, parsed: ParsedClaim, started: float) -> Optional[VerificationV2]:
    spec = parsed.metric
    verdicts: List[Verdict] = []
    for year, value in zip(parsed.all_years, parsed.all_values):
        if value.family == "unknown":
            value = replace(value, family=spec.family)
        sub = replace(parsed, year=year, claimed_value=value, all_years=[year],
                      all_values=[value],
                      year_is_future=bool(parsed.year_basis == "calendar" and year > datetime_now_year()))
        if sub.year_is_future:
            return None
        try:
            evidence = await fetch_structured(sub)
        except SourceUnavailable:
            return None  # the normal path reports the outage
        except Exception:
            logger.exception("Two-point lookup failed for %r", text[:120])
            return None
        v = assess(sub, evidence)
        if v.verdict != MOSTLY_ACCURATE:
            v = _soften_for_alternate_measure(sub, v)
        verdicts.append(v)

    if any(v.verdict == NO_VERDICT for v in verdicts):
        verdict, reason = NO_VERDICT, next(v.reason for v in verdicts if v.verdict == NO_VERDICT)
    elif any(v.verdict == CONTRADICTED for v in verdicts):
        verdict, reason = CONTRADICTED, None
    elif any(v.verdict == MOSTLY_ACCURATE for v in verdicts):
        verdict, reason = MOSTLY_ACCURATE, None
    else:
        verdict, reason = SUPPORTED, None

    headline = " ".join(f"{y}: {v.headline}" for y, v in zip(parsed.all_years, verdicts))
    caveats: List[str] = []
    for v in verdicts:
        for c in v.caveats:
            if c not in caveats:
                caveats.append(c)
    evidence = [d.to_dict() for v in verdicts for d in v.evidence]
    confidence = min((v.confidence for v in verdicts), key=lambda t: _TIER_RANK.get(t, 0))
    return VerificationV2(
        claim=text, verdict=verdict, confidence=confidence if verdict != NO_VERDICT else LOW,
        headline=headline, reason=reason, caveats=caveats, evidence=evidence,
        claim_value=" → ".join(v.claimed_display for v in verdicts if v.claimed_display) or None,
        official_value=" → ".join(v.official_display for v in verdicts if v.official_display) or None,
        tier=TIER_STRUCTURED, model_calls=0,
        elapsed_seconds=round(time.monotonic() - started, 2),
        parsed=_parsed_summary(parsed),
        notes=["two-point claim: each value checked against its own year"],
        points=[_point(v, str(y)) for y, v in zip(parsed.all_years, verdicts) if v.evidence],
        charts=[c for c in [__import__("services.charts", fromlist=["slope"]).slope(
            [{"when": str(y), "claim": v.claimed_display, "official": v.evidence[0].display_value(),
              "value": v.evidence[0].quantity.magnitude, "ok": v.verdict in (SUPPORTED, MOSTLY_ACCURATE)}
             for y, v in zip(parsed.all_years, verdicts) if v.evidence])] if c],
    )


async def _interpreted(text: str, parse_text: str, parsed: ParsedClaim, client_ip: Optional[str],
                       started: float, note: str = "") -> Optional[VerificationV2]:
    """The claim read by one small call and answered by the engine, or None."""
    from services import interpret, reader
    if reader.available():
        r = await reader.read(parse_text, client_ip)
        v = await reader.judge(r, parse_text, parsed) if r is not None else None
        if v is None or (v.verdict == NO_VERDICT and v.reason != NO_VALUE_IN_CLAIM):
            return None
        said = "; ".join(r.describe)
        cached, cost, calls = r.cached, r.cost_usd, r.model_calls
    else:
        q = await interpret.interpret(parse_text, client_ip)
        if q is None:
            return None
        v = await interpret.run(q, parse_text, parsed)
        if v is None or v.verdict == NO_VERDICT:
            return None
        v = interpret.cap(v)
        said, cached, cost, calls = q.describe(), q.cached, q.cost_usd, q.model_calls
    shown = parsed
    if v.evidence and v.evidence[0].geography.level != "nation":
        shown = replace(parsed, geography=v.evidence[0].geography)
    result = _verdict_to_result(text, replace(shown, aside=""), v, started)
    result.tier = "dataset"
    result.model_calls = calls
    result.notes.append(f"interpreted ({'cached' if cached else f'${cost:.5f}'}): {said}"
                        + (f"; {note}" if note else "") + "; figure from the agency")
    return result


_ONE_IN = re.compile(r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine)\s+(?:in|out of)\s+(?:every\s+)?"
                     r"(?:\d{1,3}(?![\d,])|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty)\b", re.I)


_OF_EVERYONE = re.compile(
    r"\s*(?:of\s+)?(?:(?:all|the|every|our|us|these|american|u\.?s\.?|total)\s+)*(?:"
    r"people|persons?|americans?|residents?|adults?|workers?|households?|families|homes|us|citizens|children|kids|teens?|teenagers?|"
    r"women|men|seniors?|(?:black|white|hispanic|latino|asian|young|older|working[- ]age)\s+\w+|\w+ans|\w+ers|"
    r"(?:is|are|was|were|has|have|had|lacks?|lacked|lived?|lives|went|goes|go|did|does|do|in)\b|[,.;?!]|$)", re.I)


def _share_in_words(parsed: ParsedClaim, text: str) -> ParsedClaim:
    """"One in twelve had no insurance" states 8.3%, and "3 in 10" states 30%,
    not 3%."""
    m = _ONE_IN.search(text) if parsed.metric is not None else None
    if m is None:
        return parsed
    from services import compute
    if parsed.claimed_value is not None:
        of_share = re.sub(r"[^\d.]", "", parsed.claimed_value.raw or "") in \
            re.findall(r"\d+", compute.digits(m.group(0)))
        if not of_share:
            return parsed               # another figure is the claim's
    q, held = compute.amount(m.group(0)), compute.how(text, m.group(0))
    if q is None or q.family != PERCENT or parsed.metric.family != PERCENT:
        return replace(parsed, claimed_value=None)
    if not _OF_EVERYONE.match(text[m.end():]):
        # "One in four unemployed Americans", "three out of four states": a
        # share of something else, which this metric does not measure.
        return replace(parsed, claimed_value=None, metric=None)
    # Its two numbers would otherwise read as two figures.
    again = parse_claim(f"{text[:m.start()]}{q.magnitude:.1f}% of{text[m.end():]}")
    if again.metric is None or again.metric.metric != parsed.metric.metric:
        again = parsed
    return replace(again, text=parsed.text, claimed_value=q, comparator="equals" if held == "nearly" else held)


async def _half_read(text: str, parse_text: str, parsed: ParsedClaim, v: Verdict, phrase: str,
                     allow_grounding: bool, client_ip: Optional[str], started: float) -> VerificationV2:
    """The rules judged the claim without the phrase that changes it
    ("strictly along party lines"). The reader takes it whole; without one,
    the official record is shown and no verdict given."""
    if allow_grounding:
        whole = await _interpreted(text, parse_text, parsed, client_ip, started, note=f"the rules do not read \u201c{phrase}\u201d")
        if whole is not None:
            return whole
    held = replace(v, verdict=NO_VERDICT, confidence=LOW, reason=HALF_READ)
    result = _verdict_to_result(text, replace(parsed, aside=""), held, started)
    result.caveats = [f"The claim also says \u201c{phrase}\u201d, which this check does not read, so there is no verdict."] \
        + list(result.caveats)
    result.notes.append("the rules read only part of the claim; the record is shown without a verdict")
    return result


async def _cps_income(parsed: ParsedClaim) -> Optional[Verdict]:
    """Median household income against Census's CPS figure, the one its
    report headlines, when the ACS figure is a near miss."""
    if parsed.metric is None or parsed.metric.metric != "median_household_income":
        return None
    if parsed.geography is not None and parsed.geography.level != "nation":
        return None
    from services import derived
    year = parsed.year or datetime_now_year() - 1
    try:
        dp = await derived.cps_median_income(year)
    except Exception:  # noqa: BLE001
        logger.exception("CPS income lookup failed")
        return None
    return assess(parsed, [dp]) if dp is not None else None


async def _cps_poverty(parsed: ParsedClaim) -> Optional[Verdict]:
    """The poverty rate against the official (CPS) measure, the one Census
    headlines, when the ACS figure is a near miss."""
    if parsed.metric is None or parsed.metric.metric != "poverty_rate":
        return None
    if parsed.geography is not None and parsed.geography.level != "nation":
        return None
    from evidence.sources import census as census_source
    year = parsed.year or datetime_now_year() - 1
    try:
        dp = await census_source.official_poverty(year)
    except Exception:  # noqa: BLE001
        logger.exception("Official poverty lookup failed")
        return None
    return assess(parsed, [dp]) if dp is not None else None


_EIA_WAIT = 8.0


async def _eia_gas(parsed: ParsedClaim) -> Optional[Verdict]:
    """A gas price against EIA's U.S. retail average (regular, all
    formulations), the figure news reports quote, when BLS's average price is
    a near miss. The two surveys differ by a few cents a gallon."""
    if parsed.metric is None or parsed.metric.metric != "gas_price":
        return None
    if parsed.geography is not None and parsed.geography.level != "nation":
        return None
    from evidence.datasets import Candidate, eia
    c = Candidate(provider="eia", id="PET.EMM_EPMR_PTE_NUS_DPG",
                  title="U.S. Regular All Formulations Retail Gasoline Prices (Dollars per Gallon)",
                  units="Dollars per Gallon", frequency="weekly, monthly, annual",
                  meta={"route": "petroleum/pri/gnd"})
    year = parsed.year or datetime_now_year() - 1
    try:
        # EIA's API can take 30 seconds or more; the answer is cached once it
        # comes, so a slow first try keeps the BLS answer and later ones hit.
        dp = await asyncio.wait_for(asyncio.shield(eia.fetch(c, year, parsed.month)), _EIA_WAIT)
    except asyncio.TimeoutError:
        logger.info("EIA gasoline lookup slower than %ss; BLS answer kept", _EIA_WAIT)
        return None
    except Exception:  # noqa: BLE001 — the BLS answer stands without it
        logger.exception("EIA gasoline lookup failed")
        return None
    if dp is None:
        return None
    dp = replace(dp, metric=parsed.metric.metric, label="Average retail price of regular gasoline (EIA)")
    return assess(parsed, [dp])


# Verbs that say a figure was arrived at, not averaged.
_REACHED_RE = re.compile(
    r"\b(?:hit|hits|hitting|reached|reaches|reaching|peaked|peaking|topped|"
    r"(?:rose|risen|climbed|jumped|surged|soared|spiked|shot up|fell|fallen|dropped|declined|dipped|sank|slid|"
    r"plunged|tumbled|eased|slowed|cooled|falling|rising|dropping|climbing)\s+to|"
    r"bottomed(?: out)?|as (?:high|low) as|a (?:high|low|peak) of)\b", re.IGNORECASE)
_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
                "October", "November", "December")


async def _reached_in_year(parsed: ParsedClaim, base: Verdict) -> Optional[Verdict]:
    """A claim that a monthly figure "hit", "reached" or "fell to" a level in a
    year, which the year's average does not match.

    "Unemployment fell to 3.9% in 2021" is true (December) though 2021
    averaged 5.3%; "inflation hit 9.1% in 2022" is true (June) though the
    year's rate was 8.0%. Held to the average, both came back Contradicted.
    So each month of that year is read, newest first, and if one matches the
    claim, that month is the answer, with the year's average stated beside it.
    """
    spec = parsed.metric
    if (spec is None or spec.source != "BLS" or spec.bls_kind not in ("rate", "cpi_yoy", "price")
            or parsed.year is None or parsed.month is not None or parsed.quarter is not None
            or parsed.claimed_value is None or parsed.is_trend_claim or not base.evidence
            or eia_prices.serves(spec, parsed.geography)):     # twelve EIA requests is too slow
        return None
    reached = bool(_REACHED_RE.search(parsed.text))
    # A 12-month change has two official readings for a year: the change in
    # the annual average, and the 12 months to December, which is the one the
    # December release headlines ("inflation was 3.4% in 2023"). A claim that
    # misses the first is tried against the second before it is called wrong.
    if reached:
        months = range(12, 0, -1)
    elif spec.bls_kind == "cpi_yoy":
        months = (12,)
    else:
        return None
    average = base.evidence[0].display_value()
    for month in months:
        in_month = replace(parsed, month=month)
        try:
            got = await fetch_structured(in_month)
        except SourceUnavailable:
            return None
        if not got:
            continue                      # not published yet
        v = assess(in_month, got)
        if v.verdict == SUPPORTED:
            when = f"{_MONTH_NAMES[month - 1]} {parsed.year}"
            if reached:
                more = (f"The claim says it reached that level in {parsed.year}; the {parsed.year} average "
                        f"was {average}.")
                note = f"Read as the level reached in {when}, not the {parsed.year} average ({average})."
            else:
                more = (f"That is the change over the 12 months to December {parsed.year}; the change in the "
                        f"{parsed.year} annual average was {average}.")
                note = (f"Read as the 12 months to December {parsed.year}. The change in the annual average, "
                        f"the other official figure for the year, was {average}.")
            return replace(v, confidence=MEDIUM, headline=f"{v.headline.rstrip('.')}. {more}",
                           caveats=list(v.caveats) + [note])
    return None


async def _with_record(text: str, parsed: ParsedClaim, v: Verdict):
    """A figure that also claims a record ("3.4%, the lowest since 1969"): the
    record is checked too, against every month in its window."""
    from services import derived
    if parsed.claimed_value is None or v.verdict not in (SUPPORTED, MOSTLY_ACCURATE):
        return v, parsed
    rec = await derived.record_aside(text)
    if rec is None:
        return v, parsed
    parsed = replace(parsed, aside="")
    if rec.verdict == SUPPORTED:
        return replace(v, caveats=v.caveats + [f"The record checks out too: {rec.headline}"]), parsed
    return replace(v, verdict=MISLEADING, headline=f"{v.headline} But: {rec.headline}",
                   caveats=v.caveats + rec.caveats), parsed


def datetime_now_year() -> int:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).year


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-Z0-9\"\u201c$])|\n+")
_FIGURE = re.compile(r"\d")
_YEAR_ONLY = re.compile(r"^(?:19|20)\d\d$")


def one_sentence(text: str) -> Tuple[str, bool]:
    """A highlighted paragraph, cut to the sentence most worth checking: the one
    with a figure in it, an official statistic named, and the most specifics.
    Returns (sentence, whether it was cut)."""
    limit = config.AI_MAX_CLAIM_CHARS
    if len(text) <= limit and len(text.split()) <= 60:
        return text, False
    parts = [p.strip() for p in _SENTENCE_SPLIT.split(text) if p and p.strip()]
    best, best_score = None, -1.0
    for i, p in enumerate(parts):
        if len(p) > limit or len(p.split()) < 4:
            continue
        nums = re.findall(r"\d[\d,.]*", p)
        score = 0.0
        if any(not _YEAR_ONLY.match(n.rstrip(".,")) for n in nums):
            score += 3
        if nums:
            score += 1
        try:
            if parse_claim(p).metric is not None:
                score += 2
        except Exception:  # noqa: BLE001
            pass
        from services import regulatory
        if regulatory.topic(p):
            score += 1
        score -= i * 0.01  # earlier sentences win ties
        if score > best_score:
            best, best_score = p, score
    if best is None:
        # No sentence fits: the start of the text, cut at a word.
        best = text[:limit].rsplit(" ", 1)[0]
    return best, True


# How long ago a claim must have been made before "is" stops meaning today.
_STILL_NOW_DAYS = 45
_SAID_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
                "October", "November", "December")


def as_said(text: str, said_on) -> Optional[tuple]:
    """(the claim with its period written in, that period in words) for a
    claim that names no period and was made some time ago; None otherwise.

    "The unemployment rate is 8.3%" said in February 2012 is a claim about the
    figure that was newest then, January 2012's. Checked today with no date,
    it is held against this month's and marked wrong. For a monthly series the
    newest figure on a given day is the month before; for the rest, the year
    before.
    """
    from datetime import date as _date
    if said_on is None or (_date.today() - said_on).days <= _STILL_NOW_DAYS:
        return None
    p = parse_claim(text)
    if p.metric is None or p.year is not None or p.quarter is not None or p.has_unresolved_period \
            or p.structured_blocker or p.claimed_value is None:
        return None
    if p.metric.source in ("BLS", "FRED"):
        month = said_on.month - 1 or 12
        year = said_on.year if said_on.month > 1 else said_on.year - 1
        period = f"{_SAID_MONTHS[month - 1]} {year}"
    else:
        period = str(said_on.year - 1)
    return f"{text.rstrip(' .!?')} in {period}", period


def _named_headline(dp) -> str:
    from claims.verdict import _long_date
    from evidence.citation import agency_short
    from evidence.datapoint import POINT_IN_TIME
    where = "" if dp.geography.level == "nation" else f" in {dp.geography.name}"
    if dp.observed.kind == POINT_IN_TIME and dp.observed.record_date:
        when = f"as of {_long_date(dp.observed.record_date)}"
    else:
        when = f"for {dp.observed.describe(short=True)}"
    return f"{dp.label}{where}: {dp.display_value()} {when}, according to {agency_short(dp.source)}."


async def _named_local(text: str, parsed: ParsedClaim, started: float) -> Optional[VerificationV2]:
    """"median household income in Pasadena CA": a figure named for a city,
    county, ZIP code or neighborhood. The Census Bureau's own figure answers
    it, as a lookup does, free; a paid search could only look for the page."""
    from services import dataset_tier
    from services.lookup import _titled, _with_state, reads_as_claim
    geo = parsed.geography
    if geo is not None and geo.level == "zcta" and parsed.claimed_value is not None \
            and str(int(parsed.claimed_value.magnitude)).zfill(5) == geo.fips:
        parsed = replace(parsed, claimed_value=None)        # the ZIP Code itself, read as a figure
    if (parsed.metric is None or parsed.claimed_value is not None or geo is None or not geo.name
            or geo.level not in ("place", "county", "metro", "zcta", "unknown")
            or parsed.year_is_future or len(text.split()) > 12 or reads_as_claim(text)):
        return None
    if geo.level == "unknown":
        geo = replace(geo, name=_titled(_with_state(geo.name)))
    try:
        dps, note = await dataset_tier.local_datapoints(text, replace(parsed, geography=geo), forgiving=True)
    except SourceUnavailable:
        return None
    if not dps:
        return None
    judged = replace(parsed, geography=dps[0].geography)
    verdict = assess(judged, dps)
    if verdict.verdict != NO_VERDICT or verdict.reason != NO_VALUE_IN_CLAIM or not verdict.evidence:
        return None
    named = _verdict_to_result(text, judged, verdict, started)
    named.headline = _named_headline(verdict.evidence[0])
    if note:
        named.caveats = [note] + list(named.caveats)
    named.notes.append("names a local figure: the official figure, no model call")
    return named


def _undated_caveat(v: VerificationV2) -> str:
    """Say which period an undated claim was held to, as the evidence shows it."""
    ev = v.evidence[0] if v.evidence else {}
    label, kind = ev.get("period_label"), ev.get("period_kind")
    if label and kind == "monthly":
        what = f"the newest month, {label}"
    elif label and kind == "annual":
        what = f"{label}, the newest full year"
    elif label:
        what = f"{label}, the newest figure"
    else:
        what = "the newest figure"
    return f"The claim names no date, so it was checked against {what}. If it was said earlier, give the date it was said."


# How a level moved over the month, in the words reports use. Only when the
# verb leads to the level ("rose 8 cents to $38.10", "held steady at 4.0%"),
# so the level is what was checked and the move is said about the same month.
_MOVE_FLAT_RE = re.compile(
    r"\b(?:held steady|held|holding steady|stayed|remained|was unchanged|were unchanged|unchanged|"
    r"was steady|were steady|steady|held flat|was flat|were flat|flat)\s+(?:at|on)\b", re.I)
_MOVE_RE = re.compile(
    r"\b(?P<verb>rose|risen|increased|climbed|edged up|ticked up|went up|grew|jumped|gained|"
    r"fell|fallen|declined|dropped|decreased|edged down|ticked down|went down|slipped|dipped)"
    r"(?:\s+by)?(?P<amount>\s+(?:[^.;:]|\.(?=\d)){1,40}?)?\s+to\b", re.I)
_DOWN_VERBS = {"fell", "fallen", "declined", "dropped", "decreased", "edged down", "ticked down",
               "went down", "slipped", "dipped"}
_OTHER_SPAN_RE = re.compile(r"\b(?:years?|yearly|annual\w*|decades?|since|quarters?|12 months|twelve months)\b", re.I)
_TO_A_DATE_RE = re.compile(r"\s*(?:the\s+)?(?:" + "|".join(_MONTH_NAMES) + r"|(?:19|20)\d\d\b)", re.I)
_POINTS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:percentage\s+)?points?\b", re.I)
_CENTS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*cents?\b", re.I)


def _said_move(text: str, unit: str) -> Optional[Tuple[str, Optional[float], str]]:
    """(direction, amount or None, the words) for the move the claim states."""
    flat = _MOVE_FLAT_RE.search(text)
    if flat:
        return "flat", None, flat.group(0).rsplit(" ", 1)[0]
    m = _MOVE_RE.search(text)
    if not m:
        return None
    direction = "down" if m.group("verb").lower() in _DOWN_VERBS else "up"
    words = (m.group("amount") or "").strip()
    if _OTHER_SPAN_RE.search(words) or _TO_A_DATE_RE.match(text, m.end()):
        return None                 # "rose 4.1% over the year to December": not the move since last month
    amount = None
    if words:
        pts, cents = _POINTS_RE.search(words), _CENTS_RE.search(words)
        if pts and unit == "percent":
            amount = float(pts.group(1))
        elif cents and unit == "usd":
            amount = float(cents.group(1)) / 100
        elif unit == "usd" and re.fullmatch(r"\$\s*\d+(?:\.\d+)?", words):
            amount = float(words.replace("$", "").strip())
        elif "%" not in words and unit != "percent":
            # "rose 165,000 to 159.2 million": a count in the series' own unit.
            q = parse_quantity(words)
            if q is not None and q.family not in ("unknown", "percent"):
                amount = abs(q.magnitude)
        # "%" is left alone: a relative change or points, the claim does not say.
    return direction, amount, f"{m.group('verb')} {words}".strip()


async def _move_as_reported(parsed: ParsedClaim, year: int, month: int, py: int, pm: int,
                            revision: dict) -> Optional[Tuple[float, float]]:
    """(the month, the month before) as the archive the claim matches has them."""
    from datetime import date
    from services import derived
    s = (derived._FIRST_PRINT.get(parsed.metric.metric) or {}).get("M") if parsed.metric else None
    if s is None or parsed.metric.metric == "jobs_added" or not revision.get("archive"):
        return None
    day = date.fromisoformat(revision["archive"])
    now = await derived._as_published(parsed.metric.metric, s, date(year, month, 1), day)
    before = await derived._as_published(parsed.metric.metric, s, date(py, pm, 1), day)
    return (now, before) if now is not None and before is not None else None


async def _check_move(text: str, v: VerificationV2) -> VerificationV2:
    """A level checked for one month whose claim also says how it moved since
    the month before ("rose 8 cents to $38.10", "held steady at 4.0%"). The
    month before is read from the same series, and the move is held to it.
    Free: one more read of a series already fetched. Never raises."""
    try:
        if v.verdict not in (SUPPORTED, MOSTLY_ACCURATE) or v.tier != TIER_STRUCTURED or not v.evidence:
            return v
        ev = v.evidence[0]
        if ev.get("period_kind") != "monthly" or not ev.get("period_year") or len(v.evidence) != 1:
            return v
        parsed = parse_claim(text)
        spec = parsed.metric
        if spec is None or spec.source != "BLS" or spec.bls_kind in ("change",) or parsed.is_trend_claim:
            return v
        unit = ev.get("unit") or ""
        said = _said_move(text, unit)
        if said is None:
            return v
        direction, amount, words = said
        label = ev.get("period_label") or ""
        month_name = label.split(" ")[0]
        if month_name not in _SAID_MONTHS:
            return v
        month, year = _SAID_MONTHS.index(month_name) + 1, int(ev["period_year"])
        py, pm = (year - 1, 12) if month == 1 else (year, month - 1)
        before = await fetch_structured(replace(parsed, year=py, month=pm, present=False))
        if not before:
            return v
        prev, cur = before[0].quantity.magnitude, float(ev["value"])
        prev_shown, prev_label = before[0].display_value(), f"{_SAID_MONTHS[pm - 1]} {py}"
        step = 0.01 if unit == "usd" else 0.1 if unit == "percent" else 1.0
        delta = round(cur - prev, 6)
        moved = abs(delta) > step / 2

        def size(x: float) -> str:
            x = abs(x)
            if unit == "usd":
                return f"{round(x * 100):.0f} cents" if x < 1 else f"${x:,.2f}"
            if unit == "percent":
                return f"{x:.1f} point" + ("" if x <= 1 + 1e-9 else "s")
            return f"{x:,.0f}"
        actual = (f"{'up' if delta > 0 else 'down'} {size(delta)} from {prev_shown} in {prev_label}"
                  if moved else f"the same as in {prev_label} ({prev_shown})")

        verdict = v.verdict
        if direction == "flat":
            if not moved:
                note, verdict = f"It {words} as claimed: {actual}.", verdict
            elif abs(delta) <= step + 1e-9:
                note, verdict = (f"The claim says it {words}; it moved by the smallest step reported, "
                                 f"{actual}."), MOSTLY_ACCURATE
            else:
                note, verdict = f"The claim says it {words}, but it did not: {actual}.", CONTRADICTED
        else:
            right_way = moved and ((delta > 0) == (direction == "up"))
            if not right_way:
                note, verdict = f"The claim says it {words}, but it did not: {actual}.", CONTRADICTED
            elif amount is not None and abs(abs(delta) - amount) > step / 2 + 1e-9:
                note, verdict = f"The claim says it {words}; it moved {actual}.", MOSTLY_ACCURATE
            else:
                note = f"The move matches too: {actual}."
        if verdict == CONTRADICTED and direction != "flat" and v.revision:
            # The claim quotes the first report, since revised. Its move is
            # held to the month before as it stood in that same report.
            then = await _move_as_reported(parsed, year, month, py, pm, v.revision)
            if then is None:
                return v
            if (then[0] - then[1] > step / 2) if direction == "up" else (then[1] - then[0] > step / 2):
                v.caveats.append(f"As first reported it {words}, from {then[1]:g}% in {prev_label}; "
                                 f"both months have been revised since.")
                return v
            v.verdict = CONTRADICTED
            v.headline = (f"{ev.get('label', 'The figure')} was first reported as {then[0]:g}% in {label}, as claimed, but "
                          f"{prev_label} was {then[1]:g}% in the same report, so the claim's “{words}” is wrong.")
            v.notes.append(f"move since {prev_label} checked against the first reports")
            return v
        if verdict == CONTRADICTED:
            v.verdict = CONTRADICTED
            v.headline = (f"{ev.get('label', 'The figure')} was {ev.get('value_display')} in {label}, as claimed, "
                          f"but it was {actual}, so the claim's “{words}” is wrong.")
        elif verdict == MOSTLY_ACCURATE and v.verdict == SUPPORTED:
            v.verdict = MOSTLY_ACCURATE
            v.headline = f"{v.headline} {note}"
            note = ""
        v.caveats = ([note] if note else []) + list(v.caveats)
        v.notes.append(f"move since {prev_label} checked against the same series")
        return v
    except SourceUnavailable:
        return v
    except Exception:  # noqa: BLE001 — the level's answer stands without the move
        logger.exception("Move check failed for %r", (text or "")[:80])
        return v


async def verify(claim: str, allow_grounding: bool = True,
                 client_ip: Optional[str] = None, said_on=None) -> VerificationV2:
    """Verify a claim. Never raises; every failure becomes a stated reason.
    A paragraph is checked one sentence at a time: the most checkable one.
    `said_on` is the day the claim was made, when the caller knows it."""
    OUTAGES.set([])         # sources that fail during this check
    whole = (claim or "").strip()
    # People ask more than they state: "did the fda ban red dye", "is the
    # debt 36 trillion?". The question is checked as the claim it asks about.
    from claims import question
    asked = question.as_statement(whole) if len(whole.split()) <= 40 and "\n" not in whole else question.Asked(whole)
    typos = []
    if asked.changed:
        whole = asked.statement
    if len(whole.split()) <= 12 and parse_claim(whole).metric is None:
        fixed, typos = question.fix_typos(whole)
        if typos and parse_claim(fixed).metric is not None:
            whole = fixed
        else:
            typos = []
    v = await _verify_asked(whole, allow_grounding, client_ip, said_on)
    if asked.changed or typos:
        v.claim = (claim or "").strip() or v.claim
    if asked.changed:
        v.notes.append(f"asked as a question; checked as: {asked.statement}")
        if asked.yes_no and v.verdict in (SUPPORTED, CONTRADICTED) and v.headline:
            v.headline = f"{'Yes' if v.verdict == SUPPORTED else 'No'}. {v.headline}"
    for wrong, right in typos:
        v.caveats = [f"Read \u201c{wrong}\u201d as \u201c{right}\u201d."] + list(v.caveats)
    found = {}
    try:
        from services import depth
        found = await depth.analyse(whole, v)
        note = depth.reading_note(found.get("stress"), v)
        if note and note not in v.caveats:
            v.caveats = list(v.caveats) + [note]
    except Exception:  # noqa: BLE001 — an extra is never worth a failed answer
        logger.exception("Depth analysis failed for %r", (claim or "")[:80])
    try:
        from services import journey
        v.next = journey.next_steps((claim or "").strip(), v)
        # What the record does support comes first among the next checks: each is a claim this check marks Supported.
        true_instead = [{"label": r["statement"].rstrip("."), "query": r["statement"], "kind": "repair"}
                        for r in (found.get("repairs") or [])[:2]]
        if true_instead:
            v.next = (true_instead + [n for n in v.next if n["query"] not in {t["query"] for t in true_instead}])[:3]
    except Exception:  # noqa: BLE001 — a next step is never worth a failed answer
        logger.exception("Next steps failed for %r", (claim or "")[:80])
    # "How did my senators vote on it": the Senate's record is the answer so
    # far; whose two seats to pick out, only the reader can say. The card asks.
    from services import votes as votes_
    asked_as = (claim or "").strip()
    if votes_.asks_whose_senators(asked_as) and any(c.get("kind") == "chamber" and c.get("chamber") == "Senate"
                                                    for c in v.charts):
        v.ask = {"kind": "state", "query": asked_as[:400],
                 "label": "Which state is yours? It is kept on this device only, and sent only as part of your question."}
    return v


async def _verify_asked(claim: str, allow_grounding: bool = True,
                        client_ip: Optional[str] = None, said_on=None) -> VerificationV2:
    whole = (claim or "").strip()
    text, cut = one_sentence(whole)
    # A sentence picked from a passage about another country is about that
    # country, though it may not say so ("inflation was stronger than
    # expected" in a report on Japan).
    elsewhere = None
    if cut:
        from claims.geography import passage_country, resolve_geography, with_place
        if resolve_geography(text) is None:
            elsewhere = passage_country(whole)
    asked = text
    if elsewhere:
        text = with_place(text, elsewhere)
    dated = None if elsewhere else as_said(text, said_on)
    if dated is not None:
        # Free data only: the period is this service's reading, not the
        # claim's words, and a paid search on a reading is not worth its cost.
        v = await _verify_or_release(dated[0], False, client_ip, said_on)
        v = await _check_move(dated[0], v)
        v.claim = text
        said = f"{_SAID_MONTHS[said_on.month - 1]} {said_on.day}, {said_on.year}"
        if v.verdict in (SUPPORTED, MOSTLY_ACCURATE):
            v.caveats = [f"The claim names no period. It was read as {dated[1]}, the newest figure "
                         f"when it was said ({said})."] + list(v.caveats)
        elif v.verdict != NO_VERDICT and re.search(r"\b(?:now|right now|currently|today|at the moment|as of today)\b",
                                                   text, re.I):
            # "Now we have it down to 1.8%": the claim does name its period, the day it was said.
            v.caveats = [f"\u201cNow\u201d was read as {dated[1]}, the newest figure when it was said ({said})."] \
                + list(v.caveats)
        elif v.verdict != NO_VERDICT:
            # It does not match the figure of the time. The claim may be about
            # another period, so this is not a finding that it is wrong.
            v = VerificationV2(
                claim=text, verdict=NO_VERDICT, confidence=LOW, reason=PERIOD_NOT_STATED,
                headline=(f"The claim names no period. Read as {dated[1]}, the newest figure when it was "
                          f"said ({said}), it does not match; it may be about another period."),
                evidence=v.evidence, tier=v.tier, elapsed_seconds=v.elapsed_seconds, parsed=v.parsed,
                notes=list(v.notes) + ["period taken from the date the claim was said"])
    else:
        v = await _verify_or_release(text, allow_grounding, client_ip, said_on)
        v = await _check_move(text, v)
        if said_on is None and v.verdict != NO_VERDICT and v.tier in (TIER_STRUCTURED,):
            p = parse_claim(text)
            if p.metric is not None and p.year is None and p.quarter is None:
                # One note about the date: this one says which period, so
                # the release reader's shorter one goes.
                v.caveats = [c for c in v.caveats if not c.startswith("The claim doesn't name the year")] \
                    + [_undated_caveat(v)]
    if elsewhere:
        v.caveats = [f"The highlighted text is about {elsewhere}, so the sentence was checked as being about "
                     f"{elsewhere}."] + list(v.caveats)
    if cut:
        v.caveats = [f"Only one sentence of the highlighted text was checked: \u201c{asked}\u201d"] + list(v.caveats)
    return v


async def _verify_or_release(text: str, allow_grounding: bool, client_ip: Optional[str],
                             said_on=None) -> VerificationV2:
    """The engine's answer; where it has none, the figures read the way an
    agency's release states them (services/releases.py). A sentence that reader
    understands is tried there before any paid search."""
    from services import releases
    day = said_on.isoformat() if said_on else ""
    readable = releases.reads(text)
    first = releases.dated_by_release(text)     # asked before the engine, which would use last year
    started = time.monotonic()
    got = await releases.check(text, said_on) if first else None
    if got is None:
        v = await _verify_one(text, allow_grounding and not readable, client_ip, said_on=day)
        if readable and v.verdict == CONTRADICTED and releases.monthly_move(text):
            got = await releases.check(text, said_on)
            if got is None or got.verdict != SUPPORTED:     # only a true monthly figure overturns it
                return v
        elif not readable or v.verdict != NO_VERDICT:
            return v
        else:
            got = None if first else await releases.check(text, said_on)
        if got is None:     # nothing answered: the paid steps still get their turn
            return await _verify_one(text, True, client_ip, said_on=day) if allow_grounding else v
    parsed = replace(parse_claim(text), metric=None, claimed_value=None, aside="")
    out = _verdict_to_result(text, parsed, got, started)
    if len(got.evidence) > 1:       # each figure beside its own official one
        out.points = [_point(Verdict(verdict=d.extra["verdict"], confidence=got.confidence, headline="",
                                     claimed_display=d.extra["claimed"], evidence=[d]), d.label)
                      for d in got.evidence[:6]]
    out.notes.append("read as a release states it; checked against the agency's series, no model call")
    return out


async def _verify_one(claim: str, allow_grounding: bool = True,
                      client_ip: Optional[str] = None, said_on: str = "") -> VerificationV2:
    started = time.monotonic()
    text = (claim or "").strip()
    if not text:
        return VerificationV2(
            claim="", verdict=NO_VERDICT, confidence=LOW,
            headline="No claim was provided.", reason="claim_states_no_checkable_value",
        )

    from services import derived, reader
    from claims.parser import plain_dates
    from claims import coverage
    parse_text, office_note = derived.took_office(coverage.not_until(plain_dates(coverage.asserted(text))))
    parsed = _share_in_words(parse_claim(parse_text), parse_text)
    if office_note:
        parsed = replace(parsed, aside=office_note)
    blocked = _structured_is_applicable(parsed)

    # A year that has not happened has no figure; nothing to search for.
    if parsed.year_is_future and parsed.metric is not None:
        return VerificationV2(
            claim=text, verdict=NO_VERDICT, confidence=LOW,
            headline=(f"No official figure for {parsed.year} exists yet: that period has not "
                      f"happened or has not been published."),
            reason=PERIOD_UNAVAILABLE, tier=TIER_NONE,
            elapsed_seconds=round(time.monotonic() - started, 2),
            parsed=_parsed_summary(parsed),
        )

    # Claims answered by working through the agency's full series (a
    # direction, a change since a date, a record, a revision): free, exact.
    computed = await derived.check(parse_text, parsed)
    if computed is None:
        from claims.parser import income_band as _band
        if _band(parse_text):
            # Area Median Income and HUD income limits: HUD's own table.
            from services import ami
            computed = await ami.check(parse_text, parsed)
            if computed is not None and computed.verdict == NO_VERDICT:
                computed = None
    how = "computed from the full official series; no model call"
    if computed is None:
        # What a regulator did: FDA approvals, labels, recalls, shortages;
        # FTC fraud data and rules. The agency's own record, read for free.
        from services import regulatory
        computed = await regulatory.check(parse_text, parsed)
        how = "checked against the agency's own record; no model call"
    past = parsed.year is None and bool(coverage.past_time(parse_text))
    if computed is None and not past:
        # No figure stated: a direction or a judgment ("is inflation going
        # down", "is unemployment high"), answered from the series itself.
        from services import context
        computed = await context.check(parse_text, parsed)
        computed = computed and replace(computed, rule="context")
        how = "answered from the agency's full series; no model call"
    overlooked = (coverage.overlooked(parse_text, computed.rule, computed.verdict == CONTRADICTED)
                  or coverage.place_missed(parse_text, computed)) if computed is not None else None
    if overlooked and computed.verdict != NO_VERDICT:
        return await _half_read(text, parse_text, parsed, computed, overlooked, allow_grounding, client_ip, started)
    if computed is not None:
        # The computed check covers the whole claim, records included.
        result = _verdict_to_result(text, replace(parsed, aside=office_note), computed, started)
        result.notes.append(how)
        return result

    if blocked is None and _is_two_point(parsed):
        two = await _verify_two_points(text, parsed, started)
        if two is not None and (two.verdict != NO_VERDICT or not allow_grounding):
            return two
    structured_ran = False
    if blocked is None and "mind" in coverage.kinds(parse_text):
        blocked = NOT_EMPIRICAL         # "most Americans want the minimum wage abolished" is not about the wage
    unplaced = ""
    if past and (blocked is None or parsed.geography and blocked == GEOGRAPHY_UNSUPPORTED
                 and coverage.past_time(f"when {parsed.geography.name}")):
        # "Unemployment never dipped under 7% in his first term": today's 4.0% settles nothing.
        blocked, unplaced = UNRESOLVED_PERIOD, ("The claim is about a past time it does not date, so the newest figure "
                                                "can't settle it.")
    elif blocked is None and parsed.claimed_value is None and parsed.geography is not None and parsed.geography.level == "state" \
            and len(coverage.states_named(parse_text)) > 1:
        blocked, unplaced = TREND_CLAIM, "The claim compares states; one state's figure can't settle it."

    if blocked is None:
        structured_ran = True
        try:
            evidence = await fetch_structured(parsed)
        except SourceUnavailable as e:
            # Do not fall through to "not published". The source failed: a
            # published fact-check or the web search may still answer.
            logger.warning("Source unavailable for %r: %s", text[:80], e)
            return await _source_down(text, parsed, [e.source], allow_grounding, client_ip, started, said_on)
        except Exception:
            # An unexpected failure here is OUR bug, not an absence of data.
            # Falling through to evidence=[] would report it as "not published".
            logger.exception("Structured lookup failed for %r", text[:120])
            return VerificationV2(
                claim=text, verdict=NO_VERDICT, confidence=LOW,
                headline=("Verification could not be completed due to an internal "
                          "error. This is not a judgment about the claim."),
                reason="source_unavailable",
                tier=TIER_NONE,
                elapsed_seconds=round(time.monotonic() - started, 2),
                parsed=_parsed_summary(parsed),
                notes=["degraded: internal error in structured lookup"],
            )

        if not evidence:
            why = await eia_prices.no_series(parsed.metric, parsed.geography)
            if why and allow_grounding and parsed.claimed_value is not None:
                # A figure is claimed and EIA has none for that state: the search may find another source's.
                blocked, structured_ran = GEOGRAPHY_UNSUPPORTED, False
            elif why:
                # Oregon's gasoline: EIA surveys nine states, and a region's average is not a state's.
                return VerificationV2(
                    claim=text, verdict=NO_VERDICT, confidence=LOW, headline=why, reason=GEOGRAPHY_UNSUPPORTED,
                    tier=TIER_NONE, elapsed_seconds=round(time.monotonic() - started, 2),
                    parsed=_parsed_summary(parsed), notes=["EIA publishes no series for that state; no model call"])

        if evidence:
            base = assess(parsed, evidence)
            denies = parsed.comparator == "not equal"
            if denies and base.verdict == SUPPORTED:
                # "Was not X" is wrong if any official reading is X: the first
                # release, the December figure, the other survey. Each reading
                # that rescues "was X" sinks "was not X".
                said = replace(parsed, comparator="equals", negated=False)
                said_base = assess(said, evidence)
                for other in (lambda: derived.first_print_match(said, said_base),
                              lambda: _reached_in_year(said, said_base),
                              lambda: _cps_income(said), lambda: _cps_poverty(said), lambda: _eia_gas(said)):
                    try:
                        hit = await other()
                    except Exception:  # noqa: BLE001
                        logger.exception("Another reading failed for %r", text[:80])
                        continue
                    if hit is not None and hit.verdict == SUPPORTED and hit.evidence:
                        base = assess(parsed, hit.evidence)
                        break
            if not denies and base.verdict in (MOSTLY_ACCURATE, CONTRADICTED):
                # The claim may quote the first release, revised since.
                first = await derived.first_print_match(parsed, base)
                if first is not None:
                    base = first
            if not denies and base.verdict in (MOSTLY_ACCURATE, CONTRADICTED):
                # "Fell to 3.9% in 2021": a level reached that year, not its average.
                reached = await _reached_in_year(parsed, base)
                if reached is not None:
                    base = reached
            if _alternate_measure_applies(parsed, base):
                alt = await _cps_income(parsed) or await _cps_poverty(parsed) or await _eia_gas(parsed)
                if alt is not None and alt.verdict in (SUPPORTED, MOSTLY_ACCURATE):
                    base = alt
            base, parsed = await _with_record(parse_text, parsed, base)
            from services import interpret
            if interpret.misread_suspected(parsed, base):
                # 720,000 people against the U.S. population: more likely
                # the claim was misread than wrong.
                if allow_grounding:
                    # Read it again.
                    fixed = await _interpreted(text, parse_text, parsed, client_ip, started,
                                               note="rules' reading looked wrong (figures 20x apart)")
                    if fixed is not None:
                        return fixed
                else:
                    # Nothing here can read it again (a passage, a shared
                    # link, a tool call: free data only). "Contradicted" on a
                    # reading that is probably wrong is worse than no answer.
                    return VerificationV2(
                        claim=text, verdict=NO_VERDICT, confidence=LOW, reason=UNSURE_READING,
                        headline=("The official figure found is very far from the claim's, which usually "
                                  "means the claim is about a different measure or place."),
                        evidence=[d.to_dict() for d in base.evidence], tier=TIER_STRUCTURED,
                        elapsed_seconds=round(time.monotonic() - started, 2),
                        parsed=_parsed_summary(parsed),
                        notes=["rules' reading looked wrong (figures 20x apart); not re-read on free data"])
            verdict = _soften_for_alternate_measure(parsed, base)
            overlooked = coverage.overlooked(parse_text, "figure", verdict.verdict == CONTRADICTED) \
                or coverage.place_missed(parse_text, verdict)
            if overlooked and verdict.verdict != NO_VERDICT:
                return await _half_read(text, parse_text, parsed, verdict, overlooked, allow_grounding, client_ip,
                                        started)
            if verdict.verdict == NO_VERDICT and verdict.reason == NO_VALUE_IN_CLAIM and verdict.evidence:
                from services.lookup import reads_as_claim
                if allow_grounding and reader.available() and coverage.asserts(text):
                    # "A bigger deficit in 2021 than in 2020" states no figure
                    # the rules can see, but it is a claim, not a lookup.
                    whole = await _interpreted(text, parse_text, parsed, client_ip, started, note="no figure stated")
                    if whole is not None and whole.verdict != NO_VERDICT:
                        return whole
                if not reads_as_claim(text) and "mind" not in coverage.kinds(parse_text):
                    # "unemployment rate in Ohio": a figure named, not a claim
                    # made. The official figure is the answer; a paid search
                    # could only say there is nothing to judge.
                    named = _verdict_to_result(text, parsed, verdict, started)
                    named.headline = _named_headline(verdict.evidence[0])
                    named.notes.append("names a figure rather than stating one: the official figure, "
                                       "no model call")
                    return await _with_trend(named, parsed, verdict)
            # A near miss that another official measure might explain is sent
            # to the search, but the search can only upgrade it (to Supported,
            # when the claim matches e.g. an earlier BEA estimate exactly). If
            # it finds nothing better, the near miss stands.
            near_miss = base.verdict == MOSTLY_ACCURATE
            fallback = base if near_miss else verdict
            # A structured answer that landed cleanly is the best outcome: exact
            # number, stated period, zero model calls.
            if verdict.verdict != NO_VERDICT or not allow_grounding:
                return await _with_trend(_verdict_to_result(text, parsed, fallback, started), parsed, fallback)
            # The reader costs a fiftieth of a search and judges the claim whole.
            if reader.available():
                got = await _interpreted(text, parse_text, parsed, client_ip, started)
                if got is not None:
                    return got
            # Otherwise fall through — grounding may still resolve it, and the
            # structured figure is carried along as context.
            hint = (
                f"A national figure with a similar name was retrieved and did not settle the "
                f"claim: {verdict.headline} Use it only if the claim is about that same "
                f"figure; if the claim is about something else (a state or local law, another "
                f"program), ignore it and find the record the claim is about."
            )
            if allow_grounding:
                g = await _safe_ground(text, hint, client_ip, parsed.metric is not None, said_on)
                if g.ok:
                    result = _grounded_to_result(text, parsed, g, started)
                    if not near_miss or result.verdict == SUPPORTED:
                        # The figure fetched first is shown as a source only
                        # when the answer rests on its publisher, or when the
                        # search settled nothing and it is all there is.
                        if result.verdict == NO_VERDICT or any(_rests_on(g, d) for d in verdict.evidence):
                            result.evidence = [d.to_dict() for d in verdict.evidence]
                        result.notes.append("structured lookup ran first and did not settle it")
                        return result
                if near_miss:
                    kept = _verdict_to_result(text, parsed, base, started)
                    kept.model_calls = g.model_calls
                    if g.ok:
                        kept.notes.append("AI search found no official figure the claim "
                                          "matches exactly")
                    return kept
            return _verdict_to_result(text, parsed, fallback, started)

    # A series that exists but has no row for the requested period is a
    # different situation from having no series at all, and the caller can act
    # on the difference: one resolves by waiting for publication, the other
    # never resolves. Collapsing both into "Inconclusive" is exactly what made
    # the old output useless.
    if structured_ran and parsed.metric is not None:
        unresolved_reason = PERIOD_UNAVAILABLE
        unresolved_headline = (
            f"No official {parsed.metric.label.lower()} figure is published for "
            f"{parsed.year or 'that period'} yet."
        )
    else:
        unresolved_reason = blocked or NO_SERIES
        unresolved_headline = unplaced or "None of the official data series we check covers this claim."

    local = await _named_local(text, parsed, started)
    if local is not None:
        return local
    down = list(OUTAGES.get() or [])
    if not allow_grounding:
        if down:
            # A checker needed a source that did not answer: this is an outage,
            # not "no official data covers this".
            return await _source_down(text, parsed, down, False, client_ip, started, said_on)
        return VerificationV2(
            claim=text, verdict=NO_VERDICT, confidence=LOW,
            headline=unresolved_headline,
            reason=unresolved_reason,
            tier=TIER_NONE,
            elapsed_seconds=round(time.monotonic() - started, 2),
            parsed=_parsed_summary(parsed),
        )

    # A greeting or an opinion ("hello", "Taxes are bad") has nothing for any
    # paid step to find. The search's own gate turned these away, but only
    # after the interpreter had already spent a call reading them.
    from evidence import ai_search
    why_not = ai_search.gate(text, parsed.metric is not None)
    if why_not and why_not.startswith(("That reads as an opinion", "That is too short")):
        return VerificationV2(
            claim=text, verdict=NO_VERDICT, confidence=LOW, headline=why_not, reason=NOT_EMPIRICAL,
            tier=TIER_NONE, elapsed_seconds=round(time.monotonic() - started, 2),
            parsed=_parsed_summary(parsed), notes=["not a checkable claim; no model call"])

    if down:
        # The dataset steps below read from the same sources: go to the
        # published fact-checks and the web search instead.
        return await _source_down(text, parsed, down, True, client_ip, started, said_on)

    # The reader: the claim translated into parts by one small call, each
    # judged exactly from agency data.
    from services import dataset_tier
    first = reader.available()
    if first:
        got = await _interpreted(text, parse_text, parsed, client_ip, started)
        if got is not None:
            return got
    # Before any web search: look for the figure in a government dataset.
    # Costs one small model call at most, often nothing (cached picks).
    ds = await dataset_tier.verify(text, parsed, client_ip, started)
    if ds is not None:
        return ds
    if not first:
        got = await _interpreted(text, parse_text, parsed, client_ip, started)
        if got is not None:
            return got
    # Then Claude, with the same datasets as tools: about $0.002, against a
    # web search's ~$0.03, and the figure is still the agency's own. Those
    # tools hold statistics, not FDA or FTC records, so an FDA or FTC claim
    # goes straight to search.
    from services import regulatory
    reg_hint = regulatory.search_hint(text)
    if not reg_hint:
        ds = await dataset_tier.verify_found(text, parsed, client_ip, started, said_on=said_on)
        if ds is not None:
            return ds

    hint = ""
    if parsed.structured_blocker and parsed.metric is not None:
        hint = (
            f"Do not answer with the all-population annual total for "
            f"{parsed.metric.label.lower()}: {parsed.structured_blocker}. Find the "
            f"figure for exactly what the claim describes."
        )
    if blocked == GEOGRAPHY_UNSUPPORTED and parsed.geography:
        if not parsed.geography.is_known:
            hint = (
                f"The claim names \"{parsed.geography.name}\", which could not be "
                f"resolved to the United States or a U.S. state, so no U.S. national "
                f"series was used. If it is a place outside the U.S. (or a city, or the "
                f"world), find the figure from that jurisdiction's own statistical agency."
            )
        else:
            hint = (
                f"The claim is about {parsed.geography.name}, which is below the level "
                f"the official series covers. Find a figure for that specific place."
            )

    from claims.parser import income_band
    band = income_band(text)
    if band:
        hint = (
            f"The claim is about an income band or HUD's Area Median Income (\u201c{band}\u201d), "
            f"not Census median household income. Use HUD's published income limits for that "
            f"area, year and household size (huduser.gov), or the local housing agency's own "
            f"table built from them (for New York City, HPD's area median income chart). If "
            f"the claim gives a definition, such as a range for \u201cmiddle income\u201d, say "
            f"whose definition it matches, if any; there is no single official one."
        )
    if reg_hint:
        # The free check read the agency's record and could not settle it (a
        # product it could not find, a year the data does not carry, a recall
        # another agency ran). Claude searches, told where the record lives.
        # These claims often state no number, so the figure gate does not apply.
        hint = f"{hint} {reg_hint}".strip()
    # A fact-checker has already published a check of this very claim: its
    # rating is the answer, named as theirs, and no search is paid for.
    published = await _published_check(text, parsed, started)
    if published is not None:
        return published
    g = await _safe_ground(text, hint, client_ip, parsed.metric is not None or bool(reg_hint), said_on)
    if not g.ok and g.skipped:
        # Deliberately not sent: a limit, or a claim the gate keeps away from
        # the paid tier. Not an outage, and nothing was spent.
        return VerificationV2(
            claim=text, verdict=NO_VERDICT, confidence=LOW,
            headline=(g.error if g.limited or g.error.startswith("That reads as")
                      else f"{unresolved_headline} {g.error}"),
            reason=unresolved_reason,
            tier=TIER_NONE, model_calls=0,
            elapsed_seconds=round(time.monotonic() - started, 2),
            parsed=_parsed_summary(parsed),
            notes=["degraded: ai limit reached"] if g.limited else [],
        )
    if not g.ok:
        return VerificationV2(
            claim=text, verdict=NO_VERDICT, confidence=LOW,
            headline=f"Could not retrieve evidence for this claim ({g.error}).",
            reason=unresolved_reason,
            tier=TIER_NONE, model_calls=g.model_calls,
            elapsed_seconds=round(time.monotonic() - started, 2),
            parsed=_parsed_summary(parsed),
        )
    return _grounded_to_result(text, parsed, g, started)


def to_response_dict(v: VerificationV2) -> Dict[str, Any]:
    from services.presentation import build_display
    out = asdict(v)
    out["display"] = build_display(v)
    return scrub(out)       # no configured key leaves in an answer, however it got there
