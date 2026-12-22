"""Claims about what a regulator did: FDA approvals, labels, recalls and
shortages (services/fda.py), FTC fraud data and rules (services/ftc.py), and
what happened to a bill in Congress or a state legislature (services/bills.py),
how members voted and whom the Senate confirmed (services/votes.py), and
executive orders and federal rules (services/register.py).

These are facts, not figures: "Ozempic is approved for weight loss" is
settled by the label FDA approved, "the FTC banned noncompetes" by the
Federal Register. Each check reads the agency's own record, says what it
shows, and links to it. The rules here read the claim for free; a phrasing
they miss reaches them through the interpreter's "regulatory" query.
"""
import re
from dataclasses import replace
from typing import List, Optional, Sequence

from claims.verdict import CONTRADICTED, HIGH, SUPPORTED, Verdict, assess
from evidence.datapoint import POINT_IN_TIME, Datapoint, Geography, Period
from evidence.excerpt import make as make_excerpt, row as ex_row
from evidence.units import UNKNOWN, Quantity, parse_quantity

NEGATION = re.compile(r"\b(not|never|isn'?t|wasn'?t|hasn'?t|haven'?t|aren'?t|weren'?t|doesn'?t|"
                      r"don'?t|didn'?t|no longer|unapproved|without)\b", re.I)


def fact(source: str, label: str, official: str, url: str, *, year: Optional[int] = None,
         record_date: str = "", basis: str = "", rows: Sequence = (), series_id: str = "",
         units: str = "", note: str = "", magnitude: Optional[float] = None, family: str = UNKNOWN) -> Datapoint:
    """A Datapoint for a fact that is not a number: shown as `official`."""
    shown = list(rows) or [ex_row(label, official, cited=True)]
    return Datapoint(
        quantity=Quantity(magnitude=float(year or 0) if magnitude is None else float(magnitude),
                          family=family, raw=""),
        metric="regulatory_record", label=label,
        observed=Period(year=year, kind=POINT_IN_TIME, basis=basis, record_date=record_date or None),
        geography=Geography.national(), source=source, source_url=url,
        series_id=series_id or None,
        extra={"display": official, "publisher_short": source,
               "excerpt": make_excerpt(shown, units=units, note=note)},
    )


def verdict(outcome: str, headline: str, dps: List[Datapoint], *, caveats=(), claimed: str = "",
            confidence: str = HIGH) -> Verdict:
    return Verdict(verdict=outcome, confidence=confidence, headline=headline,
                   claimed_display=claimed, official_display=dps[0].extra.get("display", "") if dps else "",
                   evidence=list(dps), caveats=list(caveats))


def figure_check(parsed, figure_text: str, dp: Datapoint, text: str, family: str) -> Optional[Verdict]:
    """A number the agency published, judged by the same rules as every figure."""
    claimed = parse_quantity(figure_text)
    if claimed is None:
        return None
    claimed = replace(claimed, family=family)
    if family == UNKNOWN and claimed.magnitude < 1000 and not claimed.approximate:
        claimed = replace(claimed, precision=1.0)  # "60 novel drugs" means 60, not 55-64
    at = text.lower().find(figure_text.lower())
    before = text[max(0, at - 24):max(at, 0)].lower()
    comp = "equals"
    if re.search(r"\b(more than|over|above|exceed(?:ed|s|ing)?|topped|at least)\s*$", before):
        comp = "greater than"
    elif re.search(r"\b(less than|under|below|fewer than|nearly|almost)\s*$", before):
        comp = "less than"
    from claims import logic
    if at >= 0 and logic.denied(text, at):
        comp = logic.negate(comp)       # "did not approve more than 50": at most 50
    pc = replace(parsed, metric=None, year=dp.observed.year, month=None, quarter=None, geography=None,
                 claimed_value=claimed, comparator=comp, all_values=[], all_years=[dp.observed.year],
                 negated=False, claimed_upper=None, excluded_value=None)
    return assess(pc, [dp])


_FDA_TOPIC = re.compile(r"\bFDA\b|\bFood and Drug Administration\b|\bblack[- ]box\b|\bboxed warning\b|"
                        r"\bapproved (?:for|to treat)\b|\brecalled\b|\bdrug shortages?\b", re.I)
