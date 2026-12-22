"""Claims about executive orders and federal rules, read from the Federal
Register, where every one of them is published.

  an order by number   "Executive Order 14067 was signed by Biden"
  an order by subject  "Trump signed an executive order withdrawing the United
                        States from the World Health Organization"
  how many             "Biden signed 162 executive orders"
                       "Trump signed more than 200 executive orders in 2025"
  whether it stands    "Trump revoked Biden's executive order on artificial
                        intelligence", "EO 14110 is still in effect"
  a rule               "The EPA finalized a rule limiting PFAS in drinking water in 2024"
                       "The FDA banned Red Dye No. 3 in food"

An order or rule is matched by the words of its title, never guessed: when
the Federal Register lists nothing whose title carries the claim's subject,
nothing is said. A published rule can later be blocked by a court or undone
by another rule, and the Federal Register does not say so on the rule itself,
so a matched rule is reported as published, with that caveat.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import List, Optional, Tuple

from claims.verdict import CONTRADICTED, MEDIUM, SUPPORTED, Verdict
from config import logger
from evidence.excerpt import row as ex_row
from evidence.sources import SourceUnavailable, federalregister as fr
from evidence.units import UNKNOWN
from services.regulatory import NEGATION, fact, figure_check, verdict

PUBLISHED_ONLY = ("This confirms what the Federal Register published. A court or a later rule can block "
                  "or undo a rule after it is published.")
LAG = "The Federal Register can take a few days to publish a newly signed order."

# (surname, Federal Register name, shown, terms as (first day, last day))
_PRESIDENTS = (
    ("Bush", "george-w-bush", "George W. Bush", ((date(2001, 1, 20), date(2009, 1, 20)),)),
    ("Obama", "barack-obama", "Barack Obama", ((date(2009, 1, 20), date(2017, 1, 20)),)),
    ("Trump", "donald-trump", "Donald Trump", ((date(2017, 1, 20), date(2021, 1, 20)),
                                               (date(2025, 1, 20), date(2029, 1, 20)))),
    ("Biden", "joe-biden", "Joe Biden", ((date(2021, 1, 20), date(2025, 1, 20)),)),
)
_SURNAME = re.compile(r"\b(Bush|Obama|Trump|Biden)\b")
_EO = r"executive\s+orders?"
_EO_NUMBER = re.compile(r"\b(?:Executive\s+Order|E\.?O\.?)\s*(?:No\.?\s*|#\s*)?(\d{4,5})\b", re.I)
_EO_COUNT = re.compile(
    r"\b(?:signed|issued|has signed|has issued|put out)\s+(?:(?:only|just|more than|fewer than|less than|over|"
    r"under|about|around|nearly|almost|at least|a record)\s+)?(?P<n>\d[\d,]*)\s+" + _EO + r"\b", re.I)
_EO_TOPIC = re.compile(
    r"\b(?:signed|issued|has signed|has issued)\s+an?\s+" + _EO + r"\s+"
    r"(?:(?:that|which|to|on|about|for|regarding|concerning|aimed at|directing|ordering)\s+)?(?P<topic>.+)$", re.I)
_YEAR = re.compile(r"\b((?:19|20)\d{2})\b")
_TERM = re.compile(r"\b(first|second)\s+(?:term|four\s+years)\b", re.I)
_HUNDRED = re.compile(r"\bfirst\s+(?:100|hundred)\s+days\b", re.I)
_DAY_ONE = re.compile(r"\b(?:on\s+)?(?:his\s+)?(?:first day|day one|inauguration day|day\s+(?:that\s+)?he\s+(?:was\s+(?:inaugurated|"
                      r"sworn in)|took office|entered office))\b", re.I)
# "Signed the birthright citizenship executive order": the subject comes first.
_EO_THE = re.compile(r"\b(?:signed|issued)\s+(?:the|his|a|an)\s+(?P<topic>[^.;,]{4,80}?)\s+" + _EO + r"\b", re.I)
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
           "december")
_ON_DAY = re.compile(r"\b(?P<m>" + "|".join(_MONTHS) + r")\s+(?:(?P<d>\d{1,2}),?\s+)?(?P<y>(?:19|20)\d\d)\b", re.I)

_STOP = {"the", "a", "an", "of", "and", "or", "to", "in", "on", "for", "from", "by", "with", "at", "as", "that",
         "which", "its", "his", "their", "all", "any", "new", "no", "into", "it", "is", "was", "be", "us",
         "federal", "national", "rule", "rules", "final", "regulation", "regulations", "standard", "standards",
         "requirement", "requirements", "order", "executive", "president", "administration", "government",
         "would", "will", "has", "have", "had", "been", "this", "these", "those", "than", "more", "most"}
_SAME = {"dye": ("dye", "color"), "ban": ("ban", "prohibit", "revoke", "repeal"), "banning": ("ban", "prohibit", "revoke"),
         "limits": ("limit", "standard", "regulation"), "limiting": ("limit", "standard", "regulation"),
         "america": ("america", "united"), "american": ("america", "united"), "u.s.": ("united",),
         "birthright": ("birthright", "citizenship"), "withdrew": ("withdraw",), "pulled": ("withdraw",), "pulling": ("withdraw",)}


def _president(text: str):
    m = _SURNAME.search(text or "")
    return next((p for p in _PRESIDENTS if m and p[0] == m.group(1)), None)


def _president_named(slug_or_name: str):
    s = (slug_or_name or "").lower()
    return next((p for p in _PRESIDENTS if p[1] == s or p[0].lower() in s), None)


def _stem(w: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 4:
            return w[:-len(suffix)]
    return w


def _words(phrase: str) -> List[str]:
    """The content words of a subject, for matching against a title."""
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z.']*|\d+", phrase or ""):
        w = w.lower().strip(".'")
        if w and w not in _STOP and not re.fullmatch(r"(?:19|20)\d{2}", w) and w not in out:
            out.append(w)
    return out


def _has(word: str, hay: set) -> bool:
    options = _SAME.get(word, (word,))
    return any(_stem(o) in hay for o in options)


def _coverage(topic_words: List[str], doc: dict) -> Tuple[float, int]:
    """Share of the subject's words in the document, and how many are in its title."""
    title = {_stem(w) for w in re.findall(r"[a-z]+|\d+", (doc.get("title") or "").lower())}
    body = title | {_stem(w) for w in re.findall(r"[a-z]+|\d+", (doc.get("abstract") or "").lower())}
    if not topic_words:
        return 0.0, 0
    in_title = sum(_has(w, title) for w in topic_words)
    return sum(_has(w, body) for w in topic_words) / len(topic_words), in_title


