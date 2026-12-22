"""CDC / NCHS vital statistics read from data.cdc.gov (Socrata SODA API, no
key needed).

  w9j2-ggv5  NCHS - Death rates and life expectancy at birth (1900-2018):
             year, race ("All Races"), sex ("Both Sexes" | "Male" | "Female"),
             average_life_expectancy
  a5a8-jsrq, ncvk-7amm, ss2j-8ajj, it4f-frdc
             U.S. State Life Expectancy by Sex, 2018 / 2019 / 2020 / 2021:
             state (2021: area), sex ("Total" | "Male" | "Female"),
             leb (2020: le). 2018-2020 carry a "United States" row; 2021 does not.
  xkb8-kh2a  VSRR Provisional Drug Overdose Death Counts: state ("US", "TX"),
             year, month, period ("12 month-ending"), indicator, data_value
             (reported), predicted_value (adjusted for pending investigations)
  bi63-dtpu  NCHS - Leading Causes of Death: United States (1999-2017, final):
             year, cause_name, state, deaths
  9dzk-mvmi  Monthly Provisional Counts of Deaths by Select Causes, 2020-2023:
             year, month, jurisdiction_of_occurrence, one column per cause

  r8kw-7aab  Provisional COVID-19 Death Counts by Week Ending Date and State:
             group ("By Year"), year, state ("United States", "Texas"),
             covid_19_deaths (deaths with COVID-19 on the death certificate)
  t6u2-f84c  Mapping Injury, Overdose, and Violence - National: intent
             ("FA_Deaths", "FA_Homicide", "FA_Suicide", "All_Homicide",
             "All_Suicide"), type ("year"), period ("2022-01-01T00:00:00.000"),
             count
  fpsi-y8tj  the same by state: name ("Texas"), period ("2022"), count_sup

Answers are cached for a week; NCHS revises provisional counts monthly.
"""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

from config import logger
from evidence.cache import cached
from evidence.sources import SourceUnavailable

_WEEK = 7 * 24 * 3600
_BASE = "https://data.cdc.gov/resource"


def page(dataset: str) -> str:
    """The dataset's page on data.cdc.gov, for a reader."""
    return f"https://data.cdc.gov/d/{dataset}"


async def _get(dataset: str, params: Dict[str, str]) -> List[Dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=20.0) as c:
            r = await c.get(f"{_BASE}/{dataset}.json", params=params)
    except httpx.HTTPError as e:
        raise SourceUnavailable("CDC", f"request failed: {e}") from e
    if r.status_code == 404:
        return []
    if r.status_code in (403, 429):
        raise SourceUnavailable("CDC", "data.cdc.gov rate limit reached")
    if r.status_code >= 400:
        raise SourceUnavailable("CDC", f"HTTP {r.status_code}")
    try:
        d = r.json()
    except ValueError:
        return []
    return d if isinstance(d, list) else []


def _q(v: str) -> str:
    """A SoQL string literal."""
    return "'" + str(v).replace("'", "''") + "'"


def _num(v) -> Optional[float]:
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


async def _rows(namespace: str, dataset: str, params: Dict[str, str]) -> List[Dict[str, Any]]:
    async def load():
        return await _get(dataset, params)
    key = dataset + "|" + "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    try:
        return await cached(namespace, key, _WEEK, load) or []
    except SourceUnavailable:
        raise
    except Exception:  # noqa: BLE001 — an odd payload is "not found", not a crash
        logger.exception("data.cdc.gov %s failed", dataset)
        return []


# ------------------------------------------------------------------ life expectancy

LE_HISTORIC = "w9j2-ggv5"
# year: (dataset, place column, value column)
LE_BY_STATE = {
    2018: ("a5a8-jsrq", "state", "leb"),
    2019: ("ncvk-7amm", "state", "leb"),
    2020: ("ss2j-8ajj", "state", "le"),
    2021: ("it4f-frdc", "area", "leb"),
}


