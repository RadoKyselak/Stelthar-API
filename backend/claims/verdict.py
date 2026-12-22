"""Turn a claim plus an authoritative datapoint into a verdict.

Two design decisions carried over from PLAN.md, both aimed at the failure the
old taxonomy could not express.

First, `Inconclusive` is gone as an output. It was the modal answer and it told
the user nothing — a dead adapter, an unparseable plan and a genuinely
unanswerable question all produced the same word. Every non-verdict here names
its own reason (`NO_SERIES`, `PERIOD_UNAVAILABLE`, `NOT_EMPIRICAL`,
`PERIOD_MISMATCH`, `GEOGRAPHY_UNSUPPORTED`), so the caller learns what would
have to change for an answer to exist.

Second, `MISLEADING` is a first-class verdict. Most real-world misinformation is
not a fabricated number — it is a true number with a dishonest frame. A system
that can only say Supported is actively harmful there, because it stamps a
misleading claim as true. `TREND_MISMATCH` covers the mechanical version of this
that a series can prove on its own.

Confidence is a coarse tier, never a percentage. The old score presented two
decimal places derived from a formula that had never been calibrated against
ground truth, and whose largest component had silently been returning a constant
for months. A tier that reflects what is actually known is more honest than a
number that looks precise and is not.
"""
from dataclasses import dataclass, field
from typing import List, Optional

from claims.parser import ParsedClaim
from evidence.datapoint import POINT_IN_TIME, Datapoint, Request
from evidence.citation import agency_short
from evidence.units import PERCENT, humanize, humanize_claim

# Verdicts.
SUPPORTED = "Supported"
MOSTLY_ACCURATE = "Mostly accurate"
CONTRADICTED = "Contradicted"
MISLEADING = "Misleading"
NO_VERDICT = "No verdict"

# A near miss is off by at most one step in the claim's last written digit
# (4.1% against 4.0%) AND within this share of the official figure, so a
# coarse claim ("3%" against 3.6%) is still Contradicted.
NEAR_MISS_MAX_RELATIVE = 0.05
# Any gap this small is a near miss, however precisely the claim was written.
TINY_RELATIVE_GAP = 0.002
# Rounding never makes a figure more than this far off "Supported".
ROUNDING_MAX_RELATIVE = 0.10
# Nor "Mostly accurate": "about 400,000" for 238,422 is wrong, however round
# the claim's number. A hedge widens the band tenfold, so without this cap a
# one-digit round number covered almost anything.
LOOSE_MAX_RELATIVE = 0.25

# Reasons a verdict could not be reached. Each is actionable.
NO_SERIES = "no_official_series_for_this_claim"
PERIOD_UNAVAILABLE = "data_not_published_for_that_period"
PERIOD_MISMATCH = "evidence_covers_a_different_period"
GEOGRAPHY_UNSUPPORTED = "no_official_series_at_that_geography"
NOT_EMPIRICAL = "claim_is_not_empirically_testable"
NO_VALUE_IN_CLAIM = "claim_states_no_checkable_value"
TREND_CLAIM = "claim_describes_a_trend_and_needs_a_series"
UNRESOLVED_PERIOD = "claim_names_a_period_that_cannot_be_resolved_to_a_date"
ALTERNATE_MEASURE = "agency_publishes_more_than_one_official_figure"
# The words fit several records ("did the Senate pass the bill today"): the
# answer lists them, each one tap from its own check.
WHICH_ONE = "more_than_one_record_fits"
# The official figure is so far from the claim's that the claim was probably
# read as the wrong measure or place, and nothing was available to read it again.
UNSURE_READING = "claim_could_not_be_read_with_confidence"
PARTLY_CHECKED = "claim_only_partly_checked"
HALF_READ = "claim_adds_a_condition_not_read"
# The claim names no period; read against the day it was said, it does not
# match, and it may be about some other period.
PERIOD_NOT_STATED = "claim_does_not_state_its_period"

HIGH, MEDIUM, LOW = "High", "Medium", "Low"


