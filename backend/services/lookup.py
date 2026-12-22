"""Retrieval, not verification: give a writer the number and its citation.

`verify` answers "is this claim true", which requires the caller to already
suspect something. That is a rare motion. Looking a figure up while writing is
a constant one — and it is the same engine, pointed the other way: parse the
metric, period and geography, fetch the datapoint, and format its provenance.

The difference that matters is who chooses the question. In verification the
claim comes from a stranger's article, so narrow coverage means most claims go
unanswered. Here the user chooses the query, learns the boundary within a day,
and stops asking outside it — so the boundary has to be *legible*. Every
decline therefore names what is available instead of only what is missing.

Tier 1 only, by construction. A lookup that silently costs a model call is a
lookup someone stops trusting to be instant, and the grounded tier cannot
produce a citation with a series id and a stated period anyway — which is the
entire product.
"""
import difflib
import re
import time
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Dict, List, Optional

from claims.metrics import BY_METRIC, MetricSpec, all_metrics
from claims.geography import USPS, Geography, _state_from, resolve_geography
from claims.parser import parse_claim
from config import logger
from evidence.citation import render
from evidence.datapoint import Datapoint
from evidence.sources import SourceUnavailable, down_message
from evidence.datasets import finder
from utils.redact import scrub
from services import dataset_tier
from services.verify_v2 import fetch_structured, has_structured_adapter

# Reasons a lookup produced nothing. Each names a different fix, because
# "no data" covering an outage is the failure this codebase already paid for
# once: a dead adapter and a genuinely unavailable figure are not the same
# problem and must not read the same.
METRIC_UNKNOWN = "metric_not_recognised"
METRIC_NOT_WIRED = "metric_recognised_but_not_yet_wired"
QUALIFIER_UNSUPPORTED = "qualifier_not_covered_by_series"
GEOGRAPHY_UNSUPPORTED = "no_official_series_at_that_geography"
PERIOD_UNAVAILABLE = "not_published_for_that_period"
SOURCE_DOWN = "source_unavailable"
AMBIGUOUS = "query_matches_more_than_one_series"
PLACE_UNKNOWN = "place_not_recognised"

# Terse forms people type into a search box but never write into a sentence.
# They live here rather than in claims/metrics.py because that registry indexes
# the phrases a *claim* uses: an article says "the consumer price index rose",
# it does not say "cpi". Adding these there would change how claims parse, for
# the benefit of a motion claims do not have.
_QUERY_ALIASES = {
    "debt": "national_debt",
    "jobs": "nonfarm_employment",
    "payrolls": "nonfarm_employment",
    "employment": "nonfarm_employment",
    "wages": "avg_hourly_earnings",
    "earnings": "avg_hourly_earnings",
    "lfpr": "labor_force_participation",
    "participation": "labor_force_participation",
    "u3": "unemployment_rate",
}

# Terse forms that genuinely name more than one series. Guessing between them
# is how a writer ends up citing the index when they meant the rate, so the
# lookup asks instead.
_AMBIGUOUS_QUERIES = {
    "cpi": ("inflation_rate", "cpi_index"),
    "prices": ("inflation_rate", "producer_price_inflation"),
}

# Sources with a typed-datapoint adapter today. A suggestion pointing at a
# metric that cannot be fetched is worse than no suggestion.
def is_wired(spec: MetricSpec) -> bool:
    return has_structured_adapter(spec)


def wired_metrics() -> List[MetricSpec]:
    return [s for s in all_metrics() if is_wired(s)]


@dataclass
class LookupResult:
    query: str
    ok: bool
    reason: Optional[str] = None
    headline: str = ""
    value: Optional[str] = None
    metric: Optional[str] = None
    label: Optional[str] = None
    citations: Dict[str, str] = field(default_factory=dict)
    evidence: Optional[Dict[str, Any]] = None
    # Other periods retrieved alongside the answer, so "2023" can offer 2022
    # without a second round trip.
    also: List[Dict[str, Any]] = field(default_factory=list)
    # What the user could have asked instead. Populated on every decline.
    suggestions: List[Dict[str, str]] = field(default_factory=list)
    degraded: bool = False
    model_calls: int = 0
    elapsed_seconds: float = 0.0
    # How the figure was found, when it was not by the rules alone.
    note: str = ""
    # The rules found nothing, and an explicit search (Enter / Find) would
    # have Claude look through the datasets.
    deeper: bool = False
    # The same answer as a full claim check (display block and all), when the
    # query was answered by one: a client that can draw it shows that instead.
    check: Optional[Dict[str, Any]] = None


