"""Federal funding gaps and government shutdowns, read live.

    "The 2025 shutdown was the longest ever"      "the 2013 shutdown lasted 16 days"
    "how long did the 2018 shutdown last"         "how many government shutdowns have there been"

Nothing here is typed in. The table is fetched when the question is asked from
the House of Representatives' Office of the Historian ("Funding Gaps and
Shutdowns in the Federal Government"), which lists every funding gap since
fiscal 1977: the last funded day, the day funding was restored, whether it was
the whole government or part, and whether agencies followed shutdown
procedures. It is kept for a day. If the page cannot be read or its table has
changed shape, this module answers nothing and the claim goes on to the search.

Two counts of one shutdown are both in use: the days between the lapse
and the restoring law (42 for October-November 2025), and the count that
includes the day it ended (43, the House's own figure for it). A claim of
either is right, and the answer gives both.
"""
import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import List, Optional, Sequence

import httpx

from claims.verdict import CONTRADICTED, MEDIUM, NO_VALUE_IN_CLAIM, NO_VERDICT, SUPPORTED, Verdict
from evidence.cache import cached
from evidence.excerpt import row as ex_row
from services.regulatory import fact, verdict

logger = logging.getLogger(__name__)
SOURCE = "https://history.house.gov/Institution/Shutdown/Government-Shutdowns/"
_DAY = 86400


@dataclass(frozen=True)
class Gap:
    start: date           # "Date Funding Ended", as the House lists it
    end: date             # the day funding was restored
    days: int             # the House's own "Duration of Funding Gap (in Days)"
    shutdown: bool        # agencies followed shutdown procedures and furloughed staff
    scope: str            # "" for the whole government, else "part of the government"

    def fits(self, days: int, slack: int = 0) -> bool:
        """Counts of one shutdown differ by a day, by whether its first or last
        day is included (42 or 43 for 2025; 34 or 35 for 2018-19). Either is right."""
        return self.days - 1 - slack <= days <= self.days + 1 + slack

    def when(self) -> str:
        a, b = self.start, self.end
        return (f"the end of funding on {_MONTHS[a.month - 1]} {a.day}" + (f", {a.year}" if a.year != b.year else "")
                + f" to {_MONTHS[b.month - 1]} {b.day}, {b.year}")


_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")
_DATE = re.compile(r"(" + "|".join(_MONTHS) + r")\s+(\d{1,2}),\s+(\d{4})")


def _day(cell: str) -> Optional[date]:
    m = _DATE.search(cell or "")
    return date(int(m.group(3)), _MONTHS.index(m.group(1)) + 1, int(m.group(2))) if m else None


def parse(html: str) -> List[Gap]:
    """The House's table as gaps, oldest first. A row that does not read as
    one (a heading, a changed layout) is skipped, never guessed at."""
    out: List[Gap] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html or "", re.S | re.I):
        cells = [" ".join(re.sub(r"<[^>]+>", " ", c).split())
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        if len(cells) < 5:
            continue
        kind = re.search(r"\b(Full|Partial)\b", cells[0], re.I)
        last_funded, restored = _day(cells[1]), _day(cells[3])
        followed = re.match(r"\s*(yes|no)\b", cells[4], re.I)       # a footnote number may follow
        listed = re.fullmatch(r"\d{1,3}", cells[2].strip())
        if not (kind and last_funded and restored and followed and listed) or restored <= last_funded:
            continue
        if abs((restored - last_funded).days - int(listed.group(0))) > 1:
            continue                # the dates and the count disagree: not a row to answer from
        out.append(Gap(last_funded, restored, int(listed.group(0)), followed.group(1).lower() == "yes",
                       "" if kind.group(1).lower() == "full" else "part of the government"))
    return sorted(out, key=lambda g: g.start)


async def gaps() -> List[Gap]:
    """The table as the House publishes it now; [] when it cannot be read."""
    async def load():
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=5.0), follow_redirects=True) as c:
            r = await c.get(SOURCE, headers={"User-Agent": "Mozilla/5.0 (compatible; fact-check)"})
        if r.status_code != 200:
            return None
        rows = parse(r.text)
        # Fewer rows than the table has had since 2019 means it was not read whole.
        return [[g.start.isoformat(), g.end.isoformat(), g.days, g.shutdown, g.scope] for g in rows] if len(rows) >= 20 else None
    try:
        raw = await cached("shutdowns", "house-historian", _DAY, load)
    except Exception as e:  # noqa: BLE001 — an unreadable page is "no answer here", not a failure
        logger.info("Shutdown table not read: %s", type(e).__name__)
        return []
    return [Gap(date.fromisoformat(a), date.fromisoformat(b), int(d), bool(s), str(sc)) for a, b, d, s, sc in raw or []]


