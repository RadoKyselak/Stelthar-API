"""Claims about how Congress voted, read from the chambers' own roll calls.

  a member     "Senator Joe Manchin voted for the Inflation Reduction Act"
  a party      "Every Republican senator voted against the Inflation Reduction Act"
               "Only three House Democrats voted for H.R. 1"
  a nominee    "The Senate confirmed Ketanji Brown Jackson 53-47"
               "Senator Susan Collins voted to confirm Brett Kavanaugh"
  a Congress   "The 118th Congress enacted fewer than 300 laws"

The vote read for a bill is the last one a chamber took on passing it (the
final version, when a bill went back and forth), found through Congress.gov's
record of the bill; each senator's or representative's vote is in the
Senate's or the House Clerk's file for that roll call. A nomination is found
by the nominee's name in the Senate's list of votes for a session.

Only a recorded vote is read. A bill passed by voice vote or unanimous
consent has no roll call, and no claim about who voted for it is settled
here. A name missing from a roll call is never read as a "no" vote.
"""
import asyncio
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

from claims import logic
from claims.verdict import CONTRADICTED, MISLEADING, MOSTLY_ACCURATE, SUPPORTED, Verdict
from config import logger
from evidence.excerpt import row as ex_row
from evidence.sources import SourceUnavailable, congress, rollcall
from evidence.units import UNKNOWN
from services.regulatory import fact, figure_check, verdict

ONLY_ROLL_CALL = "This reads the recorded vote, not the reasons for it or what the measure does."

FOR, AGAINST, NOT_FOR, ABSENT = "for", "against", "not_for", "absent"
ALL, NONE, COUNT, MOST = "all", "none", "count", "most"
EVERYONE = "*"          # a "party" read that counts every member
UPPER, LOWER = "Senate", "House"

_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
              "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "a single": 1, "single": 1,
              "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
              "ninety": 90, "a dozen": 12, "dozen": 12, "two dozen": 24}
_NUM = (r"(?:\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
        r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|a dozen)")
_TITLE = r"(?:Sen\.|Senator|Rep\.|Representative|Congressman|Congresswoman|Leader|Speaker)"
_PERSON = r"[A-Z][\w'’.-]*(?:\s+(?:[A-Z][\w'’.-]*|de|del|la|van|von)){0,3}"
_FOR = r"(?:for|in favou?r of|yes on|yea on|aye on|to pass|to approve|to advance|to confirm|to support)"
_AGAINST = r"(?:against|no on|nay on|to block|to reject|to kill|to oppose|down)"
_VOTED = re.compile(
    r"\b(?P<neg>did(?:n['’]t| not) vote|never voted|voted|votes|voting)\s+"
    r"(?P<dir>" + _FOR + "|" + _AGAINST + r")\b")
_MISSED = re.compile(r"\b(?:did(?:n['’]t| not) vote|missed the vote|skipped the vote|was absent|abstained)\b")
_MEMBER = re.compile(r"(?P<title>" + _TITLE + r")?\s*(?P<name>" + _PERSON + r")(?:\s*\([^)]{1,12}\))?\s+"
                     r"(?:(?:has|had|also|then|later|ultimately|still|even)\s+){0,2}$")
_PARTY_WORD = r"(?P<party>Republicans?|Democrats?|Democratic|GOP|independents?)"
_ROLE = r"(?:senators?|representatives?|House members?|members(?: of Congress| of the House)?|lawmakers|" \
        r"congress(?:men|women|man|woman)|legislators)"
_QUANT = re.compile(
    r"\b(?P<q>not (?:every(?: single)?|all(?: of the)?|each)|every(?: single)?|all(?: of the)?(?:\s+\d{1,3})?|each|"
    r"(?:at least|no fewer than|no less than|more than|over|fewer than|less than|under|at most|no more than)\s+"
    + _NUM + r"(?:\s+of(?: the)?)?|"
    r"most(?: of the)?|(?:a|the) majority of(?: the)?|more than half(?: of the| of)?|"
    r"any(?:\s+of(?: the)?)?|no|zero|none of the|not a single|not one|"
    r"(?:only|just|exactly)\s+" + _NUM + r"|a single|" + _NUM + r")\s+"
    r"(?:(?P<ch1>House|Senate)\s+)?" + _PARTY_WORD + r"(?:\s+(?:in the\s+)?(?P<role>" + _ROLE + r"))?"
    r"(?:\s+in\s+the\s+(?P<ch2>House|Senate))?\b", re.I)
_QUANT_AFTER = re.compile(
    r"\b(?:(?P<ch1>House|Senate)\s+)?" + _PARTY_WORD + r"(?:\s+in\s+the\s+(?P<ch2>House|Senate))?\s+"
    r"(?P<q>all|unanimously)\b", re.I)
_CHAMBER_WORD = re.compile(r"\b(?:in|by|through)\s+the\s+(House|Senate)\b|\b(House|Senate)\s+(?:vote|floor)\b")
_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")
_TALLY = re.compile(r"\b(\d{1,3})\s*(?:-|–|—|to)\s*(\d{1,3})\b")
_NOT_NAMES = {"the", "it", "he", "she", "they", "this", "that", "who", "congress", "senate", "house", "bill",
              "republicans", "democrats", "lawmakers", "nobody", "everyone", "senators", "members", "president",
              "republican", "democrat", "most", "many", "some", "several", "both", "all", "and", "but", "yet",
              "then", "in", "on", "when", "while", "after", "before", "although", "white"}

_CONFIRM_SENATE = re.compile(
    r"\bSenate\s+(?:has\s+|had\s+)?(?:\w+ly\s+)?(?P<verb>confirmed|rejected|voted to confirm|voted to reject|"
    r"voted down|voted against confirming)\s+(?:the nomination of\s+|President \w+['’]s nominee,?\s+)?"
    r"(?:(?:Judge|Justice|Dr\.|Gen\.|General|Gov\.|Governor|Sen\.|Senator|Rep\.|Secretary|Director)\s+)?"
    r"(?P<name>" + _PERSON + r")")
_CONFIRM_PASSIVE = re.compile(
    r"(?P<name>" + _PERSON + r")(?:['’]s nomination)?\s+(?:was|has been|had been|got)\s+(?:\w+ly\s+)?"
    r"(?P<verb>confirmed|rejected)\b")
_CONFIRM_MEMBER = re.compile(
    r"\b(?:to confirm|against confirming|for confirming|(?:for|against)(?: the)?(?: nomination| confirmation)? of|"
    r"for|against)\s+(?:(?:Judge|Justice|Dr\.|Gen\.|General|Secretary|Director)\s+)?(?P<name>" + _PERSON + r")"
    r"(?:['’]s\s+(?:confirmation|nomination))?")
_NOMINEE_CUE = re.compile(r"\bconfirm\w*|\bnominat\w+|\bnominee\b", re.I)
_CONGRESS_CUE = re.compile(r"\bSenat\w+|\bHouse\b|\bCongress\w*|\bRep\.|\bSen\.|\bRepresentative\b|\blawmakers?\b|"
                           r"\bbill\b|\bAct\b|\bamendment\b|\bresolution\b|\bnominat\w+|\bconfirm\w*")
_SCAN_SESSIONS = 24   # twelve years back, when the claim names no year
_SCAN_BATCH = 6

# The branches that read whether a thing passed and by what count, not who
# voted which way ("confirmed with broad Democratic support").
OUTCOME = "votes_outcome"

_LAWS = re.compile(
    r"\b(?:the\s+)?(?P<c>\d{2,3})(?:st|nd|rd|th)\s+Congress\s+(?:has\s+|had\s+)?(?:only\s+|just\s+)?"
    r"(?:passed|enacted|produced|made)\s+(?:(?:only|just|more than|fewer than|less than|over|under|about|"
    r"around|nearly|almost|at least)\s+)?(?P<n>\d[\d,]*)\s+(?:new\s+|public\s+)?(?:laws|bills into law)\b", re.I)


# ------------------------------------------------------------------ reading

def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c)).lower()


def _tokens(name: str) -> List[str]:
    return [t for t in re.findall(r"[a-z]+", _fold(name).replace("’", "'").replace("'", ""))
            if t not in ("jr", "sr", "ii", "iii", "iv")]


def _number(q: str) -> Optional[int]:
    m = re.search(r"\d{1,3}", q)
    if m:
        return int(m.group(0))
    for word, n in _NUM_WORDS.items():
        if re.search(r"\b" + word + r"\b", q, re.I):
            return n
    return None


def _party(word: str) -> str:
    w = word.lower()
    return "R" if w.startswith(("republican", "gop")) else "D" if w.startswith("democrat") else "I"


@dataclass
class Read:
    kind: str                         # "member", "party", "confirm", "laws"
    direction: str = ""               # FOR, AGAINST, NOT_FOR, ABSENT
    name: str = ""                    # the member
    chamber: str = ""                 # UPPER, LOWER or "" (not said)
    party: str = ""                   # R, D, I
    quantity: str = ""                # ALL, NONE, COUNT
    number: Optional[int] = None
    exact: bool = False               # "only three": no more than that
    op: str = "eq"                    # COUNT: eq, ge ("at least"), gt, lt, le
    negated: bool = False             # "not every": the quantifier is denied
    nominee: str = ""
    role_words: Tuple[str, ...] = ()
    confirmed: bool = True            # the claim says the Senate confirmed (False: rejected)
    tally: Optional[Tuple[int, int]] = None
    year: Optional[int] = None
    congress: Optional[int] = None
    figure: str = ""