@dataclass
class Verdict:
    verdict: str
    confidence: str                       # High | Medium | Low
    headline: str                         # the evidence-first one-liner
    reason: str = ""                      # set when verdict is NO_VERDICT
    claimed_display: str = ""
    official_display: str = ""
    delta_display: str = ""
    relative_delta: Optional[float] = None
    # "0.1 percentage point": the size of the miss in words. Equality claims only.
    gap_display: str = ""
    comparator: str = "equals"
    evidence: List[Datapoint] = field(default_factory=list)
    caveats: List[str] = field(default_factory=list)
    # Set when the claim matches what the agency first published and the
    # figure has been revised since: {"first", "current", "period", "archive"}.
    # The verdict stays Supported; this is what lets a client say so plainly.
    revision: Optional[dict] = None
    # Which rule gave it ("votes", "figure"), for claims/coverage.py.
    rule: str = ""

    def to_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "confidence": self.confidence,
            "headline": self.headline,
            "reason": self.reason or None,
            "claim_value": self.claimed_display or None,
            "official_value": self.official_display or None,
            "delta": self.delta_display or None,
            "relative_delta": self.relative_delta,
            "caveats": self.caveats,
            "evidence": [d.to_dict() for d in self.evidence],
        }


def _satisfies_comparator(
    claimed: float, official: float, comparator: str, tol_abs: Optional[float],
    relative_fallback: float = 0.01,
) -> bool:
    """Does the official figure satisfy what the claim asserted?

    For a directional claim the claimed number is a THRESHOLD, not a target:
    "the debt is over $33 trillion" against an actual $40.1 trillion is
    supported, even though the two numbers are nowhere near equal. Comparing
    them for equality — which a naive delta check does — would contradict a
    true claim.

    For an equality claim the tolerance is absolute and derived from how
    precisely the claim was written, so "9%" agrees with 9.06% while "3.7%"
    does not agree with 4.0%. Only when the written precision cannot be
    determined does it fall back to a relative band.
    """
    if comparator == "greater than":
        return official > claimed
    if comparator == "at least":
        return official >= claimed
    if comparator == "less than":
        return official < claimed
    if comparator == "at most":
        return official <= claimed
    if comparator == "not equal":
        return not _satisfies_comparator(claimed, official, "equals", tol_abs, relative_fallback)

    diff = abs(claimed - official)
    if tol_abs is not None:
        return diff <= tol_abs
    denom = abs(official) if abs(official) > 1e-12 else 1.0
    return diff / denom <= relative_fallback


def _is_near_miss(
    claimed: float, official: float, precision: Optional[float], tolerance: Optional[float],
) -> bool:
    """Is a failed equality claim off by only one step in its last digit?

    "Unemployment in Texas was 4.1%" against BLS's 4.0% is not false in the
    way "10%" is. Calling both Contradicted overstates the error; calling the
    first Supported hides it. It is Mostly accurate, and the headline states
    the gap.
    """
    if precision is None or precision <= 0:
        return False
    diff = abs(claimed - official)
    denom = abs(official) if abs(official) > 1e-12 else 1.0
    # A few cents on a $34 wage (a later revision, usually) is close, not false.
    if diff / denom <= TINY_RELATIVE_GAP:
        return True
    if diff > ((tolerance or 0.0) + precision) * (1 + 1e-9):
        return False
    return diff / denom <= NEAR_MISS_MAX_RELATIVE


def _long_date(iso: str) -> str:
    """2024-12-31 -> December 31, 2024 (anything else is returned as given)."""
    import calendar as _cal
    try:
        y, m, d = (int(x) for x in str(iso)[:10].split("-"))
        return f"{_cal.month_name[m]} {d}, {y}"
    except (ValueError, IndexError):
        return str(iso)


def _gap_phrase(delta: float, family: str) -> str:
    """'0.1 percentage point', '$70.00 billion'."""
    gap = abs(delta)
    if family == PERCENT:
        n = f"{gap:.2f}".rstrip("0").rstrip(".")
        return f"{n} percentage point{'s' if gap > 1 + 1e-9 else ''}"
    return humanize(gap, family)


def _phrase_for(comparator: str) -> str:
    return {
        "greater than": "more than", "at least": "at least",
        "less than": "less than", "at most": "at most",
        "not equal": "not", "between": "between",
    }.get(comparator, "")


