"""Plain-language presentation of a verification result.

Every client (the extension's in-page panel, its popup, the web page) renders
this one `display` block. The wording therefore lives in one place, and it
improves for every installed copy as soon as the API deploys, with no Chrome
Web Store review in between.

Nothing here changes a verdict. It only explains one: what the verdict means,
which figure it rests on and where that figure came from, how the check was
done, how to cite it, and what to try when there is no answer.
"""
import math
import re
from datetime import date
from html import escape
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from claims import verdict as V
from utils.today import today
from evidence.citation import (
    _READABLE_PAGES, agency_name, agency_short, clean_basis, dataset_name, identifier,
)

# key, meaning
_VERDICTS = {
    V.SUPPORTED: ("supported", "Matches the official figure."),
    V.MOSTLY_ACCURATE: ("mostly-accurate", "Close to the official figure, but not exact."),
    V.CONTRADICTED: ("contradicted", "The official figure says otherwise."),
    V.MISLEADING: ("misleading", "The number may be right, but the framing misleads."),
    V.NO_VERDICT: ("no-verdict", "No official figure settles this claim."),
}
# What the card says, where the API's verdict word would read as jargon.
_LABELS = {V.NO_VERDICT: "Can't verify"}

# why, what to try
_REASONS = {
    V.NO_SERIES: (
        "None of the official data series we check covers this claim.",
        "Claims with a national or state figure work best: unemployment, inflation, "
        "GDP, prices, the deficit, the national debt, population or income.",
    ),
    V.PERIOD_UNAVAILABLE: (
        "The agency has not published a figure for that period yet.",
        "Try an earlier period, or check again after the next release.",
    ),
    V.PERIOD_MISMATCH: (
        "The official figure we found covers a different period than the claim.",
        "Name the exact year, quarter or month in the claim.",
    ),
    V.GEOGRAPHY_UNSUPPORTED: (
        "Official figures are not published for that place at this level.",
        "Try the state or national figure.",
    ),
    V.WHICH_ONE: ("More than one record fits these words.", "Pick the one you mean."),
    V.NOT_EMPIRICAL: (
        "This is an opinion or a prediction, not a statement that data can check.",
        "",
    ),
    V.NO_VALUE_IN_CLAIM: (
        "The claim does not state a number to check.",
        "The official figure is shown above.",
    ),
    V.TREND_CLAIM: (
        "The claim compares points in time, and one figure cannot settle that.",
        "Give each figure its own year, e.g. “from 8.1% in 2020 to 3.6% in 2023”.",
    ),
    V.UNRESOLVED_PERIOD: (
        "The claim's time frame cannot be pinned to a date.",
        "Name the year instead of a relative period such as “when X took office”.",
    ),
    V.ALTERNATE_MEASURE: (
        "The agency publishes more than one official figure for this, and the claim "
        "may be quoting the other one.",
        "",
    ),
    V.UNSURE_READING: (
        "The official figure found is far from the claim's, so the claim may be about something else.",
        "Check this claim on its own, naming the measure and the place.",
    ),
    V.HALF_READ: (
        "The claim adds a condition this check does not read.",
        "Check the condition on its own.",
    ),
    V.PARTLY_CHECKED: (
        "Part of this sentence matches the official figure; another figure in it was not checked.",
        "Check the other figure on its own, naming what it measures.",
    ),
    V.PERIOD_NOT_STATED: (
        "The claim does not say which period its figure is for.",
        "Name the month or year in the claim.",
    ),
    "no_source_found": (
        "No published source could be found to check this against.",
        "",
    ),
    "source_unavailable": (
        "A government data source did not respond.",
        "Try again in a minute.",
    ),
}

_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")


def _safe_url(url: Optional[str]) -> str:
    """Only http(s) links reach a client; web-search results are untrusted."""
    if not url:
        return ""
    try:
        scheme = urlparse(url).scheme.lower()
    except ValueError:
        return ""
    return url if scheme in ("http", "https") else ""


def _long_date(iso: str) -> str:
    try:
        d = date.fromisoformat(iso[:10])
    except ValueError:
        return iso
    return f"{_MONTHS[d.month - 1]} {d.day}, {d.year}"


