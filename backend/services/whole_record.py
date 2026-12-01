"""Questions one period's figure cannot answer, worked out from the series.

    ever       "Has unemployment ever been above 10 percent"
    record     "Is the debt the highest ever", "unemployment at an all-time low"
    compare    "Is inflation lower than in 2022", "are wages higher than last year"
    two places "Unemployment rate in California vs Texas"
    the Fed    "Is the Fed raising rates"
    jobs       "How many jobs did the economy add last month"

Until 2026-12-01 these were answered from one year's figure ("has unemployment
ever been above 10 percent": "No", from the latest annual rate), from one of
the two places, or not at all. Every figure here is the agency's own series,
read from FRED's public download: free, no model call.

A check answers only wording it reads completely. A word it does not know
("teacher pay", "natural gas") may change what is measured, so it declines.
"""
import calendar
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, FrozenSet, List, Optional, Tuple

from claims.geography import _STATE_FIPS, USPS, resolve_geography
from claims.verdict import CONTRADICTED, NO_VALUE_IN_CLAIM, NO_VERDICT, SUPPORTED, Verdict
from config import logger
from evidence.excerpt import make as make_excerpt, row as ex_row
from evidence.datapoint import POINT_IN_TIME, Period
from evidence.units import INDEX, JOBS, PERCENT, USD, humanize
from services import charts, derived

_BLS, _BEA = derived._BLS, derived._BEA
_FED = ("Board of Governors of the Federal Reserve System", "The Federal Reserve")
_MONTHS = derived._MONTHS


@dataclass(frozen=True)
class Measure:
    series: derived.Series
    noun: str                       # "unemployment", as a sentence uses it
    fmt: Callable[[float], str]
    metrics: Tuple[str, ...]        # parser metric ids that mean this
    words: str                      # wording that means this when the parser names none
    plural: bool = False
    yoy: bool = False               # read as the 12-month change of a level
    scale: float = 1.0              # the series' units to the claim's
    # The directions in which "not in this series" means "never": what came
    # before it was all on the other side.
    complete: FrozenSet[str] = frozenset()
    before: str = ""                # what to say when it does not


def _s(sid: str, freq: str, family: str, title: str, publisher, units: str) -> derived.Series:
    return derived.Series(sid, freq, family, title, publisher, units)


def _pct(places: int) -> Callable[[float], str]:
    return lambda v: f"{v:.{places}f}%"


def _money(places: int) -> Callable[[float], str]:
    return lambda v: f"${v:,.{places}f}"


def _price(sid: str, noun: str, words: str, metric: str, per: str, places: int = 2, plural: bool = False) -> Measure:
    return Measure(_s(sid, "M", USD, f"Average price, {per}", _BLS, "dollars, U.S. city average"), f"the price of {noun}",
                   _money(places), (metric,), words, plural=plural, complete=frozenset({">"}))


