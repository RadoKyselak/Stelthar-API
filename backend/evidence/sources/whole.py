"""Whole official series, one download each: what a claim that compares, ranks
or calls something a record has to be checked against.

  eia_total(msn)        EIA Monthly Energy Review, annual, 1949 on
  fbi(offense, state)   FBI Crime Data Explorer, one offense by year, 1985 on
  overdoses(state)      CDC overdose deaths by calendar year: final counts from
                        1999, then provisional ones
  infant_mortality()    CDC/NCHS infant deaths per 1,000 live births, 1915 on
  uninsured()           Census CPS ASEC, uninsured all year, 2013 on
  spm_poverty(group)    Census Supplemental Poverty Measure, 2009 on
  apportionment()       decennial census: each state's people and House seats, 1910 on
  city_census()         decennial census: every place's people, 2000 on
  debt_daily()          Treasury's Debt to the Penny, every business day since April 1993
  world(code, year)     World Bank: one indicator for every country in a year

Each returns what the agency published. A year an agency has not finished
publishing is left out, never estimated. Every loader is cached; an outage
raises SourceUnavailable, which is not the same as "no such figure".
"""
import asyncio
import csv
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

import config
from evidence.cache import cached
from evidence.sources import SourceUnavailable

_DAY = 24 * 3600
_WEEK = 7 * _DAY
Rows = List[Tuple[date, float]]


async def _fetch(source: str, url: str, params: Optional[Dict[str, str]] = None, headers: Optional[Dict] = None,
                 timeout: float = 30.0) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            r = await c.get(url, params=params, headers=headers)
    except httpx.HTTPError as e:
        raise SourceUnavailable(source, f"request failed: {type(e).__name__}") from e
    if r.status_code >= 400:
        raise SourceUnavailable(source, f"HTTP {r.status_code}")
    return r


def _json(r: httpx.Response, source: str) -> Any:
    try:
        return r.json()
    except ValueError as e:
        raise SourceUnavailable(source, "answered with something that is not data") from e


def _float(v) -> Optional[float]:
    try:
        return None if v in (None, "") else float(str(v).replace(",", ""))
    except ValueError:
        return None


def _years(pairs) -> Rows:
    return [(date(int(y), 1, 1), float(v)) for y, v in pairs]


# ------------------------------------------------------------------ EIA

EIA_PAGE = "https://www.eia.gov/totalenergy/data/monthly/"


async def eia_total(msn: str) -> Rows:
    async def load():
        r = await _fetch("EIA", "https://api.eia.gov/v2/total-energy/data/", {
            "frequency": "annual", "data[0]": "value", "facets[msn][]": msn, "sort[0][column]": "period",
            "sort[0][direction]": "asc", "length": "200", "api_key": config.DATA_GOV_API_KEY or "DEMO_KEY"})
        rows = ((_json(r, "EIA") or {}).get("response") or {}).get("data") or []
        return [[int(x["period"]), v] for x in rows if (v := _float(x.get("value"))) is not None]
    return _years(await cached("whole_eia", msn, _WEEK, load) or [])


# ------------------------------------------------------------------ FBI

async def fbi(offense: str, state: str = "", place: str = "United States") -> List[Dict[str, float]]:
    """[{year, count, rate, coverage}] for each finished year, oldest first."""
    from evidence.sources import fbi_crime
    last = datetime.now(timezone.utc).year - 1

    async def load():
        path = f"/summarized/state/{state}/{offense}" if state else f"/summarized/national/{offense}"
        d = await fbi_crime._get(path, {"from": "01-1985", "to": f"12-{last}"})
        years = (fbi_crime.read_year(d, y, place) for y in range(1985, last + 1))
        return [{k: y[k] for k in ("year", "count", "rate", "coverage")} for y in years if y]
    return await cached("whole_fbi", f"{state or 'US'}|{offense}|{last}", _WEEK, load) or []


# ------------------------------------------------------------------ CDC

async def _cdc(dataset: str, params: Dict[str, str]) -> List[Dict[str, Any]]:
    from evidence.sources import cdc
    return await cdc._rows("whole_cdc", dataset, params)


async def overdoses(state: str = "US") -> Rows:
    """Overdose deaths in each calendar year (the 12 months ending December)."""
    rows = await _cdc("xkb8-kh2a", {
        "$where": f"state='{state}' AND month='December' AND period='12 month-ending' "
                  "AND indicator='Number of Drug Overdose Deaths'", "$limit": "100"})
    got = {int(r["year"]): v for r in rows
           if (v := _float(r.get("predicted_value")) or _float(r.get("data_value"))) is not None}
    if state == "US":
        from evidence.sources import cdc
        got.update(await cdc.final_overdoses())
    return _years(sorted(got.items()))


