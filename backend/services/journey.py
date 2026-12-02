"""Where to go from an answer.

A check that ends on a verdict is a dead end; the record it came from almost
always answers a next question too. Each answer gets up to three: the other
chamber's vote, what became of the bill, the same figure over time or a year
earlier, the measure for a state. Rules only; every step is a query the
engine answers for free.
"""
import re
from typing import Dict, List

_POPULAR = (("Is inflation going down?", "is inflation going down"),
            ("Is unemployment high?", "is unemployment high"),
            ("How big is the national debt?", "national debt"))


def _bill(text: str) -> str:
    from claims import question
    from services import bills
    t = question.proper(text)
    try:
        ref = bills._ref(t)
    except Exception:  # noqa: BLE001
        return ""
    if ref is None or ref.level != "federal":
        return ""
    return ref.canonical or ref.name or t[ref.span[0]:ref.span[1]]


# Subjects answered from a whole series rather than a wired measure.
_BY_WORD = (
    (re.compile(r"\boverdos", re.I), [("Overdose deaths against a year ago", "Are overdose deaths lower than last year?"),
                                      ("Have they ever topped 100,000?", "Have overdose deaths ever been above 100,000?")]),
    (re.compile(r"\b(?:crude|oil)\b", re.I), [("Oil against a year ago", "Is oil higher than last year?"),
                                              ("Has oil ever topped $140?", "Has oil ever been over $140 a barrel?")]),
    (re.compile(r"\bdiesel\b", re.I), [("Diesel against a year ago", "Is diesel more expensive than last year?")]),
    (re.compile(r"\bcpi\b", re.I), [("The inflation rate now", "inflation rate"),
                                     ("The price index itself", "consumer price index")]),
    (re.compile(r"\bgas\b(?!\s+(?:tax|station))", re.I), [("Gas prices now", "gas prices"),
                                                             ("Has gas ever topped $5?", "Has gas ever been over $5 a gallon?")]),
)


def _named_loosely(text: str):
    """The measure a line most plainly names by one of its words ("mortgage",
    "eggs", "poverty"), when exactly one measure's names use that word."""
    from claims.metrics import all_metrics
    owners: Dict[str, set] = {}
    for spec in all_metrics():
        for phrase in spec.phrases:
            for w in re.findall(r"[a-z]{4,}", phrase.lower()):
                owners.setdefault(w, set()).add(spec.metric)
    by_metric = {s.metric: s for s in all_metrics()}
    for w in re.findall(r"[a-z]{4,}", (text or "").lower()):
        for form in (w, w.rstrip("s")):
            if len(owners.get(form, ())) == 1:
                return by_metric[next(iter(owners[form]))]
    return None


def rescue(claim: str) -> List[tuple]:
    """For a line that got no answer: the nearest things that do have one,
    built from whatever was recognised in it (a bill, a measure, a state, a
    shutdown). [(label, query)], each a query the free engine answers."""
    from claims import question
    from claims.geography import resolve_geography
    from claims.parser import parse_claim
    out: List[tuple] = []
    t = question.proper(" ".join((claim or "").split()))
    try:
        parsed = parse_claim(question.as_statement(t).statement)
    except Exception:  # noqa: BLE001
        return out
    bill = _bill(claim)
    if bill:
        # "Congress", not one chamber: a bill one chamber passed without a roll call has none to show there.
        out += [("How Congress voted", f"How did Congress vote on the {bill}?"),
                ("Did it become law?", f"Did the {bill} become law?")]
    spec = parsed.metric or _named_loosely(t)
    if spec is not None:
        from services.lookup import is_wired
        from services.verify_v2 import has_structured_adapter
        if not (is_wired(spec) and has_structured_adapter(spec)):
            spec = None             # a measure with no free source today is no rescue
    geo = parsed.geography or resolve_geography(t)
    state = geo.name if geo is not None and geo.level == "state" else ""
    if spec is not None and not bill:
        phrase = spec.phrases[0]
        where = f" in {state}" if state and "state" in (spec.geo_levels or ()) else ""
        out.append((f"{spec.label.split(' (')[0]}{where}, latest", f"{phrase}{where}"))
        if parsed.year and 2006 <= parsed.year < 2026:
            out.append((f"The same in {parsed.year}", f"{phrase}{where} in {parsed.year}"))
        if spec.source == "BLS":
            out.append(("Which way is it going?", f"is {phrase}{where} going up"))
    elif state and not bill:
        out += [(f"Unemployment in {state}", f"unemployment rate in {state}"),
                (f"People living in {state}", f"population of {state}"),
                (f"Household income in {state}", f"median household income in {state}")]
    for rx, steps in _BY_WORD:
        if rx.search(t) and not bill and len(out) < 3:
            out += steps
    from services import shutdowns
    if shutdowns.topic(t) and not bill:
        out += [("How long the 2025 shutdown lasted", "How long did the 2025 shutdown last?"),
                ("Every shutdown since 1977", "How many government shutdowns have there been?")]
    return out[:3]


