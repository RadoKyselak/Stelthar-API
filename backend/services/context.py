"""Questions that state no figure: "is inflation going down", "is unemployment
high", "are egg prices still crazy", "are wages keeping up with inflation".

No single number settles these, and the old answer was "can't verify" or a
bare figure. The agency's series does answer them:

  a direction   the newest figure against a year earlier and three months
                earlier. Both agree with the claim: Supported. Both against
                it: Contradicted. Split: no verdict, both shown.
  a judgment    "high", "bad", "crazy" are not checkable, so no verdict: the
                newest figure, a year earlier, and the range of the past ten
                years, which is what a reader needs to judge for themselves.

Each answer carries the series itself (extra["chart"]) for a trend line.
One request to the agency for the series; no model, no search.
"""
import re
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import List, Optional, Tuple

from claims import question
from claims.metrics import BY_METRIC
from claims.verdict import (CONTRADICTED, HIGH, MEDIUM, NO_VALUE_IN_CLAIM, NO_VERDICT, SUPPORTED, Verdict)
from config import logger
from evidence.datapoint import Datapoint
from evidence.sources import SourceUnavailable

_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")
# A thing whose price is asked about by name: its 12-month change answers "going up".
_PRICED = (
    (r"\brents?\b|\brental\b", "cpi_rent", "Rent"),
    (r"\bgrocer(?:y|ies)\b|\bfood at home\b", "cpi_food_at_home", "Grocery prices"),
    (r"\bfood prices?\b|\bfood costs?\b", "cpi_food", "Food prices"),
    (r"\b(?:car|auto) insurance\b", "cpi_car_insurance", "Car insurance"),
    (r"\bused cars?\b", "cpi_used_vehicles", "Used car prices"),
    (r"\bnew cars?\b|\bcar prices\b", "cpi_new_vehicles", "New car prices"),
    (r"\belectric(?:ity)? bills?\b|\bpower bills?\b", "cpi_electricity", "Electricity prices"),
    (r"\bhousing costs?\b|\bshelter\b", "cpi_shelter", "Housing costs"),
    (r"\bhealth ?care costs?\b|\bmedical (?:costs?|bills?)\b", "cpi_medical", "Medical care prices"),
    (r"\bwages?\b|\bpay\b|\bpaychecks?\b|\bearnings\b", "wage_growth", "Average hourly earnings"),
    (r"\bprices\b|\bcost of living\b", "inflation_rate", "Consumer prices"),
)
_KEEPING_UP = re.compile(r"\b(?:wages?|pay|paychecks?|earnings|incomes?)\b.{0,40}?\b(?:keep(?:ing|s)?\s+up\s+with|kept\s+up\s+"
                         r"with|keeping\s+pace\s+with|outpac\w+|beat(?:ing|s)?|ris(?:ing|en)\s+faster\s+than|"
                         r"growing\s+faster\s+than|ahead\s+of)\b.{0,20}?\b(?:inflation|prices|cost of living)\b", re.I)
_SINCE = re.compile(r"\bsince\s+(?:(january|february|march|april|may|june|july|august|september|october|november|"
                    r"december)\s+)?((?:19|20)\d{2})\b", re.I)
_CAUSED = re.compile(r"\b(lowered|raised|cut|fixed|caused|brought\s+(?:down|up)|drove\s+(?:down|up)|made)\b", re.I)


def _when(d: date) -> str:
    return f"{_MONTHS[d.month - 1]} {d.year}"


def _fmt(v: float, family: str) -> str:
    if family == "percent":
        return f"{v:.1f}%"
    if family == "usd":
        return f"${v:,.2f}" if abs(v) < 1000 else __import__("evidence.units", fromlist=["humanize"]).humanize(v, family)
    from evidence.units import humanize
    return humanize(v, family)


def _monthly(rows: List[Tuple[date, float]]) -> List[Tuple[date, float]]:
    """The last observation of each month (a weekly or daily series)."""
    out = {}
    for d, v in rows:
        out[date(d.year, d.month, 1)] = v
    return sorted(out.items())