async def infant_mortality() -> Rows:
    """Final rates where NCHS has published them, then its provisional ones."""
    old, mid, new = await asyncio.gather(
        _cdc("epev-k6ss", {"$where": "type='Infant'", "$limit": "200"}),
        _cdc("nfuu-hu6j", {"$where": "stub_name='Total' AND unit_num=1", "$limit": "100"}),
        _cdc("jqwm-z2g9", {"$where": "indicator='Infant mortality' AND year_and_quarter like '%Q4'",
                           "$limit": "100"}))
    got: Dict[int, float] = {}
    for r in new:
        if (v := _float(r.get("rate"))) is not None:
            got[int(r["year_and_quarter"][:4])] = v
    for r in mid:
        if (v := _float(r.get("estimate"))) is not None:
            got[int(r["year"])] = v
    for r in old:
        if (v := _float(r.get("mortality_rate"))) is not None:
            got[int(r["year"])] = v
    return _years(sorted(got.items()))


# ------------------------------------------------------------------ Census

_X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_P60 = "https://www2.census.gov/programs-surveys/demo/tables/p60/"


def sheet(content: bytes) -> List[List[str]]:
    """The first sheet of an .xlsx file as rows of text, by column position."""
    try:
        z = zipfile.ZipFile(io.BytesIO(content))
        names = z.namelist()
        shared: List[str] = []
        if "xl/sharedStrings.xml" in names:
            shared = ["".join(t.text or "" for t in si.iter(f"{_X}t"))
                      for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(f"{_X}si")]
        first = sorted(n for n in names if n.startswith("xl/worksheets/sheet"))[0]
        root = ET.fromstring(z.read(first))
    except (zipfile.BadZipFile, ET.ParseError, IndexError, KeyError):
        return []
    out = []
    for row in root.iter(f"{_X}row"):
        cells: Dict[int, str] = {}
        for c in row.findall(f"{_X}c"):
            v = c.find(f"{_X}v")
            text = v.text if v is not None and v.text else ""
            if c.get("t") == "s" and text:
                text = shared[int(text)]
            col = 0
            for ch in re.match(r"[A-Z]*", c.get("r") or "").group(0):
                col = col * 26 + ord(ch) - 64
            cells[col or len(cells) + 1] = text
        out.append([cells.get(i, "") for i in range(1, max(cells, default=0) + 1)])
    return out


def _year_cell(cell: str) -> Optional[int]:
    """"2024", or "20243" where a footnote mark follows the year."""
    m = re.match(r"\s*((?:19|20)\d\d)\d{0,2}\s*$", str(cell))
    return int(m.group(1)) if m else None


async def _report_file(name: str) -> List[List[str]]:
    """A table from the newest Census income, poverty or coverage report that
    carries it. The reports are numbered folders; the newest has every year."""
    async def load():
        r = await _fetch("CENSUS", _P60)
        numbers = sorted({int(n) for n in re.findall(r'href="(\d{3})/"', r.text)}, reverse=True)[:12]

        async def has(n: int):
            try:
                got = await _fetch("CENSUS", f"{_P60}{n}/")
            except SourceUnavailable:
                return None
            return n if f'href="{name}"' in got.text else None
        newest = max((n for n in await asyncio.gather(*(has(n) for n in numbers)) if n), default=None)
        if newest is None:
            return None
        return sheet((await _fetch("CENSUS", f"{_P60}{newest}/{name}")).content)
    return await cached("whole_census", f"p60|{name}", _WEEK, load) or []


def read_uninsured(rows: List[List[str]]) -> List[Tuple[int, float]]:
    """The all-people column. A year given twice (a new processing system)
    keeps the later row, the one comparable with what follows."""
    got: Dict[int, float] = {}
    for r in rows:
        y = _year_cell(r[0]) if r else None
        v = _float(r[1]) if y and len(r) > 1 else None
        if v is not None and v < 50:
            got[y] = round(v, 1)
    return sorted(got.items())


async def uninsured() -> Rows:
    return _years(read_uninsured(await _report_file("uninsured-rate.xlsx")))


