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
from claims.verdict import CONTRADICTED, MISLEADING, NO_VALUE_IN_CLAIM, NO_VERDICT, SUPPORTED, Verdict
from config import logger
from evidence.excerpt import make as make_excerpt, row as ex_row
from evidence.datapoint import POINT_IN_TIME, Period
from evidence.units import INDEX, JOBS, PERCENT, USD, humanize
from services import charts, derived

_BLS, _BEA = derived._BLS, derived._BEA
_FED = ("Board of Governors of the Federal Reserve System", "The Federal Reserve")
_EIA = ("U.S. Energy Information Administration", "EIA")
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
    loader: Optional[Callable] = None   # rows from somewhere other than FRED
    source: str = ""                # ... and what to cite for them
    url: str = ""
    grows: bool = False             # a count that rises with the population: a record is the usual state


def _s(sid: str, freq: str, family: str, title: str, publisher, units: str) -> derived.Series:
    return derived.Series(sid, freq, family, title, publisher, units)


def _pct(places: int) -> Callable[[float], str]:
    return lambda v: f"{v:.{places}f}%"


def _money(places: int) -> Callable[[float], str]:
    return lambda v: f"{'-' if v < 0 else ''}${abs(v):,.{places}f}"


def _price(sid: str, noun: str, words: str, metric: str, per: str, places: int = 2, plural: bool = False) -> Measure:
    return Measure(_s(sid, "M", USD, f"Average price, {per}", _BLS, "dollars, U.S. city average"), f"the price of {noun}",
                   _money(places), (metric,), words, plural=plural, complete=frozenset({">"}))


def _OVERDOSE():
    return _overdose_rows()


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
    # Daily and weekly prices from the Energy Information Administration, as FRED republishes them.
    # Daily, because a month's average hides its peak: oil's was $145 in a July 2008 whose average was $134.
    Measure(_s("DHHNGSP", "D", USD, "Natural gas spot price, Henry Hub", _EIA, "dollars per million BTU, daily"),
            "the price of natural gas (Henry Hub, per million BTU)", _money(2), ("gas_price",),
            r"natural\s+gas(?:\s+prices?)?", before="This series begins in 1997."),
    Measure(_s("DCOILWTICO", "D", USD, "Crude oil price, West Texas Intermediate", _EIA, "dollars per barrel, daily"),
            "the price of a barrel of U.S. crude oil (WTI)", _money(2), (),
            r"(?:a\s+)?barrel\s+of\s+(?:crude\s+)?oil|(?:crude\s+)?oil(?:\s+prices?)?|crude(?:\s+prices?)?",
            complete=frozenset({">"}), before="This series begins in 1986."),
    Measure(_s("GASDESW", "W", USD, "Retail diesel price, U.S. average", _EIA, "dollars per gallon, weekly"),
            "the price of a gallon of diesel", _money(2), (), r"diesel(?:\s+fuel)?(?:\s+prices?)?",
            before="This series begins in 1994."),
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
            "the number of jobs on payrolls", lambda v: humanize(v, JOBS), (),
            r"jobs|(?:americans|people|workers)\s+(?:are\s+|were\s+)?(?:working|employed)|employment(?!\s+rate)",
            scale=1e3, grows=True),
    Measure(_s("histpov2", "A", PERCENT, "Official poverty rate (CPS ASEC)", ("U.S. Census Bureau", "Census"),
               "percent of people below the poverty level"), "the official poverty rate", _pct(1), ("poverty_rate",),
            r"(?:official\s+)?poverty(?:\s+rate)?", loader=lambda: _poverty_rows(), source="CENSUS",
            url="https://www.census.gov/data/tables/time-series/demo/income-poverty/historical-poverty-people.html",
            before="The official measure begins in 1959; nothing earlier is comparable."),
    Measure(_s("xkb8-kh2a", "M", JOBS, "Drug overdose deaths, 12 months ending", ("CDC, National Center for Health "
               "Statistics", "CDC"), "deaths in the 12 months ending that month, provisional"),
            "drug overdose deaths over the past 12 months", lambda v: f"{v:,.0f}", (),
            r"(?:drug\s+)?overdose\s+deaths|(?:fatal\s+)?overdoses", loader=_OVERDOSE, source="CDC", plural=True,
            url="https://www.cdc.gov/nchs/nvss/vsrr/drug-overdose-data.htm",
            before="These provisional counts begin in 2015."),
    Measure(_s("CUUR0000SEHA", "M", INDEX, "Rent of primary residence (CPI-U)", _BLS, "index, 1982-84=100"),
            "rent", lambda v: f"{v:,.1f}", ("cpi_rent",), r"rents?"),
    Measure(_s("CPIAUCNS", "M", INDEX, "Consumer prices (CPI-U)", _BLS, "index, 1982-84=100"),
            "consumer prices", lambda v: f"{v:,.1f}", (), r"(?:consumer )?prices|cost of living", plural=True),
)
_DEBT_OWED_BY_OTHERS = re.compile(r"\b(?:student|credit[- ]card|household|consumer|medical|corporate|state|"
                                  r"mortgage|auto|car|china|japan)(?:['’]s)?\s+debt\b", re.I)

