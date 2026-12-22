"""Which causes of death rank where, from CDC's counts.

    "Heart disease is the leading cause of death"     "COVID was still a top-three killer in 2023"
    "In 2021 only heart disease and cancer killed more Americans than COVID"
    "COVID killed more Americans in 2021 than heart disease or cancer did"

Ranks are worked out from the year's deaths by underlying cause, the way CDC
ranks them: the ten leading causes, or fewer where the published table leaves
a cause out (evidence/sources/cdc.py). National and all ages only; a claim
about a state, an age or a sex is left to the other checks.
"""
import re
from typing import Dict, List, Optional, Tuple

from claims.coverage import denied_near, kinds
from claims.verdict import CONTRADICTED, HIGH, MEDIUM, SUPPORTED, Verdict
from evidence.excerpt import row as ex_row
from evidence.sources import cdc
from evidence.units import PERSONS
from services.regulatory import NEGATION, fact, verdict

# cause key: (how a claim names it, how the answer does)
NAMES: Dict[str, Tuple[str, str]] = {
    "heart": (r"heart (?:disease|attacks?|problems?)|cardiac disease|diseases? of the heart", "heart disease"),
    "cancer": (r"cancers?", "cancer"),
    "stroke": (r"strokes?", "stroke"),
    "alzheimers": (r"alzheimer['’]?s?(?: disease)?", "Alzheimer's disease"),
    "diabetes": (r"diabetes", "diabetes"),
    "suicide": (r"suicides?", "suicide"),
    "accidents": (r"unintentional injur(?:y|ies)|accidents?|accidental (?:deaths?|injur(?:y|ies))", "unintentional injuries"),
    "clrd": (r"chronic lower respiratory diseases?", "chronic lower respiratory diseases"),
    "flu_pneumonia": (r"(?:the )?(?:flu|influenza)(?: (?:and|or) pneumonia)?", "influenza and pneumonia"),
    "kidney": (r"kidney disease", "kidney disease"),
    "covid": (r"covid(?:[- ]?19)?|(?:the )?coronavirus", "COVID-19"),
    "liver": (r"(?:chronic )?liver disease(?: and cirrhosis)?", "chronic liver disease"),
}
_ANY = "|".join(p for p, _ in NAMES.values())
_C = rf"(?:{_ANY})"
_LIST = rf"{_C}(?:(?:\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or)\s+){_C})*"
_NUM = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9,
        "tenth": 10}
_KILLER = r"(?:killers?|causes? of (?:death|mortality))"
_RANKED = re.compile(
    rf"\b(?P<c>{_C})\b(?P<mid>[^.;,]{{0,60}}?)\b(?:(?P<nth>{'|'.join(_ORD)}|\d{{1,2}}(?:st|nd|rd|th))[- ]"
    rf"(?:leading|biggest|largest|most common|top)|(?:no\.?|number)\s*(?P<n>\d{{1,2}}|one|{'|'.join(_NUM)})|"
    rf"(?P<top>leading|biggest|largest|top|deadliest|most common))\s+{_KILLER}", re.I)
_AMONG = re.compile(rf"\b(?P<c>{_C})\b(?P<mid>[^.;,]{{0,60}}?)\btop[- ](?P<n>\d{{1,2}}|{'|'.join(_NUM)})\b(?:\s+\w+)?\s+{_KILLER}",
                    re.I)
_ONLY = re.compile(rf"\bonly\s+(?P<above>{_LIST})\s+(?:killed|caused|claimed|took|kills?|causes?)\b[^.;,]{{0,40}}?\bmore\b[^.;,]"
                   rf"{{0,40}}?\bthan\s+(?P<c>{_C})\b", re.I)
_MORE = re.compile(rf"\b(?P<c>{_C})\s+(?:\w+\s+)?(?:killed|kills?|caused|causes?|claimed|claims?|took)\b[^.;,]{{0,30}}?\b"
                   rf"(?P<way>more|fewer)\b[^.;,]{{0,60}}?\bthan\s+(?P<than>{_LIST})\b(?P<tail>[^.;]*)", re.I)
_DIED = re.compile(rf"\b(?P<way>more|fewer)\s+(?:americans|people)\s+(?:die|died|were killed)\b[^.;,]{{0,20}}?\b(?:of|from|by|due to)\s+"
                   rf"(?P<c>{_C})\b[^.;,]{{0,30}}?\bthan\s+(?:of\s+|from\s+|by\s+)?(?P<than>{_LIST})\b(?P<tail>[^.;]*)", re.I)