_TOPIC = re.compile(r"\b(?:government\s+|federal\s+|dhs\s+)?shut\s?downs?\b|\bfunding\s+gaps?\b|"
                    r"\bgovernment\s+(?:was\s+|is\s+|has\s+been\s+)?(?:shut\s+down|closed)\b", re.I)
_YEAR = re.compile(r"\b((?:19|20)\d\d)\b")
_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
          "ten": 10, "eleven": 11, "twelve": 12}
_LENGTH = re.compile(
    r"(?P<hedge>about|around|roughly|nearly|almost|only|just|over|more\s+than|at\s+least|less\s+than|under|fewer\s+than)?"
    r"(?:\s+(?:about|around|roughly))?\s*\b(?P<n>\d{1,3}|" + "|".join(_WORDS) + r")[\s-]+(?P<unit>days?|weeks?|months?)\b", re.I)
_LONGEST = re.compile(r"\blongest\b|\brecord[- ]long\b|\blonger than any\b", re.I)
_HOW_LONG = re.compile(r"\bhow\s+(?:long|many\s+days)\b", re.I)
_HOW_MANY = re.compile(r"\bhow\s+many\b[^.?]{0,30}\bshut\s?downs\b", re.I)


def topic(text: str) -> bool:
    return bool(_TOPIC.search(text or ""))


def _whole(g: Gap) -> bool:
    return g.shutdown and not g.scope


def _pick(text: str, GAPS: Sequence[Gap]) -> Optional[Gap]:
    """The shutdown a claim names by its year: the longest that touched that
    year (the 35-day one for "the 2018 shutdown", not January's weekend)."""
    if re.search(r"\bdhs\b|homeland security", text, re.I):
        return None     # the table does not say which part of the government; the search can
    years = {int(y) for y in _YEAR.findall(text)}
    hits = [g for g in GAPS if g.shutdown and ({g.start.year, g.end.year} & years)]
    if not hits:
        return None
    return max(hits, key=lambda g: g.days)


def _dp(g: Gap, label: str, shown: str, GAPS: Sequence[Gap]):
    rows = [ex_row(f"Funding ended {g.start:%B} {g.start.day}, {g.start.year}; restored {g.end:%B} {g.end.day}, "
                   f"{g.end.year}", f"{g.days} days", cited=True)]
    longest = max((x for x in GAPS if _whole(x)), key=lambda x: x.days)
    if longest is not g:
        rows.append(ex_row(f"Longest government-wide shutdown: {longest.when()}", f"{longest.days} days"))
    return fact("House Historian", label, shown, SOURCE, year=g.end.year, record_date=g.end.isoformat(),
                basis="House Office of the Historian, table of funding gaps since fiscal 1977", rows=rows)


def _describe(g: Gap) -> str:
    what = "government shutdown" if not g.scope else "partial government shutdown" if g.shutdown else "funding gap"
    return (f"The {what} ran from {g.when()}: {g.days} days in the House Historian's table. Counts differ by a "
            f"day depending on whether the first and last days are included.")


_READ = ("Read just now from the House Historian's table of funding gaps, which lists each one since fiscal 1977.")