def _direction(m) -> str:
    neg = not m.group("neg").lower().startswith(("voted", "votes", "voting"))
    against = bool(re.match(_AGAINST, m.group("dir"), re.I))
    if neg:
        return FOR if against else NOT_FOR   # "did not vote against" is read as a vote for
    return AGAINST if against else FOR


def _chamber_of(title: str, text: str) -> str:
    t = (title or "").lower()
    if t.startswith("sen"):
        return UPPER
    if t.startswith(("rep", "congress", "speaker")):
        return LOWER
    return ""


def _member_before(text: str, at: int) -> Optional[Tuple[str, str]]:
    m = _MEMBER.search(text[:at])
    if not m:
        return None
    name = m.group("name").strip()
    words = name.split()
    while words and _fold(words[0]) in _NOT_NAMES:
        words = words[1:]
    if not words or _fold(words[-1]) in _NOT_NAMES or words[-1] == "BILL":
        return None
    return " ".join(words), _chamber_of(m.group("title") or "", text)


# "Did anyone vote against it", "nobody voted no": every member, of any party.
# It opens its clause: "Senator Jane Nobody voted" is a person.
_ANYBODY = re.compile(
    r"(?:^|[,;:]\s*|\b(?:that|and|but|while|whereas|true|actually)\s+)(?:(?P<any>any ?one|any ?body|some ?one|some ?body|any\s+(?:single\s+)?(?:senators?|representatives?|"
    r"members?(?: of (?:Congress|the House))?|lawmakers?))|"
    r"(?P<none>nobody|no ?one|no\s+(?:senators?|representatives?|members?|lawmakers?))|"
    r"(?P<all>every ?one|every ?body|every\s+(?:single\s+)?(?:senator|representative|member|lawmaker)))"
    r"(?:\s+(?:in\s+(?:the\s+)?)?(?P<ch>House|Senate))?(?:\s+(?:actually|ever|really|even|else))?\s*$", re.I)


def _anybody_read(text: str, at: int) -> Optional[Read]:
    m = _ANYBODY.search(text[:at])
    if not m:
        return None
    said = m.group(0).lower()
    chamber = (m.group("ch") or "").title() or (UPPER if "senator" in said else
                                                LOWER if "representative" in said or "house" in said else "")
    r = Read(kind="party", party=EVERYONE, chamber=chamber)
    if m.group("any"):
        r.quantity, r.number, r.op = COUNT, 1, "ge"
    else:
        r.quantity = NONE if m.group("none") else ALL
    return r


def _party_read(text: str, at: int) -> Optional[Read]:
    before = text[:at]
    m = None
    for m in _QUANT.finditer(before):
        pass
    after = None
    for after in _QUANT_AFTER.finditer(before):
        pass
    hit = m if m and at - m.end() <= 40 else None
    if hit is None and after is not None and at - after.end() <= 6:
        hit = after
    return _party_said(hit) if hit is not None else None


# "Confirmed with the votes of three Democrats", "without a single Republican vote".
_WITH = re.compile(r"\b(?P<w>with|without)\s+(?:the\s+)?(?:(?:votes?|help|support|backing|yes votes)\s+(?:of|from)\s+)?(?=(?P<rest>.*))",
                   re.I)


_OPPOSED = re.compile(r"\s*(?:senators?\s+|members?\s+)?(?:(?:all|both|each)\s+)?(?:(?:who\s+)?(?:voting|voted|votes?)\s+(?:no|nay|against|to reject)|"
                      r"oppos\w+|against|dissenting|voting\s+in\s+opposition|in\s+opposition|crossing|defect\w+|breaking)\b", re.I)
_SIDE_UNKNOWN = re.compile(r"\s*(?:senators?\s+|members?\s+)?(?:abstain\w*|absent|not\s+voting|missing|present|recus\w+|crossing|defect\w+|breaking)\b",
                           re.I)


def _with_party(tail: str) -> Optional[Read]:
    for w in _WITH.finditer(tail):
        hit = _QUANT.match(tail, w.end())
        r = _party_said(hit) if hit else None
        if r is None and hit is None:
            continue
        if w.group("w").lower() == "without":
            if hit.group("q").lower() not in ("any", "a single", "one"):
                return None                             # "without three Democrats": who was missing, not who voted
            r = r or Read(kind="party", party=_party(hit.group("party")))
            r.quantity, r.number, r.op, r.exact = NONE, None, "eq", False
        after = tail[hit.end():]
        if r is None or _SIDE_UNKNOWN.match(after):
            return None
        r.direction = AGAINST if _OPPOSED.match(after) else FOR
        return r
    return None


def _party_said(hit) -> Optional[Read]:
    """The party and how many of it, from a match of _QUANT or _QUANT_AFTER."""
    q = hit.group("q").lower()
    chamber = hit.group("ch1") or hit.group("ch2") or ""
    role = (hit.groupdict().get("role") or "").lower()
    if not chamber and role.startswith("senator"):
        chamber = UPPER
    elif not chamber and (role.startswith(("representative", "house", "congress")) or "of the house" in role):
        chamber = LOWER
    r = Read(kind="party", party=_party(hit.group("party")), chamber=chamber.title())
    if q.startswith("not ") and not q.startswith(("not a single", "not one")):
        r.negated, q = True, q[4:]
    bound = re.match(r"(at least|no fewer than|no less than|more than|over|fewer than|less than|under|at most|"
                     r"no more than)\s+(.*)", q)
    if q.startswith(("most", "a majority", "the majority", "more than half")):
        r.quantity = MOST
    elif bound and _number(bound.group(2)) is not None:
        r.quantity, r.number = COUNT, _number(bound.group(2))
        r.op = {"at least": "ge", "no fewer than": "ge", "no less than": "ge", "more than": "gt", "over": "gt",
                "fewer than": "lt", "less than": "lt", "under": "lt", "at most": "le",
                "no more than": "le"}[bound.group(1)]
    elif q.startswith(("every", "all", "each", "unanimously")):
        r.quantity = ALL
        r.number = _number(q) if re.search(r"\d", q) else None
    elif q == "any" or q.startswith("any of"):
        r.quantity, r.number, r.op = COUNT, 1, "ge"
    elif q in ("no", "zero", "none of the", "not a single", "not one"):
        r.quantity = NONE
    else:
        n = _number(q)
        if n is None:
            return None
        r.quantity, r.number = COUNT, n
        r.exact = True
    return r


_BY_MAJORITY = re.compile(
    r"\b(?P<who>(?:Democratic|Democrats?|Republican|Republicans|GOP)(?:\s+(?:senators?|representatives?|members?|"
    r"lawmakers))?)\s+voted\s+(?P<d>yes|yea|aye|for(?:\s+it)?|no|nay|against(?:\s+it)?)\s+(?:by|in)\s+(?:a\s+)?majority\b", re.I)


def plain(text: str) -> str:
    """"Democratic senators voted yes by majority" -> "most Democratic senators
    voted for"; "voted yes" -> "voted for": the forms the reader below knows."""
    t = _BY_MAJORITY.sub(lambda m: f"most {m.group('who')} voted "
                         f"{'against' if m.group('d').lower().startswith(('no', 'nay', 'against')) else 'for'}", text)
    t = re.sub(r"\bvoted\s+(?:yes|yea|aye)\b", "voted for", t, flags=re.I)
    return re.sub(r"\bvoted\s+(?:no|nay)\b(?!\s+(?:on|to))", "voted against", t, flags=re.I)


def read(text: str, bill_span: Optional[Tuple[int, int]] = None) -> Optional[Read]:
    """What the claim says about a vote, or None."""
    t = " ".join((text or "").split())
    if not t:
        return None
    laws = _LAWS.search(t)
    if laws:
        return Read(kind="laws", congress=int(laws.group("c")), figure=laws.group("n"))
    years = [int(y) for y in _YEAR.findall(t)]
    year = years[0] if years else None

    rest = t
    if bill_span:
        said = t[bill_span[0]:bill_span[1]].lower()
        rest = t[:bill_span[0]] + ("for BILL" if said.startswith("to ") else "BILL") + t[bill_span[1]:]
    voted = _VOTED.search(rest)
    if voted:
        r = _party_read(rest, voted.start()) or _anybody_read(rest, voted.start())
        if r is None:
            who = _member_before(rest, voted.start())
            if who:
                r = Read(kind="member", name=who[0], chamber=who[1])
        if r is not None:
            r.direction, r.year = _direction(voted), year
            if not r.chamber:
                c = _CHAMBER_WORD.search(rest)
                if c:
                    r.chamber = c.group(1) or c.group(2)
            if bill_span is None:
                if not _NOMINEE_CUE.search(t):
                    return None
                nm = _CONFIRM_MEMBER.search(rest, voted.start())
                if not nm:
                    return None
                r.nominee, r.chamber = nm.group("name"), UPPER
            return r
    missed = _MISSED.search(rest)
    if missed and bill_span:
        who = _member_before(rest, missed.start())
        if who:
            return Read(kind="member", name=who[0], chamber=who[1], direction=ABSENT, year=year)

    if bill_span is None:
        m = _CONFIRM_SENATE.search(t) or _CONFIRM_PASSIVE.search(t)
        if m and len(_tokens(m.group("name"))) >= 2:
            verb = m.group("verb").lower()
            r = Read(kind="confirm", nominee=m.group("name"), chamber=UPPER, year=year,
                     confirmed=not verb.startswith(("rejected", "voted to reject", "voted down", "voted against")))
            tail = t[m.end():]
            role = re.search(r"\b(?:as|to be|to the|for)\s+(?:the\s+|an?\s+)?([A-Za-z][\w .'’-]{2,80})", tail)
            if role:
                r.role_words = tuple(w for w in _tokens(role.group(1))
                                     if w not in ("the", "of", "and", "for", "united", "states", "in", "by", "a"))[:6]
            scrub = _YEAR.sub(" ", t)
            tally = _TALLY.search(scrub)
            if tally:
                a, b = int(tally.group(1)), int(tally.group(2))
                if a <= 101 and b <= 101 and a + b >= 3:
                    r.tally = (a, b)
            side = _with_party(t[m.end():]) if r.confirmed else None
            if side is not None:
                r.party, r.quantity, r.number, r.op, r.exact, r.negated, r.direction = \
                    side.party, side.quantity, side.number, side.op, side.exact, side.negated, side.direction
            return r
    return None


