"""What a client draws for an answer.

A check should show the record, not only state it: the chamber seat by seat,
the claim and the official figure on one scale, the series the figure sits
in, the stops a bill made on its way to law. Each builder here returns plain
data (numbers and short strings) in one of a few known shapes; the client
(extension/result-view.js) draws it, and services/presentation.py lets only
well-formed shapes through.

    chamber    every seat of a roll call: party, vote, who
    ruler      the claim and the official figure on one scale
    trend      a series over time, with marked months, a shaded span,
               the last year drawn heavy, or a second series beside it
    snapshot   a few figures side by side, each with its recent line
    steps      the stops on the way (a bill's journey to law)
    label      what something is approved for, and what it is not
    document   the page a fact comes from, with the line marked
    nutrition  a food's label, with the claim beside the figure
    slope      two points in time, each checked
    states     one figure for every state and D.C., on a grid of the country
    passage    a passage as written, each checked claim marked with its verdict

Design rules agreed with the owner (docs/design/mirador-visuals-mock.png):
a seat's colour says who (party), its fill says how they voted (filled for,
outlined against, grey for not voting); bars and scales start where they
say they start; every chart has the same facts in words.
"""
import math
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")
_PARTY_ORDER = {"D": 0, "I": 1, "R": 2}


def month(d: date) -> str:
    return f"{_MONTHS[d.month - 1]} {d.year}"


# ------------------------------------------------------------------ chamber

def chamber(v: Dict[str, Any], pick: Iterable[dict] = ()) -> Dict[str, Any]:
    """A roll call seat by seat, Democrats to the left, Republicans to the
    right; within a party, those for, then against, then not voting. `pick`
    is the members the answer is about (one senator, a state's two)."""
    from evidence.sources import rollcall
    picked = list(pick)

    def party(m):
        p = (m.get("party") or "").upper()[:1]
        return p if p in _PARTY_ORDER else "?"

    def rank(m):
        return (_PARTY_ORDER.get(party(m), 3), {rollcall.YEA: 0, rollcall.NAY: 1}.get(m.get("vote"), 2),
                (m.get("last") or "").lower())
    members = sorted(v.get("members") or [], key=rank)
    senate = v.get("chamber") == "Senate"
    seats = []
    for m in members:
        code = {rollcall.YEA: "y", rollcall.NAY: "n"}.get(m.get("vote"), "o")
        name = " ".join(x for x in (m.get("first"), m.get("last")) if x)
        tail = f" ({party(m)}-{m.get('state')})" if m.get("state") and "(" not in name else ""
        seats.append([party(m), code, f"{'Sen.' if senate else 'Rep.'} {name}{tail}"])
    tally = {}
    for p, code, _ in seats:
        t = tally.setdefault(p, {"y": 0, "n": 0, "o": 0})
        t[code] += 1
    when = v.get("date") or ""
    try:
        d = date.fromisoformat(when)
        when = f"{_MONTHS[d.month - 1]} {d.day}, {d.year}"
    except ValueError:
        pass
    return {"kind": "chamber", "chamber": v.get("chamber") or "", "total": max(100 if senate else 435, len(seats)),
            "title": f"{v.get('chamber')} roll call {v.get('number')} · {when}",
            "yea": int(v.get("yea") or 0), "nay": int(v.get("nay") or 0), "seats": seats, "tally": tally,
            "pick": [i for i, m in enumerate(members) if any(m is x for x in picked)]}


# ------------------------------------------------------------------ ruler

def _step(span: float) -> float:
    """A tick step of 1, 2 or 5 times a power of ten giving four to seven ticks."""
    raw = span / 5.0
    if raw <= 0:
        return 1.0
    mag = 10 ** math.floor(math.log10(raw))
    return min((s * mag for s in (1, 2, 5, 10)), key=lambda s: abs(s - raw))


def short(v: float, family: str, step: float = 0.0) -> str:
    """"$36T", "4.1%", "340M": a figure as a tick or a marker says it."""
    a = abs(v)
    if family == "percent":
        dec = 0 if step >= 1 or not step else 1 if step >= 0.1 else 2
        return f"{v:.{dec}f}%"
    pre = "$" if family == "usd" else ""
    for size, tag in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= size and (not step or step >= size / 100):
            return f"{'-' if v < 0 else ''}{pre}{a / size:.3g}{tag}"
    if family == "usd":
        return f"{'-' if v < 0 else ''}${a:,.2f}" if step and step < 1 else f"{'-' if v < 0 else ''}${a:,.0f}"
    return f"{v:,.2f}".rstrip("0").rstrip(".") if step and step < 1 else f"{v:,.0f}"