MEASURES: Tuple[Measure, ...] = (
    Measure(derived.UNRATE, "unemployment", _pct(1), ("unemployment_rate",),
            r"unemployment(?: rate)?|jobless(?:ness)?(?: rate)?",
            before="Unemployment in the 1930s and 1940s, before this series begins, went both far higher and lower."),
    Measure(_s("CPILFENS", "M", PERCENT, "Core inflation (CPI-U less food and energy, 12-month change)", _BLS,
               "percent change from a year earlier"), "core inflation", _pct(1), ("core_inflation_rate",),
            r"core inflation(?: rate)?", yoy=True),
    Measure(_s("CPIAUCNS", "M", PERCENT, "Inflation (CPI-U, change from a year earlier)", _BLS,
               "percent change from a year earlier"), "inflation", _pct(1), ("inflation_rate",),
            r"inflation(?: rate)?", yoy=True, complete=frozenset({">", "<"})),
    Measure(_s("MORTGAGE30US", "W", PERCENT, "30-year fixed-rate mortgage average", ("Freddie Mac", "Freddie Mac"),
               "percent, weekly"), "the 30-year mortgage rate", _pct(2), ("mortgage_rate",),
            r"(?:30[- ]year )?mortgage(?: interest)? rates?", complete=frozenset({">"}),
            before="Mortgage rates before 1971 are not in this series."),
    Measure(_s("FEDFUNDS", "M", PERCENT, "Federal funds effective rate, monthly average", _FED,
               "percent, monthly average"), "the federal funds rate", _pct(2), ("fed_funds_rate",),
            r"(?:fed(?:eral)? funds rate|fed(?:['’]s)? (?:interest )?rate)", complete=frozenset({">"})),
    _price("APU000074714", "a gallon of regular gasoline", r"gas(?:oline)?(?: prices?)?", "gas_price",
           "gallon of unleaded regular gasoline"),
    _price("APU0000708111", "a dozen eggs", r"eggs?(?: prices?)?", "egg_price", "dozen grade A large eggs"),
    _price("APU0000709112", "a gallon of milk", r"milk(?: prices?)?", "milk_price", "gallon of whole milk"),
    _price("APU0000703112", "a pound of ground beef", r"(?:ground )?beef(?: prices?)?", "ground_beef_price",
           "pound of ground beef"),
    _price("APU0000717311", "a pound of coffee", r"coffee(?: prices?)?", "coffee_price", "pound of ground coffee"),
    _price("APU000072610", "a kilowatt-hour of electricity", r"electricity(?: prices?| rates?)?",
           "electricity_price", "kilowatt-hour of electricity", places=3),
    Measure(_s("GFDEBTN", "Q", USD, "Federal debt: total public debt", ("U.S. Department of the Treasury", "Treasury"),
               "millions of dollars, end of quarter"), "the national debt", lambda v: humanize(v, USD),
            ("national_debt",), r"(?:(?:national|federal|public|u\.?s\.?) )?debt", scale=1e6,
            complete=frozenset({">"}), before="Debt before 1966 is not in this series."),
    Measure(_s("FEDMINNFRWG", "M", USD, "Federal minimum hourly wage", ("U.S. Department of Labor", "Labor Department"),
               "dollars per hour"), "the federal minimum wage", _money(2), ("minimum_wage",),
            r"(?:federal )?minimum wage", complete=frozenset({">", "<"})),
    Measure(_s("CES0500000003", "M", USD, "Average hourly earnings, all private employees", _BLS,
               "dollars per hour, seasonally adjusted"), "average hourly pay", _money(2),
            ("avg_hourly_earnings", "wage_growth"),
            r"(?:average )?(?:hourly )?(?:wages?|earnings|paychecks?|pay)", plural=False, complete=frozenset({">"}),
            before="This series begins in 2006."),
    Measure(derived.GDP_ANNUAL, "real GDP growth", _pct(1), ("real_gdp_growth",), r"(?:real )?gdp growth(?: rate)?",
            complete=frozenset({">", "<"})),
    Measure(_s("PAYEMS", "M", JOBS, "Total nonfarm payroll employment", _BLS, "thousands of jobs"),
            "the number of jobs on payrolls", lambda v: humanize(v, JOBS), (), r"jobs", scale=1e3),
    Measure(_s("CUUR0000SEHA", "M", INDEX, "Rent of primary residence (CPI-U)", _BLS, "index, 1982-84=100"),
            "rent", lambda v: f"{v:,.1f}", ("cpi_rent",), r"rents?"),
    Measure(_s("CPIAUCNS", "M", INDEX, "Consumer prices (CPI-U)", _BLS, "index, 1982-84=100"),
            "consumer prices", lambda v: f"{v:,.1f}", (), r"(?:consumer )?prices|cost of living", plural=True),
)
_DEBT_OWED_BY_OTHERS = re.compile(r"\b(?:student|credit[- ]card|household|consumer|medical|corporate|state|"
                                  r"mortgage|auto|car|china|japan)(?:['’]s)?\s+debt\b", re.I)

# Words these questions are made of. Anything else may change what is measured.
_PLAIN = frozenset("""
above below upwards crossed exceeds beneath a all america american an and any are as at average be been being beyond big bigger biggest by can compared cost costs
could current currently did do does down drop dropped dropping ever exceed exceeded fall fallen falling fell few fewer
from gallon dozen pound hour go going gone got great greater grew grow growing grown had has have high higher highest
hit hits history in increase increased increasing is it its just kilowatt kwh last less level low lower lowest many
month months more most much national nationally nation never no not now of on one or over our past per percent point
price priced prices rate rates reach reached reaches really record recently right rise risen rising rn rose same
shrank shrink shrinking shrunk since still surpassed than that the their them then there these they time times to
today top topped u.s under up us usa was we week were what when where with within worse worst year years ago back
actually lately so cheaper pricier expensive decrease decreased decreasing climbing climbed jumped soared
dollars dollar million billion trillion thousand bucks cents cent country at been this these those states united
tonight yet exactly about around nearly almost roughly least compared vs versus start end beginning quarter
""".split())


def _words_left(text: str, *spans: str) -> List[str]:
    low = text.lower()
    for pattern in spans:
        low = re.sub(rf"\b(?:{pattern})\b", " ", low)
    low = re.sub(r"[$]?\d[\d,.]*\s*(?:%|k\b|m\b|bn\b|tn\b)?", " ", low)
    return [w for w in re.findall(r"[a-z][a-z.'’]*", low) if w.strip(".'’") not in _PLAIN and w != "s"]


def _state_of(parsed) -> Optional[Tuple[str, str]]:
    g = getattr(parsed, "geography", None)
    if g is None or g.level != "state":
        return None
    code = next((k for k, name in USPS.items() if name == g.name.lower()), "")
    return (code, g.name) if code else None


def measure_for(text: str, parsed) -> Optional[Tuple[Measure, str]]:
    """(measure, " in Texas" or "") when the whole sentence is about it."""
    metric = parsed.metric.metric if parsed.metric is not None else ""
    geo = getattr(parsed, "geography", None)
    state = _state_of(parsed)
    if geo is not None and geo.level != "nation" and state is None:
        return None
    for m in MEASURES:
        if metric and metric not in m.metrics:
            continue
        if not re.search(rf"\b(?:{m.words})\b", text, re.I):
            continue
        if m.series.sid == "GFDEBTN" and _DEBT_OWED_BY_OTHERS.search(text):
            return None
        spans = [m.words]
        where = ""
        if state is not None:
            if m.series.sid != "UNRATE":
                return None                    # only unemployment is read state by state here
            m = replace(m, series=replace(m.series, sid=f"{state[0]}UR", title=f"Unemployment rate, {state[1]}"),
                        before="This state series begins in 1976.", complete=frozenset())
            spans.append(re.escape(state[1].lower()))
            where = f" in {state[1]}"
        if _words_left(text, *spans):
            return None
        return m, where
    return None


