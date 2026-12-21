"""Sentences written the way the agencies write them. No model call.

"The index for gasoline fell 8.6 percent in November", "Hires and total
separations changed little at 5.4 million and 5.2 million, respectively",
"the goods and services deficit was $120.3 billion in October": the figures
people paste most come from a release, and most of them are a series the
agency publishes free that no single metric here covers.

Two steps, kept apart so each can be tested:

  read(text)   which figures the sentence states, of which series, for when.
               Pure. A figure it cannot place is left unread, never guessed.
  check(text)  each of those against the series.

The reader is used only when the engine has no answer of its own, so nothing
it says replaces a verdict reached another way. A period the sentence does not
fully state (no year) is this service's reading: the official figure can bear
it out, but a mismatch under such a reading is not a finding that the claim is
wrong.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Dict, List, Optional, Tuple

from claims.geography import resolve_geography
from claims.verdict import CONTRADICTED, HIGH, LOW, MEDIUM, MOSTLY_ACCURATE, NO_VERDICT, PARTLY_CHECKED, SUPPORTED, Verdict
from config import logger
from evidence.datapoint import MONTHLY, POINT_IN_TIME, QUARTERLY, Datapoint, Geography, Period
from evidence.excerpt import make as make_excerpt, row as ex_row
from evidence.units import JOBS, PERCENT, PERSONS, USD, Quantity

_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december")
_MONTH = "(?:" + "|".join(m.title() for m in _MONTHS) + ")"
_QUARTERS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_AGENCY = {"BLS": "U.S. Bureau of Labor Statistics", "BEA": "U.S. Bureau of Economic Analysis",
           "Census": "U.S. Census Bureau", "Federal Reserve": "Board of Governors of the Federal Reserve System"}


@dataclass(frozen=True)
class Measure:
    key: str
    label: str
    publisher: str
    level: str = ""          # FRED series of the value, seasonally adjusted
    nsa: str = ""            # for 12-month changes, where the agency uses the unadjusted index
    rate: str = ""           # the series of its rate ("the rate was 3.4 percent")
    scale: float = 1.0       # series units to base units
    family: str = ""         # of a level or a change: usd, persons, jobs, percent ("" for an index)
    sign: int = 1            # -1 where the series is a balance and the claim says "deficit"
    quarterly: bool = False
    yoy_only: bool = False   # "inflation": a 12-month rate, never read as a monthly move


def _index(key, label, sa, nsa):
    return Measure(key, label, "BLS", level=sa, nsa=nsa)


def _labor(key, label, sid, family=PERSONS, rate="", scale=1000.0):
    return Measure(key, label, "BLS", level=sid, family=family, rate=rate, scale=scale)


def _rate(key, label, sid, publisher="BLS"):
    return Measure(key, label, publisher, level=sid, family=PERCENT)


def _money(key, label, sid, publisher="BEA", scale=1e9, sign=1):
    return Measure(key, label, publisher, level=sid, family=USD, scale=scale, sign=sign)


# (pattern, measure). Patterns match the canonical wording `_canonical` leaves.
# Longer names come first, so "food at home index" is not read as "food index".
_CPI = _index("cpi_all", "CPI, all items", "CPIAUCSL", "CPIAUCNS")
_CORE = _index("cpi_core", "CPI, all items less food and energy", "CPILFESL", "CPILFENS")
_PAYROLLS = Measure("payrolls", "Total nonfarm payroll employment", "BLS", level="PAYEMS", family=JOBS, scale=1000.0)
_NAMES: List[Tuple[str, Optional[Measure]]] = [
    # The words news reports use.
    (r"core inflation", Measure("inflation_core", "Core inflation (CPI)", "BLS", level="CPILFESL",
                                nsa="CPILFENS", yoy_only=True)),
    (r"\binflation\b", Measure("inflation", "Inflation (CPI)", "BLS", level="CPIAUCSL", nsa="CPIAUCNS",
                                yoy_only=True)),
    (r"gas(?:oline)? prices", _index("cpi_gas_idx", "CPI, gasoline", "CUSR0000SETB01", "CUUR0000SETB01")),
    (r"food prices", _index("cpi_food_idx", "CPI, food", "CPIUFDSL", "CPIUFDNS")),
    (r"energy (?:prices|costs)", _index("cpi_energy_idx", "CPI, energy", "CPIENGSL", "CPIENGNS")),
    (r"electricity prices", _index("cpi_power", "CPI, electricity", "CUSR0000SEHF01", "CUUR0000SEHF01")),
    (r"used[- ](?:car|vehicle) prices", _index("cpi_used", "CPI, used cars and trucks", "CUSR0000SETA02",
                                               "CUUR0000SETA02")),
    (r"shelter costs", _index("cpi_shelter", "CPI, shelter", "CUSR0000SAH1", "CUUR0000SAH1")),
    (r"\beconomy\b(?=[^.]{0,40}\b(?:shed|added|lost|gained|cut|created)\b[^.]{0,20}\bjobs\b)", _PAYROLLS),
    (r"core cpi", _CORE),
    (r"all[- ]items index|consumer price index(?: for all urban consumers)?|consumer prices|(?<!-)\bcpi\b(?!-)",
     _CPI),
    (r"food away from home index|index for food away from home",
     _index("cpi_food_away", "CPI, food away from home", "CUSR0000SEFV", "CUUR0000SEFV")),
    (r"food at home index|index for food at home",
     _index("cpi_food_home", "CPI, food at home", "CUSR0000SAF11", "CUUR0000SAF11")),
    (r"food index|index for food", _index("cpi_food_idx", "CPI, food", "CPIUFDSL", "CPIUFDNS")),
    (r"energy index|index for energy", _index("cpi_energy_idx", "CPI, energy", "CPIENGSL", "CPIENGNS")),
    (r"gasoline index|index for gasoline",
     _index("cpi_gas_idx", "CPI, gasoline", "CUSR0000SETB01", "CUUR0000SETB01")),
    (r"shelter index|index for shelter", _index("cpi_shelter", "CPI, shelter", "CUSR0000SAH1", "CUUR0000SAH1")),
    (r"core pce price index", Measure("pce_core", "PCE price index less food and energy", "BEA", level="PCEPILFE")),
    (r"pce price index|personal consumption expenditures price index",
     Measure("pce_price", "PCE price index", "BEA", level="PCEPI")),
    (r"disposable personal income", _money("dpi", "Disposable personal income", "DSPI")),
    (r"personal saving rate", _rate("saving_rate", "Personal saving rate", "PSAVERT", "BEA")),
    (r"personal saving", _money("saving", "Personal saving", "PMSAVE")),
    (r"personal income", _money("income", "Personal income", "PI")),
    (r"personal consumption expenditures", _money("pce", "Personal consumption expenditures", "PCE")),
    (r"goods and services deficit|trade deficit",
     _money("trade_balance", "Goods and services trade deficit", "BOPGSTB", "Census", 1e6, -1)),
    (r"(?<!of )\bexports\b(?! of\b)", _money("exports", "Exports of goods and services", "BOPTEXP", "Census", 1e6)),
    (r"(?<!of )\bimports\b(?! of\b)", _money("imports", "Imports of goods and services", "BOPTIMP", "Census", 1e6)),
    (r"retail and food services sales|retail sales",
     _money("retail", "Retail and food services sales", "RSAFS", "Census", 1e6)),
    (r"housing starts", _labor("starts", "Housing starts, annual rate", "HOUST", family="units")),
    (r"building permits", _labor("permits", "Building permits, annual rate", "PERMIT", family="units")),
    (r"job openings", _labor("openings", "Job openings", "JTSJOL", rate="JTSJOR", family=JOBS)),
    (r"layoffs and discharges", _labor("layoffs", "Layoffs and discharges", "JTSLDL", rate="JTSLDR")),
    (r"total separations", _labor("separations", "Total separations", "JTSTSL", rate="JTSTSR")),
    (r"\bquits\b", _labor("quits", "Quits", "JTSQUL", rate="JTSQUR")),
    (r"\bhires\b", _labor("hires", "Hires", "JTSHIL", rate="JTSHIR")),
    (r"total nonfarm payroll employment|nonfarm payroll employment|nonfarm payrolls",
     _labor("payrolls", "Total nonfarm payroll employment", "PAYEMS", family=JOBS)),
    (r"health care employment|employment in health care",
     _labor("health_jobs", "Health care employment", "CES6562000101", family=JOBS)),
    (r"manufacturing employment|employment in manufacturing",
     _labor("manufacturing_jobs", "Manufacturing employment", "MANEMP", family=JOBS)),
    (r"(?:people |persons )?(?:employed )?part time for economic reasons",
     _labor("part_time", "People employed part time for economic reasons", "LNS12032194")),
    (r"number of unemployed(?: people| persons)?", _labor("unemployed", "Unemployed people", "UNEMPLOY")),
    (r"(?<!not in the )(?<!attached to the )(?:civilian )?labor force(?! participation)",
     Measure("labor_force", "Civilian labor force", "BLS", level="CLF16OV", family=PERSONS, scale=1000.0)),
    (r"(?:labor force )?participation rate", _rate("participation", "Labor force participation rate", "CIVPART")),
    (r"employment[- ]population ratio", _rate("emp_pop", "Employment-population ratio", "EMRATIO")),
    (r"unemployment rate|jobless rates?", _rate("unemployment", "Unemployment rate", "UNRATE")),
    (r"real gross domestic product|real gdp",
     Measure("gdp", "Real GDP, annual rate of change", "BEA", level="A191RL1Q225SBEA", family=PERCENT,
             quarterly=True)),
    (r"real gross domestic income",
     Measure("gdi", "Real GDI, annual rate of change", "BEA", level="A261RL1Q225SBEA", family=PERCENT,
             quarterly=True)),
    # Named but not carried: a figure after one of these belongs to it, and
    # must not be read as the measure named before it.
    (r"\breal (?:disposable personal income|dpi|personal consumption expenditures|pce)\b", None),
    (r"goods deficit|services surplus|personal outlays|final sales to private domestic purchasers|"
     r"gross domestic purchases|corporate profits|profits from current production|average of real gdp", None),
    (r"\bindex(?:es)? for [a-z]+(?: (?!rose|fell|increased|decreased|declined)[a-z]+){0,3}", None),
    (r"\b(?!the\b|an?\b|this\b|that\b|price\b|in\b|other\b)[a-z]+ (?:price )?index\b", None),
]
# The PCE price index for a quarter: BEA's annualized change. FRED carries the
# core figure as published and the all-items index to work it out from.
_QUARTERLY = {
    "pce_price": Measure("pce_price_q", "PCE price index, annual rate of change", "BEA", level="PCECTPI",
                         quarterly=True),
    "pce_core": Measure("pce_core_q", "PCE price index less food and energy, annual rate of change", "BEA",
                        level="DPCCRV1Q225SBEA", family=PERCENT, quarterly=True),
}
# Unemployment by group, only in a sentence about the jobless rate.
_GROUPS = [(r"adult men", "LNS14000025"), (r"adult women", "LNS14000026"), (r"teenagers", "LNS14000012"),
           (r"\bWhite\b", "LNS14000003"), (r"\bBlack\b", "LNS14000006"), (r"\bAsian\b", "LNS14032183"),
           (r"\bHispanic\b", "LNS14000009")]

_DOWN = r"shed|cut|slipped|fell|fallen|declin\w*|decreas\w*|dropped|drop|lost|lower(?:ed)?|down|edged down|shrank|contracted|falling"
_UP = r"created|rose|risen|increas\w*|climbed|jumped|grew|gained|added|up|edged up|raised|rising|gain|advanced"
_VERB_RE = re.compile(rf"\b(?:(?P<down>{_DOWN})|(?P<up>{_UP}))\b", re.I)
_LEVEL_CUE_RE = re.compile(r"\b(?:at|was|were|is|are|totaled|stood)\b[^,;]*$|\bat an? [a-z ]*rate of\b", re.I)
_YOY_RE = re.compile(r"over the (?:last|past|prior) (?:12 months|year)\b|over the (?:12 months|year)\b|"
                     r"for the 12 months|12 months ending|from (?:one|a) year (?:ago|earlier)|"
                     r"from the same month (?:one|a) year ago|year[- ]over[- ]year", re.I)
_MOM_RE = re.compile(rf"over the month|monthly rate|preceding month|from the previous month|last month|"
                     rf"month[- ]over[- ]month|from (?:{_MONTH})\b", re.I)
_UNSURE_RE = re.compile(r"\b(?:would|could|might|should|expected|forecast\w*|projected|will|plans?|if|not)\b|n['’]t\b",
                        re.I)
_FIG_RE = re.compile(
    r"(?<![\w.,/-])(?P<sign>[+−-])?(?P<cur>\$)?(?P<num>\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
    r"(?![\d,]*\d)(?:\s*(?P<scale>trillion|billion|million|thousand))?(?P<pct>\s*percent(?:age points?)?)?")
_SCALES = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12}
# The words a measure's name may follow. Any other word there may narrow it
# ("construction job openings", "single-family housing starts", "real income").
_BEFORE_NAME = frozenset("""a the of and by total nonfarm number that while but as in monthly overall national
u.s. nation's country's america's privately-owned current-dollar both us as even""".split()) | frozenset(_MONTHS)
_DEMOGRAPHIC_RE = re.compile(r"\b(?:men|women|male|female|teen\w*|youth|black|white(?! house)|asian|hispanic|latino|"
                             r"veterans?|adults?|graduates?|seniors?|immigrants?|foreign[- ]born)\b", re.I)
