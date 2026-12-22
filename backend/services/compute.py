"""The claim language: what public claims actually assert, worked out exactly.

Most claims people repeat are not "the figure for 2023 was X". They compare
two dates, call something a record, rank a state, or say a line was crossed.
Each such assertion is one Part, and each kind of Part is judged by
arithmetic over an agency's whole published series:

    value     "unemployment was 3.4% in April 2023"
    compare   "the U.S. pumped less crude in 2023 than in 2019"
              "murders jumped by more than a quarter in 2020"
              "Japan's economy was bigger than Germany's"
    record    "the poverty rate was the lowest on record in 2019"
              "the biggest one-year jump on record"
    first     "for the first time since 1952, exports exceeded imports"
    ever      "gas never averaged $5"
    crossed   "the debt passed $38 trillion in October 2025"
    streak    "violent crime fell for a second straight year"
    rank      "Phoenix is the fifth-largest city"
    count     "every state but three gained people"

A Part never carries a figure of its own except one copied from the claim.
The answer to each is True, False or unknown; a claim of several parts is
false if any part is false, true only if every part is true, and otherwise
unknown (claims/logic.py). Nothing here calls a model.
"""
import asyncio
import re
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from claims import coverage, logic
from claims.verdict import (CONTRADICTED, HIGH, MEDIUM, MOSTLY_ACCURATE, NO_VALUE_IN_CLAIM, NO_VERDICT, SUPPORTED, Verdict, _is_near_miss,
                            _satisfies_comparator)
from evidence.datapoint import (ANNUAL, FISCAL_YEAR, MONTHLY, POINT_IN_TIME, QUARTERLY, Datapoint, Geography, Period)
from evidence.excerpt import make as make_excerpt, row as ex_row
from evidence.sources import whole
from evidence.units import INDEX, JOBS, PERCENT, PERSONS, UNKNOWN, USD, Quantity, humanize, parse_quantity
from services import charts, derived

Rows = List[Tuple[date, float]]
OPS = ("value", "compare", "record", "first", "ever", "crossed", "streak", "rank", "count")
_MONTHS = derived._MONTHS


# ------------------------------------------------------------------ the measures

@dataclass(frozen=True)
class Measure:
    noun: str                                  # "the unemployment rate", as a sentence uses it
    title: str                                 # as the agency titles it
    load: Callable[[str], Awaitable[Rows]]     # rows for a place ("" is the United States)
    freq: str                                  # D W M Q A
    family: str
    pub: Tuple[str, str]                       # (full name, short name)
    source: str
    url: str
    units: str = ""
    fmt: Optional[Callable[[float], str]] = None
    year: str = "mean"                         # what one year's figure is: "mean" of its periods or the "end" one
    fiscal: bool = False
    plural: bool = False
    places: str = ""                           # "states", "cities", "countries": the places it has besides the U.S.
    margin: float = 0.0                        # differences smaller than this share are not called either way
    note: str = ""                             # what the reader should know about the series
    points: bool = False                       # a difference is in percentage points
    gaps: bool = False                         # years are missing inside it, so it holds no record or streak
    whole_numbers: bool = False                # a difference is a count ("two seats")
    national: bool = True
    before: str = ""                           # "high", "low" or "both": years before the series begins passed what is in it
    official: bool = True                      # the agency's own record begins where this series does
    revised: Tuple[float, float] = (0.0, 0.0)  # how far a month's and a year's change is commonly revised, as a share of the level
    restated: float = 0.0                      # how far a published figure is commonly restated, in its own units

    def show(self, v: float) -> str:
        return self.fmt(v) if self.fmt else humanize(v, self.family)


_BLS, _BEA = derived._BLS, derived._BEA
_FED = ("Board of Governors of the Federal Reserve System", "The Federal Reserve")
_EIA = ("U.S. Energy Information Administration", "EIA")
_TREASURY = ("U.S. Department of the Treasury", "Treasury")
_CENSUS = ("U.S. Census Bureau", "Census")
_CDC = ("CDC, National Center for Health Statistics", "CDC")
_FBI = ("Federal Bureau of Investigation", "The FBI")
_WB = ("World Bank", "World Bank")
_OMB = ("U.S. Office of Management and Budget", "OMB")


def _fred(sid: str, scale: float = 1.0, yoy: bool = False, state: str = ""):
    """Rows of a FRED series; `state` is the pattern of its state version."""
    async def load(place: str) -> Rows:
        use = sid
        if place:
            from claims.geography import USPS
            code = next((k for k, name in USPS.items() if name == place.lower()), "")
            if not state or not code:
                return []
            use = state.format(code)
        rows = await derived._rows(derived.Series(use, "M", INDEX, sid, _BLS, ""))
        if yoy:
            by = dict(rows)
            rows = [(d, round((v / by[p] - 1) * 100, 1)) for d, v in rows
                    if (p := date(d.year - 1, d.month, 1)) in by and by[p]]
        return [(d, v * scale) for d, v in rows]
    return load


def _national(fn, *args):
    async def load(place: str) -> Rows:
        return [] if place else await fn(*args)
    return load


def _eia_level(msn: str, scale: float = 1.0):
    async def load(place: str) -> Rows:
        return [] if place else [(d, v * scale) for d, v in await whole.eia_total(msn)]
    return load


def _eia_share(*msns: str):
    async def load(place: str) -> Rows:
        if place:
            return []
        total, *parts = (dict(r) for r in await asyncio.gather(*(whole.eia_total(m) for m in ("ELETPUS", *msns))))
        return [(d, round(100 * sum(p[d] for p in parts) / t, 1)) for d, t in sorted(total.items())
                if t and all(d in p for p in parts)]
    return load


def _by_year(name: str, *args):
    """A {year: figure} from evidence/sources/cdc.py, for the nation."""
    async def load(place: str) -> Rows:
        from evidence.sources import cdc
        return [] if place else whole._years(sorted((await getattr(cdc, name)(*args)).items()))
    return load


async def _life_expectancy(place: str) -> Rows:
    """CDC's own figures, final ones where its yearly report gives them."""
    if place:
        return []
    from evidence.sources import cdc
    got = await cdc.national_life_expectancy()
    return whole._years(sorted(got.items()))


def _deaths(cause: str, noun: str) -> Measure:
    from evidence.sources import cdc
    return Measure(noun, f"Deaths, by underlying cause: {noun.replace('deaths from ', '')}", _by_year("cause_series", cause),
                   "A", UNKNOWN, _CDC, "CDC", cdc.brief(548), units="deaths", fmt=lambda v: f"{v:,.0f}", year="end",
                   plural=True, gaps=True, note="Final counts, except 2020 and 2021, which are sums of monthly counts. "
                                                "2018 and 2019 are not in this table.")


def _fbi_rows(offense: str, what: str):
    async def load(place: str) -> Rows:
        from claims.geography import USPS
        code = next((k for k, name in USPS.items() if name == place.lower()), "") if place else ""
        if place and not code:
            return []
        got = await whole.fbi(offense, code, place or "United States")
        # A year agencies covering a fifth of the country did not report (2021) is not comparable.
        return [(date(int(y["year"]), 1, 1), y[what]) for y in got if (y.get("coverage") or 0) >= 85]
    return load


def _decennial(slot: int):
    async def load(place: str) -> Rows:
        got = (await whole.apportionment()).get(place or "United States") or {}
        return [(date(int(y), 1, 1), v[slot]) for y, v in sorted(got.items()) if v[slot] is not None]
    return load


async def _city(place: str) -> Rows:
    got = (await whole.city_census()).get(place) or {}
    return [(date(int(y), 1, 1), v) for y, v in sorted(got.items())]


def _world(code: str):
    async def load(place: str) -> Rows:
        from evidence.sources import worldbank
        got = await worldbank.indicator(place or "USA", code)
        return sorted((date(o["year"], 1, 1), o["value"]) for o in got)
    return load


def _fred_url(sid: str) -> str:
    return f"https://fred.stlouisfed.org/series/{sid}"


def _f(sid, noun, title, freq, family, pub, *, scale=1.0, yoy=False, state="", **kw) -> Measure:
    return Measure(noun, title, _fred(sid, scale, yoy, state), freq, family, pub, "FRED", _fred_url(sid), **kw)


def _pct(places: int = 1):
    return lambda v: f"{v:.{places}f}%"


def _usd(places: int = 2):
    return lambda v: f"{'-' if v < 0 else ''}${abs(v):,.{places}f}"


def _rate(sid, noun, title, pub=_BLS, freq="M", places=1, **kw) -> Measure:
    return _f(sid, noun, title, freq, PERCENT, pub, fmt=_pct(places), points=True, **kw)


def _price(sid, noun, title, pub=_BLS, freq="M", places=2, **kw) -> Measure:
    return _f(sid, noun, title, freq, USD, pub, fmt=_usd(places), **kw)


def _jobs(sid, noun, title) -> Measure:
    return _f(sid, noun, title, "M", JOBS, _BLS, scale=1e3, year="end", plural=True)


def _index(sid, noun, title) -> Measure:
    return _f(sid, noun, title, "M", INDEX, _BLS, fmt=lambda v: f"{v:,.1f}", plural=True, units="index, 1982-84=100")


def _crime(offense, noun, title, per: bool) -> Measure:
    from evidence.sources.fbi_crime import PAGE
    return Measure(noun, title, _fbi_rows(offense, "rate" if per else "count"), "A", UNKNOWN, _FBI, "FBI", PAGE,
                   units="per 100,000 people" if per else "offenses reported",
                   fmt=(lambda v: f"{v:,.1f} per 100,000 people") if per else (lambda v: f"{v:,.0f}"),
                   year="end", plural=not per, places="states", margin=0.02,
                   note="These are the offenses police agencies reported. The FBI's national estimates, which adjust for "
                        "agencies that did not report, can differ by a point or two. 2021 is left out: too few reported.")


def _energy(msn, noun, title, units, fmt, scale=1.0, **kw) -> Measure:
    return Measure(noun, title, _eia_level(msn, scale), "A", UNKNOWN, _EIA, "EIA", whole.EIA_PAGE, units=units, fmt=fmt,
                   year="end", **kw)


def _power(noun, title, *msns) -> Measure:
    return Measure(noun, title, _eia_share(*msns), "A", PERCENT, _EIA, "EIA", whole.EIA_PAGE,
                   units="percent of net generation, all sectors", fmt=_pct(1), year="end", points=True)


def _country(code, noun, title, family, fmt=None, points=False) -> Measure:
    return Measure(noun, title, _world(code), "A", family, _WB, "World Bank",
                   f"https://data.worldbank.org/indicator/{code}", fmt=fmt, year="end", places="countries", points=points)


_FISCAL = dict(fiscal=True, year="end")