# Life expectancy at birth, final data, each year read off the "Mortality in
# the United States" Data Brief for it: (all, male, female, brief number).
# CDC's downloadable national table stops at 2017.
FINAL_LIFE_EXPECTANCY = {2018: (78.7, 76.2, 81.2, 355), 2019: (78.8, 76.3, 81.4, 395), 2020: (77.0, 74.2, 79.9, 427),
                         2021: (76.4, 73.5, 79.3, 456), 2022: (77.5, 74.8, 80.2, 492), 2023: (78.4, 75.8, 81.1, 521),
                         2024: (79.0, 76.5, 81.4, 548)}


async def life_expectancy(year: int, sex: str = "Total", place: str = "United States"
                          ) -> Optional[Dict[str, Any]]:
    """{value, year, sex, place, dataset} for life expectancy at birth.
    sex is "Total", "Male" or "Female"; place "United States" or a state name."""
    if place == "United States" and year in FINAL_LIFE_EXPECTANCY and sex in ("Total", "Male", "Female"):
        *by_sex, n = FINAL_LIFE_EXPECTANCY[year]
        v = by_sex[("Total", "Male", "Female").index(sex)]
        return {"value": v, "shown": f"{v:.1f}", "year": year, "sex": sex, "place": place, "dataset": "", "brief": n}
    if place == "United States" and year <= 2018 and year >= 1900:
        want = {"Total": "Both Sexes"}.get(sex, sex)
        rows = await _rows("cdc_le", LE_HISTORIC, {
            "$where": f"year={_q(year)} AND race={_q('All Races')} AND sex={_q(want)}"})
        v = _num(rows[0].get("average_life_expectancy")) if rows else None
        if v is not None:
            return {"value": v, "shown": rows[0]["average_life_expectancy"], "year": year, "sex": sex,
                    "place": place, "dataset": LE_HISTORIC}
        return None
    spec = LE_BY_STATE.get(year)
    if spec is None:
        return None
    dataset, col, val = spec
    rows = await _rows("cdc_le", dataset, {"$where": f"{col}={_q(place)} AND sex={_q(sex)}"})
    v = _num(rows[0].get(val)) if rows else None
    if v is None:
        return None
    return {"value": v, "shown": rows[0][val], "year": year, "sex": sex, "place": place, "dataset": dataset}


async def national_life_expectancy() -> Dict[int, float]:
    """{year: years}: both sexes, all races, 1900 on."""
    rows = await _rows("cdc_le", LE_HISTORIC, {
        "$where": f"race={_q('All Races')} AND sex={_q('Both Sexes')}", "$limit": "300"})
    out = {int(r["year"]): v for r in rows if (v := _num(r.get("average_life_expectancy"))) is not None}
    return {**out, **{y: got[0] for y, got in FINAL_LIFE_EXPECTANCY.items()}}


# ------------------------------------------------------------------ drug overdoses

OVERDOSE = "xkb8-kh2a"
ALL_DRUGS = "Number of Drug Overdose Deaths"


# Final national counts, each read off the NCHS Data Brief that published it:
# (deaths, brief number). CDC's downloadable final counts stop at 2016
# (dataset xbxb-epbu), and its provisional ones run 1-3% higher.
FINAL_OVERDOSES = {2017: (70237, 329), 2018: (67367, 356), 2019: (70630, 394), 2020: (91799, 428),
                   2021: (106699, 457), 2022: (107941, 491), 2023: (105007, 522), 2024: (79384, 549)}
FINAL_OVERDOSE_DATA = "xbxb-epbu"


def brief(number: int) -> str:
    return f"https://www.cdc.gov/nchs/products/databriefs/db{number}.htm"


async def final_overdoses() -> Dict[int, float]:
    """{year: deaths}: final national counts, 1999 on."""
    rows = await _rows("cdc_overdose_final", FINAL_OVERDOSE_DATA, {
        "$where": "state='United States' AND sex='Both Sexes' AND age_group='All Ages' "
                  "AND race_and_hispanic_origin='All Races-All Origins'", "$limit": "100"})
    out = {int(r["year"]): v for r in rows if (v := _num(r.get("deaths"))) is not None}
    return {**out, **{y: float(n) for y, (n, _) in FINAL_OVERDOSES.items()}}