def _matches(topic_words: List[str], doc: dict) -> bool:
    share, in_title = _coverage(topic_words, doc)
    return len(topic_words) >= 2 and in_title >= 2 and share >= 0.6


def _day(iso: Optional[str]) -> str:
    try:
        d = date.fromisoformat(iso or "")
    except ValueError:
        return "an unknown date"
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def _signer(doc: dict) -> str:
    p = _president_named(((doc.get("president") or {}).get("identifier")) or "")
    return p[2] if p else ((doc.get("president") or {}).get("name") or "the President")


def _order_fact(doc: dict):
    n = doc.get("executive_order_number")
    signed = doc.get("signing_date") or ""
    official = f"Executive Order {n}, signed by {_signer(doc)} on {_day(signed)}"
    dp = fact("FEDERAL REGISTER", f"Executive Order {n}: {(doc.get('title') or '')[:120]}", official,
              doc.get("html_url") or "https://www.federalregister.gov/presidential-documents/executive-orders",
              year=int(signed[:4]) if signed[:4].isdigit() else None, record_date=signed,
              basis="Federal Register, presidential documents",
              rows=[ex_row(f"Executive Order {n}", doc.get("title") or "", cited=True),
                    ex_row("Signed", f"{_day(signed)}, by {_signer(doc)}"),
                    ex_row("Published", _day(doc.get("publication_date")))])
    from services import charts
    dp.extra["chart"] = charts.document("Federal Register \u00b7 Presidential documents", f"Executive Order {n}",
                                        doc.get("title") or "", f"Signed {_day(signed)} by {_signer(doc)}")
    return dp


# ------------------------------------------------------------------ executive orders

def _when_wrong(text: str, signed: str) -> Optional[str]:
    years = [int(y) for y in _YEAR.findall(text)]
    if years and signed[:4].isdigit() and int(signed[:4]) not in years:
        return f"It was signed in {signed[:4]}, not {years[0]}."
    return None


async def _order_by_number(text: str, number: int) -> Optional[Verdict]:
    doc = await fr.order_numbered(number)
    if doc is None:
        return None
    signed = doc.get("signing_date") or ""
    claimed = _president(text)
    said_signed = re.search(r"\b(?:signed|issued)\b", text, re.I)
    has_year = bool(_YEAR.search(_EO_NUMBER.sub(" ", text)))
    if not ((claimed and said_signed) or has_year):
        return None     # nothing about the order's record is claimed
    dp = _order_fact(doc)
    line = f"Executive Order {number}, “{doc.get('title')}”, was signed by {_signer(doc)} on {_day(signed)}."
    good = True
    if claimed and claimed[2] != _signer(doc):
        good = False
    wrong = _when_wrong(_EO_NUMBER.sub(" ", text), signed)
    if wrong:
        good = False
        line += " " + wrong
    if said_signed and NEGATION.search(text[max(0, said_signed.start() - 22):said_signed.start()]):
        good = not good
    return verdict(SUPPORTED if good else CONTRADICTED, line, [dp])


_UNDONE = re.compile(r"\b(?:revok|rescind|repeal|revers|cancell?|scrapp?|eliminat|overturn|undo|undid|undone|tore up|"
                     r"threw out|thrown out|got rid of|did away with|nullif)\w*", re.I)
_STANDS = re.compile(r"\bstill\s+(?:in\s+(?:effect|force|place)|stands|on the books|active|the law)\b|"
                     r"\b(?:left|leaves?|leaving|kept|keeps?|keeping)\b.{0,160}?\b(?:in\s+(?:place|effect|force)|standing|intact)\b|"
                     r"\bremain(?:s|ed)?\s+(?:in\s+(?:effect|force|place)|on the books)\b", re.I)