MEASURES: Dict[str, Measure] = {
    # work
    "unemployment_rate": replace(_rate("UNRATE", "the unemployment rate", "Unemployment rate", state="{0}UR"), places="states"),
    "black_unemployment_rate": _rate("LNS14000006", "the Black unemployment rate", "Unemployment rate, Black or African American"),
    "hispanic_unemployment_rate": _rate("LNS14000009", "the Hispanic unemployment rate", "Unemployment rate, Hispanic or Latino"),
    "white_unemployment_rate": _rate("LNS14000003", "the white unemployment rate", "Unemployment rate, White"),
    "asian_unemployment_rate": _rate("LNU04032183", "the Asian unemployment rate", "Unemployment rate, Asian"),
    "women_unemployment_rate": _rate("LNS14000002", "the unemployment rate for women", "Unemployment rate, women"),
    "men_unemployment_rate": _rate("LNS14000001", "the unemployment rate for men", "Unemployment rate, men"),
    "teen_unemployment_rate": _rate("LNS14000012", "the teen unemployment rate", "Unemployment rate, 16 to 19 years"),
    "jobs": _jobs("PAYEMS", "payroll jobs", "Total nonfarm payroll employment"),
    "manufacturing_jobs": _jobs("MANEMP", "manufacturing jobs", "Employment, manufacturing"),
    "construction_jobs": _jobs("USCONS", "construction jobs", "Employment, construction"),
    "government_jobs": _jobs("USGOVT", "government jobs", "Employment, all government"),
    "federal_jobs": _jobs("CES9091000001", "federal government jobs", "Employment, federal government"),
    "health_care_jobs": _jobs("CES6562000101", "health care jobs", "Employment, health care"),
    "labor_force_participation": _rate("CIVPART", "the labor force participation rate", "Labor force participation rate"),
    "women_participation": _rate("LNS11300002", "the labor force participation rate for women", "Labor force participation rate, women"),
    "men_participation": _rate("LNS11300001", "the labor force participation rate for men", "Labor force participation rate, men"),
    "black_participation": _rate("LNS11300006", "the Black labor force participation rate",
                                 "Labor force participation rate, Black or African American"),
    "hispanic_participation": _rate("LNS11300009", "the Hispanic labor force participation rate",
                                    "Labor force participation rate, Hispanic or Latino"),
    "underemployment_rate": _rate("U6RATE", "the U-6 underemployment rate", "Unemployed, underemployed and discouraged workers (U-6)"),
    "college_unemployment_rate": _rate("LNS14027662", "the unemployment rate for college graduates",
                                       "Unemployment rate, bachelor's degree and higher, 25 years and over"),
    "no_diploma_unemployment_rate": _rate("LNS14027659", "the unemployment rate for people without a high school diploma",
                                          "Unemployment rate, less than a high school diploma, 25 years and over"),
    "long_term_unemployed_share": _rate("LNS13025703", "the share of the unemployed out of work 27 weeks or more",
                                        "Unemployed 27 weeks and over, percent of the unemployed"),
    "multiple_job_holders": _f("LNS12026619", "people holding more than one job", "Multiple jobholders", "M", PERSONS, _BLS,
                               scale=1e3, plural=True),
    "part_time_for_economic_reasons": _f("LNS12032194", "people working part time who want full-time work",
                                         "Part time for economic reasons", "M", PERSONS, _BLS, scale=1e3, plural=True),
    "private_jobs": _jobs("USPRIV", "private-sector jobs", "Employment, total private"),
    "leisure_hospitality_jobs": _jobs("USLAH", "leisure and hospitality jobs", "Employment, leisure and hospitality"),
    "mining_oil_gas_jobs": _jobs("CES1021000001", "mining, quarrying and oil and gas jobs",
                                 "Employment, mining, quarrying, and oil and gas extraction"),
    "quits_rate": _rate("JTSQUR", "the quits rate", "Quits rate, total nonfarm"),
    "layoffs": _jobs("JTSLDL", "layoffs and discharges", "Layoffs and discharges, total nonfarm"),
    "productivity_growth": _rate("PRS85006092", "labor productivity growth",
                                 "Nonfarm business labor productivity, percent change, annual rate", freq="Q"),
    "prime_age_participation": _rate("LNS11300060", "the labor force participation rate for ages 25 to 54",
                                     "Labor force participation rate, 25 to 54 years"),
    "employment_population_ratio": _rate("EMRATIO", "the employment-population ratio", "Employment-population ratio"),
    "job_openings": _jobs("JTSJOL", "job openings", "Job openings, total nonfarm"),
    "jobless_claims": _f("ICSA", "new jobless claims", "Initial claims for unemployment insurance", "W", UNKNOWN,
                         ("U.S. Department of Labor", "Labor Department"), fmt=lambda v: f"{v:,.0f}", plural=True),
    "hourly_wages": _price("CES0500000003", "average hourly earnings", "Average hourly earnings, all private employees"),
    "real_weekly_earnings": _f("LES1252881600Q", "median weekly earnings after inflation",
                               "Median usual weekly real earnings, full-time", "Q", USD, _BLS, fmt=_usd(0),
                               units="1982-84 dollars"),
    "minimum_wage": _price("FEDMINNFRWG", "the federal minimum wage", "Federal minimum hourly wage",
                           ("U.S. Department of Labor", "Labor Department")),
    # prices
    "inflation": _rate("CPIAUCNS", "inflation", "Inflation (CPI-U, change from a year earlier)", yoy=True),
    "core_inflation": _rate("CPILFENS", "core inflation", "Core inflation (CPI-U less food and energy)", yoy=True),
    "pce_inflation": _rate("PCEPI", "PCE inflation", "PCE price index, change from a year earlier", _BEA, yoy=True),
    "core_pce_inflation": _rate("PCEPILFE", "core PCE inflation",
                                "PCE price index less food and energy, change from a year earlier", _BEA, yoy=True),
    "food_inflation": _rate("CPIUFDNS", "food inflation", "Food prices (CPI-U, change from a year earlier)", yoy=True),
    "consumer_prices": _index("CPIAUCNS", "consumer prices", "Consumer Price Index (CPI-U)"),
    "grocery_prices": _index("CUUR0000SAF11", "grocery prices", "Food at home (CPI-U)"),
    "restaurant_prices": _index("CUUR0000SEFV", "restaurant prices", "Food away from home (CPI-U)"),
    "rent": _index("CUUR0000SEHA", "rents", "Rent of primary residence (CPI-U)"),
    "used_car_prices": _index("CUUR0000SETA02", "used car prices", "Used cars and trucks (CPI-U)"),
    "gas_price": _price("GASREGW", "the average price of a gallon of regular gas", "U.S. regular gasoline price, weekly",
                        _EIA, "W", 3),
    "diesel_price": _price("GASDESW", "the average price of a gallon of diesel", "U.S. diesel price, weekly", _EIA, "W", 3),
    "oil_price": _price("DCOILWTICO", "the price of a barrel of U.S. crude oil", "Crude oil price, West Texas Intermediate",
                        _EIA, "D"),
    "egg_price": _price("APU0000708111", "the price of a dozen eggs", "Average price, dozen grade A large eggs", places=3),
    "milk_price": _price("APU0000709112", "the price of a gallon of milk", "Average price, gallon of whole milk", places=3),
    "ground_beef_price": _price("APU0000703112", "the price of a pound of ground beef", "Average price, pound of ground beef",
                                places=3),
    "chicken_price": _price("APU0000706111", "the price of a pound of whole chicken", "Average price, pound of whole chicken", places=3),
    "bread_price": _price("APU0000702111", "the price of a pound of white bread", "Average price, pound of white bread", places=3),
    "bacon_price": _price("APU0000704111", "the price of a pound of bacon", "Average price, pound of sliced bacon", places=3),
    "chicken_breast_price": _price("APU0000FF1101", "the price of a pound of boneless chicken breast",
                                   "Average price, pound of boneless chicken breast", places=3),
    "sugar_price": _price("APU0000715211", "the price of a pound of sugar", "Average price, pound of white sugar", places=3),
    "banana_price": _price("APU0000711211", "the price of a pound of bananas", "Average price, pound of bananas", places=3),
    "new_car_prices": _index("CUSR0000SETA01", "new car prices", "New vehicles (CPI-U)"),
    "car_repair_prices": _index("CUUR0000SETD", "car maintenance and repair prices", "Motor vehicle maintenance and repair (CPI-U)"),
    "coffee_price": _price("APU0000717311", "the price of a pound of coffee", "Average price, pound of ground coffee", places=3),
    "electricity_price": _price("APU000072610", "the price of a kilowatt-hour of electricity",
                                "Average price, kilowatt-hour of electricity", places=3),
    # the economy
    "real_gdp_growth": _rate("A191RL1A225NBEA", "real GDP growth", "Real GDP, percent change from the year before", _BEA, "A"),
    "quarterly_gdp_growth": _rate("A191RL1Q225SBEA", "real GDP growth", "Real GDP, percent change, annual rate", _BEA, "Q"),
    "gdp": _f("GDPA", "GDP", "Gross domestic product", "A", USD, _BEA, scale=1e9),
    "trade_deficit": _f("BOPGSTB", "the trade deficit", "Trade deficit, goods and services", "M", USD,
                        ("U.S. Census Bureau and Bureau of Economic Analysis", "BEA"), scale=-1e6, year="sum"),
    "exports": _f("EXPGS", "exports", "Exports of goods and services, annual rate", "Q", USD, _BEA, scale=1e9, plural=True),
    "imports": _f("IMPGS", "imports", "Imports of goods and services, annual rate", "Q", USD, _BEA, scale=1e9, plural=True),
    "imports_from_china": _f("IMPCH", "goods imports from China", "U.S. imports of goods from China", "M", USD, _CENSUS, scale=1e6,
                             year="sum", plural=True),
    "exports_to_china": _f("EXPCH", "goods exports to China", "U.S. exports of goods to China", "M", USD, _CENSUS, scale=1e6,
                           year="sum", plural=True),
    "corporate_profits": _f("CP", "corporate profits after tax", "Corporate profits after tax, annual rate", "Q", USD, _BEA,
                            scale=1e9, plural=True),
    "gdp_per_person": _f("A939RC0A052NBEA", "GDP per person", "Gross domestic product per capita", "A", USD, _BEA, fmt=_usd(0)),
    "industrial_production": _f("INDPRO", "industrial production", "Industrial production index", "M", INDEX, _FED,
                                fmt=lambda v: f"{v:,.1f}", units="index, 2017=100"),
    "retail_sales": _f("RSAFS", "retail sales", "Advance retail and food services sales", "M", USD, _CENSUS, scale=1e6, year="sum",
                       plural=True),
    "credit_card_debt": _f("REVOLSL", "credit card and other revolving debt", "Revolving consumer credit outstanding", "M", USD, _FED,
                           scale=1e6, year="end"),
    "consumer_debt": _f("TOTALSL", "consumer credit", "Consumer credit outstanding, without mortgages", "M", USD, _FED, scale=1e6,
                        year="end"),
    "treasury_10_year_yield": _rate("DGS10", "the 10-year Treasury yield", "10-year Treasury yield", _FED, "D", 2),
    "treasury_30_year_yield": _rate("DGS30", "the 30-year Treasury yield", "30-year Treasury yield", _FED, "D", 2),
    "mortgage_rate_15_year": _rate("MORTGAGE15US", "the 15-year mortgage rate", "15-year fixed-rate mortgage average",
                                   ("Freddie Mac", "Freddie Mac"), "W", 2),
    "money_supply": _f("M2SL", "the M2 money supply", "M2 money stock", "M", USD, _FED, scale=1e9, year="end"),
    "fed_balance_sheet": _f("WALCL", "the Federal Reserve's balance sheet", "Federal Reserve total assets", "W", USD, _FED, scale=1e6,
                            year="end"),
    "savings_rate": _rate("PSAVERT", "the personal saving rate", "Personal saving rate", _BEA),
    "mortgage_rate": _rate("MORTGAGE30US", "the 30-year mortgage rate", "30-year fixed-rate mortgage average",
                           ("Freddie Mac", "Freddie Mac"), "W", 2),
    "fed_funds_rate": _rate("FEDFUNDS", "the federal funds rate", "Federal funds effective rate", _FED, places=2),
    "home_price": _f("MSPUS", "the median price of a new home", "Median sales price of new houses sold", "Q", USD, _CENSUS,
                     fmt=_usd(0)),
    "homeownership_rate": _rate("RHORUSQ156N", "the homeownership rate", "Homeownership rate", _CENSUS, "Q"),
    "rental_vacancy_rate": _rate("RRVRUSQ156N", "the rental vacancy rate", "Rental vacancy rate", _CENSUS, "Q"),
    "new_home_sales": _f("HSN1F", "new home sales", "New single-family houses sold, annual rate", "M", UNKNOWN, _CENSUS, scale=1e3,
                         fmt=lambda v: f"{v:,.0f}", plural=True),
    "building_permits": _f("PERMIT", "housing permits", "New housing units authorized by permits, annual rate", "M", UNKNOWN, _CENSUS,
                           scale=1e3, fmt=lambda v: f"{v:,.0f}", plural=True),
    "vehicle_sales": _f("TOTALSA", "car and truck sales", "Total vehicle sales, annual rate", "M", UNKNOWN, _BEA, scale=1e6,
                        fmt=lambda v: f"{v / 1e6:.1f} million", plural=True),
    "housing_starts": _f("HOUST", "housing starts", "Housing starts, annual rate", "M", UNKNOWN, _CENSUS, scale=1e3,
                         fmt=lambda v: f"{v:,.0f}", plural=True),
    # the budget
    "deficit": _f("FYFSD", "the federal deficit", "Federal deficit, fiscal year", "A", USD, _TREASURY, scale=-1e6, **_FISCAL),
    "federal_revenue": _f("FYFR", "federal revenue", "Federal receipts, fiscal year", "A", USD, _TREASURY, scale=1e6, **_FISCAL),
    "revenue_share_of_gdp": _rate("FYFRGDA188S", "federal revenue as a share of GDP", "Federal receipts, percent of GDP", _OMB, "A",
                                  **_FISCAL),
    "spending_share_of_gdp": _rate("FYONGDA188S", "federal spending as a share of GDP", "Federal net outlays, percent of GDP", _OMB,
                                   "A", **_FISCAL),
    "federal_spending": _f("FYONET", "federal spending", "Federal net outlays, fiscal year", "A", USD, _TREASURY, scale=1e6,
                           **_FISCAL),
    "interest_on_debt": _f("FYOINT", "federal interest costs", "Federal net interest outlays, fiscal year", "A", USD, _OMB,
                           scale=1e6, **_FISCAL),
    "deficit_share_of_gdp": _rate("FYFSGDA188S", "the federal deficit as a share of GDP", "Federal deficit, percent of GDP",
                                  _OMB, "A", scale=-1.0, **_FISCAL),
    "debt_share_of_gdp": _rate("GFDEGDQ188S", "federal debt as a share of GDP", "Federal debt, percent of GDP",
                               _TREASURY, "Q", year="end"),
    "national_debt": Measure("the national debt", "Total public debt outstanding", _national(whole.debt_daily), "D", USD,
                             _TREASURY, "TREASURY", whole.DEBT_PAGE, year="end",
                             fmt=lambda v: f"${v / 1e12:,.2f} trillion",
                             note="Treasury's daily record begins in April 1993."),
    # income, poverty, coverage
    "real_median_household_income": _f("MEHOINUSA672N", "median household income after inflation",
                                       "Real median household income", "A", USD, _CENSUS, fmt=_usd(0),
                                       units="inflation-adjusted dollars",
                                       note="Restated each year in the newest year's dollars, so older reports show other "
                                            "amounts for the same year."),
    "median_household_income": _f("MEHOINUSA646N", "median household income", "Median household income, dollars of the year",
                                  "A", USD, _CENSUS, fmt=_usd(0)),
    "poverty_rate": Measure("the official poverty rate", "Official poverty rate (CPS ASEC)", None, "A", PERCENT, _CENSUS,
                            "CENSUS", "https://www.census.gov/data/tables/time-series/demo/income-poverty/"
                                      "historical-poverty-people.html", fmt=_pct(1), year="end", points=True),
    "supplemental_poverty_rate": Measure(
        "the supplemental poverty rate", "Supplemental Poverty Measure, all people", _national(whole.spm_poverty), "A", PERCENT,
        _CENSUS, "CENSUS", "https://www.census.gov/topics/income-poverty/supplemental-poverty-measure.html", fmt=_pct(1),
        year="end", points=True, note="This table begins in 2009."),
    "child_supplemental_poverty_rate": Measure(
        "the supplemental poverty rate for children", "Supplemental Poverty Measure, under 18", _national(whole.spm_poverty, True),
        "A", PERCENT, _CENSUS, "CENSUS", "https://www.census.gov/topics/income-poverty/supplemental-poverty-measure.html",
        fmt=_pct(1), year="end", points=True, plural=False, note="This table begins in 2009."),
    "uninsured_rate": Measure(
        "the share of people uninsured all year", "Uninsured for the whole calendar year (CPS ASEC)", _national(whole.uninsured),
        "A", PERCENT, _CENSUS, "CENSUS", "https://www.census.gov/topics/health/health-insurance.html", fmt=_pct(1),
        year="end", points=True, note="This table begins in 2013."),
    # health
    "life_expectancy": Measure("U.S. life expectancy", "Life expectancy at birth", _life_expectancy, "A", UNKNOWN, _CDC, "CDC",
                               "https://www.cdc.gov/nchs/products/databriefs/db548.htm", fmt=lambda v: f"{v:.1f} years",
                               year="end"),
    "births": Measure("births", "Births registered in the United States", _by_year("births"), "A", UNKNOWN, _CDC, "CDC",
                      "https://www.cdc.gov/nchs/products/databriefs/db535.htm", fmt=lambda v: f"{v:,.0f}", year="end",
                      plural=True),
    "heart_disease_deaths": _deaths("heart", "deaths from heart disease"),
    "cancer_deaths": _deaths("cancer", "deaths from cancer"),
    "covid_deaths": _deaths("covid", "deaths from COVID-19"),
    "accident_deaths": _deaths("accidents", "deaths from unintentional injuries"),
    "stroke_deaths": _deaths("stroke", "deaths from stroke"),
    "alzheimers_deaths": _deaths("alzheimers", "deaths from Alzheimer's disease"),
    "diabetes_deaths": _deaths("diabetes", "deaths from diabetes"),
    "infant_mortality": Measure("the infant mortality rate", "Infant deaths per 1,000 live births",
                                _national(whole.infant_mortality), "A", UNKNOWN, _CDC, "CDC",
                                "https://www.cdc.gov/nchs/nvss/deaths.htm", fmt=lambda v: f"{v:.2f} per 1,000 births",
                                year="end"),
    "overdose_deaths": Measure("drug overdose deaths", "Drug overdose deaths by calendar year",
                               _national(whole.overdoses), "A", UNKNOWN, _CDC, "CDC",
                               "https://www.cdc.gov/nchs/nvss/vsrr/drug-overdose-data.htm", fmt=lambda v: f"{v:,.0f}",
                               year="end", plural=True, margin=0.01,
                               note="CDC's final counts; the newest year may still be a provisional count, which usually "
                                    "runs a little higher."),
    "fertility_rate": _f("SPDYNTFRTINUSA", "the U.S. fertility rate", "Births per woman", "A", UNKNOWN, _WB,
                         fmt=lambda v: f"{v:.2f} births per woman", year="end"),
    # crime
    "murders": _crime("HOM", "murders", "Murder and nonnegligent manslaughter, reported", False),
    "murder_rate": _crime("HOM", "the murder rate", "Murder and nonnegligent manslaughter rate", True),
    "violent_crimes": _crime("V", "violent crimes", "Violent crime, reported", False),
    "violent_crime_rate": _crime("V", "the violent crime rate", "Violent crime rate", True),
    "property_crimes": _crime("P", "property crimes", "Property crime, reported", False),
    "property_crime_rate": _crime("P", "the property crime rate", "Property crime rate", True),
    "robberies": _crime("ROB", "robberies", "Robbery, reported", False),
    "aggravated_assaults": _crime("ASS", "aggravated assaults", "Aggravated assault, reported", False),
    "burglaries": _crime("BUR", "burglaries", "Burglary, reported", False),
    "car_thefts": _crime("MVT", "motor vehicle thefts", "Motor vehicle theft, reported", False),
    # energy
    "crude_oil_production": _energy("PAPRPUS", "U.S. crude oil production", "Crude oil production", "barrels per day",
                                    lambda v: f"{v / 1e6:.2f} million barrels a day", 1e3),
    "natural_gas_production": _energy("NGMPPUS", "U.S. natural gas production", "Natural gas marketed production",
                                      "billion cubic feet", lambda v: f"{v / 1e3:,.1f} trillion cubic feet"),
    "coal_production": _energy("CLPRPUS", "U.S. coal production", "Coal production", "short tons",
                               lambda v: f"{v / 1e6:,.0f} million short tons", 1e3),
    "energy_net_exports": _energy("TENIBUS", "U.S. net energy exports", "Total energy exports minus imports",
                                  "trillion Btu, exports minus imports", lambda v: f"{v / 1e3:,.1f} quadrillion Btu", -1.0,
                                  plural=True),
    "petroleum_net_exports": _energy("PANIPUS", "U.S. net petroleum exports", "Petroleum exports minus imports",
                                     "barrels a day, exports minus imports", lambda v: f"{v / 1e6:,.2f} million barrels a day", -1e3,
                                     plural=True),
    "natural_gas_net_exports": _energy("NGNIPUS", "U.S. net natural gas exports", "Natural gas exports minus imports",
                                       "billion cubic feet, exports minus imports", lambda v: f"{v / 1e3:,.1f} trillion cubic feet", -1.0,
                                       plural=True),
    "coal_share_of_electricity": _power("coal's share of electricity", "Electricity from coal", "CLETPUS"),
    "natural_gas_share_of_electricity": _power("natural gas's share of electricity", "Electricity from natural gas", "NGETPUS"),
    "nuclear_share_of_electricity": _power("nuclear's share of electricity", "Electricity from nuclear", "NUETPUS"),
    "wind_share_of_electricity": _power("wind's share of electricity", "Electricity from wind", "WYETPUS"),
    "solar_share_of_electricity": _power("solar's share of electricity", "Electricity from solar", "SOETPUS"),
    "renewables_share_of_electricity": _power(
        "renewables' share of electricity", "Electricity from hydropower, wind, solar, wood, waste and geothermal",
        "HVETPUS", "WYETPUS", "SOETPUS", "WDETPUS", "WSETPUS", "GEETPUS"),
    # people and seats
    "population": _f("B230RC0A052NBEA", "the population", "Resident population, yearly estimate", "A", PERSONS, _CENSUS, scale=1e3,
                     state="{0}POP", places="states", year="end", margin=0.002,
                     note="Yearly estimates; the Census Bureau revises them after each census."),
    "census_population": Measure("the population", "Resident population, decennial census", _decennial(0), "A", PERSONS, _CENSUS,
                                 "CENSUS", "https://www.census.gov/data/tables/time-series/dec/popchange-data-text.html",
                                 fmt=lambda v: f"{v:,.0f}", year="end", places="states",
                                 note="Counted every ten years; this table begins in 1910."),
    "house_seats": Measure("House seats", "Seats in the House of Representatives", _decennial(1), "A", UNKNOWN, _CENSUS,
                           "CENSUS", "https://www.census.gov/data/tables/2020/dec/2020-apportionment-data.html",
                           fmt=lambda v: f"{v:,.0f}", year="end", plural=True, places="states", national=False,
                           whole_numbers=True, note="Set by each census; this table begins in 1910."),
    "city_population": Measure("the population", "City population, decennial census", _city, "A", PERSONS, _CENSUS,
                               "CENSUS", "https://www.census.gov/programs-surveys/decennial-census/data.html",
                               fmt=lambda v: f"{v:,.0f}", year="end", places="cities", national=False,
                               note="This compares the 2000, 2010 and 2020 counts."),
    # countries
    "country_gdp": _country("NY.GDP.MKTP.CD", "GDP in U.S. dollars", "GDP (current US$)", USD),
    "country_gdp_growth": _country("NY.GDP.MKTP.KD.ZG", "real GDP growth", "GDP growth (annual %)", PERCENT, _pct(1), True),
    "country_gdp_per_person": _country("NY.GDP.PCAP.CD", "GDP per person", "GDP per capita (current US$)", USD, _usd(0)),
    "country_population": _country("SP.POP.TOTL", "the population", "Population, total", PERSONS),
    "country_life_expectancy": _country("SP.DYN.LE00.IN", "life expectancy", "Life expectancy at birth", UNKNOWN,
                                        lambda v: f"{v:.1f} years"),
    "country_unemployment": _country("SL.UEM.TOTL.ZS", "the unemployment rate", "Unemployment (modeled ILO estimate)", PERCENT,
                                     _pct(1), True),
    "country_inflation": _country("FP.CPI.TOTL.ZG", "inflation", "Inflation, consumer prices (annual %)", PERCENT, _pct(1), True),
    "country_fertility_rate": _country("SP.DYN.TFRT.IN", "the fertility rate", "Fertility rate, births per woman", UNKNOWN,
                                       lambda v: f"{v:.2f} births per woman"),
    "country_health_spending_share": _country("SH.XPD.CHEX.GD.ZS", "health spending as a share of GDP",
                                              "Health expenditure (% of GDP)", PERCENT, _pct(1), True),
    "country_health_spending_per_person": _country("SH.XPD.CHEX.PC.CD", "health spending per person",
                                                   "Health expenditure per capita (current US$)", USD, _usd(0)),
    "country_military_spending": _country("MS.MIL.XPND.CD", "military spending", "Military expenditure (current US$)", USD),
    "country_military_spending_share": _country("MS.MIL.XPND.GD.ZS", "military spending as a share of GDP",
                                                "Military expenditure (% of GDP)", PERCENT, _pct(1), True),
    "country_co2_emissions": _country("EN.GHG.CO2.MT.CE.AR5", "carbon dioxide emissions", "CO2 emissions, million tonnes", UNKNOWN,
                                      lambda v: f"{v:,.0f} million tonnes"),
    "country_co2_per_person": _country("EN.GHG.CO2.PC.CE.AR5", "carbon dioxide emissions per person", "CO2 emissions per capita, tonnes",
                                       UNKNOWN, lambda v: f"{v:.1f} tonnes per person"),
    "country_infant_mortality": _country("SP.DYN.IMRT.IN", "the infant mortality rate", "Infant deaths per 1,000 births",
                                         UNKNOWN, lambda v: f"{v:.1f} per 1,000 births"),
}


