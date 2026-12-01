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
        for label, query in _POPULAR:
            add(label, query)
    if re.search(r"\b(biden|trump|obama)\b", claim or "", re.I) and v.verdict == "No verdict" and not v.evidence:
        who = re.search(r"\b(biden|trump|obama)\b", claim, re.I).group(1).capitalize()
        out.insert(0, {"label": f"Jobs added under {who}", "query": f"how many jobs were added under {who}"})
    return out[:3]