def next_steps(claim: str, v) -> List[Dict[str, str]]:
    """Up to three further checks for an answer (a VerificationV2)."""
    out: List[Dict[str, str]] = []

    def add(label: str, query: str) -> None:
        if query.lower().strip(" ?.") != (claim or "").lower().strip(" ?.") and all(o["query"] != query for o in out):
            out.append({"label": label, "query": query})

    kinds = [c.get("kind") for c in (v.charts or [])]
    ev = (v.evidence or [{}])[0] or {}
    metric = ev.get("metric") or ""
    bill = _bill(claim)
    if "chamber" in kinds:
        chamber = next((c.get("chamber") for c in v.charts if c.get("kind") == "chamber"), "")
        if bill:
            other = "House" if chamber == "Senate" else "Senate"
            add(f"The {other} vote", f"How did the {other} vote on the {bill}?")
            add("What became of the bill?", f"Did the {bill} become law?")
        add("What else did the Senate vote on?", "What did the Senate vote on today?")
    elif "snapshot" in kinds:
        add("Is unemployment high?", "is unemployment high")
        add("Is inflation going down?", "is inflation going down")
        add("Are wages keeping up?", "are wages keeping up with inflation")
    elif "steps" in kinds and bill:
        add("The Senate vote, seat by seat", f"How did the Senate vote on the {bill}?")
        add("The House vote", f"How did the House vote on the {bill}?")
    elif metric and metric not in ("regulatory_record",) and not metric.startswith(("change:", "jobs_in_term", "wages_")):
        from claims.metrics import BY_METRIC
        spec = BY_METRIC.get(metric)
        if spec is not None:
            phrase = spec.phrases[0]
            place = ev.get("geography") or ""
            where = f" in {place}" if place and place != "United States" else ""
            if "trend" not in kinds:
                add("Which way is it going?", f"is {phrase}{where} going up")
            year = ev.get("period_year")
            if isinstance(year, int) and "trend" not in kinds:
                add(f"The same in {year - 1}", f"{phrase}{where} in {year - 1}")
            if "state" in (spec.geo_levels or ()) and not where:
                add("In one state", f"{phrase} in Texas")
            elif where:
                add("For the whole country", f"{phrase}")
    if v.verdict == "No verdict" and not v.evidence and not out:
        for label, query in rescue(claim):
            add(label, query)
    if v.verdict == "No verdict" and not v.evidence and not out:
        for label, query in _POPULAR:
            add(label, query)
    if re.search(r"\b(biden|trump|obama)\b", claim or "", re.I) and v.verdict == "No verdict" and not v.evidence:
        who = re.search(r"\b(biden|trump|obama)\b", claim, re.I).group(1).capitalize()
        out.insert(0, {"label": f"Jobs added under {who}", "query": f"how many jobs were added under {who}"})
    return out[:3]