async def history(spec, geo=None) -> List[Tuple[date, float]]:
    """A measure month by month for about eleven years, newest last. Empty
    when the series is not monthly or not one this reads.

    Kept for twelve hours in the shared store, so a series is asked of its
    agency about twice a day however many answers draw it: BLS allows 500
    requests a day, and a chart is not worth an answer's place in that."""
    import json
    from utils import spend_guard
    place = geo.fips if geo is not None and geo.level == "state" else "us"
    key = f"hist:{spec.metric}:{place}"
    store = None
    try:
        store = spend_guard.get_store()
        kept = await store.get_str(key)
        if kept:
            return [(date.fromisoformat(d), float(v)) for d, v in json.loads(kept)]
    except Exception:  # noqa: BLE001 — the store is an economy, not a dependency
        store = None
    rows = await _history(spec, geo)
    if rows and store is not None:
        try:
            await store.set_str(key, json.dumps([[d.isoformat(), v] for d, v in rows]), 12 * 3600)
        except Exception:  # noqa: BLE001
            pass
    return rows


async def _history(spec, geo=None) -> List[Tuple[date, float]]:
    from services import derived
    now = datetime.now(timezone.utc).date()
    start = now.year - 11
    if spec.source == "BLS" and spec.bls_kind in ("rate", "price", "cpi_yoy"):
        sid = spec.series_id
        if geo is not None and geo.level == "state" and geo.fips and spec.state_series_monthly:
            sid = spec.state_series_monthly.format(fips=geo.fips)
        elif geo is not None and geo.level != "nation":
            return []
        first = start - (1 if spec.bls_kind == "cpi_yoy" else 0)
        # A drawing never spends one of the day's BLS requests when FRED has the series.
        from evidence.sources import fred_mirror
        rows = [(date(int(r["year"]), int(r["period"][1:]), 1), float(r["value"]))
                for r in reversed(await fred_mirror.rows(sid, first, now.year)) if r["period"] != "M13"]
        if not rows:
            rows = await derived._bls_monthly(sid, first, now.year)
        if spec.bls_kind != "cpi_yoy":
            return rows
        by = dict(rows)
        return [(d, (v / by[date(d.year - 1, d.month, 1)] - 1) * 100) for d, v in rows
                if by.get(date(d.year - 1, d.month, 1))]
    if spec.source == "FRED" and spec.series_id and (geo is None or geo.level == "nation"):
        series = derived.Series(spec.series_id, "M", spec.family, spec.label,
                                ("Federal Reserve Bank of St. Louis (FRED)", "FRED"), "")
        return _monthly(await derived._rows(series, date(start, 1, 1)))
    return []