def _suggest(query: str, limit: int = 5) -> List[Dict[str, str]]:
    """The closest fetchable metrics to what the user typed.

    Matches against every phrase in the registry rather than the canonical id,
    because people type "jobless rate", not "unemployment_rate".
    """
    phrases: Dict[str, MetricSpec] = {}
    for spec in wired_metrics():
        phrases[spec.label.lower()] = spec
        for phrase in spec.phrases:
            phrases.setdefault(phrase.lower(), spec)

    hits = difflib.get_close_matches(query.lower(), list(phrases), n=limit * 2, cutoff=0.4)
    seen, out = set(), []
    for hit in hits:
        spec = phrases[hit]
        if spec.metric in seen:
            continue
        seen.add(spec.metric)
        out.append({"metric": spec.metric, "label": spec.label,
                    "source": spec.source, "example": f"{spec.phrases[0]} 2023"})
        if len(out) >= limit:
            break
    if not out:
        # No lexical overlap at all — show the shortest labels as a menu rather
        # than returning an empty hand.
        for spec in sorted(wired_metrics(), key=lambda s: len(s.label))[:limit]:
            out.append({"metric": spec.metric, "label": spec.label,
                        "source": spec.source, "example": f"{spec.phrases[0]} 2023"})
    return out


_PERIOD_WORDS = re.compile(r"\b(19\d{2}|20\d{2}|q[1-4]|fy\d{2,4}|in|for|the|rate|of)\b",
                           re.IGNORECASE)


def _query_stem(text: str) -> str:
    """What is left of a query once the period and filler words are removed."""
    return " ".join(_PERIOD_WORDS.sub(" ", text.lower()).split())


def _to_evidence(dp: Datapoint) -> Dict[str, Any]:
    return dp.to_dict()


# Words a search box adds around a metric and a place that are neither.
_FILLER = re.compile(
    r"\b(19\d{2}|20\d{2}|q[1-4]|fy\s?\d{2,4}|what|whats|is|was|are|the|of|in|for|at|"
    r"current|currently|latest|today|now|recent|annual|yearly|monthly|average|avg|"
    r"total|number|estimate|estimated|rate|data|stats|statistics|official|how|much|many)\b",
    re.IGNORECASE)


# Words a question is asked with, and names of people: never where a figure is for.
_NOT_A_PLACE = re.compile(
    r"\b(?:bad|good|high|low|crazy|still|really|so|too|very|did|does|do|is|are|was|were|has|have|vs|versus|under|"
    r"during|since|before|after|when|lower|lowered|raise|raised|up|down|going|rising|falling|right|rn|now|today|"
    r"trump|biden|obama|bush|clinton|reagan|harris|vance|president|administration|compared|than|and|or|not|"
    r"people|americans|percent|percentage|share|true|real|that|this|it|there|get|got|go|went|with|to|by|on|"
    r"cost|costs|price|prices|pay|paid|year|years|month|months|last|past|ago|ever|been|be|will|can|should|"
    r"my|our|your|i|we|you|they|a|an)\b", re.IGNORECASE)
_MONTH_WORD = re.compile(r"\b(january|february|march|april|may|june|july|august|september|october|november|"
                         r"december|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b\.?", re.IGNORECASE)


def _with_state(rest: str) -> str:
    """"austin tx" -> "austin, tx"; "salem new york" -> "salem, new york"."""
    words = rest.replace(",", " ").split()
    for n in (2, 1):
        tail = " ".join(words[-n:])
        if len(words) > n and _state_from(tail):
            return " ".join(words[:-n]) + ", " + (tail.upper() if len(tail) == 2 else tail)
    return rest


def _titled(name: str) -> str:
    """"los angeles" -> "Los Angeles"; "austin, TX" keeps its "TX"."""
    return " ".join(w if w.isupper() else w.capitalize() for w in name.split())


# Who a question says the figure comes from: a source, not a place or a measure.
_ATTRIBUTION = re.compile(
    r"^\s*(?:according to|as (?:reported|published|shown|noted|stated|recorded)(?: by| on| in)?|based on|"
    r"per|from)\b[^,?]{3,140}?,\s*", re.IGNORECASE)


def _is_a_sentence(text: str) -> bool:
    """A question or statement in full, as opposed to search-box words
    ("salem oregon population")."""
    t = " ".join((text or "").split())
    return len(t.split()) >= 9 or bool(_ATTRIBUTION.match(t))