_OWNER = re.compile(r"\b(Bush|Obama|Trump|Biden)['’]s\b(?P<mid>[^.;]{0,60}?)\b" + _EO, re.I)
_ORDER_ABOUT = re.compile(
    _EO + r"\s+(?:on|about|regarding|concerning|addressing|targeting|governing|for|to|that|which)\s+(?P<topic>.+?)"
    r"(?=\s+(?:is|was|were|has|have|had|still|remain\w*|in\s+(?:place|effect|force|(?:19|20)\d\d)|intact|standing|on\s+(?:his|day|"
    r"january|february|march|april|may|june|july|august|september|october|november|december)|through|after|before|"
    r"since|until|when|shortly|within|as soon)\b|[,;.]|$)", re.I)
_UNDONE_WHEN = re.compile(r"\b(?:in|on|during)\s+(?:early\s+|late\s+|mid-?)?(?:(?P<m>january|february|march|april|may|june|july|august|september|"
                          r"october|november|december)\s+(?:\d{1,2}(?:st|nd|rd|th)?,?\s+)?(?:of\s+)?)?(?P<y>(?:19|20)\d\d)\b", re.I)
_REVOKED_BY = re.compile(r"\bRevoked by:\s*(?:EO|Executive Order)\s*(\d{4,5}),\s*([A-Z][a-z]+ \d{1,2}, \d{4})")


async def _orders_meant(text: str) -> List[dict]:
    """The orders a claim about an order's fate names: by number, or by whose
    it was and what it was about."""
    num = _EO_NUMBER.search(text)
    if num:
        doc = await fr.order_numbered(int(num.group(1)))
        return [doc] if doc else []
    m = _OWNER.search(text)
    pres = _president(m.group(1)) if m else None
    if pres is None:
        return []
    about = _ORDER_ABOUT.search(text[m.start():])
    topic = f"{m.group('mid')} {about.group('topic') if about else ''}"
    topic = _spelled_out(topic)
    # "that set a $15 minimum wage for contractors in March 2025": the amount
    # and the date are not what the order is called.
    topic = re.sub(r"\s+in\s+(?:\w+\s+)?(?:19|20)\d\d\b.*$", "", topic)
    topic = re.sub(r"[$€£]\s?\d[\d,.]*(?:\s+(?:million|billion|trillion))?|\b(?:sets?|setting|created?|raised?|established|"
                   r"required?|requiring)\b", " ", topic, flags=re.I)
    words = [w for w in _words(topic) if w not in ("landmark", "sweeping", "signature", "major", "own", "old", "previous",
                                                    "former", "controversial")]
    if len(words) < 2:
        return []
    year = _YEAR.search(m.group("mid"))
    docs = await fr.orders(" ".join(words), president=pres[1], year=int(year.group(1)) if year else None)
    return [d for d in docs if _matches(words, d)]


async def _order_status(text: str) -> Optional[Verdict]:
    """Whether an order was revoked, from the Federal Register's own notes on
    it. The notes can lag or leave one out, so an order with no such note is
    never called "in effect": only a revocation on the record settles it."""
    undone, stands = _UNDONE.search(text), _STANDS.search(text)
    if not (undone or stands) or re.search(r"\bjudge|\bcourt|\bcongress\b|\bpart(?:s|ly|ially)?\b", text, re.I):
        return None
    docs = await _orders_meant(text)
    if not docs:
        return None
    fates = [_REVOKED_BY.search(d.get("executive_order_notes") or "") for d in docs]
    if not all(fates):
        return None                     # one of them has no revocation on the record
    pairs = sorted(zip(docs, fates), key=lambda x: x[0].get("signing_date") or "")
    doc, fate = pairs[0]
    by = await fr.order_numbered(int(fate.group(1)))
    who = _signer(by) if by else ""
    line = (f"Executive Order {doc.get('executive_order_number')}, \u201c{doc.get('title')}\u201d, signed by {_signer(doc)}, "
            f"was revoked on {fate.group(2)} by Executive Order {fate.group(1)}" + (f", signed by {who}." if who else "."))
    says_undone = bool(undone) and not stands
    if NEGATION.search(text):
        says_undone = not says_undone
    good = says_undone
    # "Trump revoked Biden's order": the one who did it is part of the claim.
    actor = _president(text[:undone.start()]) if undone and says_undone else None
    if actor is not None and re.match(r"['’]s", text[text.find(actor[0]) + len(actor[0]):]):
        actor = None
    by_whom = re.search(r"\bby\s+(?:(?:then[- ])?president\s+)?(?:\w+\s+)?(Bush|Obama|Trump|Biden)\b(?!['’]s)", text[undone.end():]) if undone else None
    if by_whom and says_undone:
        actor = _president(by_whom.group(1))
    if actor is not None and who and actor[2] != who:
        good = False
    if good and undone:
        # "Revoked it in 2023", "in February 2025": the date after the verb is
        # when it was undone, unless it says when the order was signed.
        tail = _EO_NUMBER.sub(" ", text[undone.end():])
        dated = _UNDONE_WHEN.search(tail)
        if dated and not re.search(r"\b(?:signed|issued|dated|from|['’]s)\b[^.;,]*$", tail[:dated.start()], re.I):
            day = datetime.strptime(fate.group(2), "%B %d, %Y").date()
            named = (dated.group("m") or "").lower()
            if int(dated.group("y")) != day.year:
                if int(dated.group("y")) == int((doc.get("signing_date") or "0")[:4] or 0) and not by_whom and re.search(_EO, tail[:dated.start()], re.I):
                    return None         # it may date the order
                good = False
            elif named and _MONTHS.index(named) + 1 != day.month:
                good = False
    years = {int(y) for y in _YEAR.findall(_EO_NUMBER.sub(" ", text))}
    known = {int(fate.group(2)[-4:]), int((doc.get("signing_date") or "0")[:4] or 0)}
    if good and years - known:
        return None
    others = [f"Executive Order {d.get('executive_order_number')} (revoked {f.group(2)})" for d, f in pairs[1:3]]
    dp = _order_fact(doc)
    dp.extra["display"] = f"Revoked {fate.group(2)} by Executive Order {fate.group(1)}"
    return verdict(SUPPORTED if good else CONTRADICTED, line, [dp],
                   caveats=[f"{_signer(doc)} signed more than one order on this; also {' and '.join(others)}."] if others else [])