# "in finance and insurance", "for workers 55 and over": a part of the whole.
_PART_RE = re.compile(rf"\b(?:in|for|among) (?!(?:the )?(?:{_MONTH}\b|(?:first|second|third|fourth) quarter|"
                      rf"\d{{4}}\b|12 months|month\b|year\b))\w", re.I)
_HEDGE_RE = re.compile(r"\b(?:more than|less than|fewer than|at least|at most|over|under|above|below|nearly|almost|"
                       r"about|around|roughly|approximately|between)\s*$", re.I)
_OTHER_UNIT_RE = re.compile(r"\s*(?:hours?|cents?|points?|basis|miles?|barrels?|gallons?|times)\b", re.I)
# What may stand between "inflation" and its rate. Anything else and the figure
# belongs to something else ("to combat inflation ..., the average rate was 0.15%").
_INFLATION_LINK_RE = re.compile(
    rf"(?:\s|,|\b(?:rate|stays?|stayed|remains?|remained|held|holds?|is|was|rose|fell|eased|cooled|accelerated|"
    rf"climbed|slowed|ticked|edged|up|down|high|steady|at|to|of|a|an|annual|hit|reached|running|in|{_MONTH})\b)*",
    re.I)
_FED_RE = re.compile(r"target range for the federal funds rate[^.]*?\b(?:to|at)\s+(\d+(?:[- ]\d/\d|\.\d+)?)\s+to\s+"
                     r"(\d+(?:[- ]\d/\d|\.\d+)?)\s+percent", re.I)