async def overdose_deaths(year: int, indicator: str = ALL_DRUGS, state: str = "US"
                          ) -> Optional[Dict[str, Any]]:
    """{reported, predicted, year, state, state_name, indicator, percent_complete,
    footnote} for the 12 months ending December of `year`. None when that
    December is not published yet."""
    rows = await _rows("cdc_overdose", OVERDOSE, {
        "$where": (f"state={_q(state)} AND year={_q(year)} AND month={_q('December')} "
                   f"AND period={_q('12 month-ending')} AND indicator={_q(indicator)}")})
    if not rows:
        return None
    r = rows[0]
    reported, predicted = _num(r.get("data_value")), _num(r.get("predicted_value"))
    if reported is None and predicted is None:
        return None
    return {"reported": reported, "predicted": predicted, "year": year, "state": state,
            "state_name": r.get("state_name") or state, "indicator": indicator,
            "percent_complete": _num(r.get("percent_complete")), "footnote": r.get("footnote") or ""}


# ------------------------------------------------------------------ causes of death

LEADING_FINAL = "bi63-dtpu"
MONTHLY_PROVISIONAL = "9dzk-mvmi"
# cause key: (bi63-dtpu cause_name, 9dzk-mvmi column)
CAUSES = {
    "all": ("All causes", "all_cause"),
    "heart": ("Heart disease", "diseases_of_heart"),
    "cancer": ("Cancer", "malignant_neoplasms"),
    "stroke": ("Stroke", "cerebrovascular_diseases"),
    "alzheimers": ("Alzheimer's disease", "alzheimer_disease"),
    "diabetes": ("Diabetes", "diabetes_mellitus"),
    "suicide": ("Suicide", "intentional_self_harm_suicide"),
    "accidents": ("Unintentional injuries", "accidents_unintentional"),
    "clrd": ("CLRD", "chronic_lower_respiratory"),
    "flu_pneumonia": ("Influenza and pneumonia", "influenza_and_pneumonia"),
    "kidney": ("Kidney disease", "nephritis_nephrotic_syndrome"),
    "covid": ("COVID-19", "covid_19_underlying_cause"),
    "liver": ("Chronic liver disease and cirrhosis", ""),
}
# The ten leading causes, final counts, from the Data Briefs for 2023 (its
# table has 2022 beside it) and 2024: {year: (brief number, {cause: deaths})}.
FINAL_CAUSES = {
    2022: (521, {"heart": 702880, "cancer": 608371, "accidents": 227039, "covid": 186552, "stroke": 165393, "clrd": 147382,
                 "alzheimers": 120122, "diabetes": 101209, "kidney": 57937, "liver": 54803}),
    2023: (521, {"heart": 680981, "cancer": 613352, "accidents": 222698, "stroke": 162639, "clrd": 145357,
                 "alzheimers": 114034, "diabetes": 95190, "kidney": 55253, "liver": 52222, "covid": 49932}),
    2024: (548, {"heart": 683491, "cancer": 619876, "accidents": 197449, "stroke": 166852, "clrd": 145643,
                 "alzheimers": 116022, "diabetes": 94445, "kidney": 55081, "liver": 52274, "suicide": 48824}),
}