def _period_text(e: Dict[str, Any]) -> str:
    if e.get("period_kind") == "point_in_time" and e.get("as_of"):
        return _long_date(e["as_of"])
    return e.get("period_label") or e.get("period") or ""


def _data_source(e: Dict[str, Any]) -> Dict[str, Any]:
    src = e.get("source") or ""
    sid = e.get("series_id") or ""
    basis = clean_basis(e.get("period_basis") or "")
    data_url = _safe_url(e.get("source_url"))
    url = _READABLE_PAGES.get(sid, data_url)
    place = e.get("geography") or ""
    publisher = e.get("publisher") or ""
    return {
        "kind": "data",
        "official": True,
        "agency": f"{publisher} (via FRED)" if src.upper() == "FRED" and publisher else agency_name(src),
        "agency_short": agency_short(src),
        # "(via FRED)" above already says where it was read; not "FRED" twice.
        "dataset": "" if src.upper() == "FRED" and publisher else dataset_name(src, sid, basis),
        "identifier": identifier(src, sid, table=e.get("table"), as_of=e.get("as_of")),
        "measure": e.get("label") or "",
        "value": e.get("value_display") or "",
        "period": _period_text(e),
        "basis": basis,
        "place": "" if place == "United States" else place,
        "url": url,
        "data_url": data_url if data_url != url else "",
    }