# A stretch of a term that no count here is taken over: "in his first month".
_PART_OF_TERM = re.compile(
    r"\b(?:first|last|final|opening|past)\s+(?!(?:100|hundred)\s+days)(?:(?:\d+|two|three|four|five|six|seven|eight|nine|ten|few)\s+)?"
    r"(?:days?|weeks?|months?|hours|years?)\b(?!\s+(?:in|of)\s+office\s+alone)"
    r"|\b(?:in|during|since|by|before|after|through|until)\s+(?:the\s+end\s+of\s+)?(?:january|february|march|april|may|june|july|august|"
    r"september|october|november|december)\b", re.I)
_UNREAD = "?"


def _between(text: str, terms):
    """The term that began in the year a claim names, or None."""
    years = {int(y) for y in _YEAR.findall(text)}
    return next((t for t in terms if t[0].year in years), None)


def _window(text: str, pres) -> Tuple[Optional[int], str, str, str]:
    """(year, since, until, words) for the period a count is claimed over."""
    terms = pres[3]
    t = _TERM.search(text)
    if _DAY_ONE.search(text):
        i = (1 if t.group(1).lower() == "second" else 0) if t else 0
        if i >= len(terms) or (not t and len(terms) > 1 and not _between(text, terms)):
            return None, "", "", _UNREAD        # which first day is meant is not said
        start = (terms[i] if t or len(terms) == 1 else _between(text, terms))[0].isoformat()
        return None, start, start, f"on {_day(start)}, the first day of " + (
            f"his {t.group(1).lower()} term" if t else "the term" if len(terms) > 1 else "his presidency")
    if _PART_OF_TERM.search(text):
        return None, "", "", _UNREAD
    if _HUNDRED.search(text):
        term = terms[1] if (t and t.group(1).lower() == "second" and len(terms) > 1) else \
            terms[-1] if (len(terms) > 1 and not t and date.today() >= terms[-1][0]) else terms[0]
        start = term[0]
        return None, start.isoformat(), (start + timedelta(days=99)).isoformat(), \
            f"in the first 100 days of the term that began {_day(start.isoformat())}"
    if t:
        i = 0 if t.group(1).lower() == "first" else 1
        if i >= len(terms):
            return None, "", "", ""
        a, b = terms[i]
        return None, a.isoformat(), (b - timedelta(days=1)).isoformat() if b <= date.today() else "", \
            f"in his {t.group(1).lower()} term"
    years = [int(y) for y in _YEAR.findall(text)]
    if years:
        return years[0], "", "", f"in {years[0]}"
    return None, "", "", ""


# "During his eight years": the whole time in office, when it lasted that long.
_WHOLE_TIME = re.compile(r"\s+(?:during|in|over|across)\s+(?:his|the)\s+(?:(?P<n>four|eight|4|8)\s+years|(?:two|both)\s+terms)"
                         r"(?:\s+(?:in office|as president|in the White House))?\b", re.I)


_AGAINST = re.compile(
    r"^(?P<left>.*?),?\s+(?:(?:well|far|much|slightly|just)\s+)?(?P<how>(?:more|fewer|less)\s+than|compared\s+(?:to|with)|versus|vs\.?|"
    r"(?:(?P<near>nearly|almost|about|roughly|more than|over)\s+)?(?P<times>twice|double|triple|(?:two|three|four|five|six|\d+)\s+times))\s+"
    r"(?:the\s+)?(?P<n>\d[\d,]*|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:" + _EO + r"\s+)?(?:that\s+)?(?P<right>[A-Z].*)$", re.I)
_WORD_N = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten".split())}