async def causes_of(year: int) -> Optional[Tuple[Dict[str, float], int, int]]:
    """({cause: deaths}, how many of the top ranks they settle, the brief they
    are from or 0) for a year. Ranks come from the ten leading causes. The
    tables for 1999-2017 hold 2017's ten, and the monthly counts for 2020 and
    2021 leave out liver disease, so only the first eight ranks are settled
    there. None for other years."""
    if year in FINAL_CAUSES:
        n, got = FINAL_CAUSES[year]
        return {k: float(v) for k, v in got.items()}, 10, n
    if 1999 <= year <= 2017:
        rows = await _rows("cdc_causes", LEADING_FINAL, {"$where": f"year={_q(year)} AND state={_q('United States')}"})
        by_name = {name: k for k, (name, _) in CAUSES.items() if k != "all"}
        got = {by_name[r["cause_name"]]: v for r in rows
               if r.get("cause_name") in by_name and (v := _num(r.get("deaths"))) is not None}
        return (got, 8, 0) if len(got) == 10 else None
    if year in (2020, 2021):
        keys = [k for k, (_, col) in CAUSES.items() if col and k != "all"]
        rows = await _rows("cdc_causes", MONTHLY_PROVISIONAL, {
            "$select": "count(*) AS months," + ",".join(f"sum({CAUSES[k][1]}) AS {k}" for k in keys),
            "$where": f"year={_q(year)} AND jurisdiction_of_occurrence={_q('United States')}"})
        if not rows or _num(rows[0].get("months")) != 12:
            return None
        got = {k: v for k in keys if (v := _num(rows[0].get(k))) is not None}
        return (got, 8, 0) if len(got) == len(keys) else None
    return None


async def cause_series(cause: str) -> Dict[int, float]:
    """{year: deaths} for one cause: final counts to 2017 and from 2022, the
    summed monthly ones for 2020 and 2021. 2018 and 2019 are not on data.cdc.gov."""
    name, _ = CAUSES[cause]
    out: Dict[int, float] = {}
    if cause != "covid":
        rows = await _rows("cdc_causes", LEADING_FINAL, {
            "$where": f"state={_q('United States')} AND cause_name={_q(name)}", "$limit": "50"})
        out = {int(r["year"]): v for r in rows if (v := _num(r.get("deaths"))) is not None}
    for year in (2020, 2021, *FINAL_CAUSES):
        got = await causes_of(year)
        if got and cause in got[0]:
            out[year] = got[0][cause]
    return out


# Births registered, each read off the "Births in the United States" Data
# Brief that gives it. CDC's downloadable counts stop at 2018.
FINAL_BIRTHS = {2019: (3747540, 442), 2020: (3613647, 442), 2021: (3664292, 507), 2022: (3667758, 507),
                2023: (3596017, 535), 2024: (3628934, 535)}


async def births() -> Dict[int, float]:
    """{year: births registered in the United States}, 1909 on."""
    rows = await _rows("cdc_births", "e6fc-ccez", {"$limit": "300"})
    out = {int(r["year"]): v for r in rows if (v := _num(r.get("birth_number"))) is not None}
    return {**out, **{y: float(n) for y, (n, _) in FINAL_BIRTHS.items()}}


async def cause_deaths(year: int, cause: str) -> Optional[Dict[str, Any]]:
    """{deaths, year, cause, final, dataset} for the United States: final
    counts for 1999-2017, provisional monthly counts summed for full years
    from 2020. None for other years."""
    name, column = CAUSES[cause]
    if year in FINAL_CAUSES and cause in FINAL_CAUSES[year][1]:
        n, got = FINAL_CAUSES[year]
        return {"deaths": float(got[cause]), "year": year, "cause": cause, "final": True, "dataset": "", "brief": n}
    if 1999 <= year <= 2017:
        rows = await _rows("cdc_causes", LEADING_FINAL, {
            "$where": f"year={_q(year)} AND state={_q('United States')} AND cause_name={_q(name)}"})
        v = _num(rows[0].get("deaths")) if rows else None
        if v is None:
            return None
        return {"deaths": v, "year": year, "cause": cause, "final": True, "dataset": LEADING_FINAL}
    if year >= 2020 and column:
        rows = await _rows("cdc_causes", MONTHLY_PROVISIONAL, {
            "$select": f"sum({column}) AS deaths, count(*) AS months",
            "$where": f"year={_q(year)} AND jurisdiction_of_occurrence={_q('United States')}"})
        if not rows:
            return None
        v, months = _num(rows[0].get("deaths")), _num(rows[0].get("months"))
        if v is None or months != 12:
            return None  # a year still being published
        return {"deaths": v, "year": year, "cause": cause, "final": False, "dataset": MONTHLY_PROVISIONAL}
    return None