async def _series(m: Measure, since: Optional[date] = None) -> List[Tuple[date, float]]:
    rows = await derived._rows(m.series)
    if m.yoy:
        by = dict(rows)
        rows = [(d, round((v / by[p] - 1) * 100, 1)) for d, v in rows
                if (p := date(d.year - 1, d.month, 1)) in by and by[p]]
    elif m.scale != 1.0:
        rows = [(d, v * m.scale) for d, v in rows]
    return [r for r in rows if since is None or r[0] >= since]


async def _debt(year: Optional[int] = None, month: Optional[int] = None):
    """Treasury's own daily debt figure: the latest, or the last of a month or year."""
    from evidence.sources import treasury
    got = await treasury.fetch_national_debt(year, "calendar", month)
    if not got or not got[0].observed.record_date:
        return None
    return got[0]


def _when(d: date, freq: str) -> str:
    # The debt's quarters are dated by their first day; any later date is a day's figure.
    if freq == "Q" and (d.day != 1 or d.month not in (1, 4, 7, 10)):
        return f"{_MONTHS[d.month - 1]} {d.day}, {d.year}"
    if freq == "W":
        return f"the week of {_MONTHS[d.month - 1]} {d.day}, {d.year}"
    return derived._when(d, freq)


_UNIT = {"M": "month", "Q": "quarter", "A": "year", "W": "week"}


def _at(d: date, freq: str) -> str:
    """"in October 2026", "on November 27, 2026"."""
    said = _when(d, freq)
    return f"on {said}" if said.endswith(f", {d.year}") and freq != "W" else f"in {said}"


def _point(m: Measure, d: date, v: float, shown_rows, *, label: str = "", basis: str = "", note: str = ""):
    shown = [ex_row(_when(day, m.series.freq) if isinstance(day, date) else day, value, cited=cited)
             for day, value, cited in shown_rows]
    dp = derived._datapoint(m.series, d, v, m.fmt(v), make_excerpt(shown, units=m.series.units, note=note),
                            metric=m.metrics[0] if m.metrics else f"fred:{m.series.sid}", label=label,
                            basis=basis or (f"week of {d.isoformat()}" if m.series.freq == "W" else ""))
    if m.series.freq == "Q" and _when(d, "Q").endswith(f", {d.year}"):     # the day's debt, from Treasury
        dp = replace(dp, source="TREASURY", series_id="debt_to_penny",
                     source_url="https://fiscaldata.treasury.gov/datasets/debt-to-the-penny/debt-to-the-penny",
                     observed=Period(year=d.year, kind=POINT_IN_TIME, basis=f"daily figure, as of {d.isoformat()}",
                                     record_date=d.isoformat()))
    return dp