def _place_in_query(text: str, parsed, spec: MetricSpec) -> Optional[Geography]:
    """The place a search-box query names, wherever it sits.

    Claims say "in Chicago"; queries say "chicago population" or "los angeles
    population", often in lower case, which the claim parser does not read
    as a place. What is left once the metric and period words are removed is
    the place. A name it cannot classify comes back at level "unknown", so
    it is looked up, never dropped: dropping it answers for the whole
    country, which is a different number from the one asked for."""
    g = parsed.geography
    if g is not None and g.level not in ("unknown", "state"):
        return g
    if _is_a_sentence(text):
        # "According to the U.S. Bureau of Labor Statistics, what was the
        # unemployment rate for California in March 2025?" is a sentence, and
        # its place is where the parser found it. Taking what is left after
        # the measure for a place name made a city of "according to u.s.
        # bureau labor statistics", and a plain state question was refused.
        return g
    rest = f" {text.lower()} "
    terms = list(spec.phrases) + [spec.label]
    terms += [k for k, v in _QUERY_ALIASES.items() if v == spec.metric]
    for term in sorted(terms, key=len, reverse=True):
        rest = re.sub(rf"\b{re.escape(term.lower())}\b", " ", rest)
    rest = re.sub(r"['\u2019]s\b", " ", rest)
    rest = _FILLER.sub(" ", rest)
    rest = _MONTH_WORD.sub(" ", rest)       # "inflation rate june 2022": June is when, not where
    rest = _NOT_A_PLACE.sub(" ", rest)      # "how bad is the debt", "gas prices trump vs biden"
    rest = re.sub(r"[^\w\s,.-]", " ", rest)
    rest = re.sub(r"\s+,", ",", " ".join(rest.split())).strip(" ,.-")
    if not rest:
        return g
    if g is not None and g.level == "state":
        # "salem oregon population": the parser saw Oregon; Salem is the place.
        if g.fips == "11":
            return g  # "Washington, DC" is the District
        state = g.name.lower()
        abbr = next((k.lower() for k, v in USPS.items() if v == state), "")
        head = re.sub(rf"\b({re.escape(state)}|{abbr}|state)\b", " ", rest)
        head = " ".join(head.replace(",", " ").split()).strip(" ,.-")
        if not head:
            return g
        rest = f"{head}, {state}"
    named = _titled(_with_state(rest))
    city_of_state = ", " in named  # "Salem, Oregon" is the city, not Oregon
    for cand in (named, rest.upper() if len(rest) <= 3 else None):
        found = resolve_geography(cand) if cand else None
        if found is None or found.level == "unknown":
            continue
        if city_of_state and found.level in ("state", "nation"):
            continue
        return found
    return Geography(name=named, level="unknown")


_LEVEL_WORDS = {"nation": "the U.S.", "state": "states", "county": "counties",
                "place": "cities", "metro": "metro areas", "zcta": "ZIP codes"}


def _found(text: str, found: List[Datapoint], accessed: Optional[date]) -> LookupResult:
    from evidence.sources import bls
    best = found[0]
    return LookupResult(
        note=bls.mirror_note(best.series_id, best.observed.kind == "annual") or (best.extra or {}).get("mirror_note", ""),
        query=text, ok=True,
        metric=best.metric, label=best.label,
        value=best.display_value(),
        headline=(f"{best.label}{'' if best.geography.level == 'nation' else ' in ' + best.geography.name}: "
                  f"{best.display_value()} — {best.observed.describe()}"),
        citations=render(best, accessed=accessed),
        evidence=_to_evidence(best),
        also=[_to_evidence(d) for d in found[1:4]],
    )


async def _local_lookup(text: str, parsed, spec: MetricSpec,
                        accessed: Optional[date]) -> LookupResult:
    """A city, county, metro, ZIP code (or a state the fixed series skips),
    read from the same free agency APIs the checker uses. No model call."""
    where = parsed.geography.name
    try:
        dps, why = await dataset_tier.local_datapoints(text, replace(parsed, metric=spec),
                                                       forgiving=True)
    except SourceUnavailable as e:
        logger.warning("Lookup source unavailable: %s", e)
        return LookupResult(
            query=text, ok=False, reason=SOURCE_DOWN, degraded=True,
            metric=spec.metric, label=spec.label,
            headline=down_message([e.source], lookup=True))
    if dps:
        out = _found(text, dps, accessed)
        out.note = why  # what was corrected: a typo or the wrong state
        return out
    if why == dataset_tier.PLACE_NOT_FOUND:
        hint = ("" if ", " in where else
                " Adding the state can help, e.g. \u201cSpringfield, IL\u201d.")
        return LookupResult(
            query=text, ok=False, reason=PLACE_UNKNOWN,
            metric=spec.metric, label=spec.label,
            headline=f"Census lists no U.S. city, county or metro area named \u201c{where}\u201d.{hint}")
    if why == dataset_tier.NOT_PUBLISHED:
        return LookupResult(
            query=text, ok=False, reason=PERIOD_UNAVAILABLE,
            metric=spec.metric, label=spec.label,
            headline=(f"{spec.label} for {where} is not published for "
                      f"{parsed.year or 'recent years'}."))
    levels = ", ".join(_LEVEL_WORDS.get(lv, lv) for lv in spec.geo_levels)
    return LookupResult(
        query=text, ok=False, reason=GEOGRAPHY_UNSUPPORTED,
        metric=spec.metric, label=spec.label,
        headline=f"{spec.label} is not available for {where}. Available for: {levels}.",
        suggestions=_suggest(text))