_AND = re.compile(r"^\s*(?:,\s*)?(?:and|but|while|whereas|,)\s", re.I)


def read_all(text: str, bill_span: Optional[Tuple[int, int]] = None) -> List[Read]:
    """Every vote a claim states about one bill: "every Republican voted
    against it and every Democrat voted for it" is two, both to be checked."""
    first = read(text, bill_span)
    if first is None or first.kind not in ("member", "party") or bill_span is None:
        return [first] if first is not None else []
    t = " ".join((text or "").split())
    rest = t[:bill_span[0]] + "BILL" + t[bill_span[1]:]
    found = list(_VOTED.finditer(rest))
    out = [first]
    for prev, m in zip(found, found[1:]):
        seg = rest[prev.end():m.start()]
        joint = re.search(r"\b(?:and|but|while|whereas)\b|,", seg)
        if not joint:
            continue
        sub = seg[joint.end():]
        r = _party_read(sub, len(sub))
        if r is None:
            who = _member_before(sub, len(sub))
            if who is None:
                out.append(None)        # a vote this cannot read: the whole is unknown unless a part is false
                continue
            r = Read(kind="member", name=who[0], chamber=who[1])
        r.direction, r.year = _direction(m), first.year
        r.chamber = r.chamber or (first.chamber if r.kind == "party" else "")
        out.append(r)
    return out


def judge_all(reads: List[Optional[Read]], votes_: List[dict], subject: str) -> Optional[Verdict]:
    """Each stated vote judged on its own; the claim is their conjunction."""
    parts = []
    for r in reads:
        if r is None:
            parts.append(None)
            continue
        mine = [v for v in votes_ if not r.chamber or r.kind != "party" or v["chamber"] == r.chamber]
        parts.append(_judge_member(r, mine, subject) if r.kind == "member" else _judge_party(r, mine, subject))
    if len(parts) == 1:
        return parts[0]
    # A part that names two possible members settles nothing about the whole.
    parts = [p if p is None or p.verdict in (SUPPORTED, CONTRADICTED, MISLEADING, MOSTLY_ACCURATE) else None
             for p in parts]
    outcome = logic.conjunction(p.verdict if p is not None else None for p in parts)
    if outcome is None:
        return None
    known = [p for p in parts if p is not None]
    if outcome == CONTRADICTED:
        known = [p for p in known if p.verdict == CONTRADICTED] + [p for p in known if p.verdict != CONTRADICTED]
    dps, caveats = [], []
    for p in known:
        dps += [d for d in p.evidence if d not in dps]
        caveats += [c for c in p.caveats if c not in caveats]
    if None in parts:
        caveats.append("Part of the claim could not be read against the roll call; the part that was is wrong.")
    return verdict(outcome, " ".join(p.headline for p in known), dps, caveats=caveats)


# ------------------------------------------------------------------ records

def _passage_votes(acts: Sequence[dict]) -> Dict[str, str]:
    """The roll call each chamber last took on passing the bill: chamber -> file."""
    best: Dict[str, Tuple[str, str]] = {}
    for a in acts:
        votes = a.get("recordedVotes") or []
        if not votes:
            continue
        t = a.get("text") or ""
        code = str(a.get("actionCode") or "")
        passage = (code in ("8000", "17000", "9000", "18000")
                   or re.match(r"(?:Passed/agreed to in|Failed of passage/not agreed to in|On passage|"
                               r"Passed (?:House|Senate))", t)
                   or (re.search(r"\bagree to the (?:Senate|House) amendments?\b|\bconference report\b", t, re.I)
                       and re.search(r"\bAgreed to\b|\bagreed to\b|\bFailed\b", t))
                   or re.search(r"\bconcurred in the (?:House|Senate) amendments?\b", t))
        if not passage or re.search(r"\bmotion to (?:recommit|commit|table|proceed|reconsider)\b|\bcloture\b", t, re.I):
            continue
        day = a.get("actionDate") or ""
        for v in votes:
            ch = UPPER if str(v.get("chamber") or "").lower().startswith("s") else LOWER
            url = v.get("url") or ""
            if url and (ch not in best or day >= best[ch][0]):
                best[ch] = (day, url)
    return {ch: url for ch, (_, url) in best.items()}


def _find_member(vote: dict, name: str) -> List[dict]:
    want = _tokens(name)
    if not want:
        return []
    last = want[-1]
    hits = [m for m in vote["members"] if _tokens(m["last"])[-1:] == [last]
            or " ".join(_tokens(m["last"])) == " ".join(want[-len(_tokens(m["last"])):])]
    if len(hits) > 1 and len(want) > 1:
        first = [m for m in hits if m["first"] and _tokens(m["first"])[:1] == want[:1]]
        if first:
            hits = first
    return hits


def _show_member(m: dict, chamber: str, asked: str) -> str:
    title = "Sen." if chamber == UPPER else "Rep."
    full = f"{m['first']} {m['last']}".strip() if m["first"] else (asked if len(asked.split()) > 1 else m["last"])
    return f"{title} {full} ({m['party']}-{m['state']})"


def _show_day(iso: Optional[str]) -> str:
    try:
        d = date.fromisoformat(iso or "")
    except ValueError:
        return "an unknown date"
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def _tally(v: dict) -> str:
    extra = " and the Vice President broke the tie" if v.get("tie_breaker") and v["yea"] == v["nay"] else ""
    return f"{v['yea']}–{v['nay']}{extra}"


def _outcome(v: dict) -> str:
    """"Bill Passed, 51–50" from a chamber's own wording of the result."""
    result = re.sub(r"\s*\(.*$", "", v["result"] or "").strip() or "result not stated"
    return f"{result}, {_tally(v)}"


def _counts(v: dict, party: str) -> Dict[str, int]:
    out = {rollcall.YEA: 0, rollcall.NAY: 0, rollcall.PRESENT: 0, rollcall.NOT_VOTING: 0}
    for m in v["members"]:
        if party == EVERYONE or (m["party"] or "").upper().startswith(party):
            out[m["vote"]] = out.get(m["vote"], 0) + 1
    return out


def _party_name(p: str, n: int = 2) -> str:
    return {"R": "Republican", "D": "Democrat", "I": "independent", EVERYONE: "member"}[p] + ("" if n == 1 else "s")


def _vote_rows(v: dict, cited: str):
    rows = [ex_row(f"{v['chamber']} roll call {v['number']}, {_show_day(v['date'])}", cited, cited=True),
            ex_row("Question", v["question"] or v["title"]),
            ex_row("Result", f"{v['result']} ({v['yea']} yea, {v['nay']} nay)")]
    for p in ("R", "D", "I"):
        c = _counts(v, p)
        if sum(c.values()):
            rows.append(ex_row(_party_name(p), f"{c[rollcall.YEA]} yea, {c[rollcall.NAY]} nay, "
                                               f"{c[rollcall.NOT_VOTING] + c[rollcall.PRESENT]} not voting or present"))
    return rows


def vote_chart(v: dict, pick=()) -> dict:
    """The roll call seat by seat (services/charts.py)."""
    from services import charts
    return charts.chamber(v, pick)


def _vote_fact(v: dict, label: str, official: str, pick=()) -> Any:
    dp = fact("SENATE" if v["chamber"] == UPPER else "HOUSE CLERK", label, official, v["url"],
              year=int((v["date"] or "0")[:4] or 0) or None, record_date=v["date"] or "",
              basis=f"{v['chamber']} roll call vote", rows=_vote_rows(v, official), note=ONLY_ROLL_CALL)
    dp.extra["chart"] = vote_chart(v, pick)
    return dp


# ------------------------------------------------------------------ judging

_CAST = {rollcall.YEA: "voted Yea (for)", rollcall.NAY: "voted Nay (against)", rollcall.PRESENT: "voted Present",
         rollcall.NOT_VOTING: "did not vote"}