async def _official_poverty(place: str) -> Rows:
    from evidence.sources import census
    if place:
        return []
    got: Dict[int, float] = {}
    for y, v in await census.official_poverty_series():
        got[y] = v                      # 2013 and 2017 were published under two methods: the later stands
    return [(date(y, 1, 1), v) for y, v in sorted(got.items())]


MEASURES["poverty_rate"] = replace(MEASURES["poverty_rate"], load=_official_poverty,
                                   note="The official measure begins in 1959.")

# What came before a series begins: unemployment near 25% in 1933, crime far
# lower in 1960 than in any year this source holds. A "never" or an "ever"
# can be shown false by what a series has, but not true past where it starts.
for _keys, _side, _own in (
        (("unemployment_rate", "white_unemployment_rate", "black_unemployment_rate", "women_unemployment_rate",
          "men_unemployment_rate", "teen_unemployment_rate", "poverty_rate", "fertility_rate", "men_participation",
          "long_term_unemployed_share"), "high", True),
        (("homeownership_rate", "gas_price", "diesel_price", "egg_price", "milk_price", "ground_beef_price", "coffee_price",
          "electricity_price", "hourly_wages", "crude_oil_production", "coal_production", "debt_share_of_gdp", "home_price",
          "women_participation", "chicken_price", "bread_price", "bacon_price", "chicken_breast_price", "sugar_price", "banana_price",
          "new_car_prices", "car_repair_prices", "exports", "imports", "imports_from_china", "exports_to_china", "corporate_profits",
          "retail_sales", "credit_card_debt", "consumer_debt", "money_supply", "fed_balance_sheet", "leisure_hospitality_jobs",
          "rental_vacancy_rate"), "low", True),
        (("hispanic_unemployment_rate", "asian_unemployment_rate", "supplemental_poverty_rate", "child_supplemental_poverty_rate",
          "real_weekly_earnings", "job_openings", "jobless_claims", "health_care_jobs", "country_unemployment", "black_participation",
          "hispanic_participation", "underemployment_rate", "college_unemployment_rate", "no_diploma_unemployment_rate",
          "multiple_job_holders", "part_time_for_economic_reasons", "mining_oil_gas_jobs", "quits_rate", "layoffs",
          "productivity_growth", "pce_inflation", "core_pce_inflation", "treasury_10_year_yield", "treasury_30_year_yield",
          "mortgage_rate_15_year", "new_home_sales", "building_permits", "vehicle_sales", "country_fertility_rate",
          "country_health_spending_share", "country_health_spending_per_person", "country_military_spending",
          "country_military_spending_share", "country_co2_emissions", "country_co2_per_person"), "both", True),
        (("national_debt", "median_household_income", "real_median_household_income", "trade_deficit", "overdose_deaths"), "low", False),
        (("uninsured_rate", "murders", "murder_rate", "violent_crimes", "violent_crime_rate", "property_crimes",
          "property_crime_rate", "robberies", "aggravated_assaults", "burglaries", "car_thefts"), "both", False)):
    for _k in _keys:
        MEASURES[_k] = replace(MEASURES[_k], before=_side, official=_own)
for _k in ("jobs", "manufacturing_jobs", "construction_jobs", "government_jobs", "federal_jobs", "health_care_jobs", "private_jobs",
           "leisure_hospitality_jobs", "mining_oil_gas_jobs"):
    MEASURES[_k] = replace(MEASURES[_k], revised=(0.001, 0.005))
MEASURES["job_openings"] = replace(MEASURES["job_openings"], revised=(0.04, 0.04))
MEASURES["trade_deficit"] = replace(MEASURES["trade_deficit"], revised=(0.05, 0.04))
for _k in ("retail_sales", "exports", "imports", "corporate_profits", "layoffs", "new_home_sales", "building_permits", "vehicle_sales",
           "consumer_debt", "credit_card_debt"):
    MEASURES[_k] = replace(MEASURES[_k], revised=(0.04, 0.04))
MEASURES["productivity_growth"] = replace(MEASURES["productivity_growth"], restated=1.0)
for _k in ("pce_inflation", "core_pce_inflation"):
    MEASURES[_k] = replace(MEASURES[_k], restated=0.2)
MEASURES["quarterly_gdp_growth"] = replace(MEASURES["quarterly_gdp_growth"], restated=0.8)
MEASURES["real_gdp_growth"] = replace(MEASURES["real_gdp_growth"], restated=0.5)

_ON_RECORD = re.compile(r"\brecord(?:s|ed|-\w+)?\b|\bsince (?:data|tracking|counting|measurement)", re.I)


def _unseen(m: Measure, high: bool, text: str) -> bool:
    """Whether years before the series began could undo "never" or "ever"."""
    side = m.before in ("both", "high" if high else "low")
    return side and not (m.official and _ON_RECORD.search(text))


def menu() -> str:
    """The measures as the reader is shown them: id, what it is, how often, for where."""
    often = {"D": "daily", "W": "weekly", "M": "monthly", "Q": "quarterly", "A": "yearly"}
    out = []
    for key, m in MEASURES.items():
        where = {"states": "U.S. and states" if m.national else "states", "cities": "cities",
                 "countries": "countries"}.get(m.places, "U.S.")
        out.append(f"{key}: {m.title}; {'fiscal years' if m.fiscal else often[m.freq]}; {where}")
    return "\n".join(out)


# ------------------------------------------------------------------ periods

@dataclass(frozen=True)
class When:
    start: date
    end: date               # the first day after it
    grain: str              # Y Q M D, or S: a span of years
    name: str = ""          # how a span reads: "the early 1980s"

    def said(self, m: Measure) -> str:
        d = self.start
        if self.grain == "S":
            return self.name
        if self.grain == "Y":
            return f"fiscal year {d.year}" if m.fiscal else str(d.year)
        if self.grain == "Q":
            return f"the {('first', 'second', 'third', 'fourth')[(d.month - 1) // 3]} quarter of {d.year}"
        if self.grain == "M":
            return f"{_MONTHS[d.month - 1]} {d.year}"
        return f"{_MONTHS[d.month - 1]} {d.day}, {d.year}"


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, 1)