@dataclass(frozen=True)
class Figure:
    measure: Measure
    form: str                    # level | rate | change | mom | yoy | growth | upper | lower
    value: float                 # signed, in base units (percent for rates and percent changes)
    precision: float
    month: Optional[int] = None
    year: Optional[int] = None   # only when the sentence states it
    quarter: Optional[int] = None
    words: str = ""
    back: bool = False           # "from 4.1% to ...": the figure of the month before
    against: Optional[date] = None   # "0.5 point lower than in November 2025"


@dataclass
class Reading:
    figures: List[Figure] = field(default_factory=list)
    unread: List[str] = field(default_factory=list)


def _canonical(text: str) -> str:
    t = " ".join((text or "").split())
    t = re.sub(r"\s*%", " percent", t)
    t = t.replace("-percent", " percent")
    t = re.sub(r"\s*\((?:GDP|GDI|DPI|PCE|BEA|BLS|CPI|CPI-U)\)", "", t)
    t = re.sub(r"\s*[—–][^—–]*[—–]\s*", " ", t)          # an explanation set off by dashes
    core = "core PCE price index"
    t = re.sub(r"excluding food and energy, the PCE price index", "the " + core, t, flags=re.I)
    t = re.sub(r"PCE price index,? excluding food and energy,?", core, t, flags=re.I)
    t = re.sub(r"(?:index for )?all items less food and energy(?: index)?", "core CPI", t, flags=re.I)
    t = re.sub(r",? which excludes food and energy,?", "", t, flags=re.I)
    # "a 1.6 percent drop in used-vehicle prices" -> "used-vehicle prices fell 1.6 percent"
    t = re.sub(r"\b(?:There (?:was|is) )?[Aa] (\d+(?:\.\d+)?) percent (drop|decline|decrease|increase|rise|jump) in ([a-z-]+ prices)",
               lambda m: f"{m.group(3)} {'fell' if m.group(2) in ('drop', 'decline', 'decrease') else 'rose'} "
                         f"{m.group(1)} percent", t)
    return t