# Declines Claude cannot improve on: an outage, or a choice the user must make.
_FINAL = (SOURCE_DOWN, AMBIGUOUS)


async def lookup(query: str, accessed: Optional[date] = None, *, deep: bool = False,
                 client_ip: Optional[str] = None) -> LookupResult:
    """Resolve a query to one official figure and every citation form for it.

    The rules first, free. When they find nothing and the user asked
    explicitly (`deep`: Enter or the Find button, never while typing),
    Claude looks through the same government datasets with tools. The
    figure is still read from the agency; Claude only finds it."""
    started = time.monotonic()
    text = (query or "").strip()
    from claims import question as _q
    if _q.asks_future(text) and not re.search(r"\b(?:19|20)\d\d\b", text) and parse_claim(text).metric is not None:
        return LookupResult(query=text, ok=False, reason=PERIOD_UNAVAILABLE,
                            headline="That has not happened yet, so no official record can answer it. "
                                     "Ask what the figure is now.")
    approved = _WHEN_APPROVED.match(text)
    if approved and deep:
        # "When did the FDA approve Wegovy": FDA's own approval record has the date.
        free = await _free_check(f"The FDA approved {approved.group(1).strip().title()}", client_ip)
        if free is not None and (getattr(free, "check", None) or {}).get("verdict") == "Supported":
            free.query = text       # only an approval FDA's record shows; anything else is not an answer to "when"
            free.elapsed_seconds = round(time.monotonic() - started, 2)
            return free
    if _asks_for_a_record(text):
        # "How did the Senate vote on the Inflation Reduction Act" names a
        # bill, not inflation: the record is looked up, never a statistic.
        free = await _free_check(text, client_ip) if deep else None
        if free is not None:
            free.elapsed_seconds = round(time.monotonic() - started, 2)
            return free
        if not deep:
            return LookupResult(query=text, ok=False, reason=METRIC_UNKNOWN, deeper=True,
                                headline="Press Enter to look this up in the record.")
    text = _plain_query(text)
    middle = _MIDDLE_RENT.sub("median rent", text) if not re.search(r"\d{3}|\$", text) else text
    r = await _by_rules(middle if middle != text else query, accessed)
    if middle != text and r.ok:
        r.query = text
        r.note = ("Census publishes the median (middle) rent, not the average; that is what is shown."
                  + (f" {r.note}" if r.note else ""))
        return r
    if not r.ok and r.reason == SOURCE_DOWN and deep:
        # The agency's service didn't answer: find the figure another way.
        # A sentence gets the full claim check (fact-checks, then the web);
        # a figure asked for by name is looked up on the web.
        other = await (_claim_check(text, client_ip) if reads_as_claim(text) else _web_answer(text, client_ip))
        if other is not None and other.ok:
            other.note = " ".join(x for x in (f"{r.headline.split(' just now')[0]} just now.", other.note) if x)
            other.elapsed_seconds = round(time.monotonic() - started, 2)
            return other
    if not r.ok:
        # "How much are eggs", "how much is gas": a price asked for in plain words.
        priced = re.match(r"^\s*how much (?:is|are|does|do|for)\s+(?:an?\s+|the\s+)?(.+?)(?:\s+cost)?"
                          r"(?:\s+(?:per|a|an|each)\s+(?:dozen|gallon|pound|lb|kwh|kilowatt[- ]hour))?"
                          r"(?:\s+(?:right\s+)?now|\s+today|\s+rn|\s+currently|\s+these days|\s+at the moment)?"
                          r"[\s?.!]*$", text, re.I)
        if priced:
            for form in (f"price of {priced.group(1)}", f"{priced.group(1)} price"):
                again = await _by_rules(form, accessed)
                if again.ok:
                    return again
    if not r.ok and text and len(text.split()) <= 12:
        # "inflaton rate 2023": one slip in a measure's or a state's name.
        from claims import question
        fixed, typos = question.fix_typos(text)
        if typos:
            again = await _by_rules(fixed, accessed)
            if again.ok:
                again.note = "Showing " + ", ".join(f"\u201c{b}\u201d for \u201c{a}\u201d" for a, b in typos) + "."
                return again
    if r.ok or not text or r.reason in _FINAL or parse_claim(text).year_is_future:
        return r
    if deep:
        # Whatever the free checks can answer, they answer before any paid
        # step: a question about a record ("did the fda ban red dye", "who
        # voted against the infrastructure bill", "how many calories in a
        # big mac") or about a direction ("is rent going up").
        free = await _free_check(text, client_ip)
        if free is not None and _names_unread_time(text) and (getattr(free, "check", None) or {}).get("verdict") not in _JUDGED:
            free = None                 # today's figure, for a question about another day
        if free is not None:
            free.elapsed_seconds = round(time.monotonic() - started, 2)
            return free
    if deep and reads_as_claim(text):
        # Extension 2.1.2 and older send any text without a figure here,
        # including highlighted sentences: those get the claim check.
        out = await _claim_check(text, client_ip)
        if not out.ok and _names_unread_time(text):
            out.headline = r.headline   # not today's figure, for a question about another day
        out.elapsed_seconds = round(time.monotonic() - started, 2)
        return out
    if not finder.available() or finder.gate(text):
        if deep:
            answered = await _web_answer(text, client_ip)
            if answered is not None:
                answered.elapsed_seconds = round(time.monotonic() - started, 2)
                return answered
        return r
    if not deep:
        r.deeper = True
        return r
    found = await finder.find(text, "lookup", client_ip=client_ip)
    if found.datapoint is None:
        r.model_calls = found.model_calls
        answered = await _web_answer(text, client_ip)
        if answered is not None:
            answered.model_calls += found.model_calls
            answered.elapsed_seconds = round(time.monotonic() - started, 2)
            return answered
        r.headline += (" A search of all the government datasets could not match it "
                       "to a published figure either.")
        r.elapsed_seconds = round(time.monotonic() - started, 2)
        return r
    out = _found(text, [found.datapoint], accessed)
    out.model_calls = found.model_calls
    agency = (out.citations or {}).get("agency") or found.datapoint.source
    out.note = (f"Found in {agency} data."
                + ("" if found.exact else " It is the closest official measure, not an exact match."))
    out.elapsed_seconds = round(time.monotonic() - started, 2)
    return out