_FTC_TOPIC = re.compile(r"\bFTC\b|\bFederal Trade Commission\b|\bConsumer Sentinel\b|\bnon-?competes?\b|"
                        r"\bclick[- ]to[- ]cancel\b|\bjunk fees?\b", re.I)

_FDA_HINT = (
    "The claim is about an FDA action. Check FDA's own records: Drugs@FDA "
    "(accessdata.fda.gov/scripts/cder/daf) for approvals and dates, the Purple Book for "
    "biologics, the approved label (DailyMed) for approved uses and boxed warnings, FDA "
    "enforcement reports and recall notices, the FDA drug shortage database, and FDA "
    "announcements. Meat, poultry and egg-product recalls are run by USDA's Food Safety and "
    "Inspection Service (fsis.usda.gov), not FDA. For devices, approval (PMA) and clearance "
    "(510(k)) differ: say which applies. In OFFICIAL_VALUE give the record itself, such as "
    "\"approved June 4, 2021\" or \"Class I recall, July 2024\".")
_FTC_HINT = (
    "The claim is about the FTC. Check ftc.gov press releases and the Consumer Sentinel "
    "Network Data Book for fraud figures (reports people filed, by calendar year), and the "
    "Federal Register (federalregister.gov) for a rule's text and status: a rule can be "
    "published, then set aside by a court or withdrawn. In OFFICIAL_VALUE give the figure or "
    "the rule's status as of today.")


_BILL_HINT = (
    "The claim is about a bill's record. For a federal bill, check Congress.gov "
    "(congress.gov/bill/...): its actions, the recorded votes in each chamber, whether the "
    "President signed or vetoed it, and its Public Law number. For a state bill, check the "
    "state legislature's own bill page. Bill numbers restart every Congress and every session: "
    "name which one. In OFFICIAL_VALUE give the record, such as \"signed into law July 4, 2025\" "
    "or \"passed the House 218-214, pending in the Senate\".")


_VOTE_HINT = (
    "The claim is about a recorded vote in Congress. Check the chamber's own roll call: "
    "senate.gov (Legislation & Records, Roll Call Votes) for the Senate, clerk.house.gov/Votes "
    "for the House, or the bill's Actions tab on Congress.gov, which links to each roll call. "
    "Name the roll call number and date. A bill passed by voice vote or unanimous consent has "
    "no recorded vote. In OFFICIAL_VALUE give the record, such as \"voted Nay, roll call 325, "
    "August 7, 2022\" or \"confirmed 53-47, April 7, 2022\".")
_REGISTER_HINT = (
    "The claim is about an executive order or a federal rule. Check the Federal Register "
    "(federalregister.gov): executive orders are listed by president and year with their "
    "number and signing date; a rule is published as proposed, then final, with an effective "
    "date, and can later be blocked by a court or withdrawn. In OFFICIAL_VALUE give the record, "
    "such as \"Executive Order 14155, signed January 20, 2025\" or \"final rule published "
    "April 26, 2024\", and say if it is no longer in force.")


_FOOD_COST_TOPIC = re.compile(r"\b(thrifty food plan|food plans?|cost of food|SNAP|food stamps|"
                              r"EBT|WIC|school (?:lunch|meals?))\b", re.I)
_FOOD_COST_HINT = (
    "The claim is about USDA food assistance or food costs. Check USDA's Food and Nutrition "
    "Service (fns.usda.gov): the monthly Cost of Food reports for the four USDA Food Plans "
    "(Thrifty, Low-Cost, Moderate-Cost, Liberal), by family type and month, and SNAP maximum "
    "allotments by household size and fiscal year (the June Thrifty Food Plan cost sets the "
    "next year's maximum SNAP benefit for four). Name the month or fiscal year.")
_NUTRITION_HINT = (
    "The claim is about what is in a food. Check USDA FoodData Central (fdc.nal.usda.gov), "
    "using the food as eaten (raw or cooked as the claim implies) and the portion the claim "
    "names; say which food entry and portion weight you used. Amounts vary with size and "
    "variety, so within about 10% is a match.")