def _mentions(t: str) -> List[Tuple[int, int, Optional[Measure]]]:
    found: List[Tuple[int, int, Optional[Measure]]] = []

    def free(a, b):
        return all(b <= x or a >= y for x, y, _ in found)

    if re.search(r"unemployment rates?|jobless rates?", t, re.I):
        for pattern, sid in _GROUPS:
            for m in re.finditer(pattern, t):
                if free(*m.span()):
                    word = m.group(0)
                    group = _rate(f"unemployment_{word.lower().replace(' ', '_')}", f"Unemployment rate, {word}", sid)
                    # "Black women", "young Hispanic men": narrower than any series here.
                    words = t[:m.start()].split()[-1:] + t[m.end():].split()[:1]
                    if any(_DEMOGRAPHIC_RE.match(w.strip("(,")) or w.lower() == "young" for w in words):
                        group = None
                    found.append((*m.span(), group))
    for pattern, measure in _NAMES:
        for m in re.finditer(pattern, t, re.I):
            if not free(*m.span()):
                continue
            before = t[:m.start()].rstrip()
            narrowed = bool(before) and before[-1].isalnum() and before.split()[-1].lower() not in _BEFORE_NAME
            # "prices for U.S. exports", "the price of imports": a price series, not this one.
            priced = re.search(r"\bprices? (?:for|of|on)(?: all)?(?: U\.S\.)?$", before, re.I) \
                or (re.match(r"\s+prices?\b(?! index)", t[m.end():], re.I) is not None)
            # "retail sales at clothing stores", "food prices at restaurants": one outlet's share.
            outlet = re.match(r"\s+(?:at|of|from|by)\s+(?:[a-z-]+\s+){0,3}?"
                              r"(?:stores|restaurants|dealers|retailers|stations|bars|shops)\b", t[m.end():], re.I)
            found.append((*m.span(), None if narrowed or priced or outlet else measure))
    return sorted(found, key=lambda x: x[0])


def _number(m: re.Match) -> Tuple[float, float]:
    """(value in base units, place value of its last written digit)."""
    raw, scale = m.group("num").replace(",", ""), _SCALES.get((m.group("scale") or "").lower(), 1.0)
    value = float(raw) * scale
    if "." in raw:
        precision = 10 ** -len(raw.split(".")[1]) * scale
    elif scale > 1 or m.group("pct"):
        precision = scale
    else:
        zeros = len(raw) - len(raw.rstrip("0"))
        precision = 10.0 ** min(zeros, 3)
    return value, precision


def _fits(measure: Measure, m: re.Match) -> bool:
    """Whether a figure is written the way this measure's figures are: a
    percent for a rate or an index, dollars for money, a count for a count."""
    if m.group("pct"):
        return True                                # a percent change, or a rate
    if measure.family == USD:
        return bool(m.group("cur"))
    if measure.family == PERCENT or not measure.family:
        return False
    return not m.group("cur") and bool(m.group("scale") or "," in m.group("num") or len(m.group("num")) >= 4)


def _is_period_number(t: str, m: re.Match) -> bool:
    """A year, a day of a month, or a count of months or weeks."""
    if m.group("cur") or m.group("scale") or m.group("pct"):
        return False
    num = m.group("num")
    if re.fullmatch(r"(?:19|20)\d\d", num):
        return True
    if re.match(r"\s*(?:months?|weeks?|days?|years?)\b", t[m.end():], re.I):
        return True
    return bool(re.search(rf"\b{_MONTH}\s+$", t[:m.start()]) or re.search(r"\b(?:tables?|quarter|the)\s+$", t[:m.start()], re.I)
                and len(num) < 3)


def _main_month(t: str) -> Tuple[Optional[int], Optional[int]]:
    """The month the sentence is about: not one it compares with."""
    for m in re.finditer(rf"\b({_MONTH})\b(?:\s+(\d{{4}}))?", t):
        before = t[max(0, m.start() - 60):m.start()]
        if re.search(r"\b(?:than|since|from)\s+(?:(?:in|for)\s+)?$", before, re.I):
            continue                               # "lower than in November 2025": the comparison's month
        if re.search(r"(?:from|than|after|following|since)\b[^,;.]*$", before, re.I) \
                and not re.search(r"\b(?:in|for)\s*$", before, re.I):
            continue
        if re.search(r"(?:after (?:rising|falling)|following|from \$?[\d.,]+[^,;]*)\b[^,;]*\bin\s*$", before, re.I):
            continue
        return _MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)) if m.group(2) else None
    return None, None


def _month_back(month: Optional[int], n: int) -> Optional[int]:
    return None if month is None else (month - n - 1) % 12 + 1


def _year_for(month: Optional[int], main: Optional[int], year: Optional[int]) -> Optional[int]:
    """The year of a month compared with the main one: an earlier month, so
    December beside January is the year before."""
    if year is None or month is None or main is None:
        return year
    return year - 1 if month > main else year


def _fraction(s: str) -> float:
    m = re.fullmatch(r"(\d+)[- ](\d)/(\d)", s)
    return int(m.group(1)) + int(m.group(2)) / int(m.group(3)) if m else float(s)