_DECADE = re.compile(r"(?:THE )?(?:(EARLY|MID|LATE)[- ])?'?((?:18|19|20)?\d)0'?S")
_THIRD = {"EARLY": (0, 4), "MID": (4, 7), "LATE": (7, 10), None: (0, 10)}


def when(text: str) -> Optional[When]:
    """"2023", "FY2023", "2023-Q3", "2020-04", "2022-06-13", "1950s",
    "early 1980s", or a span of years, "1981-1984"."""
    t = str(text or "").strip().upper()
    m = _DECADE.fullmatch(t)
    if m:
        a, b = _THIRD[m.group(1)]
        tens = m.group(2) if len(m.group(2)) == 3 else ("20" if int(m.group(2)) <= 2 else "19") + m.group(2)
        y = int(tens) * 10                  # "the 80s" are the 1980s
        return When(date(y + a, 1, 1), date(y + b, 1, 1), "S", f"the {(m.group(1) or '').lower()} {y}s".replace("  ", " "))
    m = re.fullmatch(r"((?:18|19|20)\d\d)\s?(?:-|–|/|TO)\s?((?:18|19|20)\d\d)", t)
    if m and int(m.group(1)) < int(m.group(2)):
        a, b = int(m.group(1)), int(m.group(2))
        return When(date(a, 1, 1), date(b + 1, 1, 1), "S", f"{a}–{b}")
    m = re.fullmatch(r"(?:FY\s?)?((?:18|19|20)\d\d)", t)
    if m:
        y = int(m.group(1))
        return When(date(y, 1, 1), date(y + 1, 1, 1), "Y")
    m = re.fullmatch(r"((?:19|20)\d\d)-?Q([1-4])", t)
    if m:
        s = date(int(m.group(1)), 3 * int(m.group(2)) - 2, 1)
        return When(s, _add_months(s, 3), "Q")
    m = re.fullmatch(r"((?:19|20)\d\d)-(\d\d)(?:-(\d\d))?", t)
    if not m:
        return None
    try:
        s = date(int(m.group(1)), int(m.group(2)), int(m.group(3) or 1))
    except ValueError:
        return None
    return When(s, s + timedelta(days=1), "D") if m.group(3) else When(s, _add_months(s, 1), "M")


_AGO = re.compile(r"(?:(?:over|more than|nearly|almost|about|at least|the last|the past)\s+)?(\d{1,3}|an?)\s*(years?|months?|decades?)", re.I)


def ago(text: str) -> Optional[int]:
    """The months in "40 years", "two decades", "a decade"."""
    m = _AGO.fullmatch(digits((text or "").strip()))
    if not m:
        return None
    n = 1 if m.group(1).lower() in ("a", "an") else int(m.group(1))
    return n * {"y": 12, "m": 1, "d": 120}[m.group(2)[0].lower()]


def since_when(text: str, at: date) -> Optional[Tuple[date, str]]:
    """The first day a "since" window takes in, and how it reads. "Since 1981"
    leaves 1981 out; "in 40 years" is counted back from the period."""
    n = ago(text)
    if n:
        # The far edge is a round number, not a date: it is left out.
        return _add_months(at.replace(day=1), -n) + timedelta(days=1), \
            f"in {n // 12} year{'s' if n != 12 else ''}" if n % 12 == 0 else f"in {n} months"
    w = when(text)
    return (w.end, f"since {w.name if w.grain == 'S' else w.start.year}") if w else None


@dataclass
class Reading:
    value: float
    said: str                       # "2023", "June 2022", "the week of June 13, 2022"
    at: date
    grain: str
    partial: bool = False           # the year is still being published


def _day_said(d: date, freq: str) -> str:
    said = f"{_MONTHS[d.month - 1]} {d.day}, {d.year}"
    return f"the week of {said}" if freq == "W" else said


def read_at(m: Measure, rows: Rows, w: Optional[When]) -> Optional[Reading]:
    """The series' figure for a period, or its newest one when `w` is None."""
    if not rows:
        return None
    if w is None:
        d, v = rows[-1]
        grain = {"A": "Y", "Q": "Q", "M": "M"}.get(m.freq, "D")
        return Reading(v, _obs_said(m, d), d, grain)
    if w.grain == "S":
        return None                             # several years have no one figure
    if w.grain == "D":
        back = {"D": 5, "W": 6}.get(m.freq)
        if back is None:                        # a day, in a monthly series: that month
            return read_at(m, rows, When(w.start.replace(day=1), _add_months(w.start, 1), "M"))
        hit = [(d, v) for d, v in rows if w.start - timedelta(days=back) <= d <= w.start]
        return Reading(hit[-1][1], _day_said(hit[-1][0], m.freq), hit[-1][0], "D") if hit else None
    if w.grain == "M" and m.freq in ("Q", "A"):
        return None                             # no monthly figure is published
    if w.grain == "Q" and m.freq == "A":
        return None
    inside = [(d, v) for d, v in rows if w.start <= d < w.end]
    if not inside:
        return None
    need = {("Y", "M"): 12, ("Y", "Q"): 4, ("Q", "M"): 3}.get((w.grain, m.freq), 1)
    if (w.grain, m.freq) in (("Y", "W"), ("Y", "D")):
        need = 50
    partial = len(inside) < need
    if m.year == "end":
        d, v = inside[-1]
        return Reading(v, w.said(m), d, w.grain, partial)
    total = sum(v for _, v in inside)
    v = total if m.year == "sum" else total / len(inside)
    return Reading(v, w.said(m), w.start, w.grain, partial)


def _obs_said(m: Measure, d: date) -> str:
    if m.freq in ("D", "W"):
        return _day_said(d, m.freq)
    grain = {"A": "Y", "Q": "Q", "M": "M"}[m.freq]
    return When(d, d, grain).said(m)


def series_at(m: Measure, rows: Rows, grain: str) -> List[Tuple[date, float]]:
    """The series at a coarser grain: a year's figure for each finished year."""
    if grain in ("Y", "Q", "M") and grain != {"A": "Y", "Q": "Q", "M": "M"}.get(m.freq):
        step = {"Y": 12, "Q": 3, "M": 1}[grain]
        out = []
        d = date(rows[0][0].year, 1, 1) if rows else None
        while d is not None and d <= rows[-1][0]:
            got = read_at(m, rows, When(d, _add_months(d, step), grain))
            if got is not None and not got.partial:
                out.append((d, got.value))
            d = _add_months(d, step)
        return out
    return list(rows)


# ------------------------------------------------------------------ figures the claim states

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
          "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
          "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
          "seventy": 70, "eighty": 80, "ninety": 90, "a dozen": 12, "zero": 0}
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
             "ninth": 9, "tenth": 10}
_FRACTIONS = {"half": 1 / 2, "third": 1 / 3, "quarter": 1 / 4, "fourth": 1 / 4, "fifth": 1 / 5, "sixth": 1 / 6,
              "eighth": 1 / 8, "tenth": 1 / 10}
_TENS_ONES = re.compile(r"\b(twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[- ](one|two|three|four|five|six|seven|"
                        r"eight|nine)\b", re.I)


def digits(text: str) -> str:
    """Number words as digits: "twenty-eight percent" -> "28 percent"."""
    t = _TENS_ONES.sub(lambda m: str(_WORDS[m.group(1).lower()] + _WORDS[m.group(2).lower()]), text)
    return re.sub(r"\b(?:" + "|".join(sorted(_WORDS, key=len, reverse=True)) + r")\b",
                  lambda m: str(_WORDS[m.group(0).lower()]), t, flags=re.I)


_PART = {"half": 0.5, "quarter": 0.25, "third": 1 / 3}
_OF_UNIT = r"(hundred|thousand|million|billion|trillion|percentage[- ]points?|points?|percent|years?)"


def _mixed(t: str) -> str:
    """"Two and a half million" -> "2.5 million"; "half a point" -> "0.5
    percentage points". Alone, "half" stays a share."""
    def unit(u):
        return "percentage points" if re.match(r"percentage|point", u, re.I) else u
    word = "|".join(k for k in _WORDS if " " not in k)
    t = re.sub(rf"\b(\d+|{word})[- ]and[- ](?:an?[- ])?(half|quarter|third)(?:[- ]{_OF_UNIT})?\b", lambda m: (
        f"{(int(m.group(1)) if m.group(1).isdigit() else _WORDS[m.group(1).lower()]) + _PART[m.group(2).lower()]:g}"
        + (f" {unit(m.group(3))}" if m.group(3) else "")), t, flags=re.I)
    return re.sub(rf"\b(?:an?[- ])?(half|quarter|third)[- ](?:of[- ])?(?:an?[- ])?{_OF_UNIT}\b",
                  lambda m: f"{_PART[m.group(1).lower()]:g} {unit(m.group(2))}", t, flags=re.I)


def amount(text: str) -> Optional[Quantity]:
    """A figure as people write it: "$3 trillion", "a quarter" (25%), "one in
    twelve" (8.3%), "doubled" (2 times), "double digits" (10)."""
    t = _mixed(" ".join((text or "").split()))
    low = t.lower()
    m = re.search(r"\bdouble[- ]digits?\b", low)
    if m:
        return Quantity(10.0, UNKNOWN, raw=m.group(0), precision=1e-6)
    m = re.search(r"\b(?:(\d+|[a-z]+)\s+)?(?:in|out of)\s+(?:every\s+)?(\d+|[a-z]+)\b", low)
    if m:
        a, b = (int(x) if x.isdigit() else _WORDS.get(x) for x in (m.group(1) or "one", m.group(2)))
        if a and b and a < b:
            share = 100 * a / b
            return Quantity(share, PERCENT, False, m.group(0), 2 * min(100 * a / (b - 1) - share, 0.12 * share))
    m = re.search(r"\b(?:an?|one)\s+(?:full\s+|whole\s+|entire\s+)?(?:percentage\s+)?(?:year|point)\b", low)
    if m and not re.search(r"\d", low):
        return Quantity(1.0, UNKNOWN, raw=m.group(0), precision=0.2)
    m = re.search(r"\b(doubled?|tripled?|quadrupled?|halved)\b", low)
    if m:
        n = {"d": 2.0, "t": 3.0, "q": 4.0, "h": 0.5}[m.group(1)[0]]
        return Quantity(n, "times", raw=m.group(0), precision=0.2 * n)
    m = re.search(r"\b(\d+(?:\.\d+)?|" + "|".join(_WORDS) + r")\s*(?:times|x|-?fold)\b|\b(twice)\b", low)
    if m:
        n = 2.0 if m.group(2) else float(m.group(1)) if m.group(1)[0].isdigit() else float(_WORDS[m.group(1)])
        return Quantity(n, "times", raw=m.group(0), precision=0.2 * max(n, 1))
    if not re.search(r"\d", digits(low)) or re.search(r"\b(?:one|two|three|four|a)[- ](?:half|third|quarter|fourth|fifth|"
                                                      r"sixth|eighth|tenth)s?\b", low):
        m = re.search(r"\b(?:(one|two|three|four|a|an|\d)[- ])?(half|third|quarter|fourth|fifth|sixth|eighth|tenth)s?\b", low)
        if m:
            n = _WORDS.get(m.group(1) or "", int(m.group(1)) if (m.group(1) or "").isdigit() else 1)
            share = 100 * n * _FRACTIONS[m.group(2)]
            return Quantity(share, PERCENT, False, m.group(0), 2 * max(1.25, 0.1 * share))
    return parse_quantity(digits(t))


_HELD = (
    ("at least", r"at least|no less than|no fewer than|a minimum of|as (?:high|much|many) as"),
    ("at most", r"at most|no more than|up to|a maximum of"),
    ("greater than", r"more than|over|above|exceed(?:ed|s|ing)?|topp(?:ed|ing)|tops?|surpass(?:ed|es|ing)?|upwards of|"
                     r"greater than|higher than|north of|better than|passed|past|cross(?:ed|es|ing)?|clear(?:ed|s|ing)|well over"),
    ("less than", r"less than|under|below|fewer than|lower than|short of|south of"),
    ("nearly", r"nearly|almost|close to|just under|just shy of|approaching|not quite"),
)
_BEFORE = [(name, re.compile(rf"\b(?:{p})\s+(?:the\s+|an?\s+)?$", re.I)) for name, p in _HELD]
_INSIDE = [(name, re.compile(rf"\s*(?:by\s+)?(?:{p})\b", re.I)) for name, p in _HELD]


# "Raised it up to $15", "is up to 4.1%": where it went, not a ceiling.
_WENT_UP_TO = re.compile(r"\b(?:bump|rais|hik|jump|ris|rose|climb|went|go(?:es|ing|ne)\b|shot|mov|brought|bring|push|driv|drove|"
                         r"crank|ratchet|inch|cre[ep]p|tick|edg|ramp|lift|boost|back\b|is\b|are\b|was\b|were\b|now\b|"
                         r"all the way\b)\w*[^.;,]*\bup to\b", re.I)


def how(text: str, figure: str, given: str = "") -> str:
    """How the claim holds its figure: "equals", "greater than", "at least",
    "less than", "at most" or "nearly". The claim's own words decide."""
    at = text.lower().find(figure.lower())
    before = text[max(0, at - 28):at] if at >= 0 else ""
    if at >= 0 and re.search(r"\bup to\s+(?:the\s+|an?\s+)?$", text[:at] + re.match(r"(?:up to\s+)?", figure, re.I).group(0),
                             re.I) and _WENT_UP_TO.search(text[:at] + " " + figure):
        return "equals"
    # "just under" is nearly, not less than; "no more than" is not "more than".
    for name, pattern in sorted(_INSIDE, key=lambda x: x[0] != "nearly"):
        if pattern.match(figure):
            return name
    for name, pattern in sorted(_BEFORE, key=lambda x: x[0] != "nearly"):
        if pattern.search(before):
            return name
    after = text[at + len(figure):at + len(figure) + 14] if at >= 0 else ""
    if re.match(r"\s*(?:\+|or (?:more|higher|greater|better|above|over))", after, re.I):
        return "at least"
    if re.match(r"\s*or (?:less|fewer|lower|below|under)", after, re.I):
        return "at most"
    return given if given in ("greater than", "less than", "at least", "at most") else "equals"