def topic(text: str) -> str:
    """What a claim is about, for routing a miss to search: "bill", "fda", "ftc",
    "food_cost", "nutrition", "crime", "health" or ""."""
    t = text or ""
    from services import bills, register, votes
    if votes.topic(t):
        return "vote"
    if bills.read(t) is not None:
        return "bill"
    if register.topic(t):
        return "register"
    if _FDA_TOPIC.search(t):
        return "fda"
    if _FTC_TOPIC.search(t):
        return "ftc"
    from services import shutdowns
    if shutdowns.topic(t):
        return "shutdown"
    if _FOOD_COST_TOPIC.search(t):
        return "food_cost"
    from services import crime, health, nutrition
    if nutrition.read(t) is not None:
        return "nutrition"
    if crime.read(t) is not None:
        return "crime"
    if health.read(t) is not None:
        return "health"
    return ""


def search_hint(text: str) -> str:
    """Where the web search should look, when the free check could not settle it."""
    from services import crime, health
    return {"vote": _VOTE_HINT, "register": _REGISTER_HINT, "bill": _BILL_HINT, "fda": _FDA_HINT, "ftc": _FTC_HINT, "food_cost": _FOOD_COST_HINT,
            "nutrition": _NUTRITION_HINT, "crime": crime.SEARCH_HINT,
            "health": health.SEARCH_HINT}.get(topic(text), "")


_MARGIN = re.compile(r"\bby\s+(?:(?:just|only|a|an)\s+)*(?P<n>single|one|two|three|four|five|six|seven|eight|nine|ten|\d{1,3})"
                     r"[- ]votes?\b(?!\s+of\b|\s*(?:to|-|–|against)\s*\d)", re.I)
_SMALL = {"single": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
          "ten": 10}


def _with_margin(text: str, v: Verdict) -> Verdict:
    """"Passed by one vote", held to the tally the answer already shows."""
    both = re.search(r"\bby\s+(\d{1,3})\s+votes\s+(?:to|against)\s+(\d{1,3})\b", text or "", re.I)
    if both and v.verdict == SUPPORTED:     # "by 53 votes to 47" is the count itself
        same = f"{both.group(1)}–{both.group(2)}" in (v.headline or "").replace("-", "–")
        return replace(v, rule=f"{v.rule}+margin") if same else v
    m = _MARGIN.search(text or "")
    tallies = {tuple(map(int, t)) for t in re.findall(r"\b(\d{1,3})[–-](\d{1,3})\b", v.headline or "")}
    if m is None or v.verdict != SUPPORTED or len(tallies) != 1:
        return v
    said, ((yea, nay),) = _SMALL.get(m.group("n").lower()) or int(m.group("n")), tallies
    gap = abs(yea - nay)
    if said == yea and said > 20:   # "confirmed by 53 votes": how many, not by how many
        return replace(v, rule=f"{v.rule}+margin")
    if gap == said:
        return replace(v, rule=f"{v.rule}+margin")
    if abs(gap - said) == 1:
        return v                    # "one vote" said of 51-49: one vote the other way ties it
    if not re.search(r"\bconfirm|\bnominat|\bnominee", text, re.I):
        return v                    # a bill can pass a chamber twice, by two margins, and this is one of them
    return replace(v, verdict=CONTRADICTED, rule=f"{v.rule}+margin",
                   headline=f"{v.headline} That is a margin of {gap}, not {said}.")


async def check(text: str, parsed) -> Optional[Verdict]:
    """A claim checked against the publisher's own record (Congress.gov and
    state legislatures, FDA, FTC, USDA, FBI, CDC, World Bank), or None."""
    from services import bills, causes, crime, fda, ftc, health, nutrition, register, shutdowns, votes, worldbank
    for name, module in (("votes", votes), ("bills", bills), ("fda", fda), ("ftc", ftc), ("register", register),
                         ("nutrition", nutrition), ("crime", crime), ("causes", causes), ("health", health),
                         ("worldbank", worldbank),
                         ("shutdowns", shutdowns)):
        v = await module.check(text, parsed)
        if v is not None:
            v = replace(v, rule=v.rule or name)         # a module may name the narrower branch that answered
            return _with_margin(text, v) if name in ("votes", "bills") else v
    return None