def _points_move(measure: Measure, m, lead: str, tail: str, month, year, yoy: bool, mom: bool,
                 words: str) -> Optional[Figure]:
    """"slipped 0.1 percentage point", "0.5 point lower than in November
    2025": a rate's move, in points. None when it does not say since when."""
    than = re.match(rf"\s*(higher|lower)\s+than\s+(?:(?:in|for)\s+)?(?:({_MONTH})(?:\s+(\d{{4}}))?|a year)", tail)
    verbs = list(_VERB_RE.finditer(lead))
    against = None
    if than:
        sign = -1 if than.group(1) == "lower" else 1
        if than.group(3):
            against = date(int(than.group(3)), _MONTHS.index(than.group(2).lower()) + 1, 1)
            form = "pp"
        elif than.group(2):
            return None                       # "than in August": of which year, and from when
        else:
            form = "pp_y"
    elif verbs:
        sign = -1 if verbs[-1].group("down") else 1
        if not (month or mom or yoy or re.match(r"\s*to\b", tail)):     # "slipped 0.1 point to 61.8%"
            return None
        form = "pp_y" if yoy and not mom else "pp"
    else:
        return None
    value, precision = _number(m)
    return Figure(measure, form, sign * value, precision, month, year, words=words, against=against)


def read(text: str) -> Reading:
    """The figures a sentence states of the series above."""
    t = _canonical(text)
    out = Reading()
    if _UNSURE_RE.search(t):
        return out
    place = resolve_geography(t)
    if place is not None and place.level != "nation":
        return out

    fed = _FED_RE.search(t)
    if fed:
        month, year = _main_month(t)
        for form, sid, raw in (("lower", "DFEDTARL", fed.group(1)), ("upper", "DFEDTARU", fed.group(2))):
            measure = Measure(f"fed_{form}", f"Federal funds target range, {form} limit", "Federal Reserve",
                              level=sid, family=PERCENT)
            out.figures.append(Figure(measure, form, _fraction(raw), 0.01, month, year, words=raw + " percent"))
        return out

    mentions = _mentions(t)
    if not any(m for _, _, m in mentions):
        return out
    figures = [m for m in _FIG_RE.finditer(t) if not _is_period_number(t, m)
               and not any(a <= m.start() < b for a, b, _ in mentions)]
    if not figures:
        return out

    month, year = _main_month(t)
    bare_year = re.search(r"\b(?:19|20)\d\d\b", re.sub(rf"\b{_MONTH}\s+\d{{4}}\b", " ", t))
    if month is None and bare_year and not re.search(r"\bquarter\b", t, re.I):
        return out                      # "in 2023": a year's figure, which the engine reads itself
    quarter = None
    q = re.search(r"\b(first|second|third|fourth) quarter\b(?:\s+(?:of\s+)?(\d{4}))?", t, re.I)
    if q:
        quarter = _QUARTERS[q.group(1).lower()]
        year = int(q.group(2)) if q.group(2) else year
    # "... than the average monthly gain over the prior 12 months": that span is the average's own.
    yoy = bool(_YOY_RE.search(re.sub(r"\baverage\b[^.;(]*?12 months", " ", t)))
    mom = bool(_MOM_RE.search(t))

    # "Hires and total separations ... 5.4 million and 5.2 million, respectively."
    paired: Dict[int, Measure] = {}
    if "respectively" in t:
        before = [x for x in mentions if x[1] <= figures[0].start() and x[2] is not None]
        if len(before) >= 2 and len(before) == len(figures) \
                and all(re.fullmatch(r"\s*(?:,|and|,\s*and)\s*", t[a[1]:b[0]]) for a, b in zip(before, before[1:])):
            paired = {i: x[2] for i, x in enumerate(before)}

    last: Optional[Tuple[str, int, Measure]] = None      # form and sign of the figure before
    for i, m in enumerate(figures):
        words = m.group(0).strip()
        if i in paired:
            measure, mention_end = paired[i], 0
        else:
            prior = [x for x in mentions if x[1] <= m.start()]
            if not prior:
                out.unread.append(words)
                continue
            _, mention_end, measure = prior[-1]
        points = (m.group("pct") or "").strip().startswith("percentage")
        if measure is None or (points and not (measure.rate or measure.family == PERCENT)):
            out.unread.append(words)
            last = None
            continue

        start = max(mention_end, figures[i - 1].end() if i else 0)
        lead = t[start:m.start()]
        tail = t[m.end():figures[i + 1].start() if i + 1 < len(figures) else len(t)]
        if re.search(r"\baverage\b", lead, re.I) or re.search(r"(?:a year|12 months) (?:earlier|ago), when", t[:m.start()]):
            out.unread.append(words)
            continue

        if points:
            fig = _points_move(measure, m, lead, tail, month, year, yoy, mom, words)
            if fig is None:
                out.unread.append(words)
            else:
                out.figures.append(fig)
            last = None
            continue
        # "edged down from 4.1% to 4.0%": the first figure is the month before's.
        if re.search(r"\bfrom\s*$", lead) and re.fullmatch(r"\s*(?:,\s*)?to\s+", tail) and not yoy \
                and quarter is None and _fits(measure, m):
            form = "rate" if m.group("pct") else "level"
            if (form == "rate") == bool(measure.rate or measure.family == PERCENT):
                before = _month_back(month, 1)
                value, precision = _number(m)
                out.figures.append(Figure(measure, form, value, precision, before,
                                          _year_for(before, month, year), words=words, back=month is None))
                continue

        if quarter is not None and month is None:
            measure = _QUARTERLY.get(measure.key, measure)
        if quarter is not None and not measure.quarterly and month is None:
            out.unread.append(words)          # a quarter's figure of a monthly series
            continue
        is_pct, value, precision = bool(m.group("pct")), *_number(m)
        if (measure.yoy_only and not _INFLATION_LINK_RE.fullmatch(lead)) or (i not in paired and len(lead) > 90):
            out.unread.append(words)
            last = None
            continue
        if re.search(r"\b(?:target|goal)\b", lead, re.I) or re.match(r"\s*(?:inflation )?(?:target|goal)\b", tail) \
                or not _fits(measure, m) or _HEDGE_RE.search(lead) or _PART_RE.search(lead) \
                or _OTHER_UNIT_RE.match(tail) \
                or (not measure.key.startswith("unemployment_") and _DEMOGRAPHIC_RE.search(t[:m.start()])):
            out.unread.append(words)
            last = None
            continue
        verbs = list(_VERB_RE.finditer(lead))
        verb = verbs[-1] if verbs else None
        cue = _LEVEL_CUE_RE.search(lead)
        # "increased at an annual rate of 4.3 percent" is the growth; "rose
        # 8 percent to ..." is a change; "was little changed at 7.7" a level.
        if verb and cue and cue.start() > verb.end() and not re.search(r"rate of", lead, re.I):
            verb = None
        sign = -1 if (verb and verb.group("down")) else 1
        # "$200.5 billion (0.8 percent)": the same change, as a percent.
        paren = bool(is_pct and re.fullmatch(r"\s*\(\s*", lead) and last is not None and last[0] == "change")
        if m.group("sign"):
            sign = -1 if m.group("sign") in "-−" else 1
        fig_month, fig_year, form = None, year, None
        after = re.match(rf"[^\d$;]{{0,60}}?\b(?:in|for)\s+({_MONTH})\b(?:\s+(\d{{4}}))?", tail)
        own = _MONTHS.index(after.group(1).lower()) + 1 if after else None

        than = re.match(rf"\s*(more|less|higher|lower)\s+than\s+(?:the\s+)?({_MONTH})\b", tail)
        below = re.match(rf"\s*\)?\s*(?:\([^)]*\)\s*\*?\s*)?(below|above)\b", tail)
        if than:                                   # "$9.1 billion more than September exports"
            form, sign = "change", -1 if than.group(1) in ("less", "lower") else 1
        elif below:                                # a change against another period's figure
            out.unread.append(words)
            continue
        elif re.search(r"\bfrom\s*$", lead):       # "from $104.5 billion in September"
            if not own:                            # from when? it does not say
                out.unread.append(words)
                continue
            form, sign = "level", 1
            fig_month = own
        elif is_pct:
            noun = re.match(r"\s*(increase|rise|gain|decrease|decline|drop|fall)\b", tail)
            if measure.quarterly:
                form = "growth"
            elif paren:
                form, sign = "mom", last[1]
            elif noun:                              # "following a 0.7 percent increase in October"
                form = "mom"
                sign = -1 if noun.group(1) in ("decrease", "decline", "drop", "fall") else 1
            elif verb or m.group("sign"):
                form = "yoy" if yoy else "mom"
            elif last is not None and last[0] in ("mom", "yoy") and re.fullmatch(r"[^.;]{0,30}?\band\s*", lead):
                form, sign = last[0], last[1]
            elif measure.rate or measure.family == PERCENT or measure.yoy_only:
                form, sign = "rate", 1
        else:
            if m.group("sign") or (verb and not re.search(r"\b(?:to|at)\s*$", lead)):
                form = "change"
            else:
                form, sign = "level", 1

        if form is None:
            out.unread.append(words)
            continue
        if measure.yoy_only:
            # "Inflation was 3.7%" is a 12-month rate. "Inflation rose 0.4%" could be either.
            if form == "rate" or (form in ("mom", "yoy") and yoy):
                form = "yoy"
            else:
                out.unread.append(words)
                continue
        if form == "change" and yoy:
            form = "change_y"                      # "over the year, openings increased by 569,000"
        if form in ("mom", "yoy", "change", "change_y"):
            value *= sign
            if measure.family == "" and form in ("change", "change_y"):       # an index has no dollar change
                out.unread.append(words)
                continue
            # A percent change needs to say over what; "prices rose 3%" does not.
            if form == "mom" and not (month or mom or own or paren):
                out.unread.append(words)
                continue
        elif form == "growth":
            value *= sign
            if quarter is None:
                out.unread.append(words)
                continue

        # Which month.
        if form != "growth" and fig_month is None:
            earlier = re.search(r"\b(?:after|following)\b", lead, re.I)
            if earlier or (last is not None and re.fullmatch(r"[^.;]{0,30}?\band\s*", lead) and own):
                fig_month = own
            elif than:
                fig_month = month
            else:
                fig_month = own or month
            if fig_month != month:
                fig_year = _year_for(fig_month, month, year)
        each = re.match(r"\s*in each of the (?:preceding|previous|prior) (\d+) months", tail)
        if each and month:
            for back in range(1, min(int(each.group(1)), 6) + 1):
                then = _month_back(month, back)
                out.figures.append(Figure(measure, form, value, precision, then,
                                          _year_for(then, month, year), words=words))
            last = (form, sign, measure)
            continue
        out.figures.append(Figure(measure, form, value, precision, fig_month if form != "growth" else None,
                                  fig_year, quarter if form == "growth" else None, words))
        last = (form, sign, measure)
    return out