def _which_member(found: List[Tuple[dict, dict]], r: Read, subject: str) -> Optional[Verdict]:
    """"Did Collins vote for it": a senator and a representative share the
    name. Each one's vote, and no verdict on a claim that names neither."""
    from claims.verdict import NO_VERDICT, WHICH_ONE
    said = "against" if r.direction == AGAINST else "for"
    bill = subject.split(", the ", 1)[1] if ", the " in subject else subject
    lines, choices, dps = [], [], []
    for v, m in found[:6]:
        who = _show_member(m, v["chamber"], m["last"])
        did = _CAST.get(m["vote"], f"is recorded as {m['vote']}")
        lines.append(f"{who} {did}")
        title = "Senator" if v["chamber"] == UPPER else "Representative"
        name = f"{m['first']} {m['last']}".strip()
        choices.append({"label": f"{who}: {did}"[:140], "query": f"{title} {name} voted {said} the {bill}"})
        if not any(d.source_url == v["url"] for d in dps):
            dps.append(_vote_fact(v, f"{v['chamber']} vote on {subject}", _tally(v),
                                  pick=[x for w, x in found if w is v]))
    surname = r.name.split()[-1]
    head = (f"{len(found)} members named {surname} voted on {subject}: " + "; ".join(lines)
            + ". The claim does not say which one.")
    dps[0].extra["choices"] = choices
    out = verdict(NO_VERDICT, head, dps, caveats=[ONLY_ROLL_CALL])
    out.reason = WHICH_ONE
    return out


def _judge_member(r: Read, votes: List[dict], subject: str) -> Optional[Verdict]:
    found = [(v, hit) for v in votes for hit in _find_member(v, r.name)]
    # "Senator Sanders voted against the Patriot Act": he was in the House
    # then. The chamber the claim's title names wins; the other is a fallback.
    named = [f for f in found if f[0]["chamber"] == r.chamber]
    found = named or found
    want = _tokens(r.name)
    if len(found) > 1 and len(want) > 1:    # a given name picks between two of one surname
        found = [f for f in found if f[1]["first"] and _same_given(_tokens(f[1]["first"])[0], want[0])] or found
    if len(found) > 1:
        return _which_member(found, r, subject)     # two members share the name: how each voted
    if len(found) != 1:
        return None
    v, m = found[0]
    who = _show_member(m, v["chamber"], r.name)
    cast = m["vote"]
    did = {rollcall.YEA: "voted Yea (for)", rollcall.NAY: "voted Nay (against)",
           rollcall.PRESENT: "voted Present", rollcall.NOT_VOTING: "did not vote"}.get(cast, f"is recorded as {cast}")
    good = {FOR: cast == rollcall.YEA, AGAINST: cast == rollcall.NAY, NOT_FOR: cast != rollcall.YEA,
            ABSENT: cast in (rollcall.NOT_VOTING, rollcall.PRESENT)}[r.direction]
    line = f"{who} {did} on {subject}, in the {v['chamber']} roll call of {_show_day(v['date'])} ({_outcome(v)})."
    caveats = [ONLY_ROLL_CALL]
    if r.year and v["date"] and int(v["date"][:4]) != r.year:
        good = False
        line += f" The vote was in {v['date'][:4]}, not {r.year}."
    dp = _vote_fact(v, f"{who} on {subject}", cast, pick=[m])
    return verdict(SUPPORTED if good else CONTRADICTED, line, [dp], caveats=caveats, claimed=r.direction)


def _judge_party(r: Read, votes: List[dict], subject: str) -> Optional[Verdict]:
    lines, outcomes, dps, sides = [], [], [], []
    for v in votes:
        c = _counts(v, r.party)
        yea, nay = c[rollcall.YEA], c[rollcall.NAY]
        away = c[rollcall.NOT_VOTING] + c[rollcall.PRESENT]
        if yea + nay + away == 0:
            continue
        side = yea if r.direction == FOR else nay
        other = nay if r.direction == FOR else yea
        if r.quantity == ALL:
            ok = other == 0 and side > 0
        elif r.quantity == NONE:
            ok = side == 0
        elif r.quantity == MOST:
            ok = side > (yea + nay + away) / 2          # more than half of the party's members
        else:
            ok = {"eq": side == r.number, "ge": side >= (r.number or 0), "gt": side > (r.number or 0),
                  "lt": side < (r.number or 0), "le": side <= (r.number or 0)}[r.op]
        if r.negated:
            ok = not ok
        outcomes.append(ok)
        sides.append(side)
        away_note = f", and {away} did not vote" if away else ""
        lines.append(f"In the {v['chamber']} roll call of {_show_day(v['date'])} on {subject}, "
                     f"{yea} {_party_name(r.party, yea)} voted for and {nay} against{away_note}.")
        dps.append(_vote_fact(v, f"{_party_name(r.party)} on {subject}", f"{yea} for, {nay} against"))
    if not outcomes:
        return None
    if r.quantity == COUNT and not r.chamber and len(outcomes) > 1:
        good = any(outcomes)
        if good:        # the chamber that settles it is told first
            order = sorted(range(len(outcomes)), key=lambda i: not outcomes[i])
            lines, dps = [lines[i] for i in order], [dps[i] for i in order]
    else:
        good = all(outcomes)
    caveats = [ONLY_ROLL_CALL]
    if not r.chamber and len(outcomes) > 1:
        caveats.append("The claim names no chamber; both chambers' votes are shown.")
    if good and r.quantity == ALL and not r.negated and r.number is not None and len(sides) == 1 \
            and sides[0] != r.number:
        caveats.append(f"The claim says all {r.number}; {sides[0]} are recorded on that side. Members who did "
                       f"not vote, and independents who sit with a party, are counted separately.")
        return verdict(MOSTLY_ACCURATE, " ".join(lines), dps, caveats=caveats)
    if good is False and any(outcomes) and r.quantity != COUNT and not r.negated:
        return verdict(MISLEADING, " ".join(lines), dps, caveats=caveats)
    return verdict(SUPPORTED if good else CONTRADICTED, " ".join(lines), dps, caveats=caveats)


async def _bill_votes(text: str) -> Optional[Tuple[Read, List[dict], str]]:
    from services import bills
    t = " ".join((text or "").split())
    ref = bills._ref(t)
    if ref is None and read(t, (0, 0)) is not None:
        ref = await bills.resolve(t)        # a claim about a vote on a bill the list of acts does not know
    if ref is None or ref.level != "federal":
        return None
    reads = read_all(t, ref.span)
    r = reads[0] if reads else None
    if r is None or r.kind not in ("member", "party"):
        return None
    if ref.congress is None and r.year and not ref.name:
        ref.congress, ref.congress_from = bills.congress_of(r.year), "year"
    rec, _ = await bills._federal(ref)
    if rec is None:
        return None
    acts = await congress.actions(ref.congress, ref.kind, ref.number)
    files = _passage_votes(acts)
    known = [x for x in reads if x is not None]
    wanted = [r.chamber] if all(x.chamber and x.kind == "party" and x.chamber == r.chamber for x in known) \
        else [UPPER, LOWER]
    votes = [v for v in await asyncio.gather(*(rollcall.vote(files[ch]) for ch in wanted if ch in files)) if v]
    if not votes:
        return None
    subject = f"{rec.label}, the {rec.title}" if rec.title and len(rec.title) <= 90 else rec.label
    # A vote in a year the bill did not name is the bill's own date; drop it
    # as a claim about when, since the year was used to pick the Congress.
    if ref.congress_from == "year":
        for x in known:
            x.year = None
    return reads, votes, subject


# ------------------------------------------------------------------ nominations

def _same_given(a: str, b: str) -> bool:
    """Pete and Peter, Tom and Thomas: one given name is the start of the other."""
    return a == b or (min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a)))


def _nominee_votes(menu: Sequence[dict], nominee: str) -> List[dict]:
    want = _tokens(nominee)
    out = []
    for v in menu:
        q = v["question"].lower()
        if "nomination" not in q or "cloture" in q or "motion" in q:
            continue
        # The title opens with the nominee: "Confirmation: Peter Hegseth, of Tennessee, to be..."
        named = _tokens(re.sub(r"^(?:Confirmation:?|Nomination\s*-)\s*", "", v["title"]).split(",")[0])
        if len(want) >= 2 and named and want[-1] in named \
                and all(any(_same_given(w, n) for n in named) for w in want[:-1]):
            out.append(v)
    return out


async def _confirmation(r: Read) -> Optional[Tuple[dict, int]]:
    """The Senate's vote on a nominee, and how many such votes there were."""
    this_year = date.today().year
    if r.year:
        sessions = [rollcall.session_of(r.year)]
    else:
        sessions = [rollcall.session_of(y) for y in range(this_year, this_year - _SCAN_SESSIONS, -1)]
    sessions = [s for s in sessions if s[0] >= rollcall.FIRST_MENU_CONGRESS]
    for i in range(0, len(sessions), _SCAN_BATCH):
        menus = await asyncio.gather(*(rollcall.senate_menu(c, s) for c, s in sessions[i:i + _SCAN_BATCH]))
        hits = [v for menu in menus for v in _nominee_votes(menu, r.nominee)]
        if hits:
            def fit(v):
                return (sum(w in _tokens(v["title"]) for w in r.role_words), v["date"] or "")
            best = max(hits, key=fit)
            return best, len(hits)
    return None


def _post(title: str) -> str:
    t = re.sub(r"^(?:Confirmation:?|Nomination\s*-)\s*", "", title or "").strip()
    return t[:1].upper() + t[1:] if t else "the nomination"