# Not the national count of everyone, or a kind of a cause that has no count here.
_OTHER = re.compile(r"\b(?:ages?|aged|under \d+|over \d+|young\w*|older|world\w*|global\w*|countr(?:y|ies)|rates?|per capita|"
                    r"lung|breast|colon|colorectal|prostate|pancreatic|skin|ovarian|brain|car|traffic|gun|firearm\w*|overdoses?|"
                    r"drugs?|months?|weeks?|daily|since|ever|history|combined with|will|projected)\b", re.I)
_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
# The words a claim about the ranking can be made of. Any other word narrows
# the cause ("motorcycle"), the people ("among firefighters") or what is
# counted ("amputations"), or changes what is said ("overtaken by", "it is a
# myth that"), and the claim is left to a reader that takes the whole sentence.
_KNOWN = frozenset("""
the a an of in on for to and or did does do is are was were be been has have had it its that this than more fewer by as at with from any other
not isn't wasn't aren't weren't isnt wasnt didn't doesn't didnt only just still actually really also
u.s us usa united states america american americans people nation nation's country's nationwide nationally national americas america's lives
death deaths dead die dies died kill kills killed killer killers killing cause causes caused claim claims claimed took takes mortality
leading biggest largest top deadliest common most number no one two three four five six seven eight nine ten
first second third fourth fifth sixth seventh eighth ninth tenth among
ranked rank ranks ranking remains remained became stayed came year year's overall total each both either combined together put
according cdc cdc's data figures final count counts says said shows show reported reports centers disease control prevention
calendar during alone
""".split())


def _only_known(t: str, read: str) -> bool:
    """Whether the sentence, less its causes, says nothing this rule cannot
    read. A number has to be a year or part of what was read ("1 to 44" is an age)."""
    ours = set(re.findall(r"\d+", read))
    rest = re.sub(rf"\b{_C}\b", " ", re.sub(r"\b[Uu]\.[Ss]\.?(?:[Aa]\.?)?", " us ", t), flags=re.I)
    return all(w in _KNOWN or re.fullmatch(r"(?:19|20)\d\d", w) or re.sub(r"(?:st|nd|rd|th)$", "", w) in ours
               for w in re.findall(r"[a-z0-9][a-z0-9'.]*[a-z0-9]|[a-z0-9]", rest.lower().replace("\u2019", "'").replace("-", " ")))


def _key(name: str) -> Optional[str]:
    return next((k for k, (p, _) in NAMES.items() if re.fullmatch(p, name.strip(), re.I)), None)


def _keys(names: str) -> List[Optional[str]]:
    return [_key(m.group(0)) for m in re.finditer(rf"\b{_C}\b", names, re.I)]


def _named_together(t: str, m) -> List[Optional[str]]:
    """Every cause in the list that ends with the one matched: "cancer and heart disease are"."""
    lists = [x for x in re.finditer(rf"\b{_LIST}\b", t, re.I) if x.start() <= m.start("c") < x.end()]
    return _keys(lists[0].group(0)) if lists else []


def _whole(s: str) -> int:
    s = s.lower()
    return 1 if s == "one" else _NUM.get(s) or _ORD.get(s) or int(re.sub(r"\D", "", s))


def _nth(n: int) -> str:
    end = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return "leading" if n == 1 else f"{n}{end} leading"


def _said(k: str) -> str:
    return NAMES[k][1]