# "What's the average rent": the published figure is the median.
_MIDDLE_RENT = re.compile(r"\b(?:average|typical|normal)\s+(?:monthly\s+)?rent\b", re.I)


_WHEN_APPROVED = re.compile(r"^\s*when\s+(?:did|was)\s+(?:the\s+)?fda\s+approve[d]?\s+([\w' -]{2,40}?)[\s?.!]*$", re.I)
_SHORTHAND = ((re.compile(r"\bavg\.?(?=\s)", re.I), "average"), (re.compile(r"\bmin\.?\s+wage\b", re.I), "minimum wage"),
              (re.compile(r"\b(?:the\s+)?(?:latest|newest|current|most recent)\s+", re.I), ""),
              (re.compile(r"\s+(?:number|numbers|figure|figures|reading|stat|stats|data)\s*$", re.I), ""),
              (re.compile(r"\s+(?:rn|right now|atm|these days)\s*$", re.I), ""))


def _plain_query(text: str) -> str:
    """"avg rent in california", "latest cpi number", "min wage federal": the
    measure, without the shorthand around it. A sentence is left alone."""
    if len(text.split()) > 7 or re.search(r"\d", text):
        return text
    out = text.rstrip(" ?.!")
    for rx, to in _SHORTHAND:
        out = rx.sub(to, out)
    return " ".join(out.split()) or text


def _asks_for_a_record(text: str) -> bool:
    """A named bill, a vote, a nutrient in a food: answered by a record."""
    from claims import question
    from services import bills, nutrition, votes
    t = question.proper(" ".join((text or "").split()))
    if not t:
        return False
    try:
        from services import derived, whole_record
        from services import shutdowns
        return bool(bills._ref(t) is not None or votes._ASKS_FOR_RECORD.search(t) or nutrition.asks(t)
                    or shutdowns.topic(t)
                    or derived._JOBS_ASKED.search(t) or whole_record.asks(t) or derived.reads_as_computed(t))
    except Exception:  # noqa: BLE001
        return False