async def _check_confirm(r: Read) -> Optional[Verdict]:
    found = await _confirmation(r)
    if found is None:
        return None
    menu_vote, several = found
    url = rollcall.senate_vote_url(menu_vote["congress"], menu_vote["session"], menu_vote["number"])
    v = await rollcall.vote(url)
    if v is None:
        return None
    confirmed = "confirmed" in v["result"].lower() and "not" not in v["result"].lower()
    subject = _post(menu_vote["title"])
    caveats = [ONLY_ROLL_CALL]
    if several > 1:
        caveats.append(f"The Senate held {several} confirmation votes matching this name; this is the "
                       f"{'one matching the post named' if r.role_words else 'most recent'}.")
    if r.kind == "member":
        return _judge_member(r, [v], f"the nomination of {subject}")
    # "No Republicans voted to confirm Jackson" is about the party's votes, not whether she was confirmed.
    sides = _judge_party(replace(r, chamber=UPPER), [v], f"the nomination of {subject}") if r.party else None
    if r.kind == "party":
        return sides
    yea = v["yea"] + (1 if v.get("tie_breaker", "").lower().startswith("yea") and v["yea"] == v["nay"] else 0)
    line = (f"The Senate {'confirmed' if confirmed else 'did not confirm'} {subject} on "
            f"{_show_day(v['date'])}, by a vote of {_tally(v)}.")
    good = confirmed == r.confirmed
    if good and r.tally and r.tally not in ((v["yea"], v["nay"]), (yea, v["nay"])):
        good = False
        line += f" The recorded vote was {v['yea']}–{v['nay']}, not {r.tally[0]}–{r.tally[1]}."
    if good and r.year and v["date"] and int(v["date"][:4]) != r.year:
        good = False
    dp = _vote_fact(v, subject[:140], f"{'Confirmed' if confirmed else 'Not confirmed'}, {v['yea']}–{v['nay']}")
    read_ = f"{OUTCOME}+party+without" if sides is not None else OUTCOME
    if good and sides is not None:
        return replace(sides, headline=f"{line} {sides.headline}", rule=read_)
    return replace(verdict(SUPPORTED if good else CONTRADICTED, line, [dp], caveats=caveats,
                           claimed=(f"{r.tally[0]}–{r.tally[1]}" if r.tally else "")), rule=read_)


# ------------------------------------------------------------------ laws a Congress enacted

async def _check_laws(r: Read, text: str, parsed) -> Optional[Verdict]:
    from services import bills
    n = await congress.law_count(r.congress)
    if n is None:
        return None
    if parsed is None:
        from claims.parser import parse_claim
        parsed = parse_claim(text)
    label = f"Public laws enacted by the {bills._ordinal(r.congress)} Congress ({bills._years_of(r.congress)})"
    dp = fact("CONGRESS", label, f"{n:,} public laws", f"https://www.congress.gov/public-laws/{bills._ordinal(r.congress)}-congress",
              basis="Congress.gov list of public laws", magnitude=float(n), family=UNKNOWN,
              year=1789 + 2 * (r.congress - 1) + 1)
    v = figure_check(parsed, r.figure, dp, text, UNKNOWN)
    if v is None:
        return None
    v.headline = f"The {bills._ordinal(r.congress)} Congress ({bills._years_of(r.congress)}) enacted {n:,} public laws."
    if r.congress >= bills.congress_of(date.today().year):
        v.caveats.append("This Congress is still in session, so the count is to date.")
    return v


# ------------------------------------------------------------------ entry

def topic(text: str) -> bool:
    """Whether a sentence is a claim about a recorded vote (for choosing which
    sentence of a passage to check). Reads the text only; fetches nothing."""
    from services import bills
    t = plain(" ".join((text or "").split()))
    ref = bills._ref(t)
    if read(t, ref.span if ref is not None and ref.level == "federal" else None) is not None:
        return True
    if ref is not None and ref.level == "federal" and (
            _TIE.search(t[:ref.span[0]] + "BILL" + t[ref.span[1]:]) or _WHO_TIE.search(t)
            or _NOES.search(t) or _UNANIMOUS.search(t) or _DECIDER.search(t)):
        return True         # "the Vice President broke the tie on ...", "passed with 100 no votes"
    # A vote on a measure this module cannot name ("voted against the border
    # bill") is still a claim about a roll call, for a search to settle.
    if _DECIDING.search(t) and re.search(r"\bSenat\w+|\bSen\.", t):
        return True
    voted = _VOTED.search(t)
    if not voted and re.search(r"\b(?:Sen\.|Senator)\s+[A-Z]", t) and re.search(r"\bvot(?:ed|es|e|ing)\s+to\b", t):
        return True         # "Sen. Collins voted to ...": which vote is for the Senate's list to say
    if not voted or not _CONGRESS_CUE.search(t):
        return False        # "Americans voted for Trump" is an election, not a roll call
    return bool(_party_read(t, voted.start()) or _member_before(t, voted.start()))


# ------------------------------------------------------------------ the record itself

_ASKS_FOR_RECORD = re.compile(r"\b(?:how|who|which|what)\b.{0,60}\bvot\w+|\bvot(?:e|es|ed|ing)\s+on\b|"
                              r"\bvot(?:e|ing)\s+(?:results?|tally|count|record)\b|"
                              r"\b(?:latest|last|most\s+recent|newest|recent)\b.{0,30}\b(?:vote|votes|roll\s*call)\b|"
                              r"\broll[- ]call\b|\bvote (?:count|tally|total|breakdown|results?)\b|\bthe vote\b", re.I)
_BY_NUMBER = re.compile(r"\bsenate\b.{0,24}?\bvote\s+(?:no\.?\s*|number\s+|#\s*)?(\d{1,3})\b.{0,30}?\b((?:19|20)\d{2})\b",
                        re.I)
_SENATE_ACTED = re.compile(r"\bsenate\b.{0,40}\b(?:vot\w+|pass(?:ed|es)?)\b|\b(?:vot\w+|pass(?:ed|es)?)\b.{0,40}\bsenate\b",
                           re.I)
_UNNAMED = re.compile(r"\b(?:today|tonight|yesterday|this week|last night|recent(?:ly)?|latest|just|the bill|a bill|"
                      r"that bill|this bill|any(?:thing| bills?)|something)\b", re.I)


def _record_lines(v: dict, subject: str) -> str:
    parts = []
    for p in ("D", "R", "I"):
        c = _counts(v, p)
        if sum(c.values()):
            away = c[rollcall.NOT_VOTING] + c[rollcall.PRESENT]
            parts.append(f"{_party_name(p)} {c[rollcall.YEA]} for and {c[rollcall.NAY]} against"
                         + (f" ({away} not voting)" if away else ""))
    out = (f"In the {v['chamber']} roll call of {_show_day(v['date'])} on {subject}: {_outcome(v)}. "
           + "; ".join(parts) + ".")
    # When only a handful voted one way, who they were is the record people ask for.
    for cast, word in ((rollcall.NAY, "Nay"), (rollcall.YEA, "Yea")):
        few = [m for m in v["members"] if m["vote"] == cast]
        if 1 <= len(few) <= 5 and len(few) < len(v["members"]) / 4:
            out += f" Voting {word}: " + ", ".join(_show_member(m, v["chamber"], m["last"]) for m in few) + "."
    return out


def _record(votes_: List[dict], subject: str, state: str = "") -> Optional[Verdict]:
    """A roll call as an answer in itself: the tally, by party, and one
    state's members when a state is named."""
    from claims.verdict import NO_VALUE_IN_CLAIM, NO_VERDICT
    if not votes_:
        return None
    lines, dps = [], []
    for v in votes_:
        line = _record_lines(v, subject)
        mine = [m for m in v["members"] if state and (m.get("state") or "").upper() == state] \
            if v["chamber"] == UPPER else []
        if state:
            if mine and v["chamber"] == UPPER:
                line += " " + "; ".join(f"{_show_member(m, v['chamber'], m['last'])} voted "
                                        f"{'for' if m['vote'] == rollcall.YEA else 'against' if m['vote'] == rollcall.NAY else m['vote'].lower()}"
                                        for m in mine) + "."
        lines.append(line)
        dps.append(_vote_fact(v, f"{v['chamber']} vote on {subject}", _tally(v), pick=mine))
    out = verdict(NO_VERDICT, " ".join(lines), dps, caveats=[ONLY_ROLL_CALL])
    out.reason = NO_VALUE_IN_CLAIM
    return out


_TIE = re.compile(r"(?P<name>" + _PERSON + r"|[Tt]he [Vv]ice [Pp]resident|[Tt]he VP)\s+(?:cast|casts|casting|broke|breaks|"
                  r"had to break|had to cast|was)\s+(?:the|a)\s+(?:tie[- ]?breaking vote|tie[- ]?breaker|tie)\b")
_VOTE_BAR = re.compile(r"\b(?P<how>over|more\s+than|above|at\s+least|under|fewer\s+than|less\s+than|below)\s+(?P<n>\d{2,3})\b"
                       r"(?!\s*(?:%|percent|billion|million|trillion|days?|years?|hours?|pages?))", re.I)
_WHO_TIE = re.compile(r"\bwho\s+(?:cast|broke|was|had)\s+(?:the|a)\s+(?:tie[- ]?breaking vote|tie[- ]?breaker|tie)\b", re.I)
_DECIDER = re.compile(r"(?P<name>" + _PERSON + r")\s+(?:cast|casts|was|is|provided|became|delivered)\s+(?:the|a)\s+"
                      r"(?:deciding|decisive|swing|51st|50th|218th)\s+vote\b")


