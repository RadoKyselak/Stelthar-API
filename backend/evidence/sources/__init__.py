"""Source adapters.

`SourceUnavailable` exists because an outage and an absence are different
answers. An adapter that returns an empty list for both makes them
indistinguishable downstream, and the pipeline then reports a rate-limit error
as "no figure is published for that period" — a statement about the world,
made on the basis of our own failure.

Two rules:

  * Its reason is redacted as it is made (utils/redact.py), and it is never
    shown to a user: they are told which agency did not answer, in
    `down_message`.
  * Every outage is noted for the check it happened in (`OUTAGES`), so a check
    that ends with nothing because a source was down says so, and can be sent
    to the web search instead of reporting a gap in the data.
"""
import contextvars
from typing import Iterable, List, Optional

from utils.redact import redact

# The sources that failed during the current check; a list set by verify().
OUTAGES: contextvars.ContextVar[Optional[List[str]]] = contextvars.ContextVar("source_outages", default=None)

_AGENCY = {"CENSUS": "The Census Bureau", "TREASURY": "Treasury", "BLS": "BLS", "BEA": "BEA", "USDA": "USDA",
           "FDA": "FDA", "FRED": "FRED", "CDC": "CDC", "FBI": "The FBI", "HUD": "HUD", "EIA": "EIA"}


class SourceUnavailable(Exception):
    """The source could not be reached or refused the request."""

    def __init__(self, source: str, reason: str):
        self.source = source
        self.reason = redact(reason)
        super().__init__(f"{source} unavailable: {self.reason}")
        seen = OUTAGES.get()
        if seen is not None and source not in seen:
            seen.append(source)


def recovered(source: str) -> None:
    """A source that failed but was read another way: not an outage after all."""
    seen = OUTAGES.get()
    if seen is not None and source in seen:
        seen.remove(source)


def agency_names(sources: Iterable[str]) -> str:
    names = [_AGENCY.get(s.upper(), s) for s in sources] or ["The data source"]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"


def down_message(sources: Iterable[str], lookup: bool = False) -> str:
    """What a user is told. Never the error itself."""
    who = agency_names(list(sources))
    if lookup:
        return f"{who} didn't answer just now. This is an outage, not a statement about the data. Try again later."
    return (f"{who} didn't answer just now, so this could not be checked. "
            f"This is not a judgment about the claim. Try again later.")