def holds(claimed: Quantity, official: float, relation: str) -> Optional[str]:
    """SUPPORTED, MOSTLY_ACCURATE or CONTRADICTED for one figure."""
    c = claimed.magnitude
    tol = claimed.tolerance()
    if relation == "nearly":            # "nearly 30 percent": at it or a little short
        slack = max(tol or 0.0, abs(c) * 0.02)
        if c - abs(c) * 0.12 <= official <= c + slack:
            return SUPPORTED
        return MOSTLY_ACCURATE if abs(official - c) <= abs(c) * 0.2 else CONTRADICTED
    if _satisfies_comparator(c, official, relation, tol):
        # A round figure's band can be wide ("about 3 million" is 2.5 to 3.5).
        if relation == "equals" and claimed.family != PERCENT and official and abs(c - official) / abs(official) > 0.12:
            return MOSTLY_ACCURATE
        return SUPPORTED
    if relation == "equals" and _is_near_miss(c, official, claimed.precision, tol):
        return MOSTLY_ACCURATE
    if relation in ("greater than", "at least", "less than", "at most") and claimed.precision \
            and abs(official - c) <= max(abs(c) * 0.01, 0.0):
        return MOSTLY_ACCURATE          # "more than 9.4 million" against 9.37 million
    return CONTRADICTED


# ------------------------------------------------------------------ one assertion

@dataclass
class Part:
    op: str
    measure: str
    place: str = ""                     # "" is the United States
    period: str = ""                    # "" is the newest figure
    than: str = ""                      # compare/rank: the earlier period
    than_place: str = ""
    than_measure: str = ""
    relation: str = ""                  # higher lower same | highest lowest | above below
    figure: str = ""                    # copied from the claim
    held: str = ""                      # greater than, less than... as the reader took it
    of: str = "level"                   # level | change | percent_change
    since: str = ""                     # a year; "" is the whole series
    until: str = ""
    rank: int = 1
    within: bool = False                # "in the top five"
    alone: bool = False                 # "the only state"
    by: str = ""                        # count: how far each must have moved, "the only state to gain two"
    timing: str = ""                    # crossed: in | before | after | not_before
    negated: bool = False


ASKED = "asked"                         # not a claim: the figure is the answer


@dataclass
class Result:
    outcome: Optional[str]              # SUPPORTED, MOSTLY_ACCURATE, CONTRADICTED, ASKED, or None: cannot tell
    head: str
    points: List[Datapoint] = field(default_factory=list)
    caveats: List[str] = field(default_factory=list)
    claimed: str = ""
    official: str = ""
    comparator: str = "equals"


def _flip(o: Optional[str]) -> Optional[str]:
    # "Wasn't 3.7%", when it was 3.6%: neither true nor false enough to call.
    return {SUPPORTED: CONTRADICTED, CONTRADICTED: SUPPORTED}.get(o, None)


def _place_said(m: Measure, place: str) -> str:
    if not place:
        return ""
    if m.places == "countries":
        return f" in {_COUNTRY.get(place, place)}"
    return f" in {place.split(',')[0] if m.places == 'cities' else place}"


_COUNTRY: Dict[str, str] = {}


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _was(m: Measure) -> str:
    return "were" if m.plural else "was"


def _on(said: str) -> str:
    return f"on {said}" if re.search(r"\b\d{1,2}, \d{4}$", said) and not said.startswith("the week") else f"in {said}"


def datapoint(m: Measure, key: str, r: Reading, place: str, rows: Rows, *, shown=None, label: str = "",
              display: str = "", marks=(), note: str = "") -> Datapoint:
    kind = {"Y": FISCAL_YEAR if m.fiscal else ANNUAL, "Q": QUARTERLY, "M": MONTHLY}.get(r.grain, POINT_IN_TIME)
    period = Period(year=r.at.year, kind=kind, month=r.at.month if kind == MONTHLY else None,
                    quarter=(r.at.month - 1) // 3 + 1 if kind == QUARTERLY else None,
                    record_date=r.at.isoformat() if kind == POINT_IN_TIME else None)
    official = display or m.show(r.value)
    excerpt = make_excerpt([ex_row(a, b, cited=c) for a, b, c in (shown or [(_cap(r.said), official, True)])],
                           units=m.units, note=note)
    where = Geography.national()
    if place and m.places == "states":
        from claims.geography import resolve_geography
        where = resolve_geography(place) or where
    elif place:
        where = Geography(name=_COUNTRY.get(place, place), level="nation" if m.places == "countries" else "place")
    dp = Datapoint(quantity=Quantity(r.value, m.family if m.family != INDEX else UNKNOWN, raw=official),
                   metric=f"computed:{key}", label=label or _cap(m.title) + _place_said(m, place), observed=period,
                   geography=where, source=m.source, source_url=m.url, series_id=key, raw_value=str(r.value),
                   extra={"display": official, "original_source": m.pub[0], "publisher_short": m.pub[1], "units": m.units,
                          "excerpt": excerpt})
    chart = _chart(m, rows, marks)
    if chart:
        dp.extra["chart"] = chart
    return dp