async def _two_counts(text: str) -> Optional[Verdict]:
    """"Trump signed 26 on his first day, nearly three times the nine Biden
    signed on his": both counts, and how one stands to the other."""
    m = _AGAINST.search(text.rstrip(". "))
    first = _EO_COUNT.search(m.group("left")) if m else None
    a, b = (_president(m.group("left")), _president(m.group("right"))) if first else (None, None)
    if a is None or b is None or a == b:
        return None
    number = lambda s: _WORD_N[s.lower()] if s.lower() in _WORD_N else int(s.replace(",", ""))
    sides = []
    for pres, words, said in ((a, m.group("left"), first.group("n")), (b, m.group("right"), m.group("n"))):
        words = re.sub(r"\bfirst four years\b", "first term", words, flags=re.I)
        if len(pres[3]) == 1:
            words = re.sub(r"\b(?:in|during|over)\s+(?:his|the)\s+(?:(?:single|one|only|entire|whole)\s+)?term\b", "", words, flags=re.I)
        year, since, until, scope = _window(words, pres)
        if scope == _UNREAD or (not scope and len(pres[3]) > 1):
            return None
        n = await fr.order_count(pres[1], year=year, since=since, until=until)
        if n is None:
            return None
        sides.append((pres, n, number(said), f" {scope}" if scope else ""))
    (pa, na, ca, sa), (pb, nb, cb, sb) = sides
    if re.search(r"\b(?:more than|fewer than|less than|over|under|about|around|nearly|almost|at least)\s+$", text[:first.start("n")], re.I):
        return None
    good = na == ca and nb == cb
    how = m.group("how").lower()
    if good and how.startswith(("more than", "fewer", "less")) and not m.group("times"):
        good = na > nb if how.startswith("more") else na < nb
    elif good and m.group("times"):
        t = m.group("times").lower().split()[0]
        want = {"twice": 2, "double": 2, "triple": 3}.get(t) or number(t)
        if not nb or abs(na / nb - want) > 0.15 * want:
            return None                 # a loose multiple is a matter of rounding, not of record
    dp = fact("FEDERAL REGISTER", f"Executive orders signed by {pa[2]}{sa}", f"{na:,} executive orders",
              f"https://www.federalregister.gov/presidential-documents/executive-orders/{pa[1]}",
              basis="Federal Register, presidential documents", magnitude=float(na), family=UNKNOWN,
              year=date.today().year, rows=[ex_row(f"{pa[2]}{sa}", f"{na:,}", cited=True), ex_row(f"{pb[2]}{sb}", f"{nb:,}")])
    return verdict(SUPPORTED if good else CONTRADICTED,
                   f"The Federal Register lists {na:,} executive orders signed by {pa[2]}{sa} and {nb:,} by {pb[2]}{sb}.", [dp])


async def _order_count(text: str, parsed, m) -> Optional[Verdict]:
    both = await _two_counts(text)
    if both is not None:
        return both
    pres = _president(text)
    if pres is None:
        return None
    whole = _WHOLE_TIME.search(text)
    if whole:
        served = sum(b.year - a.year for a, b in pres[3] if b <= date.today())
        if served != {"four": 4, "4": 4}.get((whole.group("n") or "").lower(), 8):
            return None
        text, parsed = text[:whole.start()] + (" in his first term" if len(pres[3]) > 1 else "") + text[whole.end():], None
        m = _EO_COUNT.search(text) or m
    if len({p[0] for p in _PRESIDENTS if re.search(rf"\b{re.escape(p[0])}\b", text)}) > 1:
        return None                     # two presidents' counts are two questions
    year, since, until, words = _window(text, pres)
    if words == _UNREAD or (_TERM.search(text) and not words):
        return None
    n = await fr.order_count(pres[1], year=year, since=since, until=until)
    if n is None:
        return None
    if parsed is None:
        from claims.parser import parse_claim
        parsed = parse_claim(text)
    scope = f" {words}" if words else ""
    official = f"{n:,} executive orders"
    dp = fact("FEDERAL REGISTER", f"Executive orders signed by {pres[2]}{scope}", official,
              f"https://www.federalregister.gov/presidential-documents/executive-orders/{pres[1]}"
              + (f"/{year}" if year else ""),
              basis="Federal Register, presidential documents", magnitude=float(n), family=UNKNOWN,
              year=year or date.today().year)
    v = figure_check(parsed, m.group("n"), dp, text, UNKNOWN)
    if v is None:
        return None
    v.headline = f"The Federal Register lists {n:,} executive orders signed by {pres[2]}{scope}."
    in_office = any(a <= date.today() < b for a, b in pres[3])
    if not words and len(pres[3]) > 1:
        v.caveats.append(f"The claim names no term or year; this counts both of {pres[2]}'s terms.")
    if in_office and not (year and year < date.today().year) and not (until and until < date.today().isoformat()):
        v.caveats.append("He is in office, so the count is to date. " + LAG)
    return v


_ON_A_TOPIC = re.compile(r"\b(?:on|about|regarding|concerning|targeting|related to|dealing with|to|that|which)\s+"
                         r"(?!his\b|the\s+(?:first|second)\b|day\b|date\b|(?:january|february|march|april|may|june|july|august|september|october|"
                         r"november|december)\b)\w+", re.I)