def check_sync(text: str, GAPS: Sequence[Gap]) -> Optional[Verdict]:
    t = " ".join((text or "").split())
    if not topic(t) or re.search(r"\bwill\b|\bnext\b|\bif\b|\bcost\b|\bbecause\b|\bblame|\bfault\b", t, re.I):
        return None
    whole = [g for g in GAPS if _whole(g)]
    if not whole:
        return None
    longest = max(whole, key=lambda g: g.days)
    longer_part = [g for g in GAPS if g.shutdown and g.scope and g.days > longest.days]
    if _HOW_MANY.search(t):
        shut = [g for g in GAPS if g.shutdown]
        head = (f"There have been {len(GAPS)} funding gaps since fiscal 1977; in {len(shut)} of them agencies shut "
                f"down and furloughed staff. The longest government-wide shutdown ran from {longest.when()}.")
        out = verdict(NO_VERDICT, head, [_dp(longest, "Federal funding gaps since fiscal 1977", f"{len(GAPS)} gaps", GAPS)],
                      caveats=[_READ])
        out.reason = NO_VALUE_IN_CLAIM
        return out
    g = _pick(t, GAPS)
    length = _LENGTH.search(_YEAR.sub(" ", t))
    if g is None and (_LONGEST.search(t) or length):
        g = longest if _LONGEST.search(t) else None
    if g is None:
        return None
    caveats = [_READ]
    if _LONGEST.search(t) and not (length and re.search(r"\bnot\b|n['\u2019]t\b", t, re.I)):
        if re.search(r"\bnot\b|n['\u2019]t\b|\bsecond[- ]longest\b", t, re.I):
            return None
        is_longest = g is longest or (g.scope and g.days == max(x.days for x in GAPS))
        head = _describe(g) + (" It is the longest shutdown of the whole government on record."
                               if g is longest else
                               f" The longest government-wide shutdown ran from {longest.when()} ({longest.days} days).")
        if g is longest and longer_part:
            p = longer_part[-1]
            caveats.insert(0, f"A lapse affecting {p.scope} ran longer, from {p.when()}, {p.days} days.")
        elif g is not longest and g.scope and g.days > longest.days:
            head = _describe(g) + (f" That is longer than any shutdown of the whole government; the longest of "
                                   f"those ran from {longest.when()} ({longest.days} days).")
        good = bool(is_longest)
        if good and length:
            good = _length_ok(length, g)
            if not good:
                head += " The length the claim gives does not match."
        return verdict(SUPPORTED if good else CONTRADICTED, head, [_dp(g, "Length of the shutdown", f"{g.days} days", GAPS)],
                       caveats=caveats, confidence=MEDIUM if (g is longest and longer_part) else "High")
    if length and not _HOW_LONG.search(t):
        good = _length_ok(length, g)
        return verdict(SUPPORTED if good else CONTRADICTED, _describe(g),
                       [_dp(g, "Length of the shutdown", f"{g.days} days", GAPS)], caveats=caveats,
                       claimed=length.group(0).strip())
    out = verdict(NO_VERDICT, _describe(g), [_dp(g, "Length of the shutdown", f"{g.days} days", GAPS)], caveats=caveats)
    out.reason = NO_VALUE_IN_CLAIM
    return out


def _length_ok(m, g: Gap) -> bool:
    raw = m.group("n").lower()
    n = int(raw) if raw.isdigit() else _WORDS[raw]
    unit = m.group("unit").lower()
    days = n * (7 if unit.startswith("week") else 30 if unit.startswith("month") else 1)
    hedge = " ".join((m.group("hedge") or "").lower().split())
    if hedge in ("over", "more than", "at least"):
        return g.days + 1 > days if hedge != "at least" else g.days + 1 >= days
    if hedge in ("less than", "under", "fewer than"):
        return g.days - 1 < days
    slack = 0 if unit.startswith("day") else 3 if unit.startswith("week") else 8
    if hedge in ("about", "around", "roughly", "nearly", "almost"):
        slack = max(slack, round(days * 0.1), 1)
    return g.fits(days, slack)


async def check(text: str, parsed=None) -> Optional[Verdict]:
    if not topic(text or ""):
        return None
    table = await gaps()
    return check_sync(text, table) if table else None