def read_spm(rows: List[List[str]], child: bool) -> List[Tuple[int, float]]:
    """Table B-2's first block (all races): percent below the SPM threshold.
    Columns run total, number, margin, percent, margin for each age group."""
    got: Dict[int, float] = {}
    started = False
    for r in rows:
        first = str(r[0]).strip() if r else ""
        if first.upper() == "ALL RACES":
            started = True
            continue
        if not started:
            continue
        y = _year_cell(first)
        if y is None:
            if first:
                break           # the next race's block
            continue
        cells = [c for c in r[1:] if str(c).strip()]
        at = 8 if child else 3
        v = _float(cells[at]) if len(cells) > at else None
        if v is not None and v < 60 and y not in got:
            got[y] = round(v, 1)
    return sorted(got.items())


async def spm_poverty(child: bool = False) -> Rows:
    return _years(read_spm(await _report_file("tableB-2.xlsx"), child))


_APPORTIONMENT = "https://www2.census.gov/programs-surveys/decennial/2020/data/apportionment/apportionment.csv"


async def apportionment() -> Dict[str, Dict[str, List[Optional[float]]]]:
    """{state: {"2020": [people, House seats or None]}}, 1910 to 2020."""
    async def load():
        r = await _fetch("CENSUS", _APPORTIONMENT)
        out: Dict[str, Dict[str, List]] = {}
        for rec in csv.DictReader(io.StringIO(r.text)):
            if rec.get("Geography Type") not in ("State", "Nation"):
                continue
            people = _float(rec.get("Resident Population"))
            if people is not None:
                out.setdefault(rec["Name"], {})[rec["Year"]] = [people, _float(rec.get("Number of Representatives"))]
        return out
    return await cached("whole_census", "apportionment", 30 * _DAY, load) or {}


_PLACES = (("2020", "dec/pl", "P1_001N"), ("2010", "dec/sf1", "P001001"), ("2000", "dec/sf1", "P001001"))


async def city_census() -> Dict[str, Dict[str, float]]:
    """{"Phoenix, Arizona": {"2000": ..., "2010": ..., "2020": ...}} for places
    of 50,000 people or more in any of the three counts."""
    async def load():
        async def one(year, dataset, var):
            params = {"get": f"NAME,{var}", "for": "place:*", "in": "state:*"}
            if config.CENSUS_API_KEY:
                params["key"] = config.CENSUS_API_KEY
            r = await _fetch("CENSUS", f"https://api.census.gov/data/{year}/{dataset}", params, timeout=60.0)
            return year, _json(r, "CENSUS")[1:]
        out: Dict[str, Dict[str, float]] = {}
        for year, rows in await asyncio.gather(*(one(*p) for p in _PLACES)):
            for name, n, state, place in rows:
                slot = out.setdefault(f"{state}{place}", {"name": name})
                slot[year] = float(n)
                if year == "2020":
                    slot["name"] = name
        keep = {}
        for v in out.values():
            if max(v.get(y, 0) for y, _, _ in _PLACES) >= 50000:
                city, _, state = v.pop("name").partition(", ")
                plain = re.sub(r"\s+(?:city|town|village|CDP|municipality|urban county|unified government|"
                               r"metro(?:politan)? government|consolidated government)?(?:\s*\(balance\))?$", "", city)
                keep[f"{plain}, {state}"] = v
        return keep
    return await cached("whole_census", "places|2000-2020|50k", 30 * _DAY, load) or {}


# ------------------------------------------------------------------ Treasury

DEBT_PAGE = "https://fiscaldata.treasury.gov/datasets/debt-to-the-penny/debt-to-the-penny"


async def debt_daily() -> Rows:
    async def load():
        r = await _fetch("TREASURY", "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/"
                                     "debt_to_penny", {"fields": "record_date,tot_pub_debt_out_amt", "format": "csv",
                                                       "page[size]": "10000", "sort": "record_date"})
        return [[d, v] for d, v in list(csv.reader(io.StringIO(r.text)))[1:] if _float(v) is not None]
    got = await cached("whole_treasury", "debt_to_penny", 6 * 3600, load) or []
    return [(date.fromisoformat(d), float(v)) for d, v in got]


# ------------------------------------------------------------------ World Bank

async def world(code: str, year: int) -> Dict[str, float]:
    """{ISO3: value} for every country (not the regional totals) in a year."""
    from evidence.sources import worldbank

    async def load():
        d = await worldbank._get(f"/country/all/indicator/{code}", {"date": str(year), "per_page": "400"})
        return {r["countryiso3code"]: float(r["value"]) for r in worldbank._rows(d) or []
                if r.get("countryiso3code") and r.get("value") is not None}
    got = await cached("whole_world", f"{code}|{year}", _WEEK, load) or {}
    real = {c["iso3"] for c in await worldbank.countries()}
    return {k: v for k, v in got.items() if k in real}