def _web_source(c: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    url = _safe_url(c.get("url"))
    if not url:
        return None
    domain = (c.get("domain") or urlparse(url).netloc or "").lower()
    if domain.startswith("www."):
        domain = domain[4:]
    return {
        "kind": "web",
        "official": bool(c.get("is_official_source")),
        "title": (c.get("title") or domain)[:200],
        "domain": domain,
        "url": url,
        # The sentence on that page the answer rests on, word for word.
        "quote": " ".join(str(c.get("quote") or "").split())[:300],
    }


def _note(p: Dict[str, Any]) -> str:
    """One line on how the two figures relate, in words a reader can check."""
    verdict, gap, comparator = p.get("verdict"), p.get("gap") or "", p.get("comparator")
    official, claim = p.get("official") or "", p.get("claim") or ""
    if not claim:
        return ""
    if comparator == "not equal":
        # "3.6% is not 5%." / the denied figure is the official one.
        return f"{official} is {claim}." if verdict == V.SUPPORTED else f"The official figure is {official}."
    if comparator != "equals":
        # "$6.75 trillion is not more than $7 trillion."
        return f"{official} is {'' if verdict == V.SUPPORTED else 'not '}{claim}."
    if verdict == V.SUPPORTED:
        return f"Off by {gap}, within the claim's margin." if gap else "Exact match."
    return f"Off by {gap}." if gap else ""


def _short_basis(basis: str) -> str:
    """What fits under a number: "annual average", "12-month change from
    June 2021". The full basis is always in the citation."""
    head = (basis or "").split(",")[0].strip()
    return head if len(head) <= 34 else ""


def _relation(p: Dict[str, Any]) -> str:
    """exact | within (rounds to the claim) | off | meets | fails (thresholds)."""
    if not p.get("claim"):
        return ""
    if p.get("comparator") != "equals":
        return "meets" if p.get("verdict") == V.SUPPORTED else "fails"
    if not p.get("gap"):
        # No gap was worked out: only a supported claim can be called a match.
        # A contradicted one without a gap reads "The claim says X." beside the figure.
        return "exact" if p.get("verdict") == V.SUPPORTED else ""
    return "within" if p.get("verdict") == V.SUPPORTED else "off"


def _gap_short(gap: str) -> str:
    """"0.1 percentage point" -> "0.1 pt"; "$32.82 billion" stays."""
    return (gap or "").replace(" percentage points", " pts").replace(" percentage point", " pt")


def _comparison(p: Dict[str, Any]) -> Dict[str, Any]:
    place = p.get("place") or ""
    basis = p.get("basis") or ""
    when = p.get("period") or ""
    context = " · ".join(x for x in (
        "" if place == "United States" else place, when, _short_basis(basis),
    ) if x)
    return {
        "label": p.get("label"),
        "verdict_key": _VERDICTS.get(p.get("verdict"), ("no-verdict", ""))[0],
        "claim": p.get("claim") or "",
        "official": p.get("official") or "",
        "source": agency_short(p.get("source") or ""),
        "context": context,
        "note": _note(p),
        "measure": p.get("measure") or "",
        "place": "" if place == "United States" else place,
        "period": when,
        "basis": _short_basis(basis),
        "relation": _relation(p),
        "gap": p.get("gap") or "",
        "gap_short": _gap_short(p.get("gap") or ""),
        "citation": p.get("citation") or "",
        "citation_html": p.get("citation_html") or "",
        "url": _safe_url(p.get("url")),
        "excerpt": _clean_excerpt(p.get("excerpt")),
    }


def _clean_excerpt(ex: Any) -> Optional[Dict[str, Any]]:
    """Plain strings only, a few rows, exactly one cited: the card renders it
    as text, and a malformed excerpt is dropped rather than half-shown."""
    if not isinstance(ex, dict) or not isinstance(ex.get("rows"), list):
        return None
    rows = []
    for r in ex["rows"][:6]:
        if not isinstance(r, dict):
            return None
        rows.append({"label": str(r.get("label") or "")[:80], "value": str(r.get("value") or "")[:40],
                     "cited": bool(r.get("cited"))})
    if sum(r["cited"] for r in rows) != 1:
        return None
    return {"heading": str(ex.get("heading") or "")[:160], "units": str(ex.get("units") or "")[:60],
            "rows": rows, "note": str(ex.get("note") or "")[:240]}


def _status(v) -> str:
    """"ok", "unavailable" (an outage on our side) or "limited" (a spend cap)."""
    notes = v.notes or []
    if any(n.startswith("degraded: ai limit") for n in notes):
        return "limited"
    if v.reason == "source_unavailable" or any(n.startswith("degraded") for n in notes):
        return "unavailable"
    if (v.verdict == V.NO_VERDICT and v.tier == "none" and v.model_calls > 0
            and v.headline.startswith("Could not retrieve evidence")):
        return "unavailable"
    return "ok"


def _confidence(v) -> Dict[str, Any]:
    if v.verdict == V.NO_VERDICT:
        return {"tier": None, "text": ""}
    if v.tier == "fact_check":
        return {"tier": v.confidence, "text": "A named fact-checker's published rating of the same claim."}
    if v.tier in ("structured", "dataset"):
        text = {
            V.HIGH: "The agency's own published figure for the period and place in the claim.",
            V.MEDIUM: "The agency's own published figure, with a note to read.",
        }.get(v.confidence, "Official figure, but the match to the claim is uncertain.")
    else:
        # See verify_v2._graded_result for what earns each tier.
        text = {
            V.HIGH: ("Found by web search on the page of the agency that publishes the figure, "
                     "or on a reliable page that a published fact-check agrees with."),
            V.MEDIUM: "Found by web search in an official or reliable source. Read the notes.",
        }.get(v.confidence, "Only non-official sources were found; treat this with care.")
    return {"tier": v.confidence, "text": text}


def _method(v, sources: List[Dict[str, Any]]) -> Dict[str, Any]:
    secs = round(v.elapsed_seconds or 0.0, 1)
    if v.tier == "structured":
        agencies = sorted({s["agency_short"] for s in sources if s["kind"] == "data"})
        who = " and ".join(agencies) or "the agency"
        return {
            "kind": "official_data",
            "title": "Straight from the source",
            "text": f"The figure was read directly from {who}'s published data.",
            "model_calls": v.model_calls, "elapsed_seconds": secs,
        }
    if v.tier == "dataset":
        s0 = next((s for s in sources if s["kind"] == "data"), None)
        where = f"{s0['agency']}'s {s0['dataset']}" if s0 and s0.get("dataset") else "the agency's data"
        return {
            "kind": "dataset",
            "title": "Found in a government dataset",
            "text": (f"The matching series was found in {where}; the figure itself was "
                     f"read directly from the data."),
            "model_calls": v.model_calls, "elapsed_seconds": secs,
        }
    if v.tier == "grounded":
        web = [s for s in sources if s["kind"] == "web"]
        official = sum(1 for s in web if s["official"])
        n = len(web)
        return {
            "kind": "web_search",
            "title": "Found by web search",
            "text": (f"No direct data feed covers this, so the web was searched: {n} "
                     f"source{'s' if n != 1 else ''} read ({official} official). A verdict is given "
                     f"only when a source backs it."),
            "model_calls": v.model_calls, "elapsed_seconds": secs,
        }
    if v.tier == "fact_check":
        who = next((s["domain"] for s in sources if s["kind"] == "web"), "a fact-checker")
        return {
            "kind": "fact_check",
            "title": "A published fact-check",
            "text": f"A fact-checker ({who}) has published a check of this same claim. Its rating is shown as theirs.",
            "model_calls": v.model_calls, "elapsed_seconds": secs,
        }
    return {
        "kind": "none",
        "title": "Not checked",
        "text": "No official figure or published source was consulted for this claim.",
        "model_calls": v.model_calls, "elapsed_seconds": secs,
    }


def _web_citation(web: List[Dict[str, Any]], reported: Dict[str, str]):
    """A citation for a web-search answer: the best official page it rests on.
    Returns (plain, html)."""
    if not web:
        return "", ""
    # Only what the page itself says (its title, site and address): the
    # model's own wording of a publisher or period is not citable.
    s = next((x for x in web if x["official"]), web[0])
    body = f"“{s['title']}.” {s['domain']}."
    tail = f" (accessed {_long_date(today().isoformat())})."
    plain = f"{body} {s['url']}{tail}"
    html = (f'{escape(body)} <a href="{escape(s["url"], quote=True)}">{escape(s["url"])}</a>'
            f"{escape(tail)}")
    return plain, html


def _share_text(label: str, v, comparisons, citation: str) -> str:
    lines = [f"{label}: “{v.claim.strip()}”"]
    for c in comparisons:
        if c["official"]:
            prefix = f"{c['label']}: " if c["label"] and len(comparisons) > 1 else ""
            lines.append(f"{prefix}Official figure: {c['official']}"
                         + (f" ({c['context']})" if c["context"] else "")
                         + (f". {c['note']}" if c["note"] else "."))
    if not comparisons and v.headline:
        lines.append(v.headline.strip())
    if citation:
        lines.append(f"Source: {citation}")
    lines.append("Checked with Project Mirador")
    return "\n".join(lines)


def _reading(points: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """How the claim was read: the measure, the place and the period the
    answer is for. The engine picks these (CPI-U, not core; the city, not its
    state; the latest month for "is"), and a reader who cannot see the choice
    cannot tell a wrong answer from a different question."""
    if not points:
        return []
    first = points[0]
    periods: List[str] = []
    for p in points:
        when = p.get("period") or ""
        if when and when not in periods:
            periods.append(when)
    out = [
        {"label": "Measure", "value": first.get("measure") or ""},
        {"label": "Place", "value": first.get("place") or ""},
        {"label": "Period", "value": " and ".join(periods)},
        {"label": "Basis", "value": _short_basis(first.get("basis") or "")},
    ]
    return [c for c in out if c["value"]]


def _is_a_figure(text: str) -> bool:
    """A number with its unit and at most a few words ("7.3%", "$40.2
    trillion", "about 1.4 million jobs"), as opposed to a sentence."""
    return bool(text) and len(text) <= 32 and len(text.split()) <= 5 and any(ch.isdigit() for ch in text)


def _asks_first(v, status: str) -> bool:
    """Whether this claim's link preview asks "true or false?" (routes/share.py).
    The words sent with the link must not give the answer away.
    A verdict from the paid search is not among them: that page runs on free
    data, cannot settle the claim, and so its preview does not ask."""
    import config
    return bool(config.SHARE_CARDS and status == "ok" and v.verdict != V.NO_VERDICT and v.tier != "grounded")


def share_url(claim: str) -> str:
    """The page that shows this claim's check to someone else (routes/share.py)."""
    import config
    from urllib.parse import quote
    claim = (claim or "").strip()
    if not claim or len(claim) > 600:
        return ""
    return f"{config.PUBLIC_BASE_URL}/c?claim={quote(claim, safe='')}"


_CATCH = re.compile(r"\b(?:but|however|although|though|except|only (?:until|for|in|during|when|before|after)|"
                    r"until (?:after|he|she|they|\d)|no longer|not (?:when|while|during|after|by the time)|"
                    r"earlier (?:life|career)|at the time)\b", re.I)


def _s(x: Any, n: int) -> str:
    return " ".join(str(x if x is not None else "").split())[:n]


def _ask(a: Any) -> Optional[Dict[str, str]]:
    """{"kind": "state", "query"}: the question to run again once the reader has
    said which state is theirs. The answer stays on their device; it comes
    back only as words in the question."""
    if not isinstance(a, dict) or a.get("kind") != "state" or not _s(a.get("query"), 400):
        return None
    return {"kind": "state", "label": _s(a.get("label"), 140) or "Your state", "query": _s(a.get("query"), 400)}


def _clean_chart(c: Any) -> Optional[Dict[str, Any]]:
    """Numbers and short strings only, in one of the shapes services/charts.py
    builds: a client draws this, so anything malformed is dropped rather than
    half-drawn."""
    if not isinstance(c, dict):
        return None
    try:
        kind = c.get("kind")
        if kind == "chamber":
            seats = [[_s(p, 1) if _s(p, 1) in "DRI" else "?", v if v in ("y", "n", "o") else "o", _s(who, 60)]
                     for p, v, who in (c.get("seats") or [])][:441]
            if len(seats) < 10:
                return None
            return {"kind": kind, "chamber": _s(c.get("chamber"), 12), "total": max(len(seats), min(int(c.get("total") or 0), 441)),
                    "title": _s(c.get("title"), 120), "yea": int(c.get("yea") or 0), "nay": int(c.get("nay") or 0),
                    "seats": seats, "pick": [int(i) for i in (c.get("pick") or []) if 0 <= int(i) < len(seats)][:6],
                    "tally": {p: {k: int(t.get(k) or 0) for k in ("y", "n", "o")}
                              for p, t in (c.get("tally") or {}).items() if p in ("D", "R", "I", "?")}}
        if kind == "ruler":
            lo, hi = float(c["lo"]), float(c["hi"])
            marks = [{"value": float(m["value"]), "label": _s(m.get("label"), 60),
                      "kind": m["kind"] if m.get("kind") in ("claim", "official", "line") else "claim"}
                     for m in c.get("markers") or []][:4]
            if not hi > lo or not marks:
                return None
            band = c.get("band")
            gap = c.get("gap")
            return {"kind": kind, "lo": lo, "hi": hi, "ticks": [[float(t[0]), _s(t[1], 14)] for t in c.get("ticks") or []][:12],
                    "markers": marks,
                    "band": [float(band[0]), float(band[1]), band[2] if band[2] in ("claim", "match") else "claim"] if band else None,
                    "gap": {"a": float(gap["a"]), "b": float(gap["b"]), "label": _s(gap.get("label"), 50)} if gap else None}
        if kind == "trend":
            points = [[_s(p[0], 7), float(p[1])] for p in c.get("points") or []][-241:]
            if len(points) < 6:
                return None
            second = c.get("second")
            delta = c.get("delta")
            return {"kind": kind, "title": _s(c.get("title"), 120), "unit": _s(c.get("unit"), 2), "points": points,
                    "source": _s(c.get("source"), 40),
                    "marks": [{"at": _s(m.get("at"), 7), "label": _s(m.get("label"), 60),
                               "kind": "mark" if m.get("kind") == "mark" else "dot"} for m in c.get("marks") or []][:4],
                    "bold_from": _s(c.get("bold_from"), 7) or None,
                    "shade": [_s(c["shade"][0], 7), _s(c["shade"][1], 7)] if c.get("shade") else None,
                    "second": {"label": _s(second.get("label"), 60),
                               "points": [[_s(p[0], 7), float(p[1])] for p in second.get("points") or []][-241:]}
                    if second else None,
                    "first_label": _s(c.get("first_label"), 60),
                    "delta": {"big": _s(delta.get("big"), 24), "small": _s(delta.get("small"), 80)} if delta else None}
        if kind == "snapshot":
            tiles = [{"label": _s(t.get("label"), 30), "value": _s(t.get("value"), 16), "when": _s(t.get("when"), 40),
                      "points": [[_s(p[0], 7), float(p[1])] for p in t.get("points") or []][-48:]}
                     for t in c.get("tiles") or []][:4]
            return {"kind": kind, "tiles": tiles} if len(tiles) >= 2 else None
        if kind == "states":
            cells = [[_s(ab, 2).upper(), _s(name, 24), float(v)] for ab, name, v in (c.get("cells") or [])][:51]
            cells = [x for x in cells if len(x[0]) == 2 and x[0].isalpha() and math.isfinite(x[2])]
            if len(cells) < 40:
                return None
            have = {x[0] for x in cells}
            us = c.get("us")
            return {"kind": kind, "title": _s(c.get("title"), 120), "unit": _s(c.get("unit"), 2), "when": _s(c.get("when"), 40),
                    "source": _s(c.get("source"), 40), "cells": cells,
                    "pick": [_s(ab, 2).upper() for ab in (c.get("pick") or []) if _s(ab, 2).upper() in have][:4],
                    "us": float(us) if us is not None and math.isfinite(float(us)) else None}
        if kind == "steps":
            steps = [{"label": _s(x.get("label"), 40), "detail": _s(x.get("detail"), 60), "done": bool(x.get("done"))}
                     for x in c.get("steps") or []][:7]
            return {"kind": kind, "steps": steps} if len(steps) >= 2 else None
        if kind == "label":
            on = [_s(x, 260) for x in c.get("on") or [] if _s(x, 260)][:4]
            off = [_s(x, 120) for x in c.get("off") or [] if _s(x, 120)][:3]
            return {"kind": kind, "name": _s(c.get("name"), 60), "sub": _s(c.get("sub"), 80), "on": on, "off": off} \
                if (on or off) and _s(c.get("name"), 60) else None
        if kind == "document":
            marked = _s(c.get("marked"), 240)
            return {"kind": kind, "kicker": _s(c.get("kicker"), 70), "title": _s(c.get("title"), 80), "marked": marked,
                    "date": _s(c.get("date"), 80)} if marked else None
        if kind == "nutrition":
            official = float(c["official"])
            claim = c.get("claim")
            return {"kind": kind, "food": _s(c.get("food"), 80), "portion": _s(c.get("portion"), 80),
                    "nutrient": _s(c.get("nutrient"), 30), "official": official, "official_shown": _s(c.get("official_shown"), 30),
                    "claim": float(claim) if claim else None, "claim_shown": _s(c.get("claim_shown"), 30)} \
                if official >= 0 else None
        if kind == "slope":
            pts = [{"when": _s(p.get("when"), 30), "claim": _s(p.get("claim"), 24), "official": _s(p.get("official"), 24),
                    "value": float(p["value"]), "ok": bool(p.get("ok"))} for p in c.get("points") or []][:2]
            return {"kind": kind, "points": pts} if len(pts) == 2 else None
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    return None


def build_display(v) -> Dict[str, Any]:
    status = _status(v)
    key, meaning = _VERDICTS.get(v.verdict, ("no-verdict", ""))
    label = _LABELS.get(v.verdict, v.verdict)
    if v.verdict == V.NO_VERDICT and v.reason == V.NO_VALUE_IN_CLAIM and v.evidence:
        # A figure named, not a claim made ("unemployment rate in Ohio"):
        # the answer is the figure, not a failure to judge.
        label, meaning = "Official figure", "The text names a figure rather than stating one; this is the official number."
        if (v.evidence[0] or {}).get("metric") == "regulatory_record":
            label, meaning = "Official record", "The text asks what the record shows; this is the record."
    # True as far as it goes, with something a reader must know: "was Reagan a
    # Democrat" is yes until 1962. The search's own explanation says so; the
    # label should not hide it behind a bare "Supported".
    rep = getattr(v, "reported", None) or {}
    if "catch" in rep:      # the search was asked outright what the claim leaves out
        caught = bool((rep.get("catch") or "").strip())
    else:                   # an answer from before it was asked: read its wording
        told = " ".join(str(x) for x in (rep.get("explanation"), v.headline) if x)
        caught = bool(_CATCH.search(told))
    if v.tier == "grounded" and v.verdict == V.SUPPORTED and caught:
        label, meaning = "Supported, with a catch", "True as far as it goes. Read the explanation for what it leaves out."
    if v.verdict == V.NO_VERDICT and v.reason == V.WHICH_ONE:
        label, meaning = "Which one?", "More than one record fits these words. Pick the one you mean."
    if status == "unavailable":
        key, label = "unavailable", "Couldn't check"
        meaning = "An outage on our side, not a judgment about the claim."

    comparisons = [_comparison(p) for p in (v.points or [])]

    # The claim quotes the agency's first release, revised since. Still
    # Supported (same key, so every client colours it the same), but the label
    # says which figure it matches: a reader should not take it for today's.
    revision = None
    rev = getattr(v, "revision", None)
    if rev and v.verdict == V.SUPPORTED and status == "ok":
        label = "Accurate when published"
        meaning = "Matches the figure the agency first published, which it has since revised."
        for c in comparisons:
            c["relation"] = "first"      # matches the first release, not today's figure
        revision = {
            "first": rev.get("first", ""), "current": rev.get("current", ""),
            "period": rev.get("period", ""),
            "text": (f"First published as {rev.get('first', '')}"
                     + (f" ({_long_date(rev['archive'])} archive)" if rev.get("archive") else "")
                     + f"; since revised to {rev.get('current', '')}."),
        }

    sources = [_data_source(e) for e in (v.evidence or [])]
    sources += [s for s in (_web_source(c) for c in (v.citations or [])) if s]
    web = [s for s in sources if s["kind"] == "web"]

    summary = (v.headline or "").strip()
    reported = getattr(v, "reported", None) or {}
    reported_value, reported_context = "", ""
    if v.tier == "grounded" and reported.get("value"):
        said = " ".join(str(reported["value"]).split())
        if _is_a_figure(said):
            reported_value = said
            reported_context = " · ".join(x for x in (reported.get("period"),
                                                          reported.get("source_org")) if x)
        # The figure is shown on its own; the summary is the explanation. What
        # the search found is sometimes a sentence, not a figure ("Democrats
        # held the House majority in every Congress from the 84th through the
        # 103rd"): that belongs in the explanation, not in the slot a number
        # is drawn in, where it was set in headline type and cut off mid-word.
        summary = reported.get("explanation") or (summary if reported_value else said) or summary

    reason = None
    if v.verdict == V.NO_VERDICT and v.reason and label not in ("Official figure", "Official record", "Which one?"):
        why, try_next = _REASONS.get(v.reason, ("", ""))
        if status == "limited":
            why, try_next = "", "Exact-figure checks still work."
        reason = {"code": v.reason, "why": why, "next": try_next}

    notes: List[str] = []
    for c in v.caveats or []:
        c = (c or "").strip()
        if c and c not in notes:
            notes.append(c)

    if v.tier == "grounded":
        citation, citation_html = _web_citation(web, reported)
    else:
        citation_html = "<br>".join(c["citation_html"] for c in comparisons if c["citation_html"])
        citation = "\n".join(c["citation"] for c in comparisons if c["citation"])

    return {
        "status": status,
        "verdict": {"key": key, "label": label, "meaning": meaning},
        "summary": summary,
        "confidence": _confidence(v),
        "reading": _reading(v.points or []),
        "revision": revision,
        # One visual per answer, the first the engine drew (the one closest to
        # the question): a second drawing under it crowds a side panel.
        "charts": [c for c in (_clean_chart(x) for x in (getattr(v, "charts", None) or [])[:3]) if c][:1],
        "next": [{"label": _s(n.get("label"), 60), "query": _s(n.get("query"), 200)}
                 for n in (getattr(v, "next", None) or []) if n.get("label") and n.get("query")][:4],
        "choices": [{"label": str(c.get("label") or "")[:160], "query": str(c.get("query") or "")[:200]}
                    for c in (getattr(v, "choices", None) or []) if c.get("label") and c.get("query")][:8],
        # One thing only the reader can say, asked beside the answer: their state, for "my senators".
        "ask": _ask(getattr(v, "ask", None)),
        "reason": reason,
        "comparisons": comparisons,
        "reported_value": reported_value,
        "reported_context": reported_context,
        "sources": sources,
        "method": _method(v, sources),
        "notes": notes,
        "citation": citation,
        "citation_html": citation_html,
        "share_text": (f"True or false? “{v.claim.strip()}”" if _asks_first(v, status) else
                       _share_text(label, v, comparisons, citation.split("\n")[0] if citation else "")),
        "share_url": share_url(v.claim) if status == "ok" else "",
        "checked_on": today().isoformat(),
        "fact_checks": list(getattr(v, "fact_checks", None) or [])[:3],
    }