def reads(text: str) -> bool:
    return bool(read(text).figures)


def monthly_move(text: str) -> bool:
    """"Gasoline prices fell 8.6 percent in November 2026": a move since the
    month before, which the engine would set against the 12-month rate."""
    return not _YOY_RE.search(_canonical(text)) and any(f.form in ("mom", "change", "pp") for f in read(text).figures)


def dated_by_release(text: str) -> bool:
    """Whether the sentence means the latest release though it names no year:
    "up 3.7% from a year ago", "shed 6,000 jobs in November". The engine's own
    fallback for a claim with no year is last year's average, which is the
    wrong figure for these."""
    if re.search(r"\b(?:19|20)\d\d\b", text or "") or not reads(text):
        return False
    t = _canonical(text)
    return bool(_YOY_RE.search(t) or _main_month(t)[0] or re.search(r"\blast month\b", t, re.I))


# ------------------------------------------------------------------ checking

async def _series(sid: str, vintage: Optional[date] = None) -> Dict[date, float]:
    from services.derived import _rows, fred_series
    start = date(datetime.now(timezone.utc).year - 3, 1, 1)
    return dict(await _rows(fred_series(sid), start, vintage=vintage))


def _sid(f: Figure) -> str:
    if f.form == "rate" and f.measure.rate:
        return f.measure.rate
    if f.form == "yoy" and f.measure.nsa:
        return f.measure.nsa
    return f.measure.level