def _before(rows: List[Tuple[date, float]], months: int) -> Optional[Tuple[date, float]]:
    """The observation `months` before the newest, or the nearest earlier one
    within two months (an agency sometimes skips a month)."""
    d1 = rows[-1][0]
    total = d1.year * 12 + d1.month - 1 - months
    for back in (0, 1, 2):
        t = total - back
        want = date(t // 12, t % 12 + 1, 1)
        hit = [r for r in rows if r[0] == want]
        if hit:
            return hit[0]
    return None


def _moved(new: float, old: float, family: str, change_rate: bool) -> int:
    """+1 up, -1 down, 0 about the same."""
    if family == "percent":
        band = 0.1
        return 0 if abs(new - old) < band - 1e-9 else (1 if new > old else -1)
    if not old:
        return 0
    rel = new / old - 1
    return 0 if abs(rel) < 0.01 else (1 if rel > 0 else -1)


def _word(step: int) -> str:
    return {1: "up from", -1: "down from", 0: "unchanged from"}[step]


def _subject(text: str, parsed):
    """(spec, label, level): the measure asked about. `level` is True when the
    words name a thing with a price ("rent", "wages") rather than a rate, so
    "going up" means its 12-month change is above zero."""
    if parsed.metric is not None:
        named_rate = parsed.metric.bls_kind == "cpi_yoy" and not re.search(
            r"\binflation\b|\bgrowth\b|\bcpi\b|\bppi\b", text, re.I)
        return parsed.metric, parsed.metric.label, named_rate
    for rx, metric, label in _PRICED:
        if re.search(rx, text, re.I) and metric in BY_METRIC:
            return BY_METRIC[metric], label, True
    return None, "", False


async def _keeping_up(text: str) -> Optional[Verdict]:
    """"Wages are keeping up with inflation": average hourly earnings against
    the CPI-U, over the past twelve months or since the month named."""
    from services import derived
    if not _KEEPING_UP.search(text):
        return None
    now = datetime.now(timezone.utc).date()
    since = _SINCE.search(text)
    start_year = int(since.group(2)) if since else now.year - 2
    wages = await derived._bls_monthly("CES0500000003", start_year, now.year)
    prices = await derived._bls_monthly("CUUR0000SA0", start_year, now.year)
    if len(wages) < 13 or len(prices) < 13:
        return None
    end = min(wages[-1][0], prices[-1][0])
    if since:
        base = date(start_year, (_MONTHS.index(since.group(1).capitalize()) + 1) if since.group(1) else 1, 1)
        span = f"since {_when(base)}"
    else:
        base = date(end.year - 1, end.month, 1)
        span = f"over the 12 months to {_when(end)}"
    w, p = dict(wages), dict(prices)
    for _ in range(3):              # a month an agency skipped: the nearest earlier one
        if base in w and base in p:
            break
        base = date(base.year - (base.month == 1), (base.month - 2) % 12 + 1, 1)
    if base not in w or base not in p or end not in w or end not in p:
        return None
    if not since:
        span = f"from {_when(base)} to {_when(end)}"
    wg, pg = (w[end] / w[base] - 1) * 100, (p[end] / p[base] - 1) * 100
    negated = bool(re.search(r"\b(?:not|n['’]t|never|fail(?:ed|ing)?\s+to)\b", text, re.I))
    ahead = wg >= pg
    good = ahead != negated
    head = (f"Average hourly earnings rose {wg:.1f}% {span}; consumer prices (CPI-U) rose {pg:.1f}%. "
            f"Wages {'kept up with' if ahead else 'fell behind'} prices by {abs(wg - pg):.1f} percentage points.")
    series = derived.Series("CES0500000003", "M", "usd", "Average hourly earnings, private employees",
                            ("U.S. Bureau of Labor Statistics", "BLS"), "dollars, seasonally adjusted")
    from evidence.excerpt import make as make_excerpt, row as ex_row
    dp = derived._datapoint(
        series, end, wg, f"{wg:.1f}",
        make_excerpt([ex_row(f"Average hourly earnings, {_when(base)} to {_when(end)}", f"+{wg:.1f}%", cited=True),
                      ex_row(f"CPI-U, {_when(base)} to {_when(end)}", f"+{pg:.1f}%")],
                     note="Both from the BLS API: series CES0500000003 and CUUR0000SA0."),
        metric="wages_vs_prices", label="Growth in average hourly earnings", basis=f"{_when(base)} to {_when(end)}")
    from evidence.units import PERCENT, Quantity
    dp = replace(dp, quantity=Quantity(magnitude=wg, family=PERCENT, raw=f"{wg:.1f}"), source="BLS",
                 source_url="https://data.bls.gov/timeseries/CES0500000003")
    from services import charts
    both = [d for d, _ in wages if d >= base and d in p and d <= end]
    dp.extra["chart"] = charts.trend(
        [(d, w[d] / w[base] * 100) for d in both], f"Wages and prices, {_when(base)} = 100", "index", "BLS",
        second=("Consumer prices (CPI-U)", [(d, p[d] / p[base] * 100) for d in both]),
        first_label="Average hourly earnings", marks=[(end, f"wages +{wg:.1f}%", "dot")],
        delta=(f"{'+' if wg >= pg else '\u2212'}{abs(wg - pg):.1f} pts", f"wages +{wg:.1f}% \u00b7 prices +{pg:.1f}%"))
    return Verdict(verdict=SUPPORTED if good else CONTRADICTED, confidence=HIGH, headline=head,
                   claimed_display="wages kept up" if not negated else "wages did not keep up",
                   official_display=f"wages +{wg:.1f}%, prices +{pg:.1f}%", evidence=[dp],
                   caveats=["Average hourly earnings of all private employees, not adjusted for hours or for who is "
                            "working; other wage measures differ."])


async def _economy(word: str) -> Optional[Verdict]:
    """"Is the economy good": no one figure is the economy. The three most
    quoted are shown, newest of each, and the judgment is left to the reader."""
    from claims.parser import parse_claim
    from services.verify_v2 import fetch_structured
    dps, said, tiles = [], [], []
    for metric, how in (("real_gdp_growth", "Real GDP grew {v} ({w})"), ("unemployment_rate", "the unemployment "
                        "rate was {v} ({w})"), ("inflation_rate", "consumer prices rose {v} over the year ({w})")):
        spec = BY_METRIC.get(metric)
        if spec is None:
            continue
        got = await fetch_structured(replace(parse_claim(f"{spec.phrases[0]} is"), metric=spec, present=True))
        if got:
            dps.append(got[0])
            said.append(how.format(v=got[0].display_value(), w=got[0].observed.describe(short=True)))
            try:
                recent = await history(spec)
            except Exception:  # noqa: BLE001
                recent = []
            tiles.append({"label": {"real_gdp_growth": "Real GDP growth", "unemployment_rate": "Unemployment",
                                    "inflation_rate": "Inflation"}[metric],
                          "value": got[0].display_value(), "when": got[0].observed.describe(short=True),
                          "points": recent[-48:]})
    if len(dps) < 2:
        return None
    head = "; ".join(said) + "."
    from services import charts
    dps[0].extra["chart"] = charts.snapshot(tiles)
    return Verdict(verdict=NO_VERDICT, confidence=MEDIUM, headline=head[0].upper() + head[1:],
                   reason=NO_VALUE_IN_CLAIM, official_display=dps[0].display_value(), evidence=dps,
                   caveats=[(f"Whether the economy is \u201c{word}\u201d is a judgment, so there is no verdict: "
                             if word else "No single figure is the economy: ")
                            + "these are the three most quoted official readings."])


async def check(text: str, parsed) -> Optional[Verdict]:
    """An answer from the series for a line that states no figure, or None."""
    try:
        about_a_figure = parsed.metric is not None or bool(re.search(r"\beconomy\b|\beconomic\b", text, re.I))
        if about_a_figure and parsed.claimed_value is None and not parsed.year_is_future:
            from claims.verdict import NOT_EMPIRICAL, PERIOD_UNAVAILABLE
            if question.asks_judgment(text):
                return Verdict(verdict=NO_VERDICT, confidence=MEDIUM, reason=NOT_EMPIRICAL, headline=(
                    "That asks for a judgment or a cause, which no official figure settles. "
                    "Ask for the figure itself, or state a claim with a number."))
            if question.asks_future(text) and parsed.year is None:
                return Verdict(verdict=NO_VERDICT, confidence=MEDIUM, reason=PERIOD_UNAVAILABLE, headline=(
                    "That has not happened yet, so no official record can answer it. "
                    "Ask what the figure is now, or how it has moved."))
        if parsed.claimed_value is not None or parsed.year is not None or parsed.month is not None \
                or parsed.quarter is not None or parsed.year_is_future:
            if not (_KEEPING_UP.search(text) and parsed.claimed_value is None):
                return None
        kept = await _keeping_up(text)
        if kept is not None:
            return kept
        if re.search(r"\bwill\b|\bwon['’]t\b|\bgoing to\b|\bgonna\b|\bnext (?:week|month|quarter|year)\b|"
                     r"\bby (?:20\d\d|next|the end)\b|\bsoon\b|\bforecast|\bpredict", text, re.I):
            return None             # what has not happened yet is on no record
        want = question.direction(text)
        judged = question.judgment(text)
        # "How many jobs did the economy add" asks about jobs, not how the economy is.
        economy = bool(re.search(r"\bthe economy\b|\bhow(?:['’]s| is)\s+(?:the\s+)?economy\b", text, re.I)) \
            and not re.search(r"\bjobs?\b|\bpayrolls?\b|\bunemploy|\binflation\b|\bwages?\b", text, re.I)
        if not (want or judged or economy or _CAUSED.search(text)):
            return None
        spec, label, level = _subject(text, parsed)
        if spec is None and re.search(r"\beconomy\b|\beconomic\b", text, re.I):
            return await _economy(judged or f"going {want}" if (judged or want) else "")
        if spec is None or parsed.structured_blocker:
            return None
        geo = parsed.geography
        rows = await history(spec, geo)
        if len(rows) < 14:
            return None
        from services.verify_v2 import fetch_structured
        got = await fetch_structured(replace(parsed, metric=spec, present=True, year=None, month=None))
        if not got:
            return None
        dp: Datapoint = got[0]
        (d1, v1) = rows[-1]
        year_ago, quarter_ago = _before(rows, 12), _before(rows, 3)
        if year_ago is None:
            return None
        fam = spec.family
        change_rate = spec.bls_kind == "cpi_yoy"
        where = f" in {geo.name}" if geo is not None and geo.level == "state" else ""
        ten = rows[-120:]
        lo, hi = min(ten, key=lambda r: r[1]), max(ten, key=lambda r: r[1])
        span = (f"Over the past {len(ten) // 12} years it has ranged from {_fmt(lo[1], fam)} ({_when(lo[0])}) to "
                f"{_fmt(hi[1], fam)} ({_when(hi[0])}).")
        from services import charts
        outcome, said, caveats = NO_VERDICT, "", []
        now_mark = (d1, f"now \u00b7 {_fmt(v1, 'percent' if level else fam)}", "mark")
        if level:
            # "Rent", "wages", "prices": the 12-month change is the direction.
            verb = "rose" if v1 >= 0 else "fell"
            head = (f"{label}{where} {verb} {abs(v1):.1f}% over the 12 months to {_when(d1)}"
                    f" ({_fmt(year_ago[1], 'percent')} a year earlier).")
            if want:
                moving = 1 if v1 > 0.3 else -1 if v1 < -0.3 else 0
                asked = 1 if want == "up" else -1
                outcome = SUPPORTED if moving == asked else CONTRADICTED if moving == -asked else NO_VERDICT
                said = f"going {want}"
                if outcome == NO_VERDICT:
                    caveats.append("The change over the year is close to zero, so neither direction is settled.")
        else:
            y = _moved(v1, year_ago[1], fam, change_rate)
            q = _moved(v1, quarter_ago[1], fam, change_rate) if quarter_ago else 0
            head = (f"{label}{where} was {_fmt(v1, fam)} in {_when(d1)}: {_word(y)} {_fmt(year_ago[1], fam)} a year "
                    f"earlier" + (f" and {_word(q)} {_fmt(quarter_ago[1], fam)} three months earlier"
                                  if quarter_ago else "") + ".")
            if want:
                asked = 1 if want == "up" else -1
                said = f"going {want}"
                if y == asked and q != -asked:
                    outcome = SUPPORTED
                elif y == -asked and q != asked:
                    outcome = CONTRADICTED
                else:
                    caveats.append("The comparison with a year ago and the one with three months ago point "
                                   "different ways, so neither direction is settled.")
        if want or level:
            # A direction: the last year drawn heavy, a year ago and now marked.
            dp.extra["chart"] = charts.trend(
                rows, f"{label}{where}", "percent" if level else fam, dp.source, last=40, bold_from=year_ago[0],
                marks=[(year_ago[0], f"a year earlier \u00b7 {_fmt(year_ago[1], 'percent' if level else fam)}", "dot"),
                       now_mark])
        else:
            # A judgment: ten years, with its low, its high and today.
            dp.extra["chart"] = charts.trend(
                rows, f"{label}{where}", fam, dp.source,
                marks=[(hi[0], f"high \u00b7 {_fmt(hi[1], fam)} \u00b7 {_when(hi[0])}", "dot"),
                       (lo[0], f"low \u00b7 {_fmt(lo[1], fam)} \u00b7 {_when(lo[0])}", "dot"), now_mark])
        if outcome == NO_VERDICT:
            head = f"{head} {span}"
            if judged and not want:
                caveats.insert(0, f"Whether that is “{judged}” is a judgment, so there is no verdict: "
                                  f"these are the figures.")
        elif not level:
            caveats.append(span)
        if _CAUSED.search(text) and not want:
            caveats.insert(0, "What caused a figure to move is not something the agency's data settles; "
                              "these are the figures.")
        return Verdict(verdict=outcome, confidence=HIGH if not caveats else MEDIUM, headline=head,
                       reason=NO_VALUE_IN_CLAIM if outcome == NO_VERDICT else "",
                       claimed_display=said if outcome != NO_VERDICT else "",
                       official_display=dp.display_value(), evidence=[dp], caveats=caveats)
    except SourceUnavailable as e:
        logger.warning("Context answer skipped for %r: %s", text[:80], e)
        return None
    except Exception:  # noqa: BLE001 — never block the normal pipeline
        logger.exception("Context answer failed for %r", text[:120])
        return None