_MORE_ORDERS = re.compile(r"\b(?P<way>more|fewer|less)\s+" + _EO + r"\b(?P<left>[^;]*?)\bthan\b(?P<right>[^;]+)", re.I)


async def _more_orders(text: str) -> Optional[Verdict]:
    """"Trump signed more executive orders in his first term than Biden did":
    both counted, over the terms named."""
    m = _MORE_ORDERS.search(text)
    a, b = (_president(text[:m.start()]), _president(m.group("right"))) if m else (None, None)
    if a is None or b is None or a == b:
        return None
    left, right = m.group("left"), m.group("right")
    if any(_ON_A_TOPIC.search(w) for w in (left, right)):
        return None                     # "more orders on immigration": the totals do not say
    ahead = re.search(r"(?:\b(?P<about>about|around|nearly|almost|roughly|over|more than|at least)\s+)?\b(?P<n>\d[\d,]*)\s*$", text[:m.start()], re.I)
    timed = lambda w: re.search(r"\b(?:terms?|years?|months?|weeks?|days?|presidency|in office|(?:19|20)\d\d)\b", w, re.I)
    if bool(timed(left)) != bool(timed(right)):
        mine, bare = (left, b) if timed(left) else (right, a)
        if not (_TERM.search(mine) or re.search(r"\bterm\b", mine, re.I)) or len(bare[3]) > 1:
            if not _HUNDRED.search(mine) or len(bare[3]) > 1:
                return None             # a hundred days against how long is not said
            left, right = (left, right + " in his first 100 days") if timed(left) else (left + " in his first 100 days", right)
    sides = []
    for pres, words in ((a, left), (b, right)):
        year, since, until, said = _window(words, pres)
        if said == _UNREAD:
            return None
        n = None if _TERM.search(words) and not said else await fr.order_count(pres[1], year=year, since=since, until=until)
        if n is None:
            return None
        sides.append((pres, n, f" {said}" if said else ""))
    (pa, na, sa), (pb, nb, sb) = sides
    dp = fact("FEDERAL REGISTER", f"Executive orders signed by {pa[2]}{sa}", f"{na:,} executive orders",
              f"https://www.federalregister.gov/presidential-documents/executive-orders/{pa[1]}",
              basis="Federal Register, presidential documents", magnitude=float(na), family=UNKNOWN,
              year=date.today().year, rows=[ex_row(f"{pa[2]}{sa}", f"{na:,}", cited=True), ex_row(f"{pb[2]}{sb}", f"{nb:,}")])
    more = m.group("way").lower() == "more"
    right = na > nb if more else na < nb
    if right and ahead:
        gap, by = abs(na - nb), int(ahead.group("n").replace(",", ""))
        near = (ahead.group("about") or "").lower()
        right = gap >= by if near in ("over", "more than", "at least") else abs(gap - by) <= (0.1 * gap if near else 0)
    if NEGATION.search(text):
        right = not right
    notes = [f"The claim names no term, so this counts both of {p[2]}'s terms." for p, _, s in sides
             if not s and len(p[3]) > 1]
    return verdict(SUPPORTED if right else CONTRADICTED,
                   f"The Federal Register lists {na:,} executive orders signed by {pa[2]}{sa} and {nb:,} by {pb[2]}{sb}.",
                   [dp], caveats=notes)


def _spelled_out(topic: str) -> str:
    """Initials as an order's title writes them."""
    topic = re.sub(r"\bA\.?I\.?(?=\W|$)", "artificial intelligence", topic)
    topic = re.sub(r"\bWHO\b", "World Health Organization", topic)
    return re.sub(r"\bDEI\b", "diversity equity inclusion", topic)


def _said_day(text: str) -> str:
    """"2025-01-20" or "2025-01" for the date a claim names, or ""."""
    m = _ON_DAY.search(text)
    return "" if not m else f"{m.group('y')}-{_MONTHS.index(m.group('m').lower()) + 1:02d}" + \
        (f"-{int(m.group('d')):02d}" if m.group("d") else "")