def _drawing(m: Measure, rows, marks, where: str = "") -> Optional[dict]:
    """The whole series, thinned so it draws, with every marked point kept."""
    monthly: Dict[date, float] = {}
    for d, v in rows:
        monthly[date(d.year, d.month, 1)] = v
    wanted = {date(d.year, d.month, 1): (d, label, kind) for d, label, kind in marks}
    for first, (d, _, _) in wanted.items():
        monthly[first] = dict(rows).get(d, monthly.get(first))
    keys = sorted(monthly)
    step = max(1, len(keys) // 180)
    keep = sorted({k for i, k in enumerate(keys) if i % step == 0} | set(wanted) | {keys[-1]})
    return charts.trend([(k, monthly[k]) for k in keep], f"{m.noun[0].upper()}{m.noun[1:]}{where}",
                        "percent" if m.series.family == PERCENT else m.series.family, m.series.publisher[1],
                        last=len(keep), marks=[(k, label, kind) for k, (_, label, kind) in wanted.items()])


def _answer(outcome: str, head: str, dp, claimed: str = "", caveats=None) -> Verdict:
    v = derived._verdict(outcome, head, claimed, dp.display_value(), [dp], caveats)
    if outcome == NO_VERDICT:
        v.reason = NO_VALUE_IN_CLAIM
        v.claimed_display = ""
    return v


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


# ------------------------------------------------------------------ ever, and records

_EVER = re.compile(r"\bever\b|\bnever\b|\bat (?:any|no) (?:point|time)\b|\bin (?:u\.?s\.? |american )?history\b|"
                   r"\ball[- ]time\b|\bon record\b|\brecord (?:high|low)\b", re.I)
_NEVER = re.compile(r"\bnever\b|\bnot ever\b|\b(?:has|have)n['’]t ever\b|\bat no (?:point|time)\b", re.I)
_ABOVE = re.compile(r"\b(?:above|over|more than|higher than|exceed(?:ed|s)?|topped|surpassed|passed|crossed|"
                    r"greater than|upwards of|beyond)\b", re.I)
_ATLEAST = re.compile(r"\b(?:at least|as high as)\b", re.I)
_BELOW = re.compile(r"\b(?:below|under|less than|lower than|fewer than|beneath)\b", re.I)
_ATMOST = re.compile(r"\b(?:as low as|fell to|fallen to|dropped to|down to)\b", re.I)
_HIGH = re.compile(r"\b(?:highest|biggest|largest|worst)\b|\brecord high\b|\ball[- ]time high\b|"
                   r"\b(?:been|this) (?:this )?higher\b|\bthis high\b|\bnever been higher\b", re.I)
_LOW = re.compile(r"\b(?:lowest|smallest|best)\b|\brecord low\b|\ball[- ]time low\b|\bnever been lower\b|"
                  r"\bthis low\b", re.I)
_SINCE_YEAR = re.compile(r"\bsince\s+((?:19|20)\d\d)\b", re.I)


async def _ever(text: str, parsed) -> Optional[Verdict]:
    if not _EVER.search(text) or re.search(r"\bwill\b|\bwould\b|\bcould\b|\bif\b", text, re.I):
        return None
    got = measure_for(_SINCE_YEAR.sub(" ", text), replace(parsed, geography=parsed.geography))
    if got is None:
        return None
    m, where = got
    since = _SINCE_YEAR.search(text)
    if not since and re.search(r"\b(?:19|20)\d\d\b", text):
        return None            # "the highest ever in 2020": one period, not the whole record
    rows = await _series(m, date(int(since.group(1)), 1, 1) if since else None)
    if len(rows) < 6:
        return None
    if m.series.sid == "GFDEBTN":       # the quarters stop months back; add today's figure
        today_ = await _debt()
        if today_ is None:
            return None
        day = date.fromisoformat(today_.observed.record_date)
        if day > rows[-1][0]:
            rows = rows + [(day, today_.quantity.magnitude)]
    start, unit = _when(rows[0][0], m.series.freq), _UNIT[m.series.freq]
    never = bool(_NEVER.search(text))
    claimed = parsed.claimed_value
    last_d, last_v = rows[-1]
    shows = m.fmt
    if claimed is None:
        high = bool(_HIGH.search(text))
        if not high and not _LOW.search(text):
            return None
        if m.series.family == INDEX:
            return None        # an index is at a record almost every month; that says nothing
        best_d, best_v = (max if high else min)(rows, key=lambda r: r[1])
        at = (last_v >= best_v) if high else (last_v <= best_v)
        word = "highest" if high else "lowest"
        asserts = not (never and not re.search(r"\bnever been (?:higher|lower)\b", text, re.I))
        right = at if asserts else not at
        head = (f"{_cap(m.noun)}{where} was {shows(last_v)} {_at(last_d, m.series.freq)}"
                + (f", the {word} in any {unit} since {start}." if at else
                   f". The {word} since {start} was {shows(best_v)}, {_at(best_d, m.series.freq)}."))
        dp = _point(m, last_d, last_v, [(last_d, shows(last_v), True), (best_d, shows(best_v), False)])
        dp.extra["chart"] = _drawing(m, rows, [(best_d, f"{word} · {shows(best_v)}", "dot"),
                                               (last_d, f"now · {shows(last_v)}", "mark")], where)
        caveats = [f"The series read begins in {start}."] + ([m.before] if m.before else [])
        return _answer(SUPPORTED if right else CONTRADICTED, head, dp, f"{word} on record", caveats)
    want = {PERCENT: PERCENT, USD: USD, JOBS: JOBS}.get(m.series.family)
    if want is None or claimed.family not in (want, "unknown", "count" if want == JOBS else want):
        return None
    x = claimed.magnitude
    if _ABOVE.search(text):
        op, phrase = ">", "above"
    elif _BELOW.search(text):
        op, phrase = "<", "below"
    elif _ATLEAST.search(text):
        op, phrase = ">=", "at or above"
    elif _ATMOST.search(text):
        op, phrase = "<=", "at or below"
    else:                       # "hit 25%", "been $5": reached, from the side it usually sits on
        middle = sorted(v for _, v in rows)[len(rows) // 2]
        op, phrase = (">=", "at or above") if x >= middle else ("<=", "at or below")
    test = {">": lambda v: v > x, "<": lambda v: v < x, ">=": lambda v: v >= x, "<=": lambda v: v <= x}[op]
    hits = [r for r in rows if test(r[1])]
    upward = op.startswith(">")
    ext_d, ext_v = (max if upward else min)(rows, key=lambda r: r[1])
    word = "highest" if upward else "lowest"
    said = f"{phrase} {humanize(x, m.series.family)}"
    verb = "have" if m.plural else "has"      # "consumer prices have", "unemployment has"
    if hits and m.series.sid == "GFDEBTN" and hits[-1][0] == last_d:
        d, v = hits[-1]
        head = f"{_cap(m.noun)} has been {said}: it was {shows(v)} {_at(d, m.series.freq)}."
        outcome = CONTRADICTED if never else SUPPORTED
    elif hits:
        d, v = hits[-1]
        head = (f"{_cap(m.noun)}{where} {verb} been {said} in {len(hits):,} {unit}{'s' if len(hits) != 1 else ''} "
                f"since {start}, most recently {shows(v)} {_at(d, m.series.freq)}. The {word} was "
                f"{shows(ext_v)}, {_at(ext_d, m.series.freq)}.")
        outcome = CONTRADICTED if never else SUPPORTED
    else:
        d, v = ext_d, ext_v
        head = (f"{_cap(m.noun)}{where} {verb} not been {said} in any {unit} since {start}. The {word} was "
                f"{shows(ext_v)}, {_at(ext_d, m.series.freq)}.")
        settled = since is not None or ("<" if not upward else ">") in m.complete
        outcome = (SUPPORTED if never else CONTRADICTED) if settled else NO_VERDICT
    caveats = [f"The series read begins in {start}."]
    if outcome == NO_VERDICT and m.before:
        head += f" {m.before}"
    if m.series.sid == "FEDFUNDS":
        caveats.append("This is the monthly average of the rate banks charged each other, not one day's target.")
    dp = _point(m, d, v, [(d, shows(v), True), (ext_d, shows(ext_v), False), (last_d, shows(last_v), False)])
    marks = [(ext_d, f"{word} · {shows(ext_v)}", "dot"), (last_d, f"now · {shows(last_v)}", "mark")]
    dp.extra["chart"] = _drawing(m, rows, marks, where)
    return _answer(outcome, head, dp, ("never " if never else "ever ") + said, caveats)


# ------------------------------------------------------------------ against an earlier time

_UP_WORDS = r"higher|more expensive|pricier|bigger|more|up|risen|rose|increased|gone up|grown|climbed|rising"
_DOWN_WORDS = r"lower|cheaper|less expensive|smaller|less|fewer|down|fallen|fell|decreased|dropped|gone down|shrunk"
_VERSUS_TIME = re.compile(
    rf"\b(?P<dir>{_UP_WORDS}|{_DOWN_WORDS})\b[^.;]{{0,30}}?\b(?P<link>than|since|from|compared (?:to|with)|vs\.?)\s+"
    r"(?:(?:it|they)\s+(?:was|were|did)\s+)?(?:(?:back\s+)?in\s+)?(?:the\s+(?:start|beginning)\s+of\s+)?"
    r"(?P<when>(?:19|20)\d\d|last year|a year ago|one year ago|this time last year|12 months ago)\b", re.I)
# "Is the debt going up": no earlier time named, so a year ago.
_DEBT_MOVING = re.compile(r"\bdebt\b[^.;]{0,20}?\b(?P<dir>going up|rising|increasing|growing|climbing|going down|"
                          r"falling|shrinking|decreasing|dropping|coming down)\b", re.I)


async def _compare_time(text: str, parsed) -> Optional[Verdict]:
    if parsed.claimed_value is not None or re.search(r"\bwill\b|\bnot\b|n['’]t\b|\bno (?:higher|lower)\b", text, re.I):
        return None
    m_ = _VERSUS_TIME.search(text)
    moving = None if m_ else _DEBT_MOVING.search(text)
    if not m_ and not moving:
        return None
    got = measure_for(text, parsed)
    if got is None:
        return None
    m, where = got
    if m.series.sid == "A191RL1A225NBEA":
        return None
    if m_:
        word, link, when = m_.group("dir").lower(), m_.group("link").lower(), m_.group("when").lower()
    else:
        word, link, when = moving.group("dir").lower(), "than", "a year ago"
    up = bool(re.fullmatch(_UP_WORDS + r"|going up|increasing|growing|climbing", word))
    if m.series.sid == "GFDEBTN":
        return await _compare_debt(m, up, link, when)
    rows = await _series(m)
    if len(rows) < 14:
        return None
    now_d, now_v = rows[-1]
    freq = m.series.freq
    other = None
    if when.isdigit():
        year = int(when)
        if year >= now_d.year:
            return None
        mine = [r for r in rows if r[0].year == year]
        full = {"M": 12, "Q": 4, "W": 52, "A": 1}[freq]
        if len(mine) < full - 1:
            return None
        if m.yoy:                     # a year's inflation: its average level over the year before's
            levels = dict(await derived._rows(m.series))
            this = [v for d, v in levels.items() if d.year == year]
            prior = [v for d, v in levels.items() if d.year == year - 1]
            if len(this) < 12 or len(prior) < 12:
                return None
            base_v = round((sum(this) / len(this) / (sum(prior) / len(prior)) - 1) * 100, 1)
            base_d, base_label = mine[-1][0], f"in {year} as a whole"
        elif link == "since":
            base_d, base_v = mine[0]
            base_label = f"in {_when(base_d, freq)}"
            average = sum(v for _, v in mine) / len(mine)
            if (now_v > base_v) != (now_v > average):
                other = (base_d, average)
        else:
            base_d, base_v = mine[len(mine) // 2][0], sum(v for _, v in mine) / len(mine)
            base_label = f"on average in {year}"
    else:
        year_back = now_d - timedelta(days=364) if freq == "W" else date(now_d.year - 1, now_d.month, 1)
        earlier = [r for r in rows if r[0] <= year_back]
        if not earlier:
            return None
        base_d, base_v = earlier[-1]
        base_label = f"a year earlier, in {_when(base_d, freq)}"
    index = m.series.family == INDEX
    shows = m.fmt
    same = shows(now_v) == shows(base_v)
    higher = now_v > base_v and not same
    lower = now_v < base_v and not same
    right = higher if up else lower
    verb = "were" if m.plural else "was"
    change = (now_v / base_v - 1) * 100 if base_v else 0.0
    if index:
        head = (f"{_cap(m.noun)} {verb} {abs(change):.1f}% {'higher' if change >= 0 else 'lower'} in "
                f"{_when(now_d, freq)} than {base_label.replace('in ', 'in ', 1)}.")
    else:
        how = "higher than" if higher else "lower than" if lower else "the same as"
        head = (f"{_cap(m.noun)}{where} {verb} {shows(now_v)} in {_when(now_d, freq)}, {how} the "
                f"{shows(base_v)} {base_label}.")
        if m.series.family != PERCENT and base_v:
            head = head[:-1] + f" ({change:+.1f}%)."
    caveats = []
    if m.series.sid == "CES0500000003":
        prices = dict(await derived._rows(derived.CPI_SA))
        then = ([v for d, v in prices.items() if d.year == base_d.year] if when.isdigit() and link != "since"
                else [prices[base_d]] if base_d in prices else [])
        latest = prices.get(now_d) or (prices[max(prices)] if prices else None)
        if then and latest:
            real = ((now_v / base_v) / (latest / (sum(then) / len(then))) - 1) * 100
            head += (f" After inflation, an hour's pay buys {abs(real):.1f}% "
                     f"{'more' if real >= 0 else 'less'} than it did then.")
    if index:
        caveats.append("This compares the BLS price index, so it shows the change, not a price in dollars.")
    if other is not None:
        head = (f"{_cap(m.noun)}{where} {verb} {shows(now_v)} in {_when(now_d, freq)}. Whether that is "
                f"{'higher' if up else 'lower'} than {when} depends on where in the year you start: it was "
                f"{shows(base_v)} {base_label} and {shows(other[1])} on average in {when}.")
    dp = _point(m, now_d, now_v, [(base_label if when.isdigit() else base_d, shows(base_v), False),
                                  (now_d, shows(now_v), True)])
    first = date(base_d.year - 1, base_d.month, 1)
    dp.extra["chart"] = _drawing(m, [r for r in rows if r[0] >= first],
                                 [(base_d, f"then · {shows(dict(rows)[base_d])}", "dot"),
                                  (now_d, f"now · {shows(now_v)}", "mark")], where)
    outcome = NO_VERDICT if other is not None else SUPPORTED if right else CONTRADICTED
    return _answer(outcome, head, dp, f"{'higher' if up else 'lower'} than {when}", caveats)


async def _compare_debt(m: Measure, up: bool, link: str, when: str) -> Optional[Verdict]:
    """The debt against an earlier day, both from Treasury's daily figure."""
    now = await _debt()
    if now is None:
        return None
    now_d = date.fromisoformat(now.observed.record_date)
    if when.isdigit():
        year = int(when)
        if year >= now_d.year:
            return None
        base = await _debt(year, 1 if link == "since" else None)
    else:
        base = await _debt(now_d.year - 1, now_d.month)
    if base is None:
        return None
    base_d = date.fromisoformat(base.observed.record_date)
    now_v, base_v = now.quantity.magnitude, base.quantity.magnitude
    shows = m.fmt
    higher = now_v > base_v
    right = higher if up else now_v < base_v
    head = (f"The national debt was {shows(now_v)} on {_when(now_d, 'W').replace('the week of ', '')}, "
            f"{'higher than' if higher else 'lower than' if now_v < base_v else 'the same as'} the {shows(base_v)} "
            f"on {_when(base_d, 'W').replace('the week of ', '')} ({(now_v / base_v - 1) * 100:+.1f}%).")
    rows = await _series(m, date(base_d.year - 2, 1, 1))
    if rows:
        rows = [r for r in rows if r[0] < now_d] + [(now_d, now_v)]
        before = [r for r in rows if r[0] <= base_d] or rows[:1]
        now.extra["chart"] = _drawing(m, rows, [(before[-1][0], f"then \u00b7 {shows(before[-1][1])}", "dot"),
                                                (now_d, f"now \u00b7 {shows(now_v)}", "mark")])
    out = _answer(SUPPORTED if right else CONTRADICTED, head, now,
                  f"{'higher' if up else 'lower'} than {when}")
    out.evidence = [now, base]
    return out


# ------------------------------------------------------------------ the Fed's direction

_FED_MOVING = re.compile(
    r"\b(?:fed|federal reserve)\b[^.;]{0,30}?\b(?P<dir>raising|hiking|increasing|cutting|lowering|reducing)\b"
    r"[^.;]{0,25}?\brates?\b"
    r"|\b(?:fed|federal reserve)\b[^.;]{0,20}?\b(?P<did>raised|hiked|increased|cut|lowered|reduced)\b[^.;]{0,20}?"
    r"\brates?\b[^.;]{0,20}?\b(?P<span>this year|recently|lately|last meeting)\b", re.I)


async def _fed(text: str, parsed) -> Optional[Verdict]:
    m = _FED_MOVING.search(text)
    if not m or re.search(r"\bwill\b|\bgoing to\b|\bnot\b|n['’]t\b|\bshould\b|\b(?:19|20)\d\d\b|\d%", text, re.I):
        return None
    word = (m.group("dir") or m.group("did")).lower()
    up = word.startswith(("rais", "hik", "increas"))
    today = datetime.now(timezone.utc).date()
    top = derived.Series("DFEDTARU", "M", PERCENT, "Federal funds target range, upper limit", _FED, "percent")
    bottom = replace(top, sid="DFEDTARL", title="Federal funds target range, lower limit")
    rows = await derived._rows(top, date(today.year - 6, 1, 1))
    low = await derived._rows(bottom, date(today.year - 1, 1, 1))
    if len(rows) < 30 or not low:
        return None
    moves = [(d, a, b) for (_, a), (d, b) in zip(rows, rows[1:]) if a != b]
    if not moves:
        return None
    d, was, now = moves[-1]
    start = date(today.year, 1, 1) if (m.group("span") or "").lower() == "this year" else today - timedelta(days=365)
    recent = [(x, a, b) for x, a, b in moves if x >= start]
    ups = sum(b > a for _, a, b in recent)
    downs = len(recent) - ups
    if (m.group("span") or "").lower() == "this year":
        right = (ups if up else downs) > 0
    else:
        right = d >= start and (now > was) == up
    span = f"in {today.year}" if (m.group("span") or "").lower() == "this year" else "in the past 12 months"
    day = lambda x: f"{_MONTHS[x.month - 1]} {x.day}, {x.year}"
    head = (f"The Federal Reserve's most recent change was {'an increase' if now > was else 'a cut'}, effective "
            f"{day(d)}: the target range is now {low[-1][1]:.2f}% to {rows[-1][1]:.2f}%. It raised the target "
            f"{ups} time{'s' if ups != 1 else ''} and cut it {downs} time{'s' if downs != 1 else ''} {span}.")
    shown = make_excerpt([ex_row(day(x), f"{a:.2f}% to {b:.2f}%", cited=x == d) for x, a, b in moves[-4:]],
                         units="upper limit of the target range, percent")
    dp = derived._datapoint(top, d, now, f"{now:.2f}", shown, metric="fed_funds_rate",
                            basis=f"effective {d.isoformat()}")
    dp.extra["chart"] = charts.trend(sorted({date(x.year, x.month, 1): v for x, v in rows}.items()),
                                     "Fed target rate, upper limit", "percent", "Federal Reserve", last=72)
    return _answer(SUPPORTED if right else CONTRADICTED, head, dp,
                   f"{'raising' if up else 'cutting'} rates",
                   ["This is what the Federal Reserve has done, not what it will do next."])


# ------------------------------------------------------------------ jobs, asked

_JOBS_COUNT = re.compile(
    r"\bhow many jobs\b[^.;]{0,50}?\b(?:add(?:ed)?|gain(?:ed)?|creat(?:e|ed)|lost|lose|shed)\b"
    r"|\bjobs?\s+(?:added|gained|created|lost)\s+(?:last|this) month\b|\blast (?:month['’]?s )?jobs report\b"
    r"|\b(?:did|has)\s+(?:the\s+)?(?:u\.?s\.?|economy|country|america)\b[^.;]{0,20}?\b(?:add|lose|gain|lost|added)"
    r"\s+jobs\s+last month\b"
    r"|\b(?:the\s+)?(?:u\.?s\.?|economy|country|america)\s+(?:added|lost|gained)\s+jobs\s+last month\b", re.I)


async def _jobs_count(text: str, parsed) -> Optional[Verdict]:
    if not _JOBS_COUNT.search(text) or parsed.claimed_value is not None:
        return None
    left = _words_left(text, r"jobs?", r"economy", r"added|add|gained|gain|created|create|lost|lose|shed", r"report",
                       r"how", r"month['’]?s?", "|".join(m.lower() for m in _MONTHS))
    if left:
        return None            # "in manufacturing", "under Biden": another question
    today = datetime.now(timezone.utc).date()
    rows = await derived._rows(derived.PAYEMS, date(today.year - 12, 1, 1))
    if len(rows) < 14:
        return None
    changes = [(d, (v - p) * 1000.0) for (_, p), (d, v) in zip(rows, rows[1:])]
    named = derived._MONTH_YEAR_RE.search(text)
    if named:
        want = date(int(named.group(2)), derived._month_of(named.group(1)), 1)
    elif re.search(r"\b(?:19|20)\d\d\b", text):
        return None
    else:
        want = changes[-1][0]
    by = dict(changes)
    if want not in by:
        return None
    change = by[want]
    when = derived._when(want, "M")
    head = (f"The U.S. {'added' if change >= 0 else 'lost'} {humanize(abs(change), JOBS)} jobs in {when}, "
            f"according to BLS payroll data.")
    asks_lost = bool(re.search(r"\b(?:lose|lost)\b", text, re.I))
    yes_no = bool(re.search(r"\b(?:add(?:ed)?|gain(?:ed)?|lost|lose)\s+jobs\b", text, re.I)
                  and not re.search(r"\bhow many\b", text, re.I))
    outcome = (SUPPORTED if (change < 0) == asks_lost else CONTRADICTED) if yes_no else NO_VERDICT
    prev = [d for d, _ in rows]
    i = prev.index(want)
    shown = make_excerpt([ex_row(derived._when(rows[i - 1][0], "M"), f"{rows[i - 1][1]:,.0f}"),
                          ex_row(when, f"{rows[i][1]:,.0f}", cited=True)], units=derived.PAYEMS.units)
    dp = derived._datapoint(derived.PAYEMS, want, change, f"{change:+,.0f}", shown, metric="jobs_added",
                            label="Change in total nonfarm payroll employment", basis="change from the month before")
    dp.extra["chart"] = charts.trend(changes, "Jobs added each month", JOBS, "BLS", last=36,
                                     marks=[(want, f"{when} · {change / 1000:+,.0f}k", "mark")])
    caveats = ["BLS revises this figure in each of the next two monthly reports."]
    if not named:
        caveats.insert(0, f"“Last month” is read as {when}, the newest month published.")
    return _answer(outcome, head, dp, ("lost jobs" if asks_lost else "added jobs") if yes_no else "", caveats)


# ------------------------------------------------------------------ two places

_STATE_NAMES = re.compile(r"\b(" + "|".join(sorted(map(re.escape, _STATE_FIPS), key=len, reverse=True)) + r")\b", re.I)
_BETWEEN = re.compile(r"\bvs\.?(?=\s)|\bversus\b|\bcompared (?:to|with)\b|\bthan\b|\bor\b|\band\b", re.I)
# "Rose more in Texas than California" is about change; two latest figures cannot settle it.
_CHANGE = re.compile(r"\b(?:rose|ris\w+|fell|fall\w*|grew|grow\w*|increas\w*|decreas\w*|drop\w*|declin\w*|climb\w*|"
                     r"jump\w*|chang\w*|since|faster|slower|gain\w*|lost|add\w*|improv\w*|worsen\w*)\b", re.I)
_BESIDE = r"vs\.?|versus|compared|which|states?|people|residents|populous|rate|between"


def two_states(text: str) -> Optional[Tuple[str, str]]:
    found = [m.group(1).lower() for m in _STATE_NAMES.finditer(text or "")]
    if len(found) != 2 or found[0] == found[1] or not _BETWEEN.search(text):
        return None
    return found[0], found[1]


async def _two_places(text: str, parsed) -> Optional[Verdict]:
    pair = two_states(text)
    if pair is None or parsed.claimed_value is not None or _CHANGE.search(text):
        return None
    from claims.metrics import BY_METRIC
    spec = parsed.metric
    if spec is None and re.search(r"\bpeople\b|\bresidents\b|\bpopulous\b", text, re.I):
        spec = BY_METRIC.get("population")
    if spec is None or "state" not in spec.geo_levels:
        return None
    named = [re.escape(p) for p in sorted(spec.phrases, key=len, reverse=True)]
    if _words_left(text, *named, *map(re.escape, pair), _BESIDE):
        return None            # "for teachers", "for black workers": another figure
    from services import context
    from services.verify_v2 import fetch_structured
    places = [resolve_geography(name) for name in pair]
    if any(g is None or g.level != "state" for g in places):
        return None
    dps = []
    for g in places:
        got = await fetch_structured(replace(parsed, metric=spec, geography=g, present=parsed.year is None,
                                             structured_blocker=""))
        if not got:
            return None
        dps.append(got[0])
    a, b = dps
    if a.observed.describe(short=True) != b.observed.describe(short=True):
        return None
    when = a.observed.describe(short=True)
    names = [g.name for g in places]
    values = [d.quantity.magnitude for d in dps]
    shown = [d.display_value() for d in dps]
    label = spec.label.split(" (")[0]
    head = f"{label}, {when}: {names[0]} {shown[0]}, {names[1]} {shown[1]}."
    outcome, claimed = NO_VERDICT, ""
    cmp_ = re.search(r"\b(higher|lower|more|less|fewer|bigger|smaller|greater|worse|better)\b[^.;]{0,60}?\bthan\b|"
                     r"\b(higher|lower|more|less|fewer|bigger|smaller|greater)\b", text, re.I)
    than = re.search(r"\bthan\b", text, re.I)
    if cmp_ and than and not re.search(r"\bwhich\b|\bor\b|\bnot\b|n['’]t\b|\bworse\b|\bbetter\b", text, re.I):
        word = (cmp_.group(1) or cmp_.group(2)).lower()
        up = word in ("higher", "more", "bigger", "greater")
        before = [m_.group(1).lower() for m_ in _STATE_NAMES.finditer(text[:than.start()])]
        if len(before) == 1:
            i = pair.index(before[0])
            subject, other = values[i], values[1 - i]
            right = shown[i] != shown[1 - i] and (subject > other if up else subject < other)
            outcome = SUPPORTED if right else CONTRADICTED
            claimed = f"{names[i]} {word} than {names[1 - i]}"
            if shown[0] == shown[1]:
                head = head[:-1] + ": the same figure."
    tiles = []
    for g, dp in zip(places, dps):
        try:
            recent = await context.history(spec, g)
        except Exception:  # noqa: BLE001 — the drawing is optional
            recent = []
        tiles.append({"label": g.name, "value": dp.display_value(), "when": when, "points": recent[-48:]})
    dps[0].extra["chart"] = charts.snapshot(tiles)
    out = _answer(outcome, head, dps[0], claimed)
    out.evidence = dps
    return out


# ------------------------------------------------------------------ entry

def asks(text: str) -> bool:
    """Whether a line typed into the lookup is one of these: answered here,
    never by one figure for one place or period."""
    t = " ".join((text or "").split())
    return bool(_JOBS_COUNT.search(t) or two_states(t) or _FED_MOVING.search(t) or _EVER.search(t)
                or _VERSUS_TIME.search(t) or _DEBT_MOVING.search(t))


async def check(text: str, parsed) -> Optional[Verdict]:
    for step in (_two_places, _jobs_count, _fed, _ever, _compare_time):
        try:
            v = await step(text, parsed)
        except Exception:  # noqa: BLE001 — never block the normal pipeline
            logger.exception("Whole-record check failed for %r", text[:120])
            v = None
        if v is not None:
            return v
    return None