async def _free_check(text: str, client_ip: Optional[str]) -> Optional[LookupResult]:
    """The claim check on agency data alone, as a lookup card. None when it
    settles nothing, so the next step can try."""
    from claims.verdict import NO_VALUE_IN_CLAIM, NO_VERDICT, WHICH_ONE
    from services.verify_v2 import to_response_dict as check_dict, verify
    try:
        v = await verify(text, allow_grounding=False, client_ip=client_ip)
    except Exception:  # noqa: BLE001
        logger.exception("Free check failed for %r", text[:120])
        return None
    if v.verdict == NO_VERDICT and not (v.reason in (NO_VALUE_IN_CLAIM, WHICH_ONE) and v.evidence):
        return None
    d = check_dict(v)
    ev = (v.evidence or [{}])[0] or {}
    label = d["display"]["verdict"]["label"]
    value = v.official_value or ev.get("value_display") or label
    if v.verdict != NO_VERDICT:
        value = label
    return LookupResult(
        query=text, ok=True, label=ev.get("label") or label, value=str(value)[:60], headline=v.headline,
        note=v.headline, metric=ev.get("metric"),
        citations={"agency": ev.get("source") or "", "url": ev.get("source_url") or "",
                   "attribution": ev.get("source") or "Official record",
                   "caveat": (v.caveats or [""])[0]},
        check=d)


async def _web_answer(text: str, client_ip: Optional[str]) -> Optional[LookupResult]:
    """A question no dataset answers ("how many senators voted in the latest
    vote?"), answered by web search from the official page: the Senate's roll
    call, an agency's release. Only an answer whose page is official or
    reliable is shown; anything else stays "not found"."""
    from evidence import ai_search, source_quality
    try:
        g = await ai_search.search(text, client_ip=client_ip, question=True)
    except Exception:  # noqa: BLE001 — a search failure must not take the lookup down
        logger.exception("Web answer failed for %r", text[:120])
        return None
    if g.ok and g.source_url:
        # The search found the page; the chamber's own file says what the page says, tally and all.
        from services import votes
        try:
            rec = await votes.record_from_page(g.source_url)
        except Exception:  # noqa: BLE001
            rec = None
        if rec is not None:
            from claims.parser import parse_claim
            from services.verify_v2 import _verdict_to_result, to_response_dict as check_dict
            result = _verdict_to_result(text, parse_claim(text), rec, time.monotonic())
            result.model_calls = g.model_calls
            ev = rec.evidence[0]
            return LookupResult(
                query=text, ok=True, label=ev.label, value=ev.display_value(), headline=rec.headline,
                note="Found by web search, then read from the chamber's own roll call.",
                citations={"agency": ev.source, "url": ev.source_url, "attribution": ev.source, "caveat": ""},
                model_calls=g.model_calls, check=check_dict(result))
    if not (g.ok and g.verdict == "SUPPORTED" and g.official_value and g.source_url
            and g.source_tier in (source_quality.OFFICIAL, source_quality.RELIABLE)):
        return None
    org = g.source_org or g.source_title or ""
    official = g.source_tier == source_quality.OFFICIAL
    return LookupResult(
        query=text, ok=True, label="Answer", value=g.official_value,
        headline=g.explanation or g.official_value,
        citations={"agency": org, "url": g.source_url,
                   "attribution": ", ".join(x for x in (org, g.period) if x), "caveat": ""},
        note=g.explanation + (" Found by web search on the " + ("official page." if official
                                                                else "page of a reliable source.")),
        model_calls=g.model_calls,
    )


# The same rules as intentOf() in extension/result-view.js: a sentence or a
# yes/no question is a claim; a measure ("unemployment texas 2023") or a
# what/how question is a figure to find.
_CLAIM_VERB = re.compile(
    r"\b(is|isn['’]t|was|wasn['’]t|are|aren['’]t|were|weren['’]t|has|hasn['’]t|have|had|will|"
    r"won['’]t|can|can['’]t|cause[sd]?|won|lost|rose|fell|grew|recalled|banned|approved|signed|passed|vetoed|enacted|sponsored|introduced)\b", re.I)
_WH = re.compile(r"^(what|how|which|when|where|who|whats|what['’]s)\b", re.I)