def _decided(v: dict, m: dict, line: str, dps, caveats) -> Verdict:
    """Whether one member's vote decided a roll call: only on the winning side
    of a margin one switch would have overturned, and then no more than each
    of the others on that side."""
    tie_yea = v["yea"] == v["nay"] and (v.get("tie_breaker") or "").lower().startswith("yea")
    won = rollcall.YEA if v["yea"] > v["nay"] or tie_yea else rollcall.NAY
    margin, side = abs(v["yea"] - v["nay"]), max(v["yea"], v["nay"])
    if m["vote"] != won:
        return verdict(CONTRADICTED, line + " That was the losing side, so it decided nothing.", dps, caveats=caveats)
    if margin > 2:
        return verdict(CONTRADICTED, line + f" The margin was {margin} votes, so no one vote decided it.", dps,
                       caveats=caveats)
    members = "senators" if v["chamber"] == UPPER else "members"
    return verdict(MISLEADING, line + f" One vote the other way would have changed the result, and that is true of "
                   f"each of the {side} {members} on that side.", dps, caveats=caveats)


_NOES = re.compile(r"\b(?P<n>\d{1,3})\s+(?:no|nay)\s+votes?\b|\b(?P<n2>\d{1,3})\s+(?:members?|senators?|representatives?|"
                   r"lawmakers?|people)?\s*vot(?:ed|ing)\s+(?:no|nay|against)\b", re.I)
_UNANIMOUS = re.compile(r"\bunanimous(?:ly)?\b|\bwithout (?:a single )?(?:no|dissenting) votes?\b", re.I)


async def _passage_claim(text: str) -> Optional[Verdict]:
    """"Passed the Senate unanimously", "passed the House with 100 no votes":
    the passage vote's own count of noes."""
    from services import bills
    ref = bills._ref(text)
    if ref is None or ref.level != "federal":
        return None
    rest = text[:ref.span[0]] + " BILL " + text[ref.span[1]:]
    noes, flat = _NOES.search(_YEAR.sub(" ", rest)), _UNANIMOUS.search(rest)
    if not (noes or flat) or re.search(r"\bnot\b|n['’]t\b|\balmost\b|\bnearly\b", rest, re.I):
        return None
    named = [ch for ch in (UPPER, LOWER) if re.search(rf"\b{ch}\b", rest, re.I)]
    if len(named) != 1:
        return None             # which chamber's vote is not said
    rec, _ = await bills._federal(ref)
    if rec is None:
        return None
    files = _passage_votes(await congress.actions(ref.congress, ref.kind, ref.number))
    v = await rollcall.vote(files[named[0]]) if named[0] in files else None
    if not v:
        return None             # passed by voice or unanimous consent: no roll call to read
    subject = f"{rec.label}, the {rec.title}" if rec.title and len(rec.title) <= 90 else rec.label
    line = _record_lines(v, subject)
    if flat:
        good = v["nay"] == 0
        line += "" if good else f" {v['nay']} voted against, so it was not unanimous."
    else:
        said = int(noes.group("n") or noes.group("n2"))
        good = said == v["nay"]
        line += "" if good else f" {v['nay']} voted against, not {said}."
    return verdict(SUPPORTED if good else CONTRADICTED, line, [_vote_fact(v, f"{v['chamber']} vote on {subject}", _tally(v))],
                   caveats=[ONLY_ROLL_CALL])


async def _deciding_bill(text: str) -> Optional[Verdict]:
    """"Collins cast the deciding vote on the Big Beautiful Bill": the passage
    vote in the member's chamber, and its margin."""
    from services import bills
    ref = bills._ref(text)
    if ref is None or ref.level != "federal":
        return None
    m = _DECIDER.search(text[:ref.span[0]] + "BILL" + text[ref.span[1]:])
    if not m or re.search(r"\bnot\b|n['’]t\b|\bnever\b", text, re.I):
        return None
    rec, _ = await bills._federal(ref)
    if rec is None:
        return None
    files = _passage_votes(await congress.actions(ref.congress, ref.kind, ref.number))
    votes_ = [v for v in await asyncio.gather(*(rollcall.vote(files[ch]) for ch in (UPPER, LOWER) if ch in files)) if v]
    found = [(v, hit) for v in votes_ for hit in _find_member(v, m.group("name"))]
    if len(found) != 1:
        return None
    v, member = found[0]
    subject = f"{rec.label}, the {rec.title}" if rec.title and len(rec.title) <= 90 else rec.label
    line = (f"{_show_member(member, v['chamber'], m.group('name'))} {_CAST.get(member['vote'], member['vote'])} on "
            f"{subject}, in the {v['chamber']} roll call of {_show_day(v['date'])} ({_outcome(v)}).")
    return _decided(v, member, line, [_vote_fact(v, f"{v['chamber']} vote on {subject}", _tally(v), pick=[member])],
                    [ONLY_ROLL_CALL])

_VICE_PRESIDENTS = ((date(2025, 1, 20), "Vance", "JD Vance"), (date(2021, 1, 20), "Harris", "Kamala Harris"),
                    (date(2017, 1, 20), "Pence", "Mike Pence"), (date(2009, 1, 20), "Biden", "Joe Biden"),
                    (date(2001, 1, 20), "Cheney", "Dick Cheney"), (date(1993, 1, 20), "Gore", "Al Gore"))


async def _tiebreak(text: str) -> Optional[Verdict]:
    """"Vance cast the tie-breaking vote on the Big Beautiful Bill": the
    Senate's passage vote says whether it was tied and how the Vice President voted."""
    from services import bills
    ref = bills._ref(text)
    if ref is None or ref.level != "federal":
        return None
    m = _TIE.search(text[:ref.span[0]] + "BILL" + text[ref.span[1]:])
    asked = None if m else _WHO_TIE.search(text)
    if not (m or asked) or re.search(r"\bnot\b|n['’]t\b|\bnever\b", text, re.I):
        return None
    rec, _ = await bills._federal(ref)
    if rec is None:
        return None
    files = _passage_votes(await congress.actions(ref.congress, ref.kind, ref.number))
    v = await rollcall.vote(files[UPPER]) if UPPER in files else None
    if not v or not v.get("date"):
        return None
    subject = f"{rec.label}, the {rec.title}" if rec.title and len(rec.title) <= 90 else rec.label
    day = date.fromisoformat(v["date"])
    vp = next(((short, full) for start, short, full in _VICE_PRESIDENTS if day >= start), None)
    tied = v["yea"] == v["nay"] and bool((v.get("tie_breaker") or "").strip())
    named = m.group("name") if m else "the Vice President"
    generic = named.lower().startswith("the ")
    if not tied:
        good = False
        line = (f"The Senate's vote on {subject} on {_show_day(v['date'])} was {v['yea']}–{v['nay']} "
                f"({re.sub(r'\s*\(.*$', '', v['result'] or '').strip()}). It was not tied, so no tie-breaking vote was cast.")
    else:
        who = f"Vice President {vp[1]}" if vp else "the Vice President"
        good = generic or (vp is not None and _tokens(named)[-1:] == _tokens(vp[0]))
        line = (f"The Senate's vote on {subject} on {_show_day(v['date'])} was tied {v['yea']}–{v['nay']}, "
                f"and {who} broke the tie, voting {v['tie_breaker']}.")
        if not good:
            line += f" It was not {named}."
    dp = _vote_fact(v, f"Senate vote on {subject}", _tally(v))
    if asked:
        from claims.verdict import NO_VALUE_IN_CLAIM, NO_VERDICT
        out = verdict(NO_VERDICT, line, [dp], caveats=[ONLY_ROLL_CALL])
        out.reason = NO_VALUE_IN_CLAIM
        return out
    return verdict(SUPPORTED if good else CONTRADICTED, line, [dp], caveats=[ONLY_ROLL_CALL])


# ------------------------------------------------------------------ votes on a subject

# "How did Collins vote on the Epstein files", "Moody cast the deciding vote to
# block the release of the Epstein files": no bill is named, so the Senate's
# own list of roll calls is searched for the subject. (The House Clerk
# publishes no list of titles this can search; a House vote needs its bill.)
_TOPIC_STOP = frozenset("""
vote voted votes voting voter senate senator senators sen house representative congress congressional bill bills act law
laws measure amendment resolution motion against for with from that this those these their there what when where which
who whom whose how did does have has had been being were was will would could should about into over under more most
some than then them they every each both just only also even ever never always still again really actually said says
claim claims deciding decisive cast casting block blocked blocking stop stopped stopping release released releasing
keep kept keeping help helped give gave giving raise raised raising lower cut cuts cutting kick kicked cover covered
chance republican republicans democrat democrats democratic party president trump biden obama people americans american
make made making allow allowed pass passed passing support supported oppose opposed back backed federal national
government united states country costs cost money dollars million billion trillion percent year years time times day
""".split())
_DECIDING = re.compile(r"\b(?:the\s+)?(?:deciding|decisive|tie[- ]?breaking|swing|51st|50th)\s+vote\b", re.I)
_TOPIC_SESSIONS = 4          # the current Congress and the one before
_PROCEDURE = (
    (re.compile(r"\bmotion to table\b", re.I),
     "A motion to table sets a measure aside without a vote on it: Yea is a vote to set it aside."),
    (re.compile(r"\bcloture\b", re.I), "A cloture vote ends debate so the Senate can vote; it needs 60 votes for most measures."),
    (re.compile(r"\bmotion to (?:waive|proceed|commit|recommit)\b", re.I),
     "This was a procedural motion, not a vote on the measure itself."),
)


def _topic_words(text: str, name: str = "") -> List[str]:
    skip = set(_tokens(name)) | _TOPIC_STOP
    words = [w for w in re.findall(r"[a-z][a-z'’-]{3,}", _fold(text)) if w not in skip]
    words = [w[:-1] if w.endswith("s") and len(w) > 5 else w for w in words]
    return list(dict.fromkeys(w for w in words if w not in skip))