async def _order_by_topic(text: str, m) -> Optional[Verdict]:
    if NEGATION.search(text):
        return None                     # "never signed the order on...": an order's absence is not on record
    pres = _president(text)
    topic = re.sub(r"\s+(?:in|during|on)\s+(?:(?:January|February|March|April|May|June|July|August|September|"
                   r"October|November|December)\s+)?(?:\d{1,2},?\s+)?(?:19|20)\d{2}\b.*$", "", m.group("topic"))
    topic = _spelled_out(re.sub(r"\b(?:on|during)\s+(?:his\s+)?(?:first day|day one)\b.*$", "", topic, flags=re.I))
    words = _words(topic)
    if len(words) < 2:
        return None
    years = [int(y) for y in _YEAR.findall(text)]
    term = " ".join(words)
    docs = await fr.orders(term, president=pres[1] if pres else "")
    hits = [d for d in docs if _matches(words, d)]
    # Several orders can share a subject: the one signed when the claim says
    # is the one meant, down to the day where it names one.
    hits.sort(key=lambda d: (not (d.get("signing_date") or "").startswith(_said_day(text) or "-"),
                             bool(years) and (d.get("signing_date") or "")[:4] not in {str(y) for y in years}))
    hit = hits[0] if hits else None
    if hit is None and pres is not None:
        # Nothing under the president named: was it another president's order?
        others = [d for d in await fr.orders(term) if _matches(words, d) and _coverage(words, d)[0] >= 0.9]
        other = next((d for d in others if _signer(d) != pres[2]), None)
        if other is None:
            return None
        dp = _order_fact(other)
        line = (f"The Federal Register lists Executive Order {other.get('executive_order_number')}, "
                f"“{other.get('title')}”, as signed by {_signer(other)} on {_day(other.get('signing_date'))}. "
                f"It lists no order with this subject signed by {pres[2]}.")
        return verdict(CONTRADICTED, line, [dp], confidence=MEDIUM)
    if hit is None:
        return None
    signed = hit.get("signing_date") or ""
    dp = _order_fact(hit)
    line = (f"{_signer(hit)} signed Executive Order {hit.get('executive_order_number')}, “{hit.get('title')}”, "
            f"on {_day(signed)}.")
    good = True
    if years and signed[:4].isdigit() and int(signed[:4]) not in years:
        good = False
        line += f" That was in {signed[:4]}, not {years[0]}."
    elif _said_day(text) and not signed.startswith(_said_day(text)):
        good = False
        line += f" The claim says {_ON_DAY.search(text).group(0)}."
    if good and _DAY_ONE.search(text) and pres is not None:
        starts = {a.isoformat() for a, _ in pres[3]}
        if signed not in starts:
            good = False
            line += " That was not his first day in office."
    return verdict(SUPPORTED if good else CONTRADICTED, line, [dp],
                   caveats=["Matched by the order's title; the claim's description of what it does is not checked."])


# ------------------------------------------------------------------ rules

# How a claim names an agency -> the Federal Register's name for it.
_AGENCIES = (
    (r"EPA|Environmental Protection Agency", "environmental-protection-agency", "EPA"),
    (r"FDA|Food and Drug Administration", "food-and-drug-administration", "FDA"),
    (r"USDA|Department of Agriculture|Agriculture Department", "agriculture-department", "USDA"),
    (r"FCC|Federal Communications Commission", "federal-communications-commission", "FCC"),
    (r"SEC|Securities and Exchange Commission", "securities-and-exchange-commission", "SEC"),
    (r"OSHA|Occupational Safety and Health Administration", "occupational-safety-and-health-administration", "OSHA"),
    (r"Department of Labor|Labor Department|DOL", "labor-department", "the Labor Department"),
    (r"CFPB|Consumer Financial Protection Bureau", "consumer-financial-protection-bureau", "CFPB"),
    (r"NHTSA|National Highway Traffic Safety Administration", "national-highway-traffic-safety-administration", "NHTSA"),
    (r"FAA|Federal Aviation Administration", "federal-aviation-administration", "FAA"),
    (r"Department of Transportation|Transportation Department|DOT", "transportation-department",
     "the Transportation Department"),
    (r"Department of Education|Education Department", "education-department", "the Education Department"),
    (r"CMS|Centers for Medicare (?:and|&) Medicaid Services", "centers-for-medicare-medicaid-services", "CMS"),
    (r"HHS|Department of Health and Human Services", "health-and-human-services-department", "HHS"),
    (r"IRS|Internal Revenue Service", "internal-revenue-service", "IRS"),
    (r"DHS|Department of Homeland Security", "homeland-security-department", "DHS"),
    (r"Department of Energy|Energy Department|DOE", "energy-department", "the Energy Department"),
    (r"HUD|Department of Housing and Urban Development", "housing-and-urban-development-department", "HUD"),
    (r"ATF|Bureau of Alcohol, Tobacco, Firearms,? and Explosives", "alcohol-tobacco-firearms-and-explosives-bureau", "ATF"),
    (r"DEA|Drug Enforcement Administration", "drug-enforcement-administration", "DEA"),
    (r"CPSC|Consumer Product Safety Commission", "consumer-product-safety-commission", "CPSC"),
    (r"NLRB|National Labor Relations Board", "national-labor-relations-board", "NLRB"),
)
_AGENCY = re.compile(r"\b(?:the\s+)?(?P<agency>" + "|".join(a[0] for a in _AGENCIES) + r")\b")
_RULE_VERB = re.compile(
    r"\b(?:has\s+|have\s+|had\s+)?(?P<verb>finali[sz]ed|issued|published|adopted|announced|approved|proposed|"
    r"banned|prohibited|outlawed)\s+(?:(?:an?|the|its|new|final|a new|a final|a proposed)\s+)*"
    r"(?P<noun>rules?|regulations?|standards?|bans?|limits?|requirements?)?\s*"
    r"(?:(?:that|which|to|on|for|of|about|regarding|requiring|setting)\s+)?(?P<topic>.+)$", re.I)


@dataclass
class RuleRead:
    slug: str
    agency: str
    proposed: bool
    ban: bool
    words: List[str]
    year: Optional[int]