def assess(parsed: ParsedClaim, evidence: List[Datapoint]) -> Verdict:
    """Compare a parsed claim against retrieved evidence."""
    if not evidence:
        return Verdict(
            verdict=NO_VERDICT, confidence=LOW,
            reason=PERIOD_UNAVAILABLE if parsed.metric else NO_SERIES,
            headline=(
                f"No official figure is published for {parsed.metric.label.lower()} "
                f"in {parsed.year}."
                if parsed.metric and parsed.year else
                "No official series covers this claim."
            ),
        )

    request = Request(
        metric=evidence[0].metric,
        year=parsed.year,
        year_basis=parsed.year_basis,
        geography=parsed.geography if (parsed.geography and parsed.geography.level != "place") else None,
    )

    usable = [d for d in evidence if d.answers(request)]
    caveats: List[str] = []

    if not usable:
        mismatch = evidence[0].mismatch_against(request)
        best = evidence[0]
        # Still show the number. Degrading to the data beats degrading to
        # "I don't know" — the reader can see exactly what was found and why it
        # does not settle the question.
        return Verdict(
            verdict=NO_VERDICT, confidence=LOW, reason=PERIOD_MISMATCH,
            headline=(
                f"{best.label} is {best.display_value()} for {best.observed.describe()}, "
                f"which does not answer the claim: {mismatch}."
            ),
            official_display=f"{best.display_value()} ({best.observed.describe()})",
            evidence=[best], caveats=[mismatch or "evidence does not match the request"],
        )

    official = usable[0]
    official_display = f"{official.display_value()} ({official.observed.describe()})"

    # A claim asserting two values, or anchoring one to a period we cannot
    # resolve to a date, must not be settled by comparing against a single
    # figure. Doing so produced a confident Contradicted on a TRUE claim:
    # "$27.8 trillion when Biden took office and around $34.4 trillion now" was
    # compared against today's $40.1 trillion. Declining is the correct answer
    # until the series-based trend check exists.
    if parsed.is_trend_claim or parsed.has_unresolved_period:
        reason = TREND_CLAIM if parsed.is_trend_claim else UNRESOLVED_PERIOD
        detail = (
            "The claim compares more than one point in time; a single figure "
            "cannot settle it."
            if parsed.is_trend_claim else
            "The claim anchors its value to a period given only relatively, "
            "which cannot be resolved to a date."
        )
        return Verdict(
            verdict=NO_VERDICT, confidence=LOW, reason=reason,
            headline=f"{detail} For reference, {official.label} was {official_display}.",
            official_display=official_display, evidence=usable,
            caveats=[detail],
        )

    if official.observed.basis.startswith("computed as the mean"):
        caveats.append(
            "Annual average computed from the 12 monthly observations, because "
            "the agency did not publish one for this series and period."
        )
    if parsed.is_trend_claim:
        caveats.append(
            f"The claim spans {parsed.all_years[0]}-{parsed.all_years[-1]}; "
            "a single figure cannot settle a trend."
        )

    if parsed.claimed_value is None:
        return Verdict(
            verdict=NO_VERDICT, confidence=MEDIUM, reason=NO_VALUE_IN_CLAIM,
            headline=f"{official.label} was {official_display}.",
            official_display=official_display, evidence=usable, caveats=caveats,
        )

    claimed = parsed.claimed_value
    if claimed.family != official.quantity.family and "unknown" not in (
        claimed.family, official.quantity.family
    ):
        return Verdict(
            verdict=NO_VERDICT, confidence=LOW, reason=NO_VALUE_IN_CLAIM,
            headline=(
                f"The claim's figure is in {claimed.family} but {official.label} is "
                f"reported in {official.quantity.family}; they are not comparable."
            ),
            official_display=official_display, evidence=usable, caveats=caveats,
        )

    # Survey estimates (Census ACS) carry a published margin of error. A claim
    # inside that margin cannot be called wrong on sampling noise, so the
    # equality band is widened to it — and the caveat says so.
    tolerance = claimed.tolerance()
    if parsed.metric is not None and parsed.metric.min_relative_tolerance and parsed.comparator == "equals":
        floor = abs(official.quantity.magnitude) * parsed.metric.min_relative_tolerance
        tolerance = max(tolerance or 0.0, floor)
    moe = official.extra.get("margin_of_error") if official.extra else None
    if moe and parsed.comparator == "equals":
        tolerance = max(tolerance or 0.0, float(moe))
    if official.extra and official.extra.get("caveat"):
        caveats.append(official.extra["caveat"])

    upper = getattr(parsed, "claimed_upper", None)
    if parsed.comparator == "between" and upper is not None:
        agrees = claimed.magnitude <= official.quantity.magnitude <= upper.magnitude
    else:
        agrees = _satisfies_comparator(
            claimed.magnitude, official.quantity.magnitude, parsed.comparator,
            tolerance,
        )
    # "3.6%, not 5%": the figure ruled out must not be the official one.
    ruled_out = getattr(parsed, "excluded_value", None)
    if agrees and ruled_out is not None and _satisfies_comparator(
            ruled_out.magnitude, official.quantity.magnitude, "equals", ruled_out.tolerance()):
        agrees = False

    claimed_display = humanize_claim(claimed.magnitude, official.quantity.family, claimed.precision)
    if parsed.comparator == "between" and upper is not None:
        claimed_display = (f"{claimed_display} and "
                           f"{humanize_claim(upper.magnitude, official.quantity.family, upper.precision)}")
    delta = official.quantity.magnitude - claimed.magnitude
    denom = abs(official.quantity.magnitude)
    rel = (delta / denom) if denom > 1e-12 else None
    # A round count or amount covers a wide band ("3 million" spans 2.5 to 3.5
    # million). Inside it but well off the figure is close, not right. Rates
    # are left alone: "4%" for 3.6% is how people round a rate.
    loose = bool(agrees and parsed.comparator == "equals" and rel is not None
                 and (official.quantity.family != "percent" or claimed.approximate)
                 and abs(rel) > ROUNDING_MAX_RELATIVE)
    if loose:
        agrees = False
        if abs(rel) > LOOSE_MAX_RELATIVE:
            loose = False  # too far off to be close: Contradicted below

    phrase = _phrase_for(parsed.comparator)
    if phrase:
        claim_side = f"Claim says {phrase} {claimed_display}."
    else:
        claim_side = f"Claim says {claimed_display}."

    when = official.observed.describe(short=True)
    if official.observed.kind == POINT_IN_TIME and official.observed.record_date:
        when = f"as of {_long_date(official.observed.record_date)}"  # not "for as of 2024-12-31"
    else:
        when = f"for {when}"
    # Name who published it ("Freddie Mac reports"), not the site that relays it.
    who = (official.extra or {}).get("publisher_short") or agency_short(official.source)
    headline = (
        f"{claim_side} {who} reports {official.display_value()} "
        f"{when}."
    )

    # Confidence reflects what is actually known about the evidence, not how
    # decisive the wording was.
    confidence = HIGH
    if caveats:
        confidence = MEDIUM
    if parsed.is_trend_claim:
        confidence = LOW

    if parsed.is_trend_claim:
        return Verdict(
            verdict=NO_VERDICT, confidence=LOW, reason=TREND_CLAIM,
            headline=headline, claimed_display=claimed_display,
            official_display=official_display,
            delta_display=humanize(delta, official.quantity.family),
            relative_delta=rel, evidence=usable, caveats=caveats,
        )

    if parsed.comparator == "not equal" and agrees and _is_near_miss(
            claimed.magnitude, official.quantity.magnitude, claimed.precision, tolerance):
        # "wasn't 3.7%" against 3.6%: literally right, but only just.
        caveats.append(f"The claim's figure is close: off by {_gap_phrase(delta, official.quantity.family)}.")
    if agrees:
        outcome = SUPPORTED
    elif loose or parsed.comparator == "equals" and _is_near_miss(
        claimed.magnitude, official.quantity.magnitude, claimed.precision, tolerance,
    ):
        outcome = MOSTLY_ACCURATE
        headline = (
            f"{headline[:-1]}: close, but off by "
            f"{_gap_phrase(delta, official.quantity.family)}."
        )
    else:
        outcome = CONTRADICTED

    gap = ""
    if parsed.comparator == "equals" and abs(delta) > 1e-12:
        gap = _gap_phrase(delta, official.quantity.family)

    return Verdict(
        verdict=outcome,
        confidence=confidence,
        headline=headline,
        claimed_display=claimed_display,
        official_display=official_display,
        delta_display=humanize(delta, official.quantity.family),
        relative_delta=rel,
        gap_display=gap,
        comparator=parsed.comparator,
        evidence=usable,
        caveats=caveats,
    )