def _on_topic(menu: Sequence[dict], words: List[str]) -> List[dict]:
    """Roll calls whose title names the subject: by the words that are rare in
    the list (a word in dozens of titles names nothing)."""
    if not menu or not words:
        return []
    titles = [(v, _fold(f"{v.get('title') or ''} {v.get('issue') or ''}")) for v in menu]
    rare = [w for w in words if 0 < sum(1 for _, t in titles if re.search(rf"\b{re.escape(w)}", t)) <= 12]
    if not rare:
        return []
    scored = [(sum(1 for w in rare if re.search(rf"\b{re.escape(w)}", t)), v) for v, t in titles]
    best = max((s for s, _ in scored), default=0)
    return sorted((v for s, v in scored if s and s == best), key=lambda v: (v["date"] or "", v["number"]), reverse=True)


async def _senate_topic(text: str) -> Optional[Verdict]:
    from claims.verdict import NO_VALUE_IN_CLAIM, NO_VERDICT
    from services import bills
    from claims import question
    t = question._name_case(" ".join((text or "").split()))     # "senator collins" -> "Senator Collins"
    if bills._ref(t) is not None or not re.search(r"\bvot(?:e|ed|es|ing)\b", t, re.I):
        return None
    if not re.search(r"\bSenat\w+|\bSen\.", t):
        return None         # only a claim that says it is about the Senate: "more votes than voters" is an election
    voted = re.search(r"\b(?:voted|votes|vote|voting|cast)\b", t)
    who = _member_before(t, voted.start()) if voted else None
    if who is None:             # "Sen. Roger Marshall helped ... by voting to ...": the senator named earlier
        titled = re.search(r"\b(?:Sen\.|Senator)\s+(" + _PERSON + ")", t)
        who = (titled.group(1), UPPER) if titled else None
    words = _topic_words(t, who[0] if who else "")
    if not words:
        return None
    this_year = date.today().year
    sessions = [rollcall.session_of(y) for y in range(this_year, this_year - _TOPIC_SESSIONS, -1)]
    menus = await asyncio.gather(*(rollcall.senate_menu(c, s) for c, s in sessions))
    menu = [v for m in menus for v in (m or [])]
    found = _on_topic(menu, words)
    if not found or len(found) > 8:
        return None
    votes_ = [v for v in await asyncio.gather(*(
        rollcall.vote(rollcall.senate_vote_url(x["congress"], x["session"], x["number"])) for x in found[:5])) if v]
    if not votes_:
        return None
    lines, dps, notes, cast = [], [], [], []
    for item, v in zip(found, votes_):
        what = " ".join((item.get("title") or item.get("question") or "").split())
        what = what if len(what) <= 230 else what[:227].rsplit(" ", 1)[0] + "..."
        line = f"{_show_day(v['date'])}, Senate vote {v['number']}: {what} {_outcome(v)}."
        mine = _find_member(v, who[0]) if who else []
        if who and len(mine) != 1:
            return None         # not a senator then, or two of that name: nothing to show for this claim
        if mine:
            line += f" {_show_member(mine[0], UPPER, who[0])} {_CAST.get(mine[0]['vote'], mine[0]['vote'])}."
            cast.append((v, mine[0]))
        lines.append(line)
        dps.append(_vote_fact(v, what[:140], _tally(v), pick=mine))
        notes += [n for rx, n in _PROCEDURE if rx.search(what) and n not in notes]
    caveats = notes + [ONLY_ROLL_CALL,
                       "Found by the subject in the Senate's list of roll calls; other votes may bear on it too."]
    if len(found) > len(votes_):
        caveats.append(f"{len(found) - len(votes_)} earlier votes on the subject are not shown.")
    if _DECIDING.search(t) and len(cast) == 1:
        return _decided(cast[0][0], cast[0][1], lines[0], dps, caveats)
    out = verdict(NO_VERDICT, " ".join(lines), dps, caveats=caveats)
    out.reason = NO_VALUE_IN_CLAIM
    return out


async def _by_number(text: str) -> Optional[Verdict]:
    m = _BY_NUMBER.search(text)
    if not m:
        return None
    congress, session = rollcall.session_of(int(m.group(2)))
    v = await rollcall.vote(rollcall.senate_vote_url(congress, session, int(m.group(1))))
    if not v:
        return None
    subject = " ".join((v.get("title") or v.get("question") or f"vote {v['number']}").split())[:140]
    return _record([v], subject)


async def _bill_record(text: str) -> Optional[Verdict]:
    """"How did the Senate vote on the Inflation Reduction Act", "who voted
    against the CHIPS Act": the passage vote, not a claim about it."""
    from services import bills
    if not _ASKS_FOR_RECORD.search(text):
        return None
    ref = await bills.resolve(text)
    if ref is None or ref.level != "federal":
        return None
    rec, _ = await bills._federal(ref)
    if rec is None:
        return None
    files = _passage_votes(await congress.actions(ref.congress, ref.kind, ref.number))
    named = [ch for ch in (UPPER, LOWER) if re.search(rf"\b{ch}\b", text, re.I)
             or (ch == UPPER and re.search(r"\bsenators?\b", text, re.I))
             or (ch == LOWER and re.search(r"\brepresentatives?\b|\bcongress(?:man|woman)\b", text, re.I))]
    wanted = [ch for ch in (named or [UPPER, LOWER]) if ch in files]
    votes_ = [v for v in await asyncio.gather(*(rollcall.vote(files[ch]) for ch in wanted)) if v]
    subject = f"{rec.label}, the {rec.title}" if rec.title and len(rec.title) <= 90 else rec.label
    said = _TALLY.search(_YEAR.sub(" ", text[:ref.span[0]] + " " + text[ref.span[1]:]))
    if said and votes_ and not re.search(r"\bnot\b|n['’]t\b", text, re.I):
        a, b = int(said.group(1)), int(said.group(2))
        if a + b >= 30:             # "63-36", not "a 2-1 margin"
            hit = next((v for v in votes_ if (a, b) in ((v["yea"], v["nay"]), (v["yea"] + 1, v["nay"]))
                        and ((a, b) == (v["yea"], v["nay"]) or v["yea"] == v["nay"])), None)
            lines = " ".join(_record_lines(v, subject) for v in ([hit] if hit else votes_))
            dps = [_vote_fact(v, f"{v['chamber']} vote on {subject}", _tally(v)) for v in ([hit] if hit else votes_)]
            if hit is None:
                lines += f" No recorded passage vote was {a}\u2013{b}."
            return verdict(SUPPORTED if hit else CONTRADICTED, lines, dps, caveats=[ONLY_ROLL_CALL],
                           claimed=f"{a}\u2013{b}")
    # "The Senate vote was over 60": a bar the count of votes for it cleared, or did not.
    bar = _VOTE_BAR.search(_YEAR.sub(" ", text[:ref.span[0]] + " " + text[ref.span[1]:]))
    if bar and len(votes_) == 1 and not re.search(r"\bnot\b|n['’]t\b", text, re.I):
        v, n, how = votes_[0], int(bar.group("n")), " ".join(bar.group("how").lower().split())
        good = {"over": v["yea"] > n, "more than": v["yea"] > n, "above": v["yea"] > n, "at least": v["yea"] >= n,
                "under": v["yea"] < n, "fewer than": v["yea"] < n, "less than": v["yea"] < n, "below": v["yea"] < n}[how]
        return verdict(SUPPORTED if good else CONTRADICTED, _record_lines(v, subject) + f" {v['yea']} voted for it.",
                       [_vote_fact(v, f"{v['chamber']} vote on {subject}", _tally(v))], caveats=[ONLY_ROLL_CALL],
                       claimed=f"{how} {n} votes")
    from claims.geography import USPS, resolve_geography
    g = resolve_geography(text[:ref.span[0]] + " " + text[ref.span[1]:]) if ref.span else None
    state = next((k for k, name in USPS.items() if g is not None and g.level == "state"
                  and name == g.name.lower()), "")
    return _record(votes_, subject, state)


# "My senators", "my state's two senators": the reader's own, whoever they are.
# extension/result-view.js reads the same words (MY_SENATORS) to put a remembered state in their place.
MY_SENATORS = re.compile(r"\bmy\s+(?:own\s+)?(?:(?:home\s+)?state(?:['\u2019]s|s)?\s+)?(?:two\s+|2\s+)?(?:u\.?s\.?\s+)?senators?\b",
                         re.I)


def asks_whose_senators(text: str) -> bool:
    """Whether the text asks how "my senators" voted and names no state, so
    only the reader can say whose record to open."""
    t = " ".join((text or "").split())
    m = MY_SENATORS.search(t)
    if m is None or len(t) > 300 or not re.search(r"\bvot(?:e|es|ed|ing)\b", t, re.I):
        return False
    from claims.geography import resolve_geography
    g = resolve_geography(t[:m.start()] + " " + t[m.end():])
    return g is None or g.level != "state"


_LATEST = re.compile(r"\b(?:latest|last|most\s+recent|newest|recent|just)\b", re.I)
_ONE_VOTE = re.compile(r"\b(?:vote|roll\s*call)(?:\s+(?:result|tally|count|outcome))?\b(?!s)", re.I)