def _year_is_over(year: int) -> bool:
    """A count for a year still running is not that year's count."""
    return year < datetime.now(timezone.utc).year


# ------------------------------------------------------------------ COVID-19

COVID = "r8kw-7aab"


async def covid_deaths(year: int, place: str = "United States") -> Optional[Dict[str, Any]]:
    """{involving, underlying?, year, dataset} for a finished year from 2020.

    CDC publishes two official counts. `involving`: COVID-19 anywhere on the
    death certificate (385,676 in 2020). `underlying`: COVID-19 as the cause
    that started the chain (351,829 in 2020), which is the figure in "leading
    causes of death". A claim may quote either, so both come back where the
    second is on data.cdc.gov (the United States, 2020-2022)."""
    if year < 2020 or not _year_is_over(year):
        return None
    rows = await _rows("cdc_covid", COVID, {
        "$where": f"`group`={_q('By Year')} AND state={_q(place)} AND year={_q(year)}"})
    involving = _num(rows[0].get("covid_19_deaths")) if rows else None
    if involving is None:
        return None
    out: Dict[str, Any] = {"involving": involving, "year": year, "dataset": COVID}
    if place == "United States":
        more = await _rows("cdc_causes", MONTHLY_PROVISIONAL, {
            "$select": "sum(covid_19_underlying_cause) AS deaths, count(*) AS months",
            "$where": f"year={_q(year)} AND jurisdiction_of_occurrence={_q('United States')}"})
        if more and _num(more[0].get("months")) == 12 and _num(more[0].get("deaths")):
            out["underlying"] = _num(more[0].get("deaths"))
    return out


# ------------------------------------------------------------------ firearms, homicide, suicide

INJURY_US = "t6u2-f84c"
INJURY_STATE = "fpsi-y8tj"
# what a claim counts: the dataset's name for it
INTENTS = {
    "firearm": "FA_Deaths",
    "firearm_homicide": "FA_Homicide",
    "firearm_suicide": "FA_Suicide",
    "homicide": "All_Homicide",
    "suicide": "All_Suicide",
}


async def injury_deaths(year: int, kind: str, state_name: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """{deaths, year, kind, dataset} from CDC's injury and violence counts
    (death certificates), for the United States or one state, for a finished
    year from 2019. None when the year or place is not published, or the
    state's count is suppressed for being small."""
    if year < 2019 or not _year_is_over(year):
        return None
    intent = INTENTS[kind]
    if state_name:
        rows = await _rows("cdc_injury", INJURY_STATE, {
            "$where": f"name={_q(state_name)} AND intent={_q(intent)} AND period={_q(year)}"})
        value = _num(rows[0].get("count_sup")) if rows else None
        dataset = INJURY_STATE
    else:
        rows = await _rows("cdc_injury", INJURY_US, {
            "$where": f"type={_q('year')} AND intent={_q(intent)} AND period={_q(f'{year}-01-01T00:00:00.000')}"})
        value = _num(rows[0].get("count")) if rows else None
        dataset = INJURY_US
    if value is None:
        return None
    return {"deaths": value, "year": year, "kind": kind, "dataset": dataset}


# ------------------------------------------------------------------ overdose deaths, month by month

_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                "November", "December")


async def overdose_series(state: str = "US") -> List[tuple]:
    """[(year, month, deaths)]: drug overdose deaths in the 12 months ending
    each month (CDC's provisional counts; its predicted value, which allows
    for records still coming in, where it gives one)."""
    rows = await _rows("cdc_overdose", OVERDOSE, {
        "$where": f"state={_q(state)} AND period={_q('12 month-ending')} AND indicator={_q(ALL_DRUGS)}",
        "$limit": "2000"})
    out = []
    for r in rows:
        value = _num(r.get("predicted_value")) or _num(r.get("data_value"))
        try:
            out.append((int(r["year"]), _MONTH_NAMES.index(r["month"]) + 1, value))
        except (KeyError, ValueError, TypeError):
            continue
    return sorted(x for x in out if x[2] is not None)