def read_rule(text: str) -> Optional[RuleRead]:
    t = " ".join((text or "").split()).rstrip(".")
    a = _AGENCY.search(t)
    if not a:
        return None
    slug, shown = next((s, n) for p, s, n in _AGENCIES if re.fullmatch(p, a.group("agency")))
    m = _RULE_VERB.search(t, a.end())
    if not m or m.start() - a.end() > 12:
        return None
    verb = m.group("verb").lower()
    ban = verb in ("banned", "prohibited", "outlawed")
    if not ban and not m.group("noun"):
        return None     # "the FDA approved Ozempic", "the EPA announced a plan": not a rule claim
    if re.search(r"\bwill\b|\bplans? to\b|\bwants? to\b|\bconsidering\b", t[:m.start()], re.I):
        return None
    if NEGATION.search(t[max(0, m.start() - 22):m.start()]):
        return None
    topic = re.sub(r"\s+(?:in|during)\s+(?:(?:January|February|March|April|May|June|July|August|September|"
                   r"October|November|December)\s+)?(?:19|20)\d{2}\b.*$", "", m.group("topic"))
    words = _words(topic)
    if len(words) < 2:
        return None
    years = [int(y) for y in _YEAR.findall(t)]
    return RuleRead(slug=slug, agency=shown, proposed=verb == "proposed", ban=ban, words=words,
                    year=years[0] if years else None)


async def _rule(text: str) -> Optional[Verdict]:
    r = read_rule(text)
    if r is None:
        return None
    kind = fr.PROPOSED if r.proposed else fr.RULE
    docs = [d for d in await fr.rules(" ".join(r.words), r.slug, kind) if _matches(r.words, d)]
    docs = [d for d in docs if "correction" not in (d.get("action") or "").lower()
            and "withdraw" not in (d.get("action") or "").lower()]
    if not docs:
        return None
    hit = docs[0]
    if r.year:
        hit = next((d for d in docs if (d.get("publication_date") or "")[:4] == str(r.year)), hit)
    pub = hit.get("publication_date") or ""
    what = "a proposed rule" if r.proposed else "a final rule"
    line = f"{r.agency} published {what}, “{hit.get('title')}”, in the Federal Register on {_day(pub)}"
    line += f" (effective {_day(hit.get('effective_on'))})." if hit.get("effective_on") and not r.proposed else "."
    good = True
    if r.year and pub[:4].isdigit() and int(pub[:4]) != r.year:
        good = False
        line += f" That was in {pub[:4]}, not {r.year}."
    dp = fact("FEDERAL REGISTER", (hit.get("title") or "")[:140], f"{what.capitalize()} published {_day(pub)}",
              hit.get("html_url") or "https://www.federalregister.gov", year=int(pub[:4]) if pub[:4].isdigit() else None,
              record_date=pub, basis="Federal Register",
              rows=[ex_row(hit.get("action") or what.capitalize(), hit.get("title") or "", cited=True),
                    ex_row("Published", _day(pub)),
                    ex_row("Effective", _day(hit.get("effective_on")) if hit.get("effective_on") else ""),
                    ex_row("Summary", (hit.get("abstract") or "")[:400])],
              note=PUBLISHED_ONLY)
    from services import charts
    dp.extra["chart"] = charts.document("Federal Register", (hit.get("action") or what.capitalize())[:60],
                                        hit.get("title") or "", f"Published {_day(pub)}")
    caveats = [PUBLISHED_ONLY]
    if r.ban:
        caveats.insert(0, "Matched by the rule's title; read its summary for exactly what it bans and when.")
    return verdict(SUPPORTED if good else CONTRADICTED, line, [dp], caveats=caveats,
                   confidence=MEDIUM if r.ban else "High")


# ------------------------------------------------------------------ entry

def topic(text: str) -> bool:
    """Whether a sentence is a claim this module reads. Fetches nothing."""
    t = text or ""
    if re.search(_EO, t, re.I) and (_UNDONE.search(t) or _STANDS.search(t)):
        return True
    if re.search(_EO, t, re.I) and (_EO_NUMBER.search(t) or _EO_COUNT.search(t) or _EO_TOPIC.search(t.rstrip("."))):
        return True
    return read_rule(t) is not None


async def check(text: str, parsed=None) -> Optional[Verdict]:
    t = " ".join((text or "").split())
    try:
        if re.search(_EO, t, re.I) or _EO_NUMBER.search(t):
            fate = await _order_status(t)
            if fate is not None:
                return fate
            num = _EO_NUMBER.search(t)
            if num:
                return await _order_by_number(t, int(num.group(1)))
            more = await _more_orders(t)
            if more is not None:
                return more
            count = _EO_COUNT.search(t)
            if count:
                return await _order_count(t, parsed, count)
            subject = _EO_TOPIC.search(t.rstrip(".")) or _EO_THE.search(t)
            if subject:
                return await _order_by_topic(t, subject)
            return None
        return await _rule(t)
    except SourceUnavailable as e:
        logger.warning("Federal Register check skipped for %r: %s", text[:80], e)
    except Exception:  # noqa: BLE001 — never fail a request over this check
        logger.exception("Federal Register check failed for %r", text[:120])
    return None