async def _latest(text: str) -> Optional[Verdict]:
    """"Latest Senate vote result", "last vote in the House": the chamber's
    newest recorded vote, read from its own file, tally and seats. One vote,
    not a list: a list is for "what did the Senate vote on today"."""
    from claims.verdict import NO_VALUE_IN_CLAIM, NO_VERDICT
    if not (_LATEST.search(text) and _ONE_VOTE.search(text)) or re.search(r"\bvotes\b|\btoday\b|\ball\b", text, re.I):
        return None
    from services import bills
    if bills._ref(text) is not None:
        return None             # a named bill: its own vote, not the newest
    senate = bool(re.search(r"\bSenat\w*|\bsenators?\b", text, re.I))
    house = bool(re.search(r"\bHouse\b|\brepresentatives\b|\bcongress(?:man|woman)\b", text, re.I))
    if not (senate or house) and not re.search(r"\bcongress\b|^\W*(?:the\s+)?(?:latest|last|most\s+recent|newest)\s+"
                                              r"(?:vote|roll\s*call)", text, re.I):
        return None             # "the last vote" in a sentence about something else is not a question about Congress
    chambers = [UPPER] if senate and not house else [LOWER] if house and not senate else [UPPER, LOWER]
    found = [x for x in await asyncio.gather(*(_newest(ch) for ch in chambers)) if x is not None]
    if not found:
        return None
    out = verdict(NO_VERDICT, " ".join(h for h, _ in found), [d for _, d in found],
                  caveats=[ONLY_ROLL_CALL, "Voice votes and unanimous consent leave no roll call, so they are not counted "
                                           "here."])
    out.reason = NO_VALUE_IN_CLAIM
    return out


def _short_title(title: str) -> str:
    what = " ".join((title or "").split())
    what = re.sub(r"^(?:Confirmation:?|Nomination\s*-)\s*", "Confirming ", what).rstrip(".")
    return what if len(what) <= 200 else what[:197].rsplit(" ", 1)[0] + "..."


async def _one_vote(url: str, what: str, lead: str):
    """(headline, fact) for one roll call: what it was, the result, and how each party voted."""
    v = await rollcall.vote(url)
    if not v:
        return None
    what = _short_title(what or v.get("title") or v.get("question") or "")
    lines = _record_lines(v, what).split(": ", 1)
    head = f"{lead}, on {_show_day(v['date'])}: {what}. " + (lines[1] if len(lines) == 2 else "")
    return head, _vote_fact(v, f"{v['chamber']} roll call {v['number']}", _tally(v))


async def _newest(chamber: str):
    """(headline, fact) for a chamber's newest recorded vote, or None."""
    cong, session = rollcall.session_of(date.today().year)
    if chamber == UPPER:
        menu = await rollcall.senate_menu(cong, session) or (await rollcall.senate_menu(cong, 1) if session == 2 else [])
        if not menu:
            return None
        top = max(menu, key=lambda x: (x["date"] or "", x["number"]))
        return await _one_vote(rollcall.senate_vote_url(top["congress"], top["session"], top["number"]),
                               top.get("title") or top.get("question") or "", "The Senate's most recent recorded vote")
    try:
        listed = await congress.house_votes_newest(cong, session) or (
            await congress.house_votes_newest(cong, 1) if session == 2 else [])
    except SourceUnavailable:
        return None
    if not listed:
        return None
    return await _one_vote(listed[0]["url"], "", "The House's most recent recorded vote")


async def record_from_page(url: str) -> Optional[Verdict]:
    """A roll call read from the chamber's own file, given the address of its
    page (what a web search cites): the record, whatever the page's snippet said."""
    from claims.verdict import NO_VALUE_IN_CLAIM, NO_VERDICT
    u = (url or "").strip().replace("http://", "https://")
    senate = re.match(r"^https://www\.senate\.gov/legislative/LIS/roll_call_votes/vote\d{4}/vote_\d{3}_\d_\d{5}\.(?:htm|xml)", u)
    house = re.match(r"^https://clerk\.house\.gov/(?:Votes/(\d{4})(\d{1,4})|evs/(\d{4})/roll(\d{1,4})\.xml)", u)
    if senate:
        xml = re.sub(r"\.htm$", ".xml", senate.group(0))
    elif house:
        year, num = (house.group(1), house.group(2)) if house.group(1) else (house.group(3), house.group(4))
        xml = f"https://clerk.house.gov/evs/{year}/roll{int(num):03d}.xml"
    else:
        return None
    v = await rollcall.vote(xml)
    if not v:
        return None
    what = " ".join((v.get("title") or v.get("question") or f"roll call {v['number']}").split())
    what = re.sub(r"^(?:Confirmation:?|Nomination\s*-)\s*", "Confirming ", what).rstrip(".")
    out = verdict(NO_VERDICT, _record_lines(v, what[:200]),
                  [_vote_fact(v, f"{v['chamber']} roll call {v['number']}", _tally(v))], caveats=[ONLY_ROLL_CALL])
    out.reason = NO_VALUE_IN_CLAIM
    return out


async def _recent(text: str) -> Optional[Verdict]:
    """"Did the Senate vote on the bill today": no bill is named, so the
    Senate's recorded votes of that day are listed, each one tap from its
    own record. (The House Clerk publishes no list this reads yet.)"""
    from datetime import timedelta
    from claims.verdict import NO_VERDICT, WHICH_ONE
    if not (_SENATE_ACTED.search(text) and _UNNAMED.search(text)):
        return None
    today = date.today()
    cong, session = rollcall.session_of(today.year)
    menu = await rollcall.senate_menu(cong, session)
    if not menu and session == 2:
        menu = await rollcall.senate_menu(cong, 1)
    days = sorted({v["date"] for v in menu if v["date"]}, reverse=True)
    if not days:
        return None
    low = text.lower()
    asked = today if re.search(r"\btoday\b|\btonight\b|\bjust\b", low) else \
        today - timedelta(days=1) if re.search(r"\byesterday\b|\blast night\b", low) else None
    target = asked.isoformat() if asked and asked.isoformat() in days else days[0]
    on = sorted((v for v in menu if v["date"] == target), key=lambda v: -v["number"])
    lead = ""
    if asked and asked.isoformat() != target:
        lead = (f"The Senate's list shows no recorded vote on {_show_day(asked.isoformat())} so far. "
                f"Its most recent were on {_show_day(target)}. ")
    year = target[:4]
    choices, rows, said = [], [], []
    for v in on[:8]:
        what = (_short_title(v["title"])[:90] if re.match(r"On the Nomination", v["question"] or "") else
                " ".join(x for x in (v["question"], v["issue"]) if x)) or v["title"][:60]
        label = f"Vote {v['number']}: {what} \u2014 {v['result']}, {v['yea']}\u2013{v['nay']}"
        choices.append({"label": label[:140], "query": f"Senate roll call vote {v['number']} in {year}"})
        rows.append(ex_row(f"Vote {v['number']}", f"{what}: {v['result']} ({v['yea']}\u2013{v['nay']})"))
        said.append(f"{what} ({v['result'].lower()}, {v['yea']}\u2013{v['nay']})")
    head = (f"{lead}The Senate held {len(on)} recorded vote{'s' if len(on) != 1 else ''} on {_show_day(target)}: "
            + "; ".join(said) + ".")
    if rows:
        rows[0] = ex_row(rows[0]["label"], rows[0]["value"], cited=True) if isinstance(rows[0], dict) else rows[0]
    dp = fact("SENATE", f"Senate recorded votes, {_show_day(target)}", f"{len(on)} recorded votes",
              f"https://www.senate.gov/legislative/LIS/roll_call_lists/vote_menu_{cong}_{on[0]['session']}.htm",
              year=int(year), record_date=target, basis="Senate list of roll call votes", rows=rows)
    dp.extra["choices"] = choices
    out = verdict(NO_VERDICT, head, [dp], caveats=[
        "No bill is named, so the day's recorded votes are listed. Voice votes and unanimous consent leave no "
        "roll call and are not in this list."])
    out.reason = WHICH_ONE
    return out


async def check(text: str, parsed=None) -> Optional[Verdict]:
    try:
        t = plain(" ".join((text or "").split()))
        loose = read(t)
        if loose is not None and loose.kind == "laws":
            return await _check_laws(loose, t, parsed)
        got = await _bill_votes(t)
        if got is not None:
            reads, votes_, subject = got
            judged = judge_all(reads, votes_, subject)
            from services import bills as bills_
            if judged is not None and re.search(bills_.LOOSELY_THE_EPSTEIN_ACT, t, re.I) \
                    and judged.verdict in (SUPPORTED, CONTRADICTED, MISLEADING, MOSTLY_ACCURATE):
                # The claim describes a vote; it does not name this one. The record, without a verdict.
                from claims.verdict import NO_VALUE_IN_CLAIM, NO_VERDICT
                judged.verdict, judged.reason = NO_VERDICT, NO_VALUE_IN_CLAIM
                judged.caveats = ["This is the vote on the bill's passage. Earlier votes on procedure, which a claim "
                                  "like this may mean, are not read here."] + list(judged.caveats)
            return judged
        if loose is not None and (loose.kind == "confirm" or loose.nominee):
            return await _check_confirm(loose)
        for other in (_tiebreak, _deciding_bill, _passage_claim, _by_number, _bill_record, _latest, _recent,
                      _senate_topic):
            got_ = await other(t)
            if got_ is not None:
                return replace(got_, rule=OUTCOME)
    except SourceUnavailable as e:
        logger.warning("vote check skipped for %r: %s", text[:80], e)
    except Exception:  # noqa: BLE001 — never fail a request over this check
        logger.exception("vote check failed for %r", text[:120])
    return None