def reads_as_claim(text: str) -> bool:
    s = " ".join((text or "").split())
    if not s or _WH.match(s):
        return False
    return s.endswith("?") or bool(_CLAIM_VERB.search(s)) or len(s.split()) >= 8


async def _claim_check(text: str, client_ip: Optional[str]) -> LookupResult:
    """The claim's verdict in the lookup card an older extension can draw:
    the verdict as the figure, what the record shows as the note."""
    from services import verify_compat
    d = await verify_compat.verify(text, client_ip=client_ip)
    verdict = d.get("verdict_detail") or "No verdict"
    headline = d.get("headline") or d.get("summary") or ""
    if d.get("degraded") or verdict == "No verdict":
        return LookupResult(query=text, ok=False, reason=METRIC_UNKNOWN, headline=headline,
                            degraded=bool(d.get("degraded")), model_calls=d.get("model_calls") or 0)
    ev = (d.get("evidence") or [{}])[0] or {}
    cites = [c for c in d.get("citations") or [] if c.get("url")]
    url = ev.get("source_url") or (cites[0]["url"] if cites else "")
    agency = ev.get("source") or (cites[0].get("publisher") or cites[0].get("domain") if cites else "")
    caveats = d.get("caveats") or []
    return LookupResult(
        query=text, ok=True, label="Claim check", value=verdict, headline=headline,
        note=headline,
        citations={"agency": agency or "", "url": url or "",
                   "attribution": f"{agency or 'Source'}, {d.get('confidence_tier') or 'Low'} confidence",
                   "caveat": caveats[0] if caveats else ""},
        model_calls=d.get("model_calls") or 0,
    )


_SOME_TIME = re.compile(
    r"\b(?:(?:right|back|just)\s+)?when\s+(?:the|he|she|they|we|it|covid|president|[a-z]+\s+(?:was|were|took|left|became|ended|started|began|hit|passed|died|won|lost))\b"
    r"|\bthe\s+(?:month|day|week|quarter|moment|year)\s+(?:that|when|before|after|of\s+the|[a-z]+\s+(?:was|took|left|became|ended|started|began|hit|passed|died|won|lost))\b"
    r"|\bat\s+the\s+(?:height|peak|worst|start|end|beginning|bottom|time)\s+of\b"
    r"|\b(?:right|just|shortly|the\s+\w+)\s+(?:before|after)\s+(?!tax|inflation)"
    r"|\bduring\s+(?:the|world|covid|his|her)\b", re.I)


_JUDGED = ("Supported", "Mostly accurate", "Misleading", "Contradicted")


def _names_unread_time(text: str) -> bool:
    from services.derived import that_day
    text = that_day(text or "")
    return bool(_SOME_TIME.search(text)) and not re.search(r"\b(?:1[89]|20)\d\d\b", text)