def _chart(m: Measure, rows: Rows, marks) -> Optional[dict]:
    monthly = {date(d.year, d.month, 1): v for d, v in rows}
    if len(monthly) < 6:
        return None
    wanted = {date(d.year, d.month, 1): (label, kind) for d, label, kind in marks}
    keys = sorted(monthly)
    step = max(1, len(keys) // 180)
    keep = sorted({k for i, k in enumerate(keys) if i % step == 0} | (set(wanted) & set(keys)) | {keys[-1]})
    return charts.trend([(k, monthly[k]) for k in keep], _cap(m.noun), m.family if m.family in (PERCENT, USD) else "",
                        m.pub[1], last=len(keep), marks=[(k, a, b) for k, (a, b) in wanted.items() if k in monthly])


def _late(m: Measure, r: Reading) -> List[str]:
    return [f"{_cap(r.said)} is not over in the data: this covers the months published so far."] if r.partial else []


async def _rows(m: Measure, place: str) -> Rows:
    rows = await m.load(place)
    # A fiscal year is dated 30 September by its agency; a year is a year here.
    return [(date(d.year, 1, 1), v) for d, v in rows] if m.freq == "A" else rows


_EVERY_TEN_YEARS = frozenset(("census_population", "city_population"))


async def judge(p: Part, text: str) -> Optional[Result]:
    """One part, judged. None when the series cannot answer it."""
    m = MEASURES.get(p.measure)
    if m is None or p.op not in OPS or (m.gaps and p.op in ("record", "first", "streak", "crossed", "count")):
        return None
    if m.places == "countries":
        from evidence.sources import worldbank
        from services.worldbank import _display_name
        _COUNTRY.update({c["iso3"]: _display_name(c) for c in await worldbank.countries()})
        _COUNTRY["USA"] = "the United States"
    if p.measure in _EVERY_TEN_YEARS and not p.period and not re.search(r"\bcensus\b", text, re.I):
        return None                     # a census is years old by the time a claim says "is"
    fn = {"value": _value, "compare": _compare, "record": _record, "first": _first, "ever": _ever, "crossed": _crossed,
          "streak": _streak, "rank": _rank, "count": _count}[p.op]
    got = await fn(p, m, text)
    if got is None:
        return None
    if p.negated and got.outcome != ASKED:
        got.outcome = _flip(got.outcome)
    if m.note and m.note not in got.caveats and (m.margin or p.op in ("record", "first", "ever")):
        got.caveats.append(m.note)
    return got


def _claimed(p: Part, m: Measure, text: str) -> Optional[Tuple[Quantity, str]]:
    q = amount(p.figure)
    if q is None:
        return None
    if q.family == UNKNOWN:
        if m.family == PERCENT and (q.magnitude > 100 or re.search(r"thousand|million|billion|trillion", p.figure, re.I)):
            return None                 # "37 million in poverty" is not a rate
        q = replace(q, family=m.family if m.family != INDEX else UNKNOWN)
    if m.family == PERCENT and q.family == PERCENT and "." not in p.figure and q.precision and q.precision > 3:
        q = replace(q, precision=1.0)
    return q, how(text, p.figure, p.held)


def _phrase(relation: str, figure: str) -> str:
    bare = re.sub(r"^\s*(?:about|around|roughly|nearly|almost|over|more than|less than|under|at least|close to|just)\s+", "",
                  figure.strip(), flags=re.I)
    lead = {"greater than": "more than ", "at least": "at least ", "less than": "less than ", "at most": "at most ",
            "nearly": "nearly "}.get(relation, "")
    return lead + bare


# (the period read, how often the series is published): the second is finer.
_FINER = frozenset((("Y", "M"), ("Y", "W"), ("Y", "D"), ("Q", "M"), ("Q", "W"), ("Q", "D"), ("M", "W"), ("M", "D")))
_SHRANK = re.compile(r"\b(?:shr[aiu]nk\w*|contract(?:ed|ing|s)?|fell|fall(?:s|en|ing)?|declin\w*|drop(?:s|ped)?|plung\w*|plummet\w*|"
                     r"negative|minus|deflation|deficit of|down)\b", re.I)
_GREW = re.compile(r"\b(?:grew|grow(?:s|n|ing)?|expand(?:ed|s|ing)?|boom(?:ed|ing)?|rose|surged)\b", re.I)
_EXTREME = re.compile(r"\b(?:(?P<high>highest|peak(?:ed)?|maximum|worst|most)|lowest|minimum|bottom)\b", re.I)
_AVERAGED = re.compile(r"\baveraged\b|\baveraging\b|\bon average\b|\baverage\s+(?:for|during|over|in)\b|"
                       r"\b(?:annual|yearly|monthly)\s+average\b", re.I)


_UP_TO = (r"hit(?:s|ting)?|reach\w*|peak\w*|topp\w*|tops|touch\w*|cross\w*|surpass\w*|exceed\w*|pass(?:ed|es|ing)|climb\w*|jump\w*|spik\w*|"
          r"soar\w*|surg\w*|shot|rose|risen|rising|got|gets?|getting|went|high of|as high as|as much as|highest|worst|maxed|"
          r"at one point|at (?:its|the|their) (?:peak|height)|height of")
_DOWN_TO = (r"hit(?:s|ting)?|reach\w*|touch\w*|fell|fall\w*|drop\w*|dip\w*|sank|sunk|slid\w*|plung\w*|plummet\w*|bottom\w*|came down|"
            r"down to|got|gets?|getting|went|low of|as low as|as little as|lowest|at one point|cross\w*")
_REACHED_UP, _REACHED_DOWN = re.compile(rf"\b(?:{_UP_TO})\b", re.I), re.compile(rf"\b(?:{_DOWN_TO})\b", re.I)
_ENDED = re.compile(r"\b(?:ended|finished|closed(?: out)?|(?:by|at) (?:the )?(?:year['’]?s? )?end(?: of)?|year[- ]end)\b", re.I)
_BEGAN = re.compile(r"\b(?:began|started|opened|kicked off|(?:at|from) the (?:start|beginning) of)\b", re.I)


async def _value(p: Part, m: Measure, text: str) -> Optional[Result]:
    rows = await _rows(m, p.place)
    w = when(p.period)
    if p.period and w is None:
        return None
    r = read_at(m, rows, w)
    if r is not None and r.partial and m.year == "sum":
        return None                     # ten months' total is not the year's
    if r is not None and not p.figure and p.measure.endswith("gdp_growth") and not coverage.is_question(text):
        down, up = bool(_SHRANK.search(text)), bool(_GREW.search(text))
        if down != up and abs(r.value) >= 0.05:     # "the economy shrank in 2001": which way growth went
            said = f"{_cap(m.noun)}{_place_said(m, p.place)} {_was(m)} {m.show(r.value)} {_on(r.said)}."
            return Result(SUPPORTED if (r.value < 0) == down else CONTRADICTED, said,
                          [datapoint(m, p.measure, r, p.place, rows, marks=[(r.at, m.show(r.value), "dot")])], _late(m, r),
                          "shrank" if down else "grew", m.show(r.value))
    if r is not None and not p.figure and (r.grain, m.freq) in _FINER and m.year != "sum" and (asks := _EXTREME.search(text)):
        # "Highest 12-month inflation in 1980": the month's figure, with the year's beside it.
        inside = [(d, v) for d, v in rows if w.start <= d < w.end]
        d, v = (max if asks.group("high") else min)(inside, key=lambda x: x[1])
        said = (f"{_cap(m.noun)}{_place_said(m, p.place)} {_was(m)} at {'their' if m.plural else 'its'} "
                f"{'highest' if asks.group('high') else 'lowest'} of {r.said} {_on(_obs_said(m, d))}, at {m.show(v)}; the "
                f"{'average for' if m.year == 'mean' else 'figure at the end of'} {r.said} was {m.show(r.value)}.")
        dp = datapoint(m, p.measure, Reading(v, _obs_said(m, d), d, {"M": "M"}.get(m.freq, "D")), p.place, rows,
                       marks=[(d, m.show(v), "dot")])
        return Result(ASKED, said, [dp], [], "", m.show(v))
    if r is not None and not p.figure:
        said = f"{_cap(m.noun)}{_place_said(m, p.place)} {_was(m)} {m.show(r.value)} {_on(r.said)}."
        dp = datapoint(m, p.measure, r, p.place, rows, marks=[(r.at, m.show(r.value), "dot")])
        return Result(ASKED, said, [dp], _late(m, r), "", m.show(r.value))
    got = _claimed(p, m, text)
    if r is None or got is None:
        return None
    q, rel = got
    if q.family == "times" or (q.family != m.family and UNKNOWN not in (q.family, m.family)):
        return None
    if q.magnitude > 0 and _SHRANK.search(text) and ("growth" in p.measure or (r.value < 0 and not m.whole_numbers)):
        # "The economy shrank 28%": growth of minus 28%.
        q = replace(q, magnitude=-q.magnitude)
        rel = {"greater than": "less than", "at least": "at most", "less than": "greater than", "at most": "at least"}.get(rel, rel)
        if rel == "nearly":
            rel, q = "equals", replace(q, precision=max(q.precision or 0, 0.2 * abs(q.magnitude)))
    out = holds(q, r.value, rel)
    marks = [(r.at, f"{_cap(r.said)} · {m.show(r.value)}", "dot")]
    head = f"{_cap(m.noun)}{_place_said(m, p.place)} {_was(m)} {m.show(r.value)} {_on(r.said)}."
    best = r
    if (r.grain, m.freq) in _FINER and m.year != "sum" and not _AVERAGED.search(text):
        inside = [(d, v) for d, v in rows if w.start <= d < w.end]
        up, down = bool(_REACHED_UP.search(text)), bool(_REACHED_DOWN.search(text))
        pick = inside[-1] if _ENDED.search(text) and not r.partial else inside[0] if _BEGAN.search(text) else None
        if pick is not None:            # "ended 2022 at 6.5%": that month's figure is the one meant
            best = Reading(pick[1], _obs_said(m, pick[0]), pick[0], {"M": "M"}.get(m.freq, "D"))
            out = holds(q, pick[1], rel)
            head = f"{_cap(m.noun)}{_place_said(m, p.place)} {_was(m)} {m.show(pick[1])} {_on(best.said)}."
            marks = [(pick[0], m.show(pick[1]), "dot")]
        elif out != SUPPORTED:
            # "Hit $5 in 2022", "7.79% in late October": a level reached in
            # that year or month, not its average. Which the claim must say:
            # one good month doesn't make "was 3.5% in 2020" true.
            week = r.grain == "M" and rel == "equals"
            for ends, meant in ((max, up or week), (min, down or week)):
                d, v = ends(inside, key=lambda x: x[1])
                if holds(q, v, rel) != SUPPORTED:
                    continue
                if not meant:
                    return Result(None, "", [])
                best = Reading(v, _obs_said(m, d), d, {"M": "M"}.get(m.freq, "D"))
                out = SUPPORTED
                head = (f"{_cap(m.noun)}{_place_said(m, p.place)} reached {m.show(v)} {_on(best.said)}; "
                        + (f"the average for {r.said} was" if m.year == "mean" else f"at the end of {r.said} it was")
                        + f" {m.show(r.value)}.")
                marks = [(d, f"{m.show(v)}", "dot")]
                break
    if out == CONTRADICTED and m.restated and abs(q.magnitude - best.value) <= m.restated:
        return Result(None, "", [])     # it may be the figure as first published
    dp = datapoint(m, p.measure, best, p.place, rows, marks=marks)
    return Result(out, head, [dp], _late(m, r), _phrase(rel, p.figure), m.show(best.value), rel)


def part_of(figure: str, text: str) -> bool:
    """"Half what it was", "49 percent of its 2008 level", "a third as many"."""
    bare = _flat_figure(figure)
    share = r"|the\s+(?!next|following|previous|past|last|first|same|year|month|week)\w+" if re.search(r"half|third|quarter|fourth|fifth|tenth", bare, re.I) \
        else ""
    return re.search(rf"(?<!by )(?<!by about )(?<!by nearly )(?<!by over ){re.escape(bare)}\s+(?:of\s+(?:its|what|the|their|that|his|where)\b"
                     rf"|what\b|as\s+\w+\b{share})", text, re.I) is not None


def _flat_figure(figure: str) -> str:
    return re.sub(r"\s+of$", "", figure.strip(), flags=re.I)


_OVERTOOK = re.compile(r"\b(?:pass(?:ed|es)?|overt(?:ook|ake[ns]?|aking)|surpass(?:ed|es)?|leapfrog\w*|pulled ahead)\b", re.I)
_WORD = {"higher": "higher than", "lower": "lower than", "same": "the same as"}


async def _compare(p: Part, m: Measure, text: str) -> Optional[Result]:
    other = MEASURES.get(p.than_measure) if p.than_measure else m
    if other is None or p.relation not in _WORD or (other is not m and other.units != m.units):
        return None
    rows = await _rows(m, p.place)
    if m.year == "sum" and rows and not p.period and (back := when(p.than)) and back.grain == "Y":
        # "Imports from China have fallen since 2018": this year so far against the same months of 2018, never one month
        # against a year.
        p = replace(p, period=str(rows[-1][0].year))
    w = when(p.period)
    if p.period and w is None:
        return None
    a = read_at(m, rows, w)
    if a is None:
        return None
    place2 = p.than_place or p.place
    if p.than_place and p.than_place != p.place or other is not m:
        rows2 = await _rows(other, place2)
        b = read_at(other, rows2, when(p.than) if p.than else w or When(a.at, _add_months(a.at, 12), "Y")
                    if m.freq == "A" else w)
    else:
        rows2 = rows
        then = when(p.than)
        if then is None and not p.than:         # "rose in 2023": against the period before it
            grain = a.grain if a.grain in ("Y", "Q", "M") else ""
            if not grain:
                return None
            back = {"Y": 12, "Q": 3, "M": 1}[grain]
            if m.source == "CENSUS" and m.places and p.measure in ("census_population", "house_seats", "city_population"):
                back = 120
            first = date(a.at.year, 1, 1) if grain == "Y" else a.at.replace(day=1)
            then = When(_add_months(first, -back), _add_months(first, -back + (12 if grain == "Y" else back)), grain)
        if then is None:
            return None
        b = read_at(m, rows, then)
    if b is None:
        return None
    if m.year == "sum" and (a.partial or b.partial):
        # Ten months against ten months, never against twelve.
        ta, tb = when(p.period), when(p.than) or When(_add_months(date(a.at.year, 1, 1), -12), date(a.at.year, 1, 1), "Y")
        if ta is None or ta.grain != "Y" or tb.grain != "Y" or rows2 is not rows or b.partial:
            return None
        ours = [(d, v) for d, v in rows if ta.start <= d < ta.end]
        then_ = [(d, v) for d, v in rows if tb.start <= d < tb.end and d.month <= ours[-1][0].month]
        if len(ours) != len(then_):
            return None
        upto = f"January to {_MONTHS[ours[-1][0].month - 1]}"
        a = replace(a, value=sum(v for _, v in ours), said=f"{upto} {ta.start.year}")
        b = replace(b, value=sum(v for _, v in then_), said=f"{upto} {tb.start.year}")
    diff = a.value - b.value
    share = diff / abs(b.value) if b.value else None
    flat = abs(diff) <= abs(b.value) * m.margin if m.margin else abs(diff) < 1e-9
    direction = "same" if flat else "higher" if diff > 0 else "lower"
    if flat and p.relation != "same" and m.margin:
        return Result(None, "", [])             # inside what late reports can move
    out = SUPPORTED if direction == p.relation else CONTRADICTED
    if p.relation == "same" and share is not None and abs(share) <= 0.01:
        out = SUPPORTED
    if out == SUPPORTED and p.than_place and p.than_place != p.place and _OVERTOOK.search(text) and a.grain == "Y":
        # "Florida passed New York in 2014": and was not already ahead.
        prior = [when(str(a.at.year - n)) for n in (1, 2)]
        was = [(read_at(m, rows, x), read_at(m, rows2, x)) for x in prior]
        if not any(x and y and (x.value <= y.value) == (p.relation == "higher") for x, y in was):
            return Result(None, "", [])
    pct = f"{abs(share) * 100:.1f}%" if share is not None and b.value > 0 else ""
    gap = f"{abs(diff):.1f} points" if m.points else m.show(abs(diff)) if m.whole_numbers else pct
    two_places = bool(p.than_place and p.than_place != p.place)
    if two_places:
        name = lambda x: x and (_COUNTRY.get(x, x.split(",")[0] if m.places == "cities" else x)) or "the United States"
        head = (f"{_cap(m.noun)} {_on(a.said)}: {m.show(a.value)} in {name(p.place)}, {m.show(b.value)} in {name(p.than_place)}.")
    elif other is not m:
        head = f"{_cap(m.noun)} {_was(m)} {m.show(a.value)} {_on(a.said)}; {other.noun} {_was(other)} {other.show(b.value)}."
    else:
        move = "unchanged" if abs(diff) < 1e-9 else f"{'up' if diff > 0 else 'down'} {gap}" if gap else \
            ("up" if diff > 0 else "down")
        head = (f"{_cap(m.noun)}{_place_said(m, p.place)} {_was(m)} {m.show(a.value)} {_on(a.said)}, "
                f"against {m.show(b.value)} {_on(b.said)}: {move}.")
    claimed = official = ""
    rel = "equals"
    if p.figure and out == SUPPORTED:
        q = amount(p.figure)
        if q is None:
            return None
        rel = how(text, p.figure, p.held)
        options: List[Tuple[str, float]] = []
        if q.family == "times":
            if not b.value or a.value <= 0 or b.value <= 0:
                return None
            ratio = a.value / b.value
            options = [("times", ratio if q.magnitude >= 1 else ratio)]
            if q.magnitude > 1 and p.relation == "lower":
                options = [("times", b.value / a.value)]
        elif q.family == PERCENT and part_of(p.figure, text):
            # "49 percent of its 2008 level": what is left, not what went.
            if a.value <= 0 or b.value <= 0:
                return None
            options = [("of", 100 * a.value / b.value)]
        elif q.family == PERCENT:
            points = re.search(r"\bpoints?\b", p.figure, re.I) or re.match(
                r"\s*(?:-\s*)?(?:percentage\s+)?points?\b", text[text.lower().find(p.figure.lower()) + len(p.figure):], re.I)
            if m.points:
                options.append(("points", abs(diff)))
            if share is not None and b.value > 0 and not (points and m.points):
                options.append(("percent", abs(share) * 100))
        else:
            options = [("amount", abs(diff))]
        if m.margin and q.family == PERCENT:
            q = replace(q, precision=max(q.precision or 0, 1.0) + 2 * 100 * m.margin, approximate=False)
        scored = [(holds(q, v, rel), kind, v) for kind, v in options]
        if m.margin and q.family == PERCENT and rel in ("equals", "nearly"):
            # The FBI's report said murder fell 14.9% in 2024; the same FBI's
            # data tool now shows 12.8%. A figure inside what later counts
            # move is not called wrong.
            scored = [(SUPPORTED if abs(v - q.magnitude) <= 100 * m.margin + 0.5 else o, kind, v) for o, kind, v in scored]
        if m.margin and rel in ("greater than", "at least", "less than", "at most") and q.family == PERCENT:
            near = [s for s in scored if abs(s[2] - q.magnitude) <= 100 * m.margin]
            if near and near[0][0] == CONTRADICTED:
                return Result(None, "", [])
        if not scored:
            return None
        rank = {SUPPORTED: 0, MOSTLY_ACCURATE: 1, CONTRADICTED: 2}
        out, kind, v = min(scored, key=lambda s: rank[s[0]])
        if out == CONTRADICTED and kind == "amount" and not two_places and other is m:
            slack = m.revised[0 if a.grain == "M" else 1] * abs(a.value)
            if slack and abs(v - q.magnitude) <= slack:
                return Result(None, "", [])         # the count as first announced, since revised
        official = {"of": f"{v:.1f}%", "times": f"{v:.1f} times", "points": f"{v:.1f} percentage points", "percent": f"{v:.1f}%",
                    "amount": m.show(v)}[kind]
        claimed = _phrase(rel, p.figure)
        if kind in ("times", "amount") and official not in head:
            head = head[:-1] + f" ({official})."
    marks = [(b.at, m.show(b.value), "mark"), (a.at, m.show(a.value), "dot")] if rows2 is rows else \
        [(a.at, m.show(a.value), "dot")]
    dps = [datapoint(m, p.measure, a, p.place, rows, marks=marks,
                     shown=[(_cap(b.said), other.show(b.value), False), (_cap(a.said), m.show(a.value), True)]
                     if rows2 is rows else None)]
    if rows2 is not rows:
        dps.append(datapoint(other, p.than_measure or p.measure, b, place2, rows2))
    return Result(out, head, dps, _late(m, a), claimed, official or m.show(a.value), rel)


def _grain_of(m: Measure, w: Optional[When]) -> str:
    """The grain a record is judged at: years against years, months against months."""
    own = {"A": "Y", "Q": "Q", "M": "M"}.get(m.freq, "D")
    if w is None or w.grain in "DS":
        return own
    order = "DMQY"
    return w.grain if order.index(w.grain) >= order.index(own) else own


def _said_grain(text: str) -> str:
    """"In a single month", "three straight years": the step a claim names."""
    m = re.search(r"\b(?:straight|consecutive|in a|in one|in any|single|one|per|a|\d+|two|three|four|five|six|seven|eight|nine|ten|twelve|"
                  r"second|third|fourth|fifth|sixth|calendar)[- ](?:(?:straight|consecutive|single|calendar|given|full)[- ])?"
                  r"(year|quarter|month|week)s?\b", text, re.I)
    return {"year": "Y", "quarter": "Q", "month": "M", "week": "D"}[m.group(1).lower()] if m else ""


def _year_on_year(rows: Rows, of: str) -> Rows:
    """The change over twelve months, at every month."""
    by = {date(d.year, d.month, 1): v for d, v in rows}
    out = []
    for d in sorted(by):
        was = by.get(date(d.year - 1, d.month, 1))
        if was is None or (of == "percent_change" and was <= 0):
            continue
        out.append((d, by[d] - was if of == "change" else (by[d] / was - 1) * 100))
    return out


def _moves(rows: Rows, of: str) -> Rows:
    if of == "level" or len(rows) < 2:
        return rows if of == "level" else []
    gaps = sorted((b[0] - a[0]).days for a, b in zip(rows, rows[1:]))
    usual = gaps[len(gaps) // 2]
    out = []
    for (before, a), (d, b) in zip(rows, rows[1:]):
        if (d - before).days > 1.6 * usual:
            continue                    # a period is missing: this is not a one-year change
        if of == "change":
            out.append((d, b - a))
        elif a > 0:
            out.append((d, (b / a - 1) * 100))
    return out


def _show_move(m: Measure, of: str, v: float) -> str:
    if of == "percent_change":
        return f"{v:+.1f}%"
    if of == "change":
        return f"{v:+.1f} points" if m.points else ("+" if v >= 0 else "-") + m.show(abs(v))
    return m.show(v)


async def _record(p: Part, m: Measure, text: str) -> Optional[Result]:
    if p.relation not in ("highest", "lowest"):
        return None
    rows = await _rows(m, p.place)
    w = when(p.period)
    if (p.period and w is None) or not rows:
        return None
    grain = _grain_of(m, w)
    whole_ = _moves(series_at(m, rows, grain), p.of)
    if not whole_:
        return None
    if w is None:
        target = whole_[-1]
    elif w.grain == "S" or (w.grain in "YQM" and grain == "D"):
        # "In the 1980s", "in October 1981": wherever in it the extreme was.
        within = [(d, v) for d, v in whole_ if w.start <= d < w.end]
        target = (max if p.relation == "highest" else min)(within, key=lambda x: x[1]) if within else None
    else:
        target = next(((d, v) for d, v in whole_ if w.start <= d < w.end), None)
    if w is not None and target is None and w.grain == "D":
        target = next(((d, v) for d, v in reversed(whole_) if w.start - timedelta(days=6) <= d <= w.start), None)
    if target is None:
        return None
    since = since_when(p.since, target[0])
    if p.since and since is None:
        return None
    until = when(p.until)
    last = until.end if until else target[0] + timedelta(days=1)
    if w is not None and w.grain == "S" and until is None:
        last = w.end
    pool = [(d, v) for d, v in whole_ if (since is None or d >= since[0]) and d < last and d != target[0]]
    if len(pool) < 1:
        return None
    high = p.relation == "highest"
    best_d, best_v = (max if high else min)(pool, key=lambda x: x[1])
    beaten = best_v > target[1] + 1e-9 if high else best_v < target[1] - 1e-9
    tied = abs(best_v - target[1]) < 1e-9
    if not beaten and (_short(whole_, since[0] if since else None) or (since is None and p.of == "level" and _unseen(m, high, text))
                       or (m.freq == "A" and _holes(sorted(pool + [target])))):
        return Result(None, "", [])
    if beaten and m.margin and abs(best_v - target[1]) <= abs(best_v) * m.margin:
        return Result(None, "", [])
    said = lambda d: When(d, d, grain).said(m) if grain != "D" else _day_said(d, m.freq)
    what = {"level": "", "change": " change", "percent_change": " percent change"}[p.of]
    one = {"Y": "one-year", "Q": "one-quarter", "M": "one-month"}.get(grain, "")
    span = "from then on" if since and p.since == p.period else since[1] if since else f"in this series, which begins in {whole_[0][0].year}"
    name = f"{_cap(m.noun)}{_place_said(m, p.place)}"
    shown_t, shown_b = _show_move(m, p.of, target[1]), _show_move(m, p.of, best_v)
    if p.of == "level":
        opener = f"{name} {_was(m)} {shown_t} {_on(said(target[0]))}"
    else:
        opener = f"The {one}{what} in {m.noun}{_place_said(m, p.place)} was {shown_t} {_on(said(target[0]))}"
    if beaten:
        head = f"{opener}, not the {p.relation} {span}: it was {shown_b} {_on(said(best_d))}."
    elif tied:
        head = f"{opener}, tied with {said(best_d)} for the {p.relation} {span}."
    else:
        head = f"{opener}, the {p.relation} {span}; next was {shown_b} {_on(said(best_d))}."
    caveats = []
    if not beaten and until is None and w is not None:
        after = [(d, v) for d, v in whole_ if d > target[0] and (v > target[1] if high else v < target[1])]
        if after:
            caveats.append(f"It has been passed since: {_show_move(m, p.of, after[0][1])} {_on(said(after[0][0]))}.")
    r = Reading(target[1], said(target[0]), target[0], grain)
    dp = datapoint(m, p.measure, r, p.place, whole_, display=shown_t, shown=[(_cap(said(best_d)), shown_b, False),
                                                                            (_cap(said(target[0])), shown_t, True)],
                   marks=[(best_d, shown_b, "mark"), (target[0], shown_t, "dot")])
    out = CONTRADICTED if beaten else SUPPORTED
    return Result(out, head, [dp], caveats, "", shown_t)


def _condition(p: Part, m: Measure) -> Optional[Callable[[float], bool]]:
    """What a point must meet: "above zero", "below 4%", or any rise or fall."""
    up = p.relation in ("higher", "above", "highest")
    if p.of != "level" and not p.figure:
        return (lambda v: v > 1e-9) if up else (lambda v: v < -1e-9)
    if not p.figure or re.fullmatch(r"zero|0", p.figure.strip(), re.I):
        return (lambda v: v > 0) if up else (lambda v: v < 0)
    q = amount(p.figure)
    if q is None:
        return None
    # "Never averaged 5 bucks" is about reaching it, so at it counts; "above 5%" is not at it.
    reach = p.held not in ("greater than", "less than")
    edge = q.magnitude
    if p.of != "level" and not up:      # "lost more than 1 million": a fall of that size
        return (lambda v: -v >= edge - 1e-9) if p.held != "greater than" else (lambda v: -v > edge + 1e-9)
    if up:
        return (lambda v: v >= edge - 1e-9) if reach else (lambda v: v > edge + 1e-9)
    return (lambda v: v <= edge + 1e-9) if reach else (lambda v: v < edge - 1e-9)


def _holes(rows: Rows) -> bool:
    """Whether periods are missing from a run of a series: a "first since"
    cannot be judged across years nobody published."""
    gaps = sorted((b[0] - a[0]).days for a, b in zip(rows, rows[1:]))
    return bool(gaps) and gaps[-1] > 1.6 * gaps[len(gaps) // 2]


def _short(rows: Rows, back: Optional[date]) -> bool:
    """Whether a series begins well after the window a claim names. It can
    still show the claim false, but not true."""
    return back is not None and rows[0][0] > back + timedelta(days=366)


async def _first(p: Part, m: Measure, text: str) -> Optional[Result]:
    """"For the first time since 1952": true then, and in no period between."""
    rows = await _rows(m, p.place)
    w = when(p.period)
    p = replace(p, held=how(text, p.figure, p.held)) if p.figure else p
    ok = _condition(p, m)
    if w is None or ok is None or not rows:
        return None
    grain = _grain_of(m, w)
    seq = _moves(series_at(m, rows, grain), p.of)
    target = next(((d, v) for d, v in seq if w.start <= d < w.end), None)
    since = since_when(p.since, target[0]) if target else None
    if target is None or (p.since and since is None):
        return None
    said = lambda d: When(d, d, grain).said(m) if grain != "D" else _day_said(d, m.freq)
    earlier = [(d, v) for d, v in seq if d < target[0] and (since is None or d >= since[0])]
    if not earlier or (since and seq[0][0] > since[0]) or _holes(earlier + [target]):
        return None
    shown = _show_move(m, p.of, target[1])
    hits = [(d, v) for d, v in earlier if ok(v)]
    span = since[1] if since else f"in a series that begins in {seq[0][0].year}"
    label = m.noun if p.of == "level" else f"the change in {m.noun}"
    verb = _was(m) if p.of == "level" else "was"
    if not ok(target[1]):
        head = f"{_cap(label)} {_on(said(target[0]))} {verb} {shown}."
        out = CONTRADICTED
    elif hits:
        d, v = hits[-1]
        head = f"{_cap(label)} {_on(said(target[0]))} {verb} {shown}, but not for the first time {span}: it was " \
               f"{_show_move(m, p.of, v)} {_on(said(d))}."
        out = CONTRADICTED
    else:
        head = f"{_cap(label)} {_on(said(target[0]))} {verb} {shown}, the first time {span}."
        out = SUPPORTED
    r = Reading(target[1], said(target[0]), target[0], grain)
    dp = datapoint(m, p.measure, r, p.place, seq, display=shown, marks=[(target[0], shown, "dot")])
    return Result(out, head, [dp], [], "", shown)


async def _ever(p: Part, m: Measure, text: str) -> Optional[Result]:
    """"Never topped 10%", "has it ever been below 3%": any point in a span."""
    rows = await _rows(m, p.place)
    p = replace(p, held=how(text, p.figure, p.held)) if p.figure else p
    ok = _condition(p, m)
    if ok is None or not rows or p.relation not in ("above", "below", "higher", "lower"):
        return None
    span = when(p.period)
    back = since_when(p.since, rows[-1][0]) if p.since and not span else None
    a = span.start if span else back[0] if back and ago(p.since) else \
        when(p.since).start if back else None
    b = span or when(p.until)
    if (p.period and span is None) or (p.since and not span and back is None):
        return None
    moves = rows
    if p.of != "level":
        # "Never lost a million jobs in a month": the changes, over the step it names.
        own = {"A": "Y", "Q": "Q", "M": "M"}.get(m.freq, "D")
        step = _said_grain(text)
        if not step or (step != own and not (step == "Y" and own == "M")):
            return None
        moves = _year_on_year(rows, p.of) if step == "Y" and own == "M" else _moves(rows, p.of)
    inside = [(d, v) for d, v in moves if (a is None or d >= a) and (b is None or d < b.end)]
    if not inside:
        return None
    up = p.relation in ("above", "higher")
    d, v = (max if up else min)(inside, key=lambda x: x[1])
    hit = ok(v)
    if not hit and (_short(rows, a) or (a is None and p.of == "level" and _unseen(m, up, text))
                    or (m.freq == "A" and _holes(inside))):
        return Result(None, "", [])
    where = f"in {span.said(m)}" if span else back[1] if back else f"since the series began in {rows[0][0].year}"
    name = f"{_cap(m.noun)}{_place_said(m, p.place)}"
    alone = len(inside) == 1
    shown = _show_move(m, p.of, v)
    if p.of == "level":
        head = f"{name} {_was(m)} {shown} {_on(_obs_said(m, d))}" + \
            ("." if alone else f", the {'highest' if up else 'lowest'} {where}.")
    else:
        over = {"Y": "one-year", "Q": "one-quarter", "M": "one-month"}.get(step, "")
        head = f"The biggest {over} {'rise' if up else 'fall'} in {m.noun}{_place_said(m, p.place)} {where} was {shown}, " \
               f"{_on(_obs_said(m, d))}."
    r = Reading(v, _obs_said(m, d), d, {"A": "Y", "Q": "Q", "M": "M"}.get(m.freq, "D"))
    dp = datapoint(m, p.measure, r, p.place, moves, display=shown, marks=[(d, shown, "dot")])
    rel = how(text, p.figure, p.held) if p.figure else "equals"
    return Result(SUPPORTED if hit else CONTRADICTED, head, [dp], [], _phrase(rel, p.figure) if p.figure else "", shown)


async def _crossed(p: Part, m: Measure, text: str) -> Optional[Result]:
    """"Passed $38 trillion in October 2025": the first day at or past a level."""
    rows = await _rows(m, p.place)
    q, w = amount(p.figure), when(p.period)
    if q is None or w is None or not rows or p.timing not in ("in", "before", "after", "not_before"):
        return None
    up = p.relation not in ("below", "lower")
    hits = [(d, v) for d, v in rows if (v >= q.magnitude if up else v <= q.magnitude)]
    figure = _phrase("equals", p.figure)
    if not hits:
        d, v = rows[-1]
        head = f"{_cap(m.noun)} has not reached {figure}: it {_was(m)} {m.show(v)} {_on(_obs_said(m, d))}."
        dp = datapoint(m, p.measure, Reading(v, _obs_said(m, d), d, "D"), p.place, rows)
        return Result(CONTRADICTED, head, [dp], [], figure, m.show(v))
    past = lambda v: v >= q.magnitude if up else v <= q.magnitude
    times = [b for a, b in zip(rows, rows[1:]) if past(b[1]) and not past(a[1])]     # every time it went past
    d, v = hits[0]
    in_it = next((x for x in times if w.start <= x[0] < w.end), None)
    if in_it and p.timing in ("in", "not_before") and in_it[0] != d:
        # It had been past it before. "Passed $4 in March 2022" is still true;
        # "for the first time", or "not until", is another matter.
        if p.timing == "not_before" or re.search(r"\bfirst\b|\bnever before\b", text, re.I):
            return Result(None, "", []) if p.timing == "not_before" else None
        d, v = in_it
    elif d == rows[0][0] or (times and (times[-1][0] - times[0][0]).days > 366 and (p.timing != "in" or any(past(b) for a, b in rows if w.start <= a < w.end))):
        return None                     # already past it when the record begins, or past it more than once
    good = {"in": w.start <= d < w.end, "before": d < w.start, "after": d >= w.end, "not_before": w.start <= d < w.end}[p.timing]
    grain = {"A": "Y", "Q": "Q", "M": "M"}.get(m.freq, "D")
    head = (f"{_cap(m.noun)} {'first ' if d == hits[0][0] else ''}{'reached' if up else 'fell to'} {figure} {_on(_obs_said(m, d))}, "
            f"when it {_was(m)} {m.show(v)}.")
    dp = datapoint(m, p.measure, Reading(v, _obs_said(m, d), d, grain), p.place, rows, marks=[(d, m.show(v), "dot")])
    return Result(SUPPORTED if good else CONTRADICTED, head, [dp], [], figure, _obs_said(m, d))


_EACH = re.compile(r"\b(?:every|each)\s+(?:single\s+)?(?P<unit>year|quarter|month)\b", re.I)


def _grew_or_shrank(p: Part, text: str) -> bool:
    """"The economy grew every year": growth above zero, not growth that rose."""
    return p.measure.endswith("gdp_growth") and bool(_SHRANK.search(text) or _GREW.search(text)) \
        and not re.search(r"\bgrowth\s+(?:\w+\s+)?(?:rose|fell|slow|accelerat|pick|cool|declin|drop|increas|decreas)|\bslow|\baccelerat", text, re.I)


def _every_time(p: Part, m: Measure, rows: Rows, text: str) -> Optional[Result]:
    """"Fell every single year Biden was in office", "has risen every year
    since 2010": each move in the window, one that goes the other way enough."""
    grain = {"year": "Y", "quarter": "Q", "month": "M"}[_EACH.search(f"{p.figure} | {text}").group("unit").lower()]
    own = {"A": "Y", "Q": "Q", "M": "M"}.get(m.freq, "D")
    if "DMQY".index(grain) < "DMQY".index(own) or p.relation not in ("higher", "lower", "above", "below"):
        return None
    levels = series_at(m, rows, grain)
    since, until = when(p.since), when(p.until)
    who = {w.lower() for w in re.findall(r"\b(" + "|".join(derived._TERM) + r")\b", text, re.I)}
    if since is not None:
        first, unsure, last = since.end, since.end, until.end if until else date.max
        window = f"since {since.said(m)}" if until is None else f"from {since.said(m)} to {until.said(m)}"
    elif len(who) == 1:
        name = who.pop()
        terms = derived._TERM[name]
        nth = re.search(r"\b(first|second)\s+term\b", text, re.I)
        a, b = terms[0][0], terms[-1][1]
        if name == "trump" or nth:
            if not nth:
                return None             # which of two terms, years apart
            second = nth.group(1).lower() == "second"
            a, b = terms[-1 if second else 0] if name == "trump" else (a + 4, b) if second else (a, a + 4)
        # The year of the inauguration is partly the last president's.
        first, unsure, last = date(a, 1, 1), date(a + 1, 1, 1), date(b, 1, 1) if b else date.max
        window = f"in {name.capitalize()}'s {'term' if b and b - a == 4 else 'years'} in office"
    elif not who and (w := when(p.period)) and "DMQY".index(w.grain if w.grain in "DMQY" else "D") > "DMQY".index(grain):
        first, unsure, last, window = w.start, w.start, w.end, f"in {w.said(m)}"      # "rose every month in 2021"
    else:
        return None
    grew = _grew_or_shrank(p, text)
    moves = [(d, v, u, x) for (_, u), (d, x) in zip(levels, levels[1:]) for v in (x if grew else x - u,) if first <= d < last]
    if len(moves) < 2:
        return None
    up = p.relation in ("higher", "above")
    wrong = [x for x in moves if (x[1] <= 0 if up else x[1] >= 0)]
    clear = [x for x in wrong if x[0] >= unsure and abs(x[1]) > abs(x[2]) * m.margin]
    said = lambda d: When(d, d, grain).said(m)
    word, other = ("rose", "fell") if up else ("fell", "rose")
    if clear:
        d, _, before, after = max(clear, key=lambda x: abs(x[1]))
        head = f"{_cap(m.noun)}{_place_said(m, p.place)} {other} {_on(said(d))}, to {m.show(after)} from {m.show(before)}." if not grew \
            else f"{_cap(m.noun)}{_place_said(m, p.place)} was {m.show(after)} {_on(said(d))}."
        at, out = d, CONTRADICTED
    elif wrong or (m.freq == "A" and _holes(rows)):
        return None
    else:
        at, out = moves[-1][0], SUPPORTED
        head = f"{_cap(m.noun)}{_place_said(m, p.place)} {word} every {_EACH.search(f'{p.figure} | {text}').group('unit').lower()} {window}: " \
               f"from {m.show(moves[0][2])} to {m.show(moves[-1][3])}."
        if grew:
            low = min(moves, key=lambda x: abs(x[1]))
            head = (f"{_cap(m.noun)}{_place_said(m, p.place)} was {'above' if up else 'below'} zero every "
                    f"{_EACH.search(f'{p.figure} | {text}').group('unit').lower()} {window}; the {'lowest' if up else 'highest'} was "
                    f"{m.show(low[3])}, {_on(said(low[0]))}.")
    value = dict(levels)[at]
    dp = datapoint(m, p.measure, Reading(value, said(at), at, grain), p.place, levels,
                   shown=[(_cap(said(d)), m.show(x), d == at) for d, _, _, x in moves][-8:], marks=[(at, m.show(value), "dot")])
    return Result(out, head, [dp], [], f"{word} every time", f"{other if clear else word} {_on(said(at))}")


_PAST_A_LEVEL = re.compile(r"\b(?:under|below|above|over|at or (?:below|above|under|over)|less than|more than)\s+\$?\d[\d.,]*\s*(?:%|percent|dollars?)?"
                           r"[^.;]{0,30}\b(?:straight|in a row|consecutive|for)\b|\b(?:stayed|remained|held|been|kept)\s+(?:\w+\s+)?"
                           r"(?:under|below|above|over)\b", re.I)


async def _streak(p: Part, m: Measure, text: str) -> Optional[Result]:
    """"Fell for a second straight year": the run of moves (or of points past
    a level) that ends at the period."""
    rows = await _rows(m, p.place)
    n_q = _ORDINALS.get(p.figure.strip().lower().split(" ")[0]) if p.figure else None
    n = n_q or p.rank
    w = when(p.period)
    if n < 2 and rows and _EACH.search(f"{p.figure} | {text}"):
        return _every_time(p, m, rows, text)
    if n < 2 or not rows or (p.period and w is None):
        return None
    own = {"A": "Y", "Q": "Q", "M": "M"}.get(m.freq, "D")
    grain = _said_grain(text) or _grain_of(m, w)
    if "DMQY".index(grain) < "DMQY".index(own):
        return None                     # months in a row, of a yearly figure
    if _PAST_A_LEVEL.search(text):
        return None                     # "below 4% for 24 straight months" is a run of levels, not of falls
    ok = _condition(replace(p, of="change", figure=""), m)
    grew = _grew_or_shrank(p, text)
    seq = series_at(m, rows, grain) if grew else _moves(series_at(m, rows, grain), "change")
    upto = [x for x in seq if w is None or x[0] < w.end]
    if not upto or (w is not None and upto[-1][0] < w.start):
        return None
    run, last = 0, None
    step = {"Y": 366, "Q": 93, "M": 32, "D": 10}[grain]
    for d, v in reversed(upto):
        if not ok(v) or (last is not None and (last - d).days > step):
            break
        run, last = run + 1, d
    unit = {"Y": "years", "Q": "quarters", "M": "months"}.get(grain, "readings")
    word = ("been above zero" if grew else "risen") if p.relation in ("higher", "above") else "been below zero" if grew else "fallen"
    said = When(upto[-1][0], upto[-1][0], grain).said(m)
    levels = series_at(m, rows, grain)
    tail = [(d, v) for d, v in levels if d <= upto[-1][0]][-(n + 2):]
    path = ", ".join(f"{m.show(v)} {_on(When(d, d, grain).said(m))}" for d, v in tail)
    unit = unit[:-1] if run == 1 else unit
    head = f"{_cap(m.noun)} had {word} for {run} {unit} in a row by {said}: {path}." if run else \
        f"{_cap(m.noun)} had not {word} {_on(said)}: {path}."
    r = Reading(tail[-1][1], said, upto[-1][0], grain)
    dp = datapoint(m, p.measure, r, p.place, levels, shown=[(_cap(When(d, d, grain).said(m)), m.show(v), d == upto[-1][0])
                                                            for d, v in tail])
    caveats = [f"The run was longer than the claim says: {run} {unit}."] if run > n else []
    return Result(SUPPORTED if run >= n else CONTRADICTED, head, [dp], caveats, f"{n} {unit}", f"{run} {unit}")


async def _table(p: Part, m: Measure) -> Optional[Tuple[Dict[str, float], str]]:
    """{place: figure} across a measure's places, and when it is for."""
    w = when(p.period)
    then = when(p.than)
    if (p.period and (w is None or w.grain == "S")) or (p.than and (then is None or then.grain == "S")):
        return None
    if m.places == "countries":
        code = m.url.rsplit("/", 1)[1]
        from evidence.sources import worldbank
        year = w.start.year if w else max((o["year"] for o in await worldbank.indicator(p.place or "USA", code)), default=0)
        table = await whole.world(code, year) if year else {}
        if p.of == "level":
            return table, str(year)
        before = await whole.world(code, then.start.year if then else year - 1)
        pairs = {k: (before.get(k), v) for k, v in table.items()}
        said = f"from {then.start.year if then else year - 1} to {year}"
    else:
        import asyncio
        if m.places == "cities":
            names = list(await whole.city_census())
        elif m.places == "states":
            from claims.geography import USPS
            from services.states import NAMES
            names = [NAMES[k] for k in NAMES if k != "DC" and k in USPS]
        else:
            return None
        gate = asyncio.Semaphore(8)

        async def one(name):
            async with gate:
                rows = await _rows(m, name)
            a = read_at(m, rows, w)
            if a is None or p.of == "level":
                return name, None, a
            back = then or When(date(a.at.year - (10 if m.source == "CENSUS" else 1), 1, 1),
                                date(a.at.year - (10 if m.source == "CENSUS" else 1) + 1, 1, 1), "Y")
            return name, read_at(m, rows, back), a
        got = await asyncio.gather(*(one(n) for n in names))
        if p.of == "level":
            read = [x for x in got if x[2] is not None]
            return {n: a.value for n, _, a in read}, read[0][2].said if read else ""
        pairs = {n: (b.value if b else None, a.value if a else None) for n, b, a in got}
        read = [(b, a) for _, b, a in got if a and b]
        said = f"from {read[0][0].said} to {read[0][1].said}" if read else ""
    out = {}
    for k, (b, a) in pairs.items():
        if a is None or b is None:
            continue
        if p.of == "change":
            out[k] = a - b
        elif b > 0:
            out[k] = (a / b - 1) * 100
    return out, said


def _named(m: Measure, place: str) -> str:
    return _COUNTRY.get(place, place) if m.places == "countries" else place.split(",")[0] if m.places == "cities" else place


_NTH = {1: "", 2: "second-", 3: "third-", 4: "fourth-", 5: "fifth-", 6: "sixth-", 7: "seventh-", 8: "eighth-", 9: "ninth-",
        10: "tenth-"}


async def _rank(p: Part, m: Measure, text: str) -> Optional[Result]:
    """"Phoenix is the fifth-largest city": where a place stands among its kind."""
    if not m.places or p.relation not in ("highest", "lowest") or not 1 <= p.rank <= 50:
        return None
    place = p.place or ("USA" if m.places == "countries" else "")
    got = await _table(p, m)
    if got is None or place not in got[0] or len(got[0]) < 5:
        return None
    table, said = got
    high = p.relation == "highest"
    mine = table[place]
    order = sorted(table.items(), key=lambda x: -x[1] if high else x[1])
    stands = 1 + sum(1 for v in table.values() if (v > mine if high else v < mine))
    level = [k for k, v in table.items() if abs(v - mine) < 1e-9 and k != place]
    good = stands <= p.rank if p.within else stands == p.rank
    if p.alone:
        good = good and not level
    kind = {"countries": "countries", "states": "states", "cities": "cities"}[m.places]
    noun = m.noun if p.of == "level" else f"growth in {m.noun}" if p.of == "percent_change" else f"change in {m.noun}"
    noun = re.sub(r"^(growth|change) in the ", r"\1 in ", noun)
    top = "; ".join(f"{_named(m, k)} {_show_move(m, p.of, v)}" for k, v in order[:max(3, min(p.rank, 5))])
    where = f" {_on(said)}" if p.of == "level" else f" {said}"
    tie = f", level with {len(level)} other{'s' if len(level) > 1 else ''}" if level else ""
    head = (f"{_cap(_named(m, place))} had the {_NTH.get(stands, f'number {stands} ')}{p.relation} {re.sub('^the ', '', noun)} "
            f"among {kind}{where} ({_show_move(m, p.of, mine)}){tie}. The {p.relation}: {top}.")
    r = Reading(mine, said, (when(p.period) or When(date.today(), date.today(), 'Y')).start, "Y")
    rows = await _rows(m, "" if place == "USA" else place)
    shown = [(_cap(_named(m, k)), _show_move(m, p.of, v), k == place) for k, v in order[:6]]
    if not any(c for _, _, c in shown):
        shown.append((_cap(_named(m, place)), _show_move(m, p.of, mine), True))
    dp = datapoint(m, p.measure, r, place, rows, display=_show_move(m, p.of, mine), shown=shown)
    if dp.extra.get("chart"):
        dp.extra.pop("chart")
    return Result(SUPPORTED if good else CONTRADICTED, head, [dp], [], f"number {p.rank}", f"number {stands}")


async def _count(p: Part, m: Measure, text: str) -> Optional[Result]:
    """"Every state but three gained people": how many places meet a condition."""
    ok = _condition(replace(p, figure=""), m)
    by = amount(p.by) if p.by else None
    if p.by:
        if by is None or not m.whole_numbers or p.of != "change":
            return None
        size = by.magnitude if p.relation in ("higher", "above") else -by.magnitude
        ok = lambda v: abs(v - size) < 1e-9
    word_ = p.figure.strip().lower()
    q = amount(p.figure)
    got = await _table(p, m)
    if ok is None or got is None or p.of == "level" or len(got[0]) < 5:
        return None
    table, said = got
    hits = sorted((k for k, v in table.items() if ok(v)), key=lambda k: table[k])
    n = len(hits)
    if re.match(r"(?:every|all|each)\b", word_):
        q = Quantity(float(len(table)), UNKNOWN, raw=p.figure)
    elif re.match(r"(?:no|none|not one|not a single)\b", word_):
        q = Quantity(0.0, UNKNOWN, raw=p.figure)
    if q is None:
        return None
    rel = how(text, p.figure, p.held)
    if q.family == PERCENT:             # "more than half of states"
        out = holds(q, 100.0 * n / len(table), rel)
    elif q.family == "times":
        return None
    else:
        out = holds(replace(q, precision=1.0, approximate=False), float(n), rel if rel != "nearly" else "equals")
    word = ("gained" if p.relation in ("higher", "above") else "lost") + (f" {p.by}" if p.by else "")
    names = f" ({', '.join(_named(m, h) for h in hits)})" if 0 < n <= 6 else ""
    noun = re.sub("^the ", "", m.noun)
    noun = noun.rstrip("s") if by is not None and by.magnitude == 1 else noun
    head = f"{n} of {len(table)} {m.places} {word} {noun} {said}{names}."
    r = Reading(float(n), said, (when(p.period) or When(date.today(), date.today(), 'Y')).start, "Y")
    dp = datapoint(m, p.measure, r, "", [], display=f"{n} {m.places}",
                   shown=[(_named(m, h), _show_move(m, p.of, table[h]), True) for h in hits[:6]] or None)
    return Result(out, head, [dp], [], str(int(q.magnitude)), str(n))


# ------------------------------------------------------------------ several parts, one claim

def combine(results: List[Optional[Result]]) -> Optional[Verdict]:
    """The claim as the conjunction of its parts, each shown."""
    asked = [r for r in results if r is not None and r.outcome == ASKED]
    if asked and len(asked) == len(results):
        return Verdict(verdict=NO_VERDICT, confidence=HIGH, headline=" ".join(r.head for r in asked),
                       reason=NO_VALUE_IN_CLAIM, official_display=asked[0].official,
                       evidence=[d for r in asked for d in r.points],
                       caveats=list(dict.fromkeys(c for r in asked for c in r.caveats)))
    # A bare figure beside a claim adds nothing to judge.
    results = [r for r in results if r is None or r.outcome != ASKED]
    outcome = logic.conjunction(r.outcome if r else None for r in results)
    if outcome is None:
        return None
    known = [r for r in results if r is not None and r.outcome is not None]
    if outcome == CONTRADICTED:             # what makes it false is said first
        known = [r for r in known if r.outcome == CONTRADICTED] + [r for r in known if r.outcome != CONTRADICTED]
    heads, dps, caveats = [], [], []
    for r in known:
        if r.head and r.head not in heads:
            heads.append(r.head)
        for d in r.points:
            if not any(x.series_id == d.series_id and x.label == d.label and x.observed == d.observed
                       and x.extra.get("display") == d.extra.get("display") for x in dps):
                dps.append(d)
        caveats += [c for c in r.caveats if c not in caveats]
    if len(known) < len(results):
        caveats.append("Part of the claim could not be checked; the part that was is wrong.")
    lead = known[0]
    return Verdict(verdict=outcome, confidence=MEDIUM if caveats else HIGH, headline=" ".join(heads[:3]),
                   claimed_display=lead.claimed, official_display=lead.official, evidence=dps, caveats=caveats,
                   comparator=lead.comparator if lead.comparator != "nearly" else "equals")