# Words these questions are made of. Anything else may change what is measured.
_PLAIN = frozenset("""
passed til till until first didnt didn't hadn't hadnt wasn't wasnt mark
dipped dip dips got nationally who whos one barrel gallon wti
straight consecutive successive row running quarters weeks president declined declining decline climb rising rise
fallen falls rises dropped increases decreases
reached reaching levels country nation history recorded before american our united states
for go goes went get gets gotten did done peak peaked broke broken through cross zero both either while even only anytime
negative positive official overall nationwide regular unleaded typical january february march april may june july august september
october november december jan feb mar apr jun jul aug sep sept oct nov dec no nah vs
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


async def _poverty_rows() -> List[Tuple[date, float]]:
    from evidence.sources import census
    return [(date(y, 1, 1), v) for y, v in await census.official_poverty_series()]


async def _overdose_rows() -> List[Tuple[date, float]]:
    from evidence.sources import cdc
    return [(date(y, m, 1), v) for y, m, v in await cdc.overdose_series()]


async def _series(m: Measure, since: Optional[date] = None) -> List[Tuple[date, float]]:
    rows = await (m.loader() if m.loader else derived._rows(m.series))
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
    if freq == "D":
        return f"{_MONTHS[d.month - 1]} {d.day}, {d.year}"
    if freq == "W":
        return f"the week of {_MONTHS[d.month - 1]} {d.day}, {d.year}"
    return derived._when(d, freq)


_UNIT = {"M": "month", "Q": "quarter", "A": "year", "W": "week", "D": "day"}


def _at(d: date, freq: str) -> str:
    """"in October 2026", "on November 27, 2026"."""
    said = _when(d, freq)
    return f"on {said}" if said.endswith(f", {d.year}") and freq != "W" else f"in {said}"


def _point(m: Measure, d: date, v: float, shown_rows, *, label: str = "", basis: str = "", note: str = ""):
    shown = [ex_row(_when(day, m.series.freq) if isinstance(day, date) else day, value, cited=cited)
             for day, value, cited in shown_rows]
    dp = derived._datapoint(m.series, d, v, m.fmt(v), make_excerpt(shown, units=m.series.units, note=note),
                            metric=m.metrics[0] if m.metrics else f"fred:{m.series.sid}", label=label or m.series.title,
                            basis=basis or (f"week of {d.isoformat()}" if m.series.freq == "W" else ""))
    if m.url:
        dp = replace(dp, source=m.source, source_url=m.url)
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

_EVER = re.compile(r"\bever\b|\bnever\b|\bat (?:any|no) (?:point|time)\b|\ball[- ]time\b|\bon record\b|"
                   r"\brecord (?:high|low)\b|\bin (?:u\.?s\.? |american |our |the )?(?:nation['’]?s? |country['’]?s? )?history\b|"
                   r"\bin the history of (?:our|the|this) (?:country|nation|united states)\b", re.I)
_OF_ALL_TIME = (r"in the history of (?:our|the|this) (?:country|nation|united states)|"
                r"in (?:u\.?s\.? |american |our |the )?(?:nation['’]?s? |country['’]?s? )?history|at any (?:time|point)|ever recorded|"
                r"on record|of all time|ever before|ever")
_NEVER = re.compile(r"\bnever\b|\bnot ever\b|\b(?:has|have)n['’]t ever\b|\bat no (?:point|time)\b", re.I)
_UNDER_WHOM = re.compile(r"\bunder\s+(?:president\s+|the\s+)?(?:\w+\s+)?(?:" + "|".join(derived._TERM) + r"|administration|presidency)\b(?!['’]?\s*\$?\d)", re.I)
_ABOVE = re.compile(r"\b(?:above|over|more than|higher than|exceed(?:ed|s)?|topped|surpassed|passed|crossed|"
                    r"greater than|upwards of|beyond)\b", re.I)
_ATLEAST = re.compile(r"\b(?:at least|as high as)\b", re.I)
_BELOW = re.compile(r"\b(?:below|under|less than|lower than|fewer than|beneath)\b", re.I)
_ATMOST = re.compile(r"\b(?:as low as|fell to|fallen to|dropped to|down to)\b", re.I)
_HIGH = re.compile(r"\b(?:highest|biggest|largest|worst|most)\b|\brecord high\b|\ball[- ]time high\b|"
                   r"\b(?:been|this) (?:this )?higher\b|\bthis high\b|\bnever been higher\b|"
                   r"\b(?:more|higher)\b[^.;]{0,40}?\bthan (?:at any (?:time|point)|ever)\b", re.I)
_LOW = re.compile(r"\b(?:lowest|smallest|best|fewest)\b|\brecord low\b|\ball[- ]time low\b|\bnever been lower\b|"
                  r"\bthis low\b|\b(?:fewer|lower|less)\b[^.;]{0,40}?\bthan (?:at any (?:time|point)|ever)\b", re.I)
# "Trump inherited the worst inflation in history": the figure when he took office.
_INHERITED = re.compile(r"\b(?P<who>biden|trump|obama|bush|clinton|reagan)\b(?:\s+(?:has|had))?\s+inherited\b", re.I)
_SINCE_YEAR = re.compile(r"\bsince\s+((?:19|20)\d\d)\b", re.I)


# A stretch of time a claim names: "since 2015", "in the past ten years", "in the
# 1980s", "during covid", "under Biden". (spans, how it is said, kind)
_NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                 "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "a": 1, "one": 1}
_LAST_N = re.compile(r"\b(?:in|over|during|within)\s+the\s+(?:last|past)\s+(?P<n>\d{1,3}|" + "|".join(_NUMBER_WORDS)
                     + r")?\s*(?P<unit>years?|decades?)\b", re.I)
_DECADE = re.compile(r"\b(?:in|during|throughout)\s+the\s+(?:(?P<c>19|20)(?P<d>\d)0['’]?s|['’]?(?P<d2>[2-9])0['’]?s)\b",
                     re.I)
_PANDEMIC = re.compile(r"\b(?:during|in|throughout)\s+(?:the\s+)?(?:covid(?:[- ]?19)?(?:\s+pandemic)?|pandemic|"
                       r"coronavirus(?:\s+pandemic)?)\b", re.I)
_GREAT_RECESSION = re.compile(r"\b(?:during|in)\s+the\s+(?:great recession|(?:2008\s+)?financial crisis)\b", re.I)
_PRESIDENCY = re.compile(
    r"\b(?:under|during)\s+(?:president\s+)?(?P<who>biden|trump|obama|bush|clinton|reagan)"
    r"(?:['’]?s?\s+(?:(?P<nth>first|second)\s+)?(?:term|presidency|administration|time in office|years))?\b", re.I)
_THIS_CENTURY = re.compile(r"\bthis century\b|\bin the 21st century\b|\bsince the turn of the century\b", re.I)


_IN_YEAR = re.compile(r"\b(?:even\s+)?(?:in|during|throughout)\s+((?:19|20)\d\d)\b", re.I)


@dataclass
class Window:
    spans: List[Tuple[date, Optional[date]]]      # [start, end), end None for "to now"
    said: str                                     # "since 2015", "under Biden (January 2021 to January 2025)"
    kind: str                                     # "since" (runs to now) or "stretch"
    rest: str = ""                                # the claim without it

    def holds(self, d: date) -> bool:
        return any(a <= d and (b is None or d < b) for a, b in self.spans)


def window(text: str) -> Optional[Window]:
    """The stretch of time a claim limits itself to, or None for all of it."""
    today = datetime.now(timezone.utc).date()

    def cut(m) -> str:
        return (text[:m.start()] + " " + text[m.end():]).strip()
    m = _SINCE_YEAR.search(text)
    if m:
        return Window([(date(int(m.group(1)), 1, 1), None)], f"since {m.group(1)}", "since", cut(m))
    m = _LAST_N.search(text)
    if m:
        raw = (m.group("n") or "one").lower()
        n = (int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]) * (10 if m.group("unit").lower().startswith("decade") else 1)
        return Window([(date(today.year - n, today.month, 1), None)], f"in the past {n} years", "since", cut(m))
    m = _THIS_CENTURY.search(text)
    if m:
        return Window([(date(2000, 1, 1), None)], "since 2000", "since", cut(m))
    m = _DECADE.search(text)
    if m:
        digit = int(m.group("d") or m.group("d2"))
        century = int(m.group("c")) if m.group("c") else (20 if digit <= 2 else 19)
        first = century * 100 + digit * 10
        return Window([(date(first, 1, 1), date(first + 10, 1, 1))], f"in the {first}s", "stretch", cut(m))
    m = _PANDEMIC.search(text)
    if m:
        return Window([(date(2020, 1, 1), date(2023, 6, 1))],
                      "during the COVID-19 public health emergency (January 2020 to May 2023)", "stretch", cut(m))
    m = _GREAT_RECESSION.search(text)
    if m:
        return Window([(date(2007, 12, 1), date(2009, 7, 1))],
                      "during the Great Recession (December 2007 to June 2009)", "stretch", cut(m))
    m = _PRESIDENCY.search(text)
    if m:
        who = m.group("who").lower()
        terms = list(derived._TERM[who])
        if m.group("nth") and len(terms) > 1:
            terms = [terms[0 if m.group("nth").lower() == "first" else 1]]
        spans = [(date(a, 1, 20), date(b, 1, 20) if b else None) for a, b in terms]
        said = " and ".join(f"January {a} to January {b}" if b else f"since January {a}" for a, b in terms)
        return Window(spans, f"under {who.capitalize()} ({said})", "since" if len(spans) == 1 and spans[0][1] is None
                      else "stretch", cut(m))
    years = list(_IN_YEAR.finditer(text))
    if len(years) == 1 and len(set(re.findall(r"\b(?:19|20)\d\d\b", text))) == 1:
        y = int(years[0].group(1))          # "never dipped below 4% in 2023": that year alone
        return Window([(date(y, 1, 1), date(y + 1, 1, 1))], f"in {y}", "stretch", cut(years[0]))
    return None


_BELOW_ZERO = re.compile(r"\bnegative\b|\b(?:below|under|less than)\s+zero\b", re.I)
_ABOVE_ZERO = re.compile(r"\bpositive\b|\b(?:above|over|more than)\s+zero\b", re.I)


async def _ever(text: str, parsed) -> Optional[Verdict]:
    if not _EVER.search(text) or re.search(r"\bwill\b|\bwould\b|\bcould\b|\bif\b", text, re.I):
        return None
    win = window(text)
    body = win.rest if win else text
    took = _INHERITED.search(body)
    if took:
        if win is not None:
            return None
        body = body[:took.start()] + " " + body[took.end():]
    got = measure_for(body, parsed)
    if got is None:
        return None
    m, where = got
    if re.search(r"\b(?:19|20)\d\d\b", body):
        return None            # "the highest ever in 2020": one period, not the whole record
    rows = await _series(m)
    if len(rows) < 6:
        return None
    if m.series.sid == "GFDEBTN":       # the quarters stop months back; add today's figure
        today_ = await _debt()
        if today_ is None:
            return None
        day = date.fromisoformat(today_.observed.record_date)
        if day > rows[-1][0]:
            rows = rows + [(day, today_.quantity.magnitude)]
    begins = rows[0][0]
    if win is not None:
        covered = begins <= min(a for a, _ in win.spans)
        rows = [r for r in rows if win.holds(r[0])]
        if len(rows) < 2:
            return None
        span = win.said
    else:
        covered = False
        span = f"since {_when(begins, m.series.freq)}"
    unit = _UNIT[m.series.freq]
    never = bool(_NEVER.search(text))
    claimed = parsed.claimed_value
    last_d, last_v = rows[-1]
    shows = m.fmt
    zero = None
    if claimed is None and m.series.family in (PERCENT, USD):
        zero = "<" if _BELOW_ZERO.search(text) else ">" if _ABOVE_ZERO.search(text) else None
    notes = [] if win is not None else [f"The series read begins in {_when(begins, m.series.freq)}."]
    if win is not None and win.said.startswith("under "):
        notes.append("A month is counted under the president in office on its first day.")
    if claimed is None and zero is None:
        high = bool(_HIGH.search(text))
        if not high and not _LOW.search(text):
            return None
        if m.series.family == INDEX or (win is not None and win.kind != "since"):
            return None        # an index is at a record almost every month; a record "in the 1980s" is another claim
        office = ""
        if took:
            who = took.group("who").lower()
            today = datetime.now(timezone.utc).date()
            first = re.search(r"\bfirst term\b", text, re.I)
            starts = [a for a, _ in derived._TERM[who] if date(a, 1, 20) <= today]
            if not starts:
                return None
            sworn = date(starts[0] if first else starts[-1], 1, 1)
            rows = [r for r in rows if r[0] <= sworn]
            if not rows or (sworn.year - rows[-1][0].year) > 1:
                return None
            last_d, last_v = rows[-1]
            office = f", when {who.capitalize()} took office"
        best_d, best_v = (max if high else min)(rows, key=lambda r: r[1])
        at = (last_v >= best_v) if high else (last_v <= best_v)
        word = "highest" if high else "lowest"
        asserts = not (never and not re.search(r"\bnever been (?:higher|lower)\b", text, re.I))
        right = at if asserts else not at
        head = (f"{_cap(m.noun)}{where} was {shows(last_v)} {_at(last_d, m.series.freq)}{office}"
                + (f", the {word} in any {unit} {span}." if at else
                   f". The {word} {span} was {shows(best_v)}, {_at(best_d, m.series.freq)}."))
        if at and high and m.grows:
            # A count that grows with the population sets records most of the time: say how often.
            recent = rows[-120:]
            peaks, top = 0, max(v for _, v in rows[:-len(recent)]) if len(rows) > len(recent) else float("-inf")
            for _, v in recent:
                if v >= top:
                    peaks, top = peaks + 1, v
            notes.insert(0, f"A record here is the usual state: it was at a record in {peaks} of the past "
                            f"{len(recent)} {unit}s, because the figure rises as the population grows.")
        dp = _point(m, last_d, last_v, [(last_d, shows(last_v), True), (best_d, shows(best_v), False)])
        dp.extra["chart"] = _drawing(m, rows, [(best_d, f"{word} · {shows(best_v)}", "dot"),
                                               (last_d, f"now · {shows(last_v)}", "mark")], where)
        return _answer(SUPPORTED if right else CONTRADICTED, head, dp, f"{word} on record",
                       notes + ([m.before] if m.before and win is None else []))
    if zero is not None:
        x, op, said = 0.0, zero, "below zero" if zero == "<" else "above zero"
    else:
        want = {PERCENT: PERCENT, USD: USD, JOBS: JOBS}.get(m.series.family)
        if want is None or claimed.family not in (want, "unknown", "count" if want == JOBS else want):
            return None
        x = claimed.magnitude
        held = _UNDER_WHOM.sub(" ", text)       # "never hit 15% under Trump" is not "under 15%"
        if _ABOVE.search(held):
            op, phrase = ">", "above"
        elif _BELOW.search(held):
            op, phrase = "<", "below"
        elif _ATLEAST.search(held):
            op, phrase = ">=", "at or above"
        elif _ATMOST.search(held):
            op, phrase = "<=", "at or below"
        else:                       # "hit 25%", "been $5": reached, from the side it usually sits on
            middle = sorted(v for _, v in rows)[len(rows) // 2]
            op, phrase = (">=", "at or above") if x >= middle else ("<=", "at or below")
        said = f"{phrase} {humanize(x, m.series.family)}"
    test = {">": lambda v: v > x, "<": lambda v: v < x, ">=": lambda v: v >= x, "<=": lambda v: v <= x}[op]
    hits = [r for r in rows if test(r[1])]
    upward = op.startswith(">")
    ext_d, ext_v = (max if upward else min)(rows, key=lambda r: r[1])
    word = "highest" if upward else "lowest"
    verb = "have" if m.plural else "has"      # "consumer prices have", "unemployment has"
    if hits and m.series.sid == "GFDEBTN" and hits[-1][0] == last_d:
        d, v = hits[-1]
        head = f"{_cap(m.noun)} has been {said}: it was {shows(v)} {_at(d, m.series.freq)}."
        outcome = CONTRADICTED if never else SUPPORTED
    elif hits:
        d, v = hits[-1]
        head = (f"{_cap(m.noun)}{where} {verb} been {said} in {len(hits):,} {unit}{'s' if len(hits) != 1 else ''} "
                f"{span}, most recently {shows(v)} {_at(d, m.series.freq)}. The {word} was "
                f"{shows(ext_v)}, {_at(ext_d, m.series.freq)}.")
        outcome = CONTRADICTED if never else SUPPORTED
    else:
        d, v = ext_d, ext_v
        head = (f"{_cap(m.noun)}{where} {verb} not been {said} in any {unit} {span}. The {word} was "
                f"{shows(ext_v)}, {_at(ext_d, m.series.freq)}.")
        settled = covered or ("<" if not upward else ">") in m.complete
        outcome = (SUPPORTED if never else CONTRADICTED) if settled else NO_VERDICT
        if not settled:
            head += (f" {m.before}" if m.before and win is None else
                     f" The series read begins in {_when(begins, m.series.freq)}, after that stretch starts.")
    if m.series.sid == "FEDFUNDS":
        notes.append("This is the monthly average of the rate banks charged each other, not one day's target.")
    dp = _point(m, d, v, [(d, shows(v), True), (ext_d, shows(ext_v), False), (last_d, shows(last_v), False)])
    marks = [(ext_d, f"{word} · {shows(ext_v)}", "dot")]
    if win is None or win.kind == "since":
        marks.append((last_d, f"now · {shows(last_v)}", "mark"))
    dp.extra["chart"] = _drawing(m, rows, marks, where)
    return _answer(outcome, head, dp, ("never " if never else "ever ") + said, notes)


# ------------------------------------------------------------------ when a level was first reached

_UNTIL_YEAR = re.compile(r"\b(?:un)?till?\s+(?:(?:early|late|mid)[- ]?)?(?P<y>(?:19|20)\d\d)\b"
                         r"|\bfirst\s+\w+(?:\s+\w+)?\b[^.;]{0,40}?\bin\s+(?P<y2>(?:19|20)\d\d)\b", re.I)


async def _first_reached(text: str, parsed) -> Optional[Verdict]:
    """"The national debt didn't hit $30 trillion until 2024": the first
    period in the series at or above that level, against the year claimed."""
    from claims import logic
    if not logic.first_reached(text) or parsed.claimed_value is None:
        return None
    named = _UNTIL_YEAR.search(text)
    if not named:
        return None
    year = int(named.group("y") or named.group("y2"))
    got = measure_for(text, parsed)
    if got is None:
        return None
    m, where = got
    if m.series.family not in (USD, PERCENT, JOBS) or parsed.claimed_value.family not in (m.series.family, "unknown"):
        return None
    x = parsed.claimed_value.magnitude
    rows = await _series(m)
    if len(rows) < 6 or rows[0][1] >= x:
        return None             # already there when the series begins: when it first got there is not in it
    if m.series.sid == "GFDEBTN":
        today_ = await _debt()
        if today_ is not None:
            rows = rows + [(date.fromisoformat(today_.observed.record_date), today_.quantity.magnitude)]
    shows = m.fmt
    first = next(((d, v) for d, v in rows if v >= x), None)
    level = humanize(x, m.series.family)
    if first is None:
        d, v = max(rows, key=lambda r: r[1])
        head = f"{_cap(m.noun)}{where} has not reached {level}. The highest was {shows(v)}, {_at(d, m.series.freq)}."
        dp = _point(m, d, v, [(d, shows(v), True)])
        return _answer(CONTRADICTED, head, dp, f"first reached {level} in {year}")
    d, v = first
    before = [r for r in rows if r[0] < d][-1]
    head = (f"{_cap(m.noun)}{where} first reached {level} {_at(d, m.series.freq)} ({shows(v)}; it was "
            f"{shows(before[1])} {_at(before[0], m.series.freq)}).")
    dp = _point(m, d, v, [(before[0], shows(before[1]), False), (d, shows(v), True)])
    dp.extra["chart"] = _drawing(m, [r for r in rows if r[0].year >= d.year - 6],
                                 [(d, f"first at {level} \u00b7 {_when(d, m.series.freq)}", "mark")], where)
    notes = ["Read from the end of each quarter, so the exact day it passed that level falls within the quarter named."] \
        if m.series.freq == "Q" else []
    return _answer(SUPPORTED if d.year == year else CONTRADICTED, head, dp, f"first reached {level} in {year}", notes)


# ------------------------------------------------------------------ a run of months

_RUN_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
              "eleven": 11, "twelve": 12}
_RUN_UNIT = r"months?|quarters?|weeks?|years?|days?"
_STREAK = re.compile(
    r"\b(?P<dir>declin\w+|fall\w*|fell|dropp\w+|decreas\w+|gone down|down|ris\w+|rose|increas\w+|climb\w+|gone up|up|"
    r"grow\w*|grew)\b[^.;]{0,25}?\b(?:for\s+)?(?P<n>\d{1,3}|" + "|".join(_RUN_WORDS) + r")\s+"
    rf"(?:(?:straight|consecutive|successive)\s+(?P<unit>{_RUN_UNIT})|(?P<unit2>{_RUN_UNIT})\s+(?:in\s+a\s+row|straight|running))\b",
    re.I)


async def _streak(text: str, parsed) -> Optional[Verdict]:
    """"Overdose deaths have declined for 18 straight months": how long the
    figure has moved one way without a break, counted from the series."""
    run_ = _STREAK.search(text)
    if not run_ or re.search(r"\bwill\b|\bnot\b|n['’]t\b|\bnever\b", text, re.I):
        return None
    rest = text[:run_.start("n")] + " " + text[run_.end():]
    win = window(rest)
    body = win.rest if win else rest
    got = measure_for(body, replace(parsed, claimed_value=None))
    if got is None:
        return None
    m, where = got
    unit = (run_.group("unit") or run_.group("unit2")).lower().rstrip("s")
    if unit != _UNIT[m.series.freq] or m.series.family == INDEX:
        return None
    rows = await _series(m)
    if len(rows) < 6:
        return None
    raw = run_.group("n").lower()
    n = int(raw) if raw.isdigit() else _RUN_WORDS[raw]
    down = bool(re.match(r"declin|fall|fell|dropp|decreas|gone down|down", run_.group("dir"), re.I))
    shows = m.fmt
    moved = (lambda a, b: b < a) if down else (lambda a, b: b > a)
    length = 0
    while length < len(rows) - 1 and moved(rows[-2 - length][1], rows[-1 - length][1]):
        length += 1
    last_d, last_v = rows[-1]
    freq = m.series.freq
    verb = "fallen" if down else "risen"
    caveats = []
    if length == 0:
        prev_d, prev_v = rows[-2]
        head = (f"{_cap(m.noun)}{where} {'rose' if last_v > prev_v else 'fell' if last_v < prev_v else 'did not move'} "
                f"in the latest {unit}: {shows(prev_v)} {_at(prev_d, freq)}, {shows(last_v)} {_at(last_d, freq)}.")
        counted = 0
    else:
        start_d, start_v = rows[-1 - length]
        head = (f"{_cap(m.noun)}{where} {'have' if m.plural or m.noun.endswith('s') else 'has'} {verb} for {length} "
                f"straight {unit}{'s' if length != 1 else ''}: from {shows(start_v)} {_at(start_d, freq)} to "
                f"{shows(last_v)} {_at(last_d, freq)}.")
        counted = length
        if win is not None:
            counted = sum(1 for d, _ in rows[-length:] if win.holds(d))
            if counted < length:
                head += f" {counted} of those {unit}s were {win.said}; the run began before that."
    if m.loader is _OVERDOSE:
        caveats.append("Each figure covers the 12 months ending that month and is provisional, so the newest ones "
                       "still change and mostly count deaths from earlier months.")
    dp = _point(m, last_d, last_v, [(rows[-1 - length][0], shows(rows[-1 - length][1]), False),
                                    (last_d, shows(last_v), True)])
    dp.extra["chart"] = _drawing(m, rows[-max(36, length + 12):],
                                 [(rows[-1 - length][0], f"run began \u00b7 {shows(rows[-1 - length][1])}", "dot"),
                                  (last_d, f"now \u00b7 {shows(last_v)}", "mark")], where)
    outcome = SUPPORTED if counted >= n else CONTRADICTED
    if length >= n > counted:
        outcome = MISLEADING        # the run is that long, but not all of it falls in the stretch claimed
    return _answer(outcome, head, dp, f"{verb} for {n} straight {unit}s", caveats)


# ------------------------------------------------------------------ against an earlier time

_UP_WORDS = r"higher|more expensive|pricier|bigger|more|up|risen|rose|increased|gone up|grown|climbed|rising"
_DOWN_WORDS = r"lower|cheaper|less expensive|smaller|less|fewer|down|fallen|fell|decreased|dropped|gone down|shrunk"
_THEN = (rf"(?:{derived._MONTH_RE})\s*,?\s*(?:19|20)\d\d|(?:19|20)\d\d|last year|a year ago|one year ago|"
         r"this time last year|12 months ago")
_VERSUS_TIME = re.compile(
    rf"\b(?P<dir>{_UP_WORDS}|{_DOWN_WORDS})\b[^.;]{{0,30}}?\b(?P<link>than|since|from|compared (?:to|with)|vs\.?)\s+"
    r"(?:(?:it|they)\s+(?:was|were|did)\s+)?(?:(?:back\s+)?in\s+)?(?:the\s+(?:start|beginning)\s+of\s+)?"
    rf"(?P<when>{_THEN})\b", re.I)
# "Gas now vs the June 2022 peak, cheaper or no?": the comparison first, the direction after or not at all.
_VERSUS_NOW = re.compile(
    r"\b(?:now|today|currently|these days)\b[^.;]{0,12}?\b(?:vs\.?|versus|compared (?:to|with)|against)\s+"
    rf"(?:(?:the|its|their)\s+)?(?P<when>{_THEN})\b", re.I)
_DIRECTION = re.compile(rf"\b(?:{_UP_WORDS}|{_DOWN_WORDS})\b", re.I)
# "Is the debt going up": no earlier time named, so a year ago.
_DEBT_MOVING = re.compile(r"\bdebt\b[^.;]{0,20}?\b(?P<dir>going up|rising|increasing|growing|climbing|going down|"
                          r"falling|shrinking|decreasing|dropping|coming down)\b", re.I)


async def _compare_time(text: str, parsed) -> Optional[Verdict]:
    if re.search(r"\bwill\b|\bnot\b|n['’]t\b|\bno (?:higher|lower)\b", text, re.I):
        return None
    m_ = _VERSUS_TIME.search(text)
    now_ = None if m_ else _VERSUS_NOW.search(text)
    moving = None if (m_ or now_) else _DEBT_MOVING.search(text)
    if not m_ and not now_ and not moving:
        return None
    got = measure_for(text, parsed)
    if got is None:
        return None
    m, where = got
    if m.series.sid == "A191RL1A225NBEA":
        return None
    asked = True                    # a direction is claimed; False: only the two figures are asked for
    if m_:
        word, link, when = m_.group("dir").lower(), m_.group("link").lower(), m_.group("when").lower()
    elif now_:
        said = _DIRECTION.search(text)
        word, link, when = (said.group(0).lower() if said else "higher"), "than", now_.group("when").lower()
        asked = said is not None
    else:
        word, link, when = moving.group("dir").lower(), "than", "a year ago"
    named = derived._MONTH_YEAR_RE.fullmatch(when)      # "march 2025"
    month = date(int(named.group(2)), derived._month_of(named.group(1)), 1) if named else None
    if parsed.claimed_value is not None and month is None:
        return None                 # a figure is claimed: the ordinary check reads it
    # "Rose in 2023 compared to 2022" sets one past year against another, not now against then.
    its_year = {when} if when.isdigit() else {str(month.year)} if month else set()
    if set(re.findall(r"\b(?:19|20)\d\d\b", text)) - its_year:
        return None
    up = bool(re.fullmatch(_UP_WORDS + r"|going up|increasing|growing|climbing", word))
    if m.series.sid == "GFDEBTN":
        return await _compare_debt(m, up, link, when) if asked and parsed.claimed_value is None else None
    rows = await _series(m)
    if len(rows) < 14:
        return None
    now_d, now_v = rows[-1]
    freq = m.series.freq
    other = None
    if month is not None:
        mine = [r for r in rows if (r[0].year, r[0].month) == (month.year, month.month)] if freq in ("M", "W", "D") else \
            [r for r in rows if r[0].year == month.year and (r[0].month - 1) // 3 == (month.month - 1) // 3]
        if not mine or month >= date(now_d.year, now_d.month, 1):
            return None
        base_d, base_v = mine[0][0], sum(v for _, v in mine) / len(mine)
        base_label = f"in {derived._when(month, 'M')}"
        said_then = parsed.claimed_value
        if said_then is not None and abs(said_then.magnitude - base_v) > max(abs(base_v) * 0.015, 0.006):
            return None             # the figure it gives for that month is not the published one: leave it
    elif when.isdigit():
        year = int(when)
        if year >= now_d.year:
            return None
        mine = [r for r in rows if r[0].year == year]
        full = {"M": 12, "Q": 4, "W": 52, "A": 1, "D": 240}[freq]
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
            base_label = f"{_at(base_d, freq)}"
            average = sum(v for _, v in mine) / len(mine)
            if (now_v > base_v) != (now_v > average):
                other = (base_d, average)
        else:
            base_d, base_v = mine[len(mine) // 2][0], sum(v for _, v in mine) / len(mine)
            base_label = f"on average in {year}"
    else:
        year_back = now_d - timedelta(days=364) if freq in ("W", "D") else date(now_d.year - 1, now_d.month, 1)
        earlier = [r for r in rows if r[0] <= year_back]
        if not earlier:
            return None
        base_d, base_v = earlier[-1]
        base_label = f"a year earlier, {_at(base_d, freq)}"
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
        head = (f"{_cap(m.noun)}{where} {verb} {shows(now_v)} {_at(now_d, freq)}, {how} the "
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
        head = (f"{_cap(m.noun)}{where} {verb} {shows(now_v)} {_at(now_d, freq)}. Whether that is "
                f"{'higher' if up else 'lower'} than {when} depends on where in the year you start: it was "
                f"{shows(base_v)} {base_label} and {shows(other[1])} on average in {when}.")
    dp = _point(m, now_d, now_v, [(base_label if when.isdigit() else base_d, shows(base_v), False),
                                  (now_d, shows(now_v), True)])
    if not asked:
        other = other or (base_d, base_v)       # nothing claimed: the two figures are the answer
    first = date(base_d.year - 1, base_d.month, 1)
    dp.extra["chart"] = _drawing(m, [r for r in rows if r[0] >= first],
                                 [(base_d, f"then · {shows(dict(rows)[base_d])}", "dot"),
                                  (now_d, f"now · {shows(now_v)}", "mark")], where)
    outcome = NO_VERDICT if other is not None else SUPPORTED if right else CONTRADICTED
    return _answer(outcome, head, dp, f"{'higher' if up else 'lower'} than {when}", caveats)


# ------------------------------------------------------------------ one year against another

_ROSE = r"rose|risen|rise|increased|increase|went up|gone up|grew|grown|climbed|jumped|higher|up"
_FELL = r"fell|fallen|fall|decreased|decrease|went down|gone down|dropped|drop|declined|decline|shrank|lower|down"
_YEAR = r"(?:19|20)\d\d"
_YEAR_PAIR = re.compile(
    rf"\bin\s+(?P<y2>{_YEAR})\s*,?\s+(?:compared (?:to|with)|from|vs\.?|versus|over|than(?:\s+in)?|relative to)\s+"
    rf"(?:in\s+)?(?P<y1>{_YEAR})\b|\bfrom\s+(?P<a1>{_YEAR})\s+to\s+(?P<a2>{_YEAR})\b"
    rf"|\bbetween\s+(?P<b1>{_YEAR})\s+and\s+(?P<b2>{_YEAR})\b", re.I)
_ONE_YEAR = re.compile(rf"\bin\s+(?P<y>{_YEAR})\b", re.I)
_MOVED = re.compile(rf"\b(?:(?P<up>{_ROSE})|(?P<down>{_FELL}))\b", re.I)
_MOVED_VERB = re.compile(r"\b(?:rose|risen|increased|went up|gone up|grew|grown|climbed|jumped|fell|fallen|decreased|"
                         r"went down|gone down|dropped|declined|shrank)\b", re.I)
# Measures that already are a change: "growth rose" is not "the economy grew".
_ALREADY_A_CHANGE = ("real_gdp_growth", "jobs_added", "wage_growth")


async def _year_change(text: str, parsed) -> Optional[Verdict]:
    """"Median household income rose in 2023 compared to 2022": the two years'
    published figures. A dollar figure is also compared after inflation, and
    when the two readings disagree there is no verdict, only both."""
    spec = parsed.metric
    if spec is None or parsed.claimed_value is not None or spec.metric in _ALREADY_A_CHANGE:
        return None
    # The direction is read from the claim's own words, never from the measure's name
    # ("bachelor's degree or higher").
    bare = text
    for phrase in sorted(spec.phrases, key=len, reverse=True):
        bare = re.sub(re.escape(phrase), " ", bare, flags=re.I)
    moved = _MOVED.search(bare)
    pair = _YEAR_PAIR.search(text)
    if not moved or re.search(r"\bnot\b|n['’]t\b|\bnever\b|\bfaster\b|\bslower\b|\bmore than\b|\bless than\b", text, re.I):
        return None
    if pair:
        y1, y2 = (int(pair.group(a) or 0) or None for a in ("y1", "y2"))
        y1 = y1 or int(pair.group("a1") or pair.group("b1"))
        y2 = y2 or int(pair.group("a2") or pair.group("b2"))
    else:
        one = _ONE_YEAR.findall(text)
        # "Poverty fell in 2023" against the year before: only where the figure is yearly.
        # A monthly figure "rose in 2023" may mean over the year or on average; the two can differ.
        if len(one) != 1 or spec.source != "CENSUS" or not _MOVED_VERB.search(bare):
            return None             # "higher in 2023" alone states no change
        y2 = int(one[0]); y1 = y2 - 1
    if y1 >= y2 or len(set(re.findall(_YEAR, text))) > 2:
        return None
    if re.search(r"\d", re.sub(_YEAR, " ", text)):
        return None
    if spec.bls_kind == "cpi_yoy" and not re.search(r"\binflation\b", text, re.I):
        return None                 # "prices fell" is not "inflation fell"
    geo = parsed.geography
    place = [re.escape(geo.name.lower())] if geo is not None and geo.level == "state" else []
    phrases = [re.escape(x) for x in sorted(spec.phrases, key=len, reverse=True)]
    if _words_left(text, *phrases, *place, r"compared|relative|versus|year|years|real|inflation[- ]adjusted|adjusted|"
                                           r"nominal|terms"):
        return None
    from services.verify_v2 import fetch_structured
    dps = []
    for y in (y1, y2):
        got = await fetch_structured(replace(parsed, year=y, month=None, quarter=None, present=False,
                                             structured_blocker="", all_years=[y]))
        if not got or got[0].observed.year != y:
            return None
        dps.append(got[0])
    a, b = (d.quantity.magnitude for d in dps)
    shown = [d.display_value() for d in dps]
    up = bool(moved.group("up"))
    within = None
    if spec.source == "BLS":
        # A monthly figure also moved within the years: December against December.
        ends = []
        for y in (y1, y2):
            got = await fetch_structured(replace(parsed, year=y, month=12, quarter=None, present=False,
                                                 structured_blocker="", all_years=[y]))
            if not got or got[0].observed.month != 12:
                return None
            ends.append(got[0])
        within = ends
    rose, fell = b > a and shown[0] != shown[1], b < a and shown[0] != shown[1]
    label = spec.label.split(" (")[0]
    where = f" in {geo.name}" if place else ""
    how = "rose" if rose else "fell" if fell else "was unchanged"
    head = f"{label}{where} {how} from {shown[0]} in {y1} to {shown[1]} in {y2}"
    dollars = spec.family == USD and a
    head += f" ({(b / a - 1) * 100:+.1f}%)." if dollars else "."
    outcome = SUPPORTED if (rose if up else fell) else CONTRADICTED
    caveats = []
    if dollars:
        prices = await derived._rows(derived.CPI_SA, date(y1, 1, 1), date(y2, 12, 31))
        p1 = [v for d, v in prices if d.year == y1]
        p2 = [v for d, v in prices if d.year == y2]
        if len(p1) == 12 and len(p2) == 12:
            inflation = (sum(p2) / sum(p1) - 1) * 100
            real = ((b / a) / (sum(p2) / sum(p1)) - 1) * 100
            flat = abs(real) < 0.5
            head += (f" Consumer prices rose {inflation:.1f}% over the same time, so after inflation it "
                     + ("was about flat." if flat else f"{'rose' if real > 0 else 'fell'} {abs(real):.1f}%."))
            wants_real = bool(re.search(r"\breal\b|inflation[- ]adjusted|after inflation", text, re.I))
            if wants_real:
                outcome = NO_VERDICT if flat else SUPPORTED if (real > 0) == up else CONTRADICTED
            elif not flat and (real > 0) != (b > a):
                outcome = NO_VERDICT
            if outcome == NO_VERDICT:
                caveats.append("In dollars and after inflation the answer differs, so there is no verdict: "
                               "both readings are given.")
            caveats.append("Inflation here is the CPI-U; the agency's own inflation-adjusted series can differ slightly.")
    error = _within_error(dps[0], dps[1]) if spec.source == "CENSUS" else None
    if error is not None and shown[0] != shown[1]:
        inside, gap_moe = error
        gap = _amount(abs(b - a), spec.family)
        if inside:
            head += (f" The change of {gap} is inside the survey's margin of error for it (plus or minus "
                     f"{_amount(gap_moe, spec.family)}), so the survey cannot say it moved.")
            outcome = NO_VERDICT
        else:
            caveats.append(f"The change of {gap} is larger than the survey's margin of error for it (plus or minus "
                           f"{_amount(gap_moe, spec.family)}).")
    if within is not None:
        e1, e2 = (d.quantity.magnitude for d in within)
        s1, s2 = (d.display_value() for d in within)
        end_rose, end_fell = e2 > e1 and s1 != s2, e2 < e1 and s1 != s2
        head += f" December to December it went from {s1} to {s2}."
        if (end_rose, end_fell) != (rose, fell):
            outcome = NO_VERDICT
            caveats.append("The yearly averages and the December figures move differently, so there is no "
                           "verdict: both readings are given.")
    out = _answer(outcome, head, dps[1], f"{'rose' if up else 'fell'} from {y1} to {y2}", caveats)
    out.evidence = [dps[1], dps[0]]
    return out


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


# ------------------------------------------------------------------ the survey's own error

def _within_error(a, b) -> Optional[Tuple[bool, float]]:
    """(is the gap inside the margin of error, the margin of error of the gap)
    for two survey estimates that publish one, else None.

    The American Community Survey publishes a 90% margin of error with every
    estimate. The Census Bureau's test for two estimates: the margin of error
    of their difference is the root of the sum of the squared margins, and a
    gap no bigger than that is not a difference the survey can vouch for
    ("Understanding and Using American Community Survey Data", chapter 7)."""
    moes = [(d.extra or {}).get("margin_of_error") for d in (a, b)]
    try:
        m1, m2 = (abs(float(x)) for x in moes)
    except (TypeError, ValueError):
        return None
    if not m1 or not m2:
        return None
    gap_moe = (m1 ** 2 + m2 ** 2) ** 0.5
    return abs(a.quantity.magnitude - b.quantity.magnitude) <= gap_moe, gap_moe


def _amount(x: float, family: str) -> str:
    return f"{x:.1f} percentage points" if family == PERCENT else humanize(x, family)


# ------------------------------------------------------------------ two places

_STATE_NAMES = re.compile(r"\b(" + "|".join(sorted(map(re.escape, _STATE_FIPS), key=len, reverse=True)) + r")\b", re.I)
_BETWEEN = re.compile(r"\bvs\.?(?=\s)|\bversus\b|\bcompared (?:to|with)\b|\bthan\b|\bor\b|\band\b", re.I)
# "Rose more in Texas than California" is about change; two latest figures cannot settle it.
_CHANGE = re.compile(r"\b(?:rose|ris\w+|fell|fall\w*|grew|grow\w*|increas\w*|decreas\w*|drop\w*|declin\w*|climb\w*|"
                     r"jump\w*|chang\w*|since|faster|slower|gain\w*|lost|add\w*|improv\w*|worsen\w*)\b", re.I)
_BESIDE = r"vs\.?|versus|compared|which|states?|people|residents|populous|rate|between|median|average|avg|typical"
_LOOSELY = ((r"\brents?\b", "median_gross_rent"), (r"\bpoverty\b", "poverty_rate"),
            (r"\b(?:household\s+)?incomes?\b", "median_household_income"),
            (r"\bunemployment\b|\bjobless\b", "unemployment_rate"),
            (r"\bpeople\b|\bresidents\b|\bpopulous\b|\bpopulation\b", "population"))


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
    if spec is None or "state" not in spec.geo_levels:
        # Said loosely: "rent texas vs new york", "who has more poverty".
        loose = next((name for rx, name in _LOOSELY if re.search(rx, text, re.I)), None)
        spec = BY_METRIC.get(loose) if loose else None
    if spec is None or "state" not in spec.geo_levels:
        return None
    named = [re.escape(p) for p in sorted(spec.phrases, key=len, reverse=True)] + [rx for rx, _ in _LOOSELY]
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
    caveats = []
    error = _within_error(a, b)
    if error is not None:
        inside, gap_moe = error
        gap = _amount(abs(values[0] - values[1]), spec.family)
        if inside and shown[0] != shown[1]:
            head += (f" The gap of {gap} is inside the survey's margin of error for it "
                     f"(plus or minus {_amount(gap_moe, spec.family)}), so the survey cannot say which is higher.")
            outcome = NO_VERDICT        # whatever was claimed, the survey does not settle it
        else:
            caveats.append(f"The gap of {gap} is larger than the survey's margin of error for it (plus or minus "
                           f"{_amount(gap_moe, spec.family)}, at the Census Bureau's 90% level), so it is a real difference.")
    tiles = []
    for g, dp in zip(places, dps):
        try:
            recent = await context.history(spec, g)
        except Exception:  # noqa: BLE001 — the drawing is optional
            recent = []
        tiles.append({"label": g.name, "value": dp.display_value(), "when": when, "points": recent[-48:]})
    dps[0].extra["chart"] = charts.snapshot(tiles)
    out = _answer(outcome, head, dps[0], claimed, caveats)
    out.evidence = dps
    return out


# ------------------------------------------------------------------ entry

def asks(text: str) -> bool:
    """Whether a line typed into the lookup is one of these: answered here,
    never by one figure for one place or period."""
    t = " ".join((text or "").split())
    from services import states
    if states.asks(t):
        return True
    return bool(_JOBS_COUNT.search(t) or two_states(t) or _FED_MOVING.search(t) or _EVER.search(t)
                or _VERSUS_TIME.search(t) or _VERSUS_NOW.search(t) or _DEBT_MOVING.search(t) or _STREAK.search(t)
                or (_YEAR_PAIR.search(t) and _MOVED.search(t)))


async def _across_states(text: str, parsed) -> Optional[Verdict]:
    """"Unemployment by state", "which state has the highest": every state at once (services/states.py)."""
    from services import states
    return await states.check(text, parsed)


async def check(text: str, parsed) -> Optional[Verdict]:
    for step in (_across_states, _two_places, _jobs_count, _fed, _first_reached, _streak, _ever, _compare_time, _year_change):
        try:
            v = await step(text, parsed)
        except Exception:  # noqa: BLE001 — never block the normal pipeline
            logger.exception("Whole-record check failed for %r", text[:120])
            v = None
        if v is not None:
            return v
    return None