def ruler(family: str, official: float, official_label: str, *, claim: Optional[float] = None, claim_label: str = "",
          comparator: str = "equals", upper: Optional[float] = None, tolerance: Optional[float] = None,
          gap: str = "", first: Optional[Tuple[float, str]] = None) -> Optional[Dict[str, Any]]:
    """The claim and the official figure on one scale, drawn to scale: far
    apart looks far apart, one tick off looks one tick off."""
    values = [x for x in (official, claim, upper, first[0] if first else None) if x is not None]
    if len(values) < 2 or any(not math.isfinite(x) for x in values):
        return None
    lo_v, hi_v = min(values), max(values)
    span = (hi_v - lo_v) or abs(official) * 0.1 or 1.0
    step = _step(span * 3.0)
    lo = math.floor((lo_v - span * 0.9) / step) * step
    hi = math.ceil((hi_v + span * 0.9) / step) * step
    if lo_v >= 0 > lo:
        lo = 0.0
    ticks, t = [], lo
    while t <= hi + step * 1e-6 and len(ticks) < 12:
        ticks.append([round(t, 10), short(t, family, step)])
        t += step
    markers: List[Dict[str, Any]] = []
    band = None
    if comparator == "between" and claim is not None and upper is not None:
        band = [claim, upper, "claim"]
    elif comparator in ("greater than", "at least") and claim is not None:
        markers.append({"value": claim, "label": claim_label, "kind": "line"})
        band = [claim, hi, "claim"]
    elif comparator in ("less than", "at most") and claim is not None:
        markers.append({"value": claim, "label": claim_label, "kind": "line"})
        band = [lo, claim, "claim"]
    elif claim is not None:
        markers.append({"value": claim, "label": claim_label, "kind": "claim"})
        if comparator == "equals" and tolerance and tolerance > 0 and tolerance < span * 2:
            band = [official - tolerance, official + tolerance, "match"]
    if first:
        markers.append({"value": first[0], "label": first[1], "kind": "claim"})
    markers.append({"value": official, "label": official_label, "kind": "official"})
    out = {"kind": "ruler", "lo": lo, "hi": hi, "ticks": ticks, "markers": markers, "band": band, "gap": None}
    if gap and claim is not None and comparator == "equals" and abs(claim - official) > 0:
        out["gap"] = {"a": min(claim, official), "b": max(claim, official), "label": f"{gap} apart"}
    return out


# ------------------------------------------------------------------ trend

def trend(rows: Sequence[Tuple[date, float]], title: str, family: str, source: str, *, last: int = 121,
          marks: Sequence[Tuple[date, str, str]] = (), bold_from: Optional[date] = None,
          shade: Optional[Tuple[date, date]] = None, second: Optional[Tuple[str, Sequence[Tuple[date, float]]]] = None,
          first_label: str = "", delta: Optional[Tuple[str, str]] = None) -> Optional[Dict[str, Any]]:
    """A series month by month. `marks` are (month, label, "mark" | "dot");
    `bold_from` draws the months since then heavy; `shade` tints a span;
    `second` is another series on the same scale."""
    keep = list(rows)[-last:]
    if len(keep) < 6:
        return None
    ym = lambda d: d.isoformat()[:7]
    start = keep[0][0]
    out = {"kind": "trend", "title": title, "unit": "%" if family == "percent" else "$" if family == "usd" else "",
           "points": [[ym(d), round(v, 3)] for d, v in keep], "source": source,
           "marks": [{"at": ym(d), "label": label, "kind": kind} for d, label, kind in marks if d >= start],
           "bold_from": ym(bold_from) if bold_from and bold_from >= start else None,
           "shade": [ym(max(shade[0], start)), ym(shade[1])] if shade and shade[1] >= start else None,
           "second": None, "first_label": first_label, "delta": {"big": delta[0], "small": delta[1]} if delta else None}
    if second:
        pts = [[ym(d), round(v, 3)] for d, v in second[1] if d >= start]
        if len(pts) >= 6:
            out["second"] = {"label": second[0], "points": pts}
    return out