def _and(items: List[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


async def check(text: str, parsed) -> Optional[Verdict]:
    t = " ".join((text or "").split())
    m = _ONLY.search(t) or _AMONG.search(t) or _RANKED.search(t) or _MORE.search(t) or _DIED.search(t)
    if m is None or _OTHER.search(t) or "group" in kinds(t) or not _only_known(t, m.group(0)):
        return None
    if m.re is _MORE and not re.search(r"\b(?:kill\w*|deaths?|lives|claim\w*|took)\b", m.group(0), re.I):
        return None
    geo = getattr(parsed, "geography", None)
    # "Alzheimer" and "COVID" are capitalised like place names; they are not.
    if geo is not None and geo.level != "nation" and not re.search(_ANY, geo.name or "", re.I) \
            and not (geo.name or "").lower().startswith(("alzheimer", "covid")):
        return None
    years = list(dict.fromkeys(int(y) for y in _YEAR.findall(t)))
    if len(years) > 1:
        return None
    year = years[0] if years else max(cdc.FINAL_CAUSES)
    got = await cdc.causes_of(year)
    cause = _key(m.group("c"))
    if got is None or cause is None:
        return None
    deaths, settled, brief = got
    order = sorted(deaths, key=lambda k: -deaths[k])
    rank = order.index(cause) + 1 if cause in deaths else None
    if rank is None and settled < 10:
        return None
    known = m.groupdict()
    listed = lambda ks: _and([f"{_said(k)} ({int(deaths[k]):,})" for k in ks])
    place = f"was the {_nth(rank)} cause of death in the United States in {year}, with {int(deaths[cause]):,} deaths" \
        if rank and rank <= settled else f"was not among the {settled} leading causes of death in the United States in {year}"
    if m.re is _MORE or m.re is _DIED:
        than = _keys(m.group("than"))
        if not than or None in than or cause in than or any(k not in deaths for k in than) or cause not in deaths:
            return None
        tail = m.group("tail") or ""
        both = bool(re.search(r"\b(?:combined|put together|together)\b", tail, re.I))
        want_more = m.group("way").lower() == "more"
        rivals = [sum(deaths[k] for k in than)] if both else [deaths[k] for k in than]
        good = all((deaths[cause] > r) == want_more for r in rivals)
        head = (f"{_cap(_said(cause))} caused {int(deaths[cause]):,} deaths in the United States in {year}; "
                f"{listed(than)}" + (f", {int(rivals[0]):,} together." if both else "."))
        used = [cause, *than]
    else:
        if m.re is _ONLY:
            above = _keys(m.group("above"))
            if None in above or rank is None or rank > settled:
                return None
            good = set(order[:rank - 1]) == set(above)
        elif m.re is _AMONG:
            n = _whole(known["n"])
            if n > settled:
                return None
            good = rank is not None and rank <= n
        elif (names := _named_together(t, m)) and len(names) > 1:
            # "Heart disease and stroke are the two leading causes": both, and in
            # the first two places.
            if None in names or not known.get("top") or not re.search(r"\bcauses\b|\bkillers\b", m.group(0), re.I) \
                    or any(k not in deaths for k in names):
                return None
            if re.search(r"\b(?:among|two of|three of|some of|all)\b", known["mid"] or "", re.I):
                return None
            good = set(order[:len(names)]) == set(names)
            head = (f"The {len(names)} leading causes of death in the United States in {year} were "
                    f"{listed(order[:len(names)])}.")
            used = list(dict.fromkeys(order[:len(names)] + names))[:6]
            place = ""
        else:
            n = 1 if known.get("top") else _whole(known.get("nth") or known.get("n"))
            if n > settled:
                return None
            # "A leading cause of death" is one of the ten, not the first.
            if known.get("top") and re.search(r"\b(?:an?|among|one of)\b[^.;,]*$", known["mid"] or "", re.I):
                good = rank is not None and rank <= 10
            else:
                good = rank == n
        ahead = order[:min((rank or settled + 1) - 1, 3)]
        if place:
            head = f"{_cap(_said(cause))} {place}." + (f" Ahead of it: {listed(ahead)}." if ahead else
                                                      f" Next was {listed(order[1:2])}.")
            used = order[:max(rank or 0, 3)][:6] + ([cause] if cause in deaths else [])
    if denied_near(t, m.start(), m.end(), NEGATION):
        good = not good
    rows = [ex_row(_cap(_said(k)), f"{int(deaths[k]):,}", cited=(k == cause)) for k in dict.fromkeys(used)]
    final = year in cdc.FINAL_CAUSES or year <= 2017
    dp = fact("CDC", f"Leading causes of death, {year}",
              f"{int(deaths[cause]):,} deaths" if cause in deaths else f"Not among the {settled} leading causes",
              cdc.brief(brief) if brief else cdc.page(cdc.LEADING_FINAL if year <= 2017 else cdc.MONTHLY_PROVISIONAL),
              year=year, magnitude=deaths.get(cause, 0.0), family=PERSONS, rows=rows, units="deaths",
              basis="National Vital Statistics System, deaths by underlying cause"
                    + (f" (NCHS Data Brief No. {brief})" if brief else ""),
              series_id=f"NCHS Data Brief {brief}" if brief else "")
    caveats = [] if years else [f"No year is named; this is {year}, the newest year CDC has final counts for."]
    if not final:
        caveats.append("Monthly counts by underlying cause, summed over the year; the final counts differ slightly.")
    return verdict(SUPPORTED if good else CONTRADICTED, head, [dp], caveats=caveats, confidence=HIGH if final else MEDIUM)