async def _by_rules(query: str, accessed: Optional[date] = None) -> LookupResult:
    """The free path: parse, fetch, cite. No model call."""
    started = time.monotonic()
    text = (query or "").strip()
    from services.derived import that_day
    text = that_day(text)

    def done(result: LookupResult) -> LookupResult:
        result.elapsed_seconds = round(time.monotonic() - started, 2)
        return result

    if not text:
        return done(LookupResult(
            query=text, ok=False, reason=METRIC_UNKNOWN,
            headline="Type a metric and a period, e.g. \"unemployment 2023\".",
            suggestions=_suggest("", limit=5),
        ))

    parsed = parse_claim(text)
    if parsed.year is None and parsed.month is None and parsed.quarter is None:
        # "unemployment rate" asks for the figure now: the latest month, not
        # last year's average.
        parsed = replace(parsed, present=True)
        if _names_unread_time(text):
            # "The jobless rate when the war ended": a time is meant that was
            # not read. Today's figure would be a wrong answer to it.
            return done(LookupResult(query=text, ok=False, reason=PERIOD_UNAVAILABLE, deeper=True,
                                     headline="Give the month or year you mean, like \u201cMarch 2023\u201d."))
    spec_override = None

    from claims.parser import income_band
    if income_band(text):
        # Area Median Income and HUD income limits, from HUD's own table.
        from services import ami
        try:
            dp = await ami.figure(text, parsed)
        except SourceUnavailable:
            dp = None
        if dp is not None:
            return done(_found(text, [dp], accessed))

    if parsed.metric is None:
        # Strip period and filler words so "debt 2023" reduces to "debt".
        stem = _query_stem(text)
        if stem in _AMBIGUOUS_QUERIES:
            options = [BY_METRIC[m] for m in _AMBIGUOUS_QUERIES[stem] if m in BY_METRIC]
            return done(LookupResult(
                query=text, ok=False, reason=AMBIGUOUS,
                headline=f"\u201c{stem}\u201d names more than one series. Which did you mean?",
                suggestions=[{"metric": o.metric, "label": o.label, "source": o.source,
                              "example": f"{o.phrases[0]} {parsed.year or 2023}"}
                             for o in options],
            ))
        alias = _QUERY_ALIASES.get(stem)
        if alias and alias in BY_METRIC:
            spec_override = BY_METRIC[alias]

    if parsed.metric is None and spec_override is None:
        return done(LookupResult(
            query=text, ok=False, reason=METRIC_UNKNOWN,
            headline=f"No official series matches “{text}”.",
            suggestions=_suggest(text),
        ))

    spec = spec_override or parsed.metric

    if not is_wired(spec):
        return done(LookupResult(
            query=text, ok=False, reason=METRIC_NOT_WIRED,
            metric=spec.metric, label=spec.label,
            headline=(
                f"{spec.label} comes from {spec.source}, which is not wired up "
                f"for lookup yet."
            ),
            suggestions=_suggest(text),
        ))

    if parsed.structured_blocker:
        return done(LookupResult(
            query=text, ok=False, reason=QUALIFIER_UNSUPPORTED,
            metric=spec.metric, label=spec.label,
            headline=f"{spec.label} is only wired up as a total: {parsed.structured_blocker}.",
            suggestions=_suggest(text),
        ))

    if parsed.year is not None and spec.min_year and parsed.year < spec.min_year:
        return done(LookupResult(
            query=text, ok=False, reason=PERIOD_UNAVAILABLE,
            metric=spec.metric, label=spec.label,
            headline=f"{spec.label} is only wired up from {spec.min_year}.",
        ))

    if parsed.year_is_future:
        return done(LookupResult(
            query=text, ok=False, reason=PERIOD_UNAVAILABLE,
            metric=spec.metric, label=spec.label,
            headline=f"{parsed.year} has not been published yet.",
        ))

    geo = _place_in_query(text, parsed, spec)
    if geo is not parsed.geography:
        parsed = replace(parsed, geography=geo)
    if geo is not None and geo.level != "nation" and geo.level not in spec.geo_levels:
        return done(await _local_lookup(text, parsed, spec, accessed))

    try:
        found = await fetch_structured(
            replace(parsed, metric=spec) if spec is not parsed.metric else parsed
        )
    except SourceUnavailable as e:
        # Explicitly NOT "no data for that period". The distinction is the
        # whole reason this branch exists.
        logger.warning("Lookup source unavailable: %s", e)
        return done(LookupResult(
            query=text, ok=False, reason=SOURCE_DOWN, degraded=True,
            metric=spec.metric, label=spec.label,
            headline=down_message([e.source], lookup=True),
        ))

    if not found:
        from evidence.sources import eia_prices
        why = await eia_prices.no_series(spec, parsed.geography)
        if why:
            return done(LookupResult(query=text, ok=False, reason=GEOGRAPHY_UNSUPPORTED, metric=spec.metric,
                                     label=spec.label, headline=why))
        return done(LookupResult(
            query=text, ok=False, reason=PERIOD_UNAVAILABLE,
            metric=spec.metric, label=spec.label,
            headline=(
                f"{spec.label} is not published for "
                f"{parsed.year if parsed.year else 'that period'}."
            ),
        ))

    return done(_found(text, found, accessed))


def to_response_dict(r: LookupResult) -> Dict[str, Any]:
    suggestions = list(r.suggestions or [])
    if not r.ok:
        try:
            from services import journey
            # Built from what was recognised in the search: more to the point than the nearest names.
            near = [{"metric": "", "label": label, "source": "", "example": query}
                    for label, query in journey.rescue(r.query)]
            suggestions = near + [s for s in suggestions if s.get("example") not in {n["example"] for n in near}]
        except Exception:  # noqa: BLE001 — a suggestion is never worth a failed reply
            pass
    return scrub({
        "query": r.query,
        "ok": r.ok,
        "reason": r.reason,
        "headline": r.headline,
        "value": r.value,
        "metric": r.metric,
        "label": r.label,
        "citations": r.citations,
        "evidence": r.evidence,
        "also": r.also,
        "suggestions": suggestions,
        "degraded": r.degraded,
        "model_calls": r.model_calls,
        "elapsed_seconds": r.elapsed_seconds,
        "note": r.note,
        "deeper": r.deeper,
        "check": getattr(r, "check", None),
    })