def snapshot(tiles: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Figures side by side: [{"label", "value", "when", "points": [(date, v)]}]."""
    out = []
    for t in tiles:
        pts = [[d.isoformat()[:7], round(v, 3)] for d, v in (t.get("points") or [])][-48:]
        out.append({"label": t["label"], "value": t["value"], "when": t.get("when") or "", "points": pts})
    return {"kind": "snapshot", "tiles": out} if len(out) >= 2 else None


def steps(stops: Sequence[Tuple[str, str, bool]]) -> Optional[Dict[str, Any]]:
    """Stops on the way: (what happened, when and how, reached)."""
    out = [{"label": a, "detail": b, "done": bool(done)} for a, b, done in stops if a]
    return {"kind": "steps", "steps": out} if len(out) >= 2 else None


def label(name: str, sub: str, on: Sequence[str], off: Sequence[str]) -> Dict[str, Any]:
    """What a product is approved for, and what the claim says that is not there."""
    return {"kind": "label", "name": name, "sub": sub, "on": [x for x in on if x][:4], "off": [x for x in off if x][:3]}


def document(kicker: str, title: str, marked: str, when: str) -> Dict[str, Any]:
    """The page a fact comes from, with the line that settles it marked."""
    return {"kind": "document", "kicker": kicker, "title": title, "marked": marked, "date": when}


def nutrition(food: str, portion: str, nutrient: str, official: float, official_shown: str,
              claim: Optional[float] = None, claim_shown: str = "") -> Dict[str, Any]:
    return {"kind": "nutrition", "food": food, "portion": portion, "nutrient": nutrient, "official": official,
            "official_shown": official_shown, "claim": claim if claim and claim > 0 else None, "claim_shown": claim_shown}


def slope(points: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Two points in time: [{"when", "claim", "official", "value", "ok"}]."""
    pts = [p for p in points if p.get("value") is not None][:2]
    return {"kind": "slope", "points": pts} if len(pts) == 2 else None


# ------------------------------------------------------------------ states

# Where each state sits on the grid of the country: (row, column), as on the design sheet.
STATE_GRID = {
    "AK": (0, 0), "ME": (0, 11), "WI": (1, 6), "VT": (1, 10), "NH": (1, 11), "WA": (2, 1), "ID": (2, 2), "MT": (2, 3),
    "ND": (2, 4), "MN": (2, 5), "IL": (2, 6), "MI": (2, 7), "NY": (2, 9), "MA": (2, 10), "OR": (3, 1), "NV": (3, 2),
    "WY": (3, 3), "SD": (3, 4), "IA": (3, 5), "IN": (3, 6), "OH": (3, 7), "PA": (3, 8), "NJ": (3, 9), "CT": (3, 10),
    "RI": (3, 11), "CA": (4, 1), "UT": (4, 2), "CO": (4, 3), "NE": (4, 4), "MO": (4, 5), "KY": (4, 6), "WV": (4, 7),
    "VA": (4, 8), "MD": (4, 9), "DE": (4, 10), "AZ": (5, 2), "NM": (5, 3), "KS": (5, 4), "AR": (5, 5), "TN": (5, 6),
    "NC": (5, 7), "SC": (5, 8), "DC": (5, 9), "OK": (6, 4), "LA": (6, 5), "MS": (6, 6), "AL": (6, 7), "GA": (6, 8),
    "HI": (7, 0), "TX": (7, 4), "FL": (7, 9)}


def states(values: Dict[str, float], names: Dict[str, str], title: str, family: str, when: str, source: str, *,
           pick: Sequence[str] = (), us: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """One figure for each state and D.C. `values` and `names` are keyed by
    postal code; `pick` is the states the answer is about; `us` the national figure."""
    cells = [[ab, names.get(ab) or ab, round(float(values[ab]), 3)] for ab in STATE_GRID
             if ab in values and math.isfinite(float(values[ab]))]
    if len(cells) < 40:
        return None             # most of the country missing is not a map of it
    return {"kind": "states", "title": title, "unit": "%" if family == "percent" else "$" if family == "usd" else "",
            "when": when, "source": source, "cells": cells, "pick": [ab for ab in pick if ab in values][:4],
            "us": round(float(us), 3) if us is not None and math.isfinite(float(us)) else None}


# ------------------------------------------------------------------ passage

def passage(text: str, spans: Sequence[Tuple[int, int, int, str]], limit: int = 6000) -> Optional[Dict[str, Any]]:
    """A passage as it was written, cut into pieces: plain text, and each
    checked claim with its place in the list and its verdict. `spans` are
    (start, end, index, verdict key); the words are never changed."""
    if not text or len(text) > limit:
        return None
    parts: List[Dict[str, Any]] = []
    at = 0
    for start, end, index, key in sorted(spans):
        if start < at or end <= start or end > len(text):
            continue            # overlapping or out of range: left unmarked, never guessed
        if start > at:
            parts.append({"text": text[at:start]})
        parts.append({"text": text[start:end], "claim": int(index), "verdict": key})
        at = end
    if at < len(text):
        parts.append({"text": text[at:]})
    return {"kind": "passage", "parts": parts} if any("claim" in p for p in parts) else None
