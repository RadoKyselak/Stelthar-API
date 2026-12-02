"""Check every claim in a passage, each on its own.

`/v2/verify` answers one claim. This answers a paragraph, a speech or the
figures on a page: the text is cut into its claims (claims/splitter.py), each
goes through the same engine, and the answers come back in order with a count
of how they fell.

What it costs is decided here, and it is nothing:

  * One claim in the text: the full pipeline, exactly as `/v2/verify` runs it,
    so a single highlighted sentence behaves as it always has.
  * Two or more: free government data only. No dataset picker, no interpreter,
    no web search. A passage with ten claims the rules cannot read would
    otherwise spend ten paid calls, and a visitor's whole daily allowance, on
    one click. A claim the free data cannot settle comes back as "Can't verify"
    with `deeper` set, and the client offers the full check for that one claim
    on request. The person asks for the paid step; it never runs by itself.

A page (`mode="page"`: a page scan, or a page fetched by its address) is text
nobody picked sentence by sentence. It is held to a stricter standard: only
statistics that one official figure can settle are checked, and only those
that end in a verdict are listed. The rest are reported as a count
(`unsettled`), not as rows of "Can't verify" about sentences nobody asked about.

A page that says when it was published (`as_of`) dates the months it names
without a year. Where the text around such a sentence names some other year,
or a sentence names no place and the text before it is about another country
or a state, the reading is less sure, and the claim is listed only when the
official figure agrees with it: a mismatch there may be the reading's fault,
not the sentence's, so it is counted with the unsettled.

Nothing here reaches a verdict. Each claim's answer is the engine's own.
"""
import asyncio
import time
from datetime import date
from typing import Any, Dict, List, Optional

import config
from claims import splitter
from claims.verdict import LOW, NO_SERIES, NO_VERDICT, NOT_EMPIRICAL, PERIOD_UNAVAILABLE
from config import logger
from services.verify_v2 import VerificationV2, to_response_dict, verify

TEXT = "text"   # something a person pasted or highlighted: every claim is listed
PAGE = "page"   # a page scan: only what the free data can settle

# How a tally names each outcome; the same keys the display block uses.
_TALLY_KEYS = ("supported", "mostly-accurate", "contradicted", "misleading", "no-verdict", "unavailable")
# Reasons the full pipeline cannot improve on: the period does not exist yet,
# the claim is an opinion, or a source is down.
_FINAL_REASONS = frozenset({PERIOD_UNAVAILABLE, NOT_EMPIRICAL, "source_unavailable"})


def _could_go_deeper(v: VerificationV2) -> bool:
    """Whether the full check (dataset search, then the web) might settle what
    the free data could not."""
    return v.verdict == NO_VERDICT and v.reason not in _FINAL_REASONS


def _entry(index: int, span: splitter.ClaimSpan, v: VerificationV2, deeper: bool) -> Dict[str, Any]:
    return {
        "index": index,
        "span": span.span,
        "start": span.start,
        "end": span.end,
        "claim": span.claim,
        "kind": span.kind,
        "inherited": list(span.inherited),
        "deeper": deeper,
        "result": to_response_dict(v),
    }


def _tally(entries: List[Dict[str, Any]]) -> Dict[str, int]:
    tally = {k: 0 for k in _TALLY_KEYS}
    for e in entries:
        key = e["result"]["display"]["verdict"]["key"]
        tally[key if key in tally else "no-verdict"] += 1
    return tally


# What a reading that rests on the page's date must come back as to be listed
# when the text nearby names another year.
_BEARS_THE_READING_OUT = frozenset({"supported", "mostly-accurate"})