def _shift(d: date, months: int) -> date:
    n = d.year * 12 + d.month - 1 - months
    return date(n // 12, n % 12 + 1, 1)


def _when_of(f: Figure, rows: Dict[date, float], said_on: Optional[date]) -> Optional[date]:
    days = sorted(d for d in rows if said_on is None or d <= said_on)
    if f.form in ("upper", "lower"):
        return days[-1] if days else None
    if f.back and not f.month:
        return days[-2] if len(days) > 1 else None
    if f.quarter:
        month = 3 * f.quarter - 2
        if f.year:
            return date(f.year, month, 1) if date(f.year, month, 1) in rows else None
        return next((d for d in reversed(days) if d.month == month), None)
    if f.month:
        if f.year:
            return date(f.year, f.month, 1) if date(f.year, f.month, 1) in rows else None
        return next((d for d in reversed(days) if d.month == f.month), None)
    return days[-1] if days else None


def _value(f: Figure, rows: Dict[date, float], day: date) -> Optional[float]:
    """The series' figure in the form the claim states it."""
    m = f.measure
    now = rows.get(day)
    if now is None:
        return None
    if f.form == "growth" and not m.family:          # an index: the quarter's change at an annual rate
        before = rows.get(_shift(day, 3))
        return ((now / before) ** 4 - 1) * 100 if before else None
    if f.form in ("rate", "growth", "upper", "lower"):
        return now
    if f.form == "level":
        return now * m.scale * m.sign
    before = rows.get(f.against or _shift(day, 12 if f.form in ("yoy", "change_y", "pp_y") else 1))
    if before is None:
        return None
    if f.form in ("pp", "pp_y"):
        return round(now - before, 4)
    if f.form in ("change", "change_y"):
        return (now - before) * m.scale * m.sign
    return (now / before - 1) * 100 if before else None


def _show(f: Figure, value: float) -> str:
    percent = f.form in ("rate", "mom", "yoy", "growth", "upper", "lower")
    signed = "+" if value > 0 and f.form in ("change", "change_y", "mom", "yoy") else ""
    if percent:
        decimals = 2 if f.form in ("upper", "lower") else 1
        return f"{signed}{value:.{decimals}f}%"
    if f.form in ("pp", "pp_y"):
        return f"{'+' if value > 0 else ''}{value:.1f} points"
    size = abs(value)
    if f.measure.family == USD:
        for cut, word in ((1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
            if size >= cut:
                return f"{signed if value > 0 else '-' if value < 0 else ''}${size / cut:,.{2 if cut == 1e12 else 1}f} {word}"
        return f"{'-' if value < 0 else signed}${size:,.0f}"
    return f"{signed}{value:,.0f}"


def _label_of(f: Figure, day: date) -> str:
    if f.quarter:
        return f"Q{(day.month - 1) // 3 + 1} {day.year}"
    if f.form in ("upper", "lower"):
        return f"{_MONTHS[day.month - 1].title()} {day.day}, {day.year}"
    return f"{_MONTHS[day.month - 1].title()} {day.year}"


_FORM_WORDS = {"mom": ", change from the month before", "yoy": ", change from a year earlier",
               "change": ", change from the month before", "change_y": ", change from a year earlier",
               "rate": ", rate", "pp": ", move in percentage points",
               "pp_y": ", move in percentage points from a year earlier"}


def _datapoint(f: Figure, value: float, day: date) -> Datapoint:
    sid, m = _sid(f), f.measure
    kind = QUARTERLY if f.quarter else POINT_IN_TIME if f.form in ("upper", "lower") else MONTHLY
    percent = f.form in ("rate", "mom", "yoy", "growth", "upper", "lower", "pp", "pp_y")
    family = PERCENT if percent else m.family if m.family in (USD, JOBS, PERSONS) else PERSONS
    label = m.label + ("" if f.form == "rate" and not m.rate else _FORM_WORDS.get(f.form, ""))
    shown = _show(f, value)
    return Datapoint(
        quantity=Quantity(magnitude=round(value, 4), family=family, raw=shown), metric=m.key, label=label,
        observed=Period(year=day.year, kind=kind, month=day.month if kind == MONTHLY else None,
                        quarter=(day.month - 1) // 3 + 1 if f.quarter else None, basis=""),
        geography=Geography.national(), source="FRED", source_url=f"https://fred.stlouisfed.org/series/{sid}",
        series_id=sid, raw_value=shown,
        extra={"original_source": _AGENCY[m.publisher], "publisher_short": m.publisher, "display": shown,
               "excerpt": make_excerpt([ex_row(f"{_label_of(f, day)} · {label}", shown, cited=True)],
                                       units="")},
    )


def _judge(f: Figure, actual: float) -> str:
    """"match", "near" or "off", at the precision the claim was written."""
    gap, p = abs(actual - f.value), f.precision
    if gap <= p / 2 + max(abs(f.value), 1) * 1e-9:
        return "match"
    same_way = f.value == 0 or actual == 0 or (actual > 0) == (f.value > 0)
    # A change worked out from two published levels can differ from the
    # agency's own by one of the series' last digits (BEA: $0.1 billion).
    if f.form in ("change", "change_y") and gap <= p / 2 + f.measure.scale * (0.1 if f.measure.scale == 1e9 else 1) + 1e-6:
        return "match"
    levelish = f.form in ("level", "change", "change_y")
    if same_way and (gap <= 1.5 * p + 1e-9 or (levelish and gap <= abs(actual) * 0.005)):
        return "near"
    return "off"


async def _first_published(f: Figure, day: date) -> Optional[float]:
    """The figure as the agency first put it out, when it has been revised."""
    from services.derived import first_release, fred_series
    got = await first_release(fred_series(_sid(f)), day)
    if got is None:
        return None
    return _value(f, await _series(_sid(f), vintage=got[1]), day)


async def check(text: str, said_on: Optional[date] = None) -> Optional[Verdict]:
    """A verdict on the figures the sentence states, or None when it reads
    none of them or no series answered. Never raises."""
    try:
        reading = read(text)
        if not reading.figures:
            return None
        said, caveats, points, results = [], [], [], []
        for f in reading.figures:
            rows = await _series(_sid(f))
            day = _when_of(f, rows, said_on)
            actual = _value(f, rows, day) if day else None
            if actual is None:
                reading.unread.append(f.words)
                continue
            outcome = _judge(f, actual)
            when = _label_of(f, day)
            if outcome != "match":
                first = await _first_published(f, day)
                if first is not None and _judge(f, first) == "match":
                    caveats.append(f"{f.measure.label}, {when}: the claim matches the figure as first published "
                                   f"({_show(f, first)}); it has since been revised to {_show(f, actual)}.")
                    outcome = "match"
            # "from X" rests on our guess of the span, so it can't contradict.
            stated = not f.back and (f.year is not None or f.form in ("upper", "lower"))
            results.append(outcome if outcome == "match" or stated else "unsure")
            dp = _datapoint(f, actual, day)
            dp.extra["claimed"] = _show(f, f.value)    # one comparison row per figure
            dp.extra["verdict"] = {"match": SUPPORTED, "near": MOSTLY_ACCURATE, "off": CONTRADICTED,
                                   "unsure": NO_VERDICT}[results[-1]]
            points.append(dp)
            said.append((outcome, f"{dp.label} was {_show(f, actual)} in {when}", _show(f, f.value)))
        if not points:
            return None

        wrong = [s for o, s in zip(results, said) if o == "off"]
        unsure = [s for o, s in zip(results, said) if o == "unsure"]
        near = [s for o, s in zip(results, said) if o == "near"]
        matched = [s for o, s in zip(results, said) if o == "match"]
        reason = None
        if wrong:
            verdict = CONTRADICTED
            headline = " ".join(f"{s[1]}, not {s[2]}." for s in wrong)
        elif unsure:
            verdict, reason = NO_VERDICT, "period_not_stated"
            headline = ("The claim doesn't say which year. " +
                        " ".join(f"{s[1]}, not {s[2]}." for s in unsure) + " It may be about another period.")
        elif near and not reading.unread:
            verdict = MOSTLY_ACCURATE
            headline = " ".join(f"{s[1]}; the claim says {s[2]}." for s in near)
        elif reading.unread:        # what matched says nothing about the rest
            verdict, reason = NO_VERDICT, PARTLY_CHECKED
            headline = (" ".join(f"{s[1]}, as claimed." for s in matched[:4]) + " Not checked: "
                        + ", ".join(f"“{w}”" for w in dict.fromkeys(reading.unread)) + ".")
        else:
            verdict = SUPPORTED
            headline = ("; ".join(s[1] for s in matched[:4]) + f"{'; …' if len(matched) > 4 else ''}. "
                        + ("The figure matches." if len(matched) == 1 else f"All {len(matched)} figures match."))
        if any(f.year is None and f.form not in ("upper", "lower") for f in reading.figures) and verdict != NO_VERDICT:
            caveats.append("The claim doesn't name the year, so the latest release for that period was used.")
        if reading.unread and reason != PARTLY_CHECKED:
            caveats.append("Not checked: " + ", ".join(f"“{w}”" for w in dict.fromkeys(reading.unread)) + ".")
        return Verdict(verdict=verdict, confidence=LOW if verdict == NO_VERDICT else MEDIUM if caveats else HIGH,
                       headline=headline, reason=reason,
                       claimed_display=", ".join(_show(f, f.value) for f in reading.figures[:4]),
                       official_display=", ".join(p.quantity.raw for p in points[:4]),
                       evidence=points, caveats=caveats)
    except Exception:  # noqa: BLE001 — the engine's own answer stands
        logger.exception("Release check failed for %r", (text or "")[:100])
        return None