async def check_text(text: str, mode: str = TEXT, client_ip: Optional[str] = None,
                     free_only: bool = False, as_of: Optional[date] = None,
                     said_on: Optional[date] = None) -> Dict[str, Any]:
    """Every claim in `text`, checked. Never raises. `free_only` keeps even a
    single claim on agency data: for callers that are not a person asking
    (an assistant's tool call), who must never spend a paid call. `as_of` is
    the day the text was published, when the page says."""
    started = time.monotonic()
    text = (text or "").strip()
    page = mode == PAGE
    # The day the text was said or written, for claims in it that name no
    # period. Passed only when given, so callers and fakes that predate it
    # are called as before.
    said = {"said_on": said_on} if said_on is not None else {}
    spans: List[splitter.ClaimSpan] = []
    truncated = False
    if config.MULTI_CLAIM:
        kinds = (splitter.STATISTIC, splitter.RECORD) if page else (
            splitter.STATISTIC, splitter.RECORD, splitter.OTHER)
        try:
            spans, truncated = splitter.split_claims(text, config.CHECK_MAX_CLAIMS, kinds, strict=page,
                                                     as_of=as_of if page else None)
        except Exception:  # noqa: BLE001 — a splitter bug must not take the check down
            logger.exception("Splitting failed for %r", text[:120])
            spans, truncated = [], False

    if page and not spans:
        entries: List[Dict[str, Any]] = []
    elif len(spans) <= 1 and not page:
        # One claim: the whole text, through the whole pipeline. The engine
        # picks the sentence itself when the text is long, as it did before.
        whole = splitter.ClaimSpan(text, text, 0, len(text), spans[0].kind if spans else splitter.OTHER)
        if free_only:
            v = await verify(text, allow_grounding=False, client_ip=client_ip, **said)
            entries = [_entry(0, whole, v, _could_go_deeper(v))]
        else:
            from evidence import fact_checks
            related = fact_checks.start(text)
            v = await verify(text, client_ip=client_ip, **said)
            v.fact_checks = await fact_checks.finish(related)
            entries = [_entry(0, whole, v, False)]
    else:
        gate = asyncio.Semaphore(config.CHECK_CONCURRENCY)

        async def one(span: splitter.ClaimSpan) -> VerificationV2:
            if span.kind == splitter.OTHER:
                # A figure, but no measure the free data covers was read from
                # it with confidence. The engine is not asked: whatever it
                # made of the sentence would be a guess with a verdict on it.
                return VerificationV2(
                    claim=span.claim, verdict=NO_VERDICT, confidence=LOW, reason=NO_SERIES,
                    headline="None of the official data series we check covers this claim.")
            claim = span.claim
            # A sentence that names no place, in a passage about another
            # country, is about that country.
            from claims.geography import passage_country, resolve_geography, with_place
            if not page and resolve_geography(claim) is None and passage_country(text):
                claim = with_place(claim, passage_country(text))
            async with gate:
                v = await verify(claim, allow_grounding=False, client_ip=client_ip, **said)
            return v

        results = await asyncio.gather(*(one(s) for s in spans))
        entries = [_entry(i, s, v, _could_go_deeper(v)) for i, (s, v) in enumerate(zip(spans, results))]

    unsettled = 0
    if page:
        # Nobody chose these sentences, so one that ended without a verdict is
        # not an answer to anything: it is counted, not listed.
        tentative = {i for i, s in enumerate(spans) if s.tentative}
        settled = [e for e in entries
                   if e["result"]["display"]["verdict"]["key"] not in ("no-verdict", "unavailable")
                   and (e["index"] not in tentative
                        or e["result"]["display"]["verdict"]["key"] in _BEARS_THE_READING_OUT)]
        unsettled = len(entries) - len(settled)
        entries = [dict(e, index=i) for i, e in enumerate(settled)]

    # The passage as written, each listed claim marked where it stands, for a
    # client to show beside the list. Something pasted only: a page is long,
    # and nothing is ever marked on the page itself.
    marked = None
    if not page and len(entries) > 1:
        from services import charts
        marked = charts.passage(text, [(e["start"], e["end"], e["index"], e["result"]["display"]["verdict"]["key"])
                                       for e in entries])

    return {
        "passage": marked,
        "mode": PAGE if page else TEXT,
        "unsettled": unsettled,
        "claims": entries,
        "count": len(entries),
        "tally": _tally(entries),
        "truncated": truncated,
        "model_calls": sum(e["result"].get("model_calls") or 0 for e in entries),
        "elapsed_seconds": round(time.monotonic() - started, 2),
    }
