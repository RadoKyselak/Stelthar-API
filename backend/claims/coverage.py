"""Whether a rule read the whole claim, or only the part it recognised.

A rule that knows "the Senate confirmed Jackson" and skips "strictly along
party lines" gives a verdict on a different, easier claim. On claims nobody
had tuned for, that was most of the wrong answers.

A list of phrases that rules miss only ever holds the ones already seen. So
the check runs the other way. The words that change what a sentence asserts
are few and known: only, first, since, every, never, than, because, most.
They come in kinds. Each rule says which kinds it reads (READS below), and a
claim holding any other kind gets no verdict from that rule. It goes to the
reader (services/reader.py) or, on free data, gets the official record and no
verdict. A rule that learns a new kind adds it to its line.
"""
import re
from typing import Dict, List, Optional

_NTH = r"(?:second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d{1,2}(?:nd|rd|th))"
# "-est" words that are not superlatives.
_NOT_EST = r"(?!(?:interest|west|midwest|southwest|northwest|rest|harvest|forest|latest|request|invest|arrest|protest|" \
           r"honest|modest|contest|test|best|guest|nest|chest|quest|suggest|digest|reinvest|crest|pest|vest|earnest|ernest)\b)"

KINDS = {
    "negation": r"\b(?:not|never|no|none|nobody|neither|nor|cannot)\b|\w+n['’]t\b|"
                r"\b(?:do|does|did|is|was|were|are|has|have|had|ca|could|wo|would|should|ai)nt\b",
    "without": r"\bwithout\b(?!\s+(?:a\s+)?(?:single\s+)?(?:no\s+votes?|dissent|objection|opposition)\b)",
    # "In 2025 alone" stresses the year; it limits nothing.
    "only": r"(?:\b(?:only|sole|solely|lone|single|exclusively)|(?<!\d{4}\s)(?<!year\s)(?<!month\s)(?<!week\s)(?<!term\s)\balone)\b"
            r"(?!\s+(?:about\s+|around\s+)?[$€£]?\d)",
    "originally": r"\bfirst\s+(?:\w+ed|won|became|got|hit|went|took|came)\b|\boriginally\b",
    "term": r"\bfirst\s+(?:term|(?:\w+\s+)?(?:days?|weeks?|months?|years?)|day in office)\b",
    "first": r"\bfirst\b(?!\s+(?:term|(?:\w+\s+)?(?:days?|weeks?|months?|years?)\b|\w+ed\b|won|became|got|hit|went|took|came|lady|step|responder|amendment|quarter|half|nations?|solar)\b)|\bfor\s+the\s+(?:last|\w+)\s+time\b|"
             r"\bmaiden\b|\bdebut",
    "order": r"\b(?:before|after|until|till|prior to|ahead of|sooner|earlier than|later than|by the time|following|preceded)\b",
    "since": r"\bsince\b",
    "still": r"\b(?:again|still|already|anymore|any more|no longer|yet|remain(?:s|ed)?|continu\w+|resum\w+|kept|keeps?|left)\b",
    "most": r"(?<!at )\b(?:most|least)\b|\b" + _NOT_EST + r"\w{2,}(?:est)\b|\b(?:best|worst|record|top|peak\w*|all[- ]time|unprecedented|"
            r"historic\w*)\b",
    # "The lowest ever": a record, which a figure for one month does not settle.
    "alltime": r"\b(?:\w{2,}est|most|least|worst|best)\s+(?:\w+\s+){0,3}?(?:ever\b|on record\b|in (?:\w+ )?history\b|of all time\b|"
               r"in\s+(?:\w+\s+){0,3}(?:years|decades)\b)|\brecord\s+(?:high|low)\b|\ball[- ]time\b",
    "rank": rf"\b{_NTH}[- ](?:largest|biggest|highest|lowest|smallest|most|least|fastest|richest|poorest|\w+est)\b|"
            r"\btop\s+(?:\d+|three|five|ten)\b|\brank\w*\b|\bnumber one\b|\bNo\.\s?1\b|\bleads?\b.{0,30}\b(?:nation|country|world|states)\b",
    "than": r"(?<!more )(?<!less )(?<!fewer )(?<!greater )(?<!higher )(?<!lower )\bthan\b|\b(?:more|less|fewer|greater|higher|lower)\s+"
            r"(?:\w+\s+){0,4}than\b(?!\s+(?:[$€£]?\d|an?\b|one\b|two\b|three\b|four\b|five\b|half\b|six\b|seven\b|eight\b|nine\b|ten\b|"
            r"twelve\b|twenty\b|thirty\b|forty\b|fifty\b|double\b|twice\b|triple\b|zero\b|doubled\b|tripled\b))|\bcompared (?:to|with)\b|"
            r"\b(?:vs\.?|versus)(?!\w)|\boutpac\w+|\boutnumber\w*|\bovertook\b|\bsurpass\w*",
    "times": r"\b(?:twice|doubl\w+|tripl\w+|quadrupl\w+|halved|(?<!first )(?<!second )half|two[- ]thirds|(?<!first )(?<!second )(?<!third )(?<!fourth )quarter of|third of|fold|"
             r"(?:two|three|four|five|six|ten|\d+)\s+times)\b",
    "every": r"\b(?:every|all|each|both|any|entire|unanimous\w*|everyone|anyone|whole)\b(?!\s*[- ]time)",
    "streak": r"\b(?:straight|consecutive|successive|in a row|running|streak)\b",
    "cause": r"\b(?:because|due to|thanks to|caus(?:e|ed|es|ing)(?!\s+of\s+(?:death|mortality|injury))|led to|leads to|as a result|resulted in|fueled|driven by|drove|"
             r"sparked|ignited|triggered|unleashed|lit the fuse|set off|brought (?:on|about)|to blame|"
             r"blame\w*|credit(?:ed|s)? (?:to|for)|responsible for|in response to|so that|which is why)\b",
    "future": r"\b(?:will|won['’]t|going to|gonna|next (?:week|month|quarter|year)|project(?:ed|s)?|forecast\w*|predict\w*|"
              r"expected to|on track to|set to|soon)\b",
    "ought": r"\b(?:should|ought|must|better off|good for|bad for|too (?:much|many|high|low)|enough|fair|unfair|"
             r"healthy|unhealthy|healthier|safe|safer|dangerous|worth)\b",
    "party": r"\b(?:republicans?|democrats?|gop|bipartisan|part(?:y|ies)|independents?)\b|\bparty[- ]lines?\b",
    "group": r"\b(?:women|men|female|male|black(?![- ]box)|white(?! house)|hispanic|latin[oax]s?|asians?|native americans?|veterans?|seniors?|elderly|"
             r"child(?:ren)?|kids|teen\w*|youth|babies|immigrants?|foreign[- ]born|undocumented|illegal|college|graduates|"
             r"renters|homeowners|married|single mothers?|pregnant|rural|urban)\b|\b(?:people|americans|adults|those|everyone|workers|anyone)\s+"
             r"(?:under|over)\s+\d\d\b|\b(?:aged|ages)\s+\d\d\b",
    "except": r"\b(?:exclud\w+|except\w*|other than|besides|apart from|not counting|aside from|outside of|but (?:one|two|three|four|five|\d+))\b",
    "adjusted": r"\b(?:per capita|per person|per[- ]household|adjusted|adjusting|in real terms|after inflation|nominal\w*)\b",
    "otc": r"\bprescription\b|\bover[- ]the[- ]counter\b|\bOTC\b",
    "few": r"\b(?:handful|a few|several|dozens|scores|narrow(?:ly)?|barely|overwhelming\w*|landslide|mostly|largely|strictly|partly|"
           r"partially|mainly|nearly all|almost all|virtually)\b",
    "span": r"\b(?:in|over|during|within)\s+(?:his|her|their|its|the)\s+(?:first|last|final|entire|whole)\b|\bthroughout\b|\bduring\b|"
            r"\bbetween\b|\bfrom\b.{1,30}\bto\b|\bin\s+(?:the\s+)?(?:past|last)?\s*(?:\w+\s+)?(?:decades?|centur\w+|generations?)\b",
    "era": r"\b(?:early|mid|late)[- ](?:(?:19|20)\d0|['’]?\d0)['’]?s\b|\b(?:(?:18|19|20)\d0|['’]\d0)['’]?s\b",
    # An official's act: "scrapped the order that set a $15 wage" is about the
    # order, whatever figure it names.
    "act": r"\b(?:sign(?:s|ed|ing)?|issu(?:es?|ed|ing)|scrap(?:s|ped|ping)?|revok(?:es?|ed|ing)|rescind\w*|repeal\w*|overturn\w*|"
           r"cancell?(?:s|ed|ing)?|revers(?:es?|ed|ing)|undid|undo|struck down|block(?:s|ed|ing)?|veto\w*|nullif\w+|"
           r"axe(?:s|d)?|withdr[ae]w\w*)\b.{0,60}?\b(?:executive orders?|orders?|rules?|regulations?|laws?|acts?|bills?|mandates?|"
           r"memos?|memorandums?|bans?)\b",
    # Workers a national wage or price does not describe.
    "covered": r"\bcontract(?:ors?|\s+workers)\b|\btipped\b|\bfast[- ]food\b|\bfarm\s?workers?\b|\bhotel workers\b",
    # What people want or think: no agency's figure holds it.
    "mind": r"\b(?:americans|people|voters|republicans|democrats|women|men|workers|citizens|the public|the country|everyone)\b"
            r"(?:\s+\w+){0,2}?\s+(?:wants?|believes?|thinks?|feels?|fears?|prefers?|trusts?|distrusts?|hates?|loves?|approves?|"
            r"disapproves?|supports?|opposes?)\b",
    # Where a recall or an outbreak began: the record names the firm, not this.
    "origin": r"\b(?:factory|factories|facility|warehouse|processing plant)\b|\btraced (?:back )?to\b|"
              r"\b(?:started|began|originated) (?:with|at|in|from)\b",
    # "Passed by one vote", "by a wide margin": how close it was.
    "margin": r"\bby\s+(?:(?:just|only|a|an|the)\s+)*(?!voice|unanimous|recorded|roll|party)(?:[\w-]+\s+){0,2}(?:votes?|margin)\b"
              r"(?!\s+of\s+\d)",
    # "It is a lie that...": the claim is that the rest is false.
    "falsely": r"\b(?:lie|lies|lying|myth|false|falsehood|hoax|untrue|fake news|not true|fiction|misinformation|nonsense|debunked)\b"
               r"(?:\s*[:,-]|\s+(?:that|to\s+(?:say|claim|think)|when)\b)|^\s*(?:myth|false|fake|lie)\b",
    "aside": r"[,;]\s+(?:and|but|while|with|even|though|although|yet|something|making|bringing|well|which|who|not)\b|"
             r"\b(?:even though|although|whereas|while|but)\b",
}
_KINDS = {k: re.compile(p, re.I) for k, p in KINDS.items()}
# Kinds that only some rules can trip over.
_ONLY_FOR = {"origin": frozenset(("fda",)), "alltime": frozenset(("figure",))}



def _k(words: str) -> frozenset:
    return frozenset(words.split())


# What each rule reads, from its code and the claims its tests hold. "figure"
# is the plain comparison of a stated figure with its series; it tells the
# reader when the rest of a sentence was not checked, so an aside or a cause
# does not stop it. A rule that is not here is not held back.
READS: Dict[str, frozenset] = {
    "figure": _k("negation since most still span every aside cause group adjusted than originally"),
    "whole_record": _k("negation since still most than every span order streak adjusted"),
    "record": _k("negation since still most every span"),
    "direction": _k("negation since still than every span"),
    "change_since": _k("negation since span than"),
    "item_change": _k("negation since span than"),
    "jobs_in_term": _k("negation span than term"),
    "census_count": _k("negation every originally"),
    "national_income": _k("negation adjusted"),
    "public_debt": _k("negation"),
    "context": _k("negation still than most span since cause ought future every"),
    "votes": _k("act negation every only party most than times"),
    "votes_outcome": _k("act negation every only most than times"),
    "bills": _k("covered act negation still originally"),
    "fda": _k("act negation originally every only cause still"),
    "ftc": _k("act negation than every"),
    "register": _k("covered act negation first term originally since still than span most every"),
    "nutrition": _k("act negation without only than every times most"),
    "crime": _k("act negation than times most since every"),
    "health": _k("negation adjusted than most every"),
    "causes": _k("negation still only rank most than every"),
    "worldbank": _k("act negation than most rank adjusted group every"),
    "shutdowns": _k("act negation most rank only than still span every"),
}


# "Inflation excluding food and energy" is the name of a measure, not a limit on one.
_NAMES_A_MEASURE = re.compile(r"\b(?:excluding|except(?: for)?|less|minus|without|not counting|leaving out|stripping out|ex)[- ]+(?:the\s+)?(?:volatile\s+)?"
                              r"food(?:,?\s+(?:and|&)\s+|\s*/\s*)(?:fuel|energy)(?:\s+(?:costs|prices))?", re.I)


_UNINSURED = re.compile(r"\bwithout\s+(?:any\s+)?(?:health|medical)(?:[- ]?care)?\s+(?:insurance|coverage)\b", re.I)


def kinds(text: str) -> Dict[str, str]:
    """{kind: the words} for every kind of qualifier in a claim."""
    t = _UNINSURED.sub("uninsured", _NAMES_A_MEASURE.sub("", " ".join((text or "").split())))
    return {k: m.group(0).strip(" ,;") for k, p in _KINDS.items() if (m := p.search(t))}


# Kinds that add a second assertion, or say when, and leave the first as it
# was. A claim false in one part is false whatever these add; the rest can
# turn the part a rule did read ("not", "until", "without") into its opposite.
_ADDS = frozenset(("aside", "cause", "term"))


def overlooked(text: str, rule: str = "", false: bool = False) -> Optional[str]:
    """The first words in the claim of a kind the rule does not read, or None.
    A rule adds what it read in this claim alone: "votes_outcome+party".
    `false`: the rule found the claim false."""
    rule, *also = rule.split("+")
    reads = READS.get(rule)
    if reads is None:
        return None
    reads = reads | set(also)
    return next((said for k, said in kinds(text).items() if k not in reads and not (false and k in _ADDS)
                 and rule in _ONLY_FOR.get(k, (rule,))), None)


# "Did not become law until 2020" says when it did, not that it did not.
_NOT_UNTIL = re.compile(r"\b(?:did\s+not|didn['’]?t)\s+(?P<v>become|pass|get|reach|hit|fall|begin|start|end|win|top|approve|sign|"
                        r"ban|confirm)\b(?P<rest>[^.;]*?)\s+until\s+(?!after\b|then\b)", re.I)
_NOT_DONE_UNTIL = re.compile(r"\b(?P<be>was|were)(?:\s+not|n['’]?t)\s+(?P<v>\w+ed|won|begun)\b(?P<rest>[^.;]*?)\s+until\s+"
                             r"(?!after\b|then\b)", re.I)
_PAST = {"become": "became", "get": "got", "hit": "hit", "fall": "fell", "begin": "began", "win": "won", "top": "topped",
         "approve": "approved", "ban": "banned"}


def not_until(text: str) -> str:
    """The claim with "did not X until T" put as "X-ed in T". Only for what
    happens once, a law or an approval. "Did not top $20 trillion until 2022"
    also says it had not before, so it is left as it is."""
    from claims.parser import parse_claim
    m = _NOT_UNTIL.search(text or "") or _NOT_DONE_UNTIL.search(text or "")
    if m and (m["v"].lower() in ("reach", "hit", "fall", "top", "reached", "topped") or parse_claim(text).metric is not None):
        return text
    out = _NOT_UNTIL.sub(lambda m: f"{_PAST.get(m['v'].lower(), m['v'].lower() + 'ed')}{m['rest']} in ", text or "")
    return _NOT_DONE_UNTIL.sub(lambda m: f"{m['be']} {m['v']}{m['rest']} in ", out)


# Words that look like a denial and deny nothing. "Never forget: COVID killed
# more than cancer" asserts what follows; read as a denial, it turned a false
# claim true.
_RHETORIC = re.compile(
    r"\b(?:(?:and|so|but|look|folks|listen),?\s+)?(?:"
    r"(?:never|do\s+not|don['’]?t|let['’]?s\s+not|let\s+us\s+not|(?:must|should|can|will)\s+(?:never|not)|can(?:no|['’]?)t)\s+(?:ever\s+)?"
    r"forget(?:\s+(?:that|this|it|about\s+it|what\s+we\s+(?:lived|went)\s+through|when))?"
    r"|(?:there(?:['’]s|\s+is|\s+was)\s+)?(?:no|without(?:\s+a)?)\s+(?:doubt|question|denying)(?:\s+(?:about\s+it|that|it))?"
    r"|make\s+no\s+mistake(?:\s+about\s+it)?"
    r"|(?:it(?:['’]s|\s+is|\s+was)\s+)?(?:no|not\s+a)\s+(?:big\s+|small\s+)?(?:surprise|wonder|joke|kidding|lie|cap|secret|exaggeration|"
    r"coincidence|accident|typo)(?:\s+that)?"
    r"|not\s+(?:to\s+mention|surprisingly|kidding|joking|gonna\s+lie|going\s+to\s+lie|to\s+brag)"
    r"|no\s+matter\s+(?:what|who|how)\b[^,.;:]*"
    r"|whether\s+(?:you\s+)?(?:\w+\s+){0,3}or\s+not|(?:believe|like)\s+it\s+or\s+not|or\s+not"
    r"|do(?:\s+not|n['’]?t)\s+get\s+me\s+wrong"
    r"|do(?:\s+not|n['’]?t)\s+let\s+(?:\w+\s+){1,2}tell\s+you\s+(?:otherwise|different(?:ly)?)"
    r"|(?:i|we|you|they|people|most\s+people|bet\s+you|many)\s+(?:still\s+)?(?:did(?:\s+not|n['’]?t)|do(?:\s+not|n['’]?t)|never|won['’]?t|"
    r"can(?:not|['’]?t)|could(?:\s+not|n['’]?t))\s+(?:know|realize|realise|talk\s+about|tell\s+you)(?:\s+(?:that|this|it))?"
    r"|(?:you|they|people|most\s+people|many)\s+(?:won['’]?t|will\s+not|will\s+never)\s+believe(?:\s+(?:that|this|it))?"
    r"|(?:no\s*(?:one|body))\s+(?:is\s+|will\s+|wants\s+to\s+|ever\s+)?(?:talk(?:s|ing)?\s+about|tell(?:s)?\s+you|mentions?|admits?)"
    r"(?:\s+(?:that|this|it|how))?"
    r"|not\s+(?:only|just)(?:\s+(?:did|was|is|were|has|have))?(?!\s*(?:about\s+|around\s+|an?\s+)?[$€£]?\d|\s+(?:an?|one|two|three|"
    r"four|five|six|seven|eight|nine|ten|half|some|any)\b)"
    r")\b\s*[:,;–—-]*\s*", re.I)
_BARE_STATE = None


def _states():
    global _BARE_STATE
    if _BARE_STATE is None:
        from claims.geography import _STATES_BY_LENGTH
        names = "|".join(re.escape(s) for s in _STATES_BY_LENGTH)
        bare = "|".join(re.escape(s) for s in (*_STATES_BY_LENGTH, "china", "japan", "canada", "mexico", "germany", "india", "russia",
                                               "britain", "brazil") if not s.endswith("s"))
        _BARE_STATE = (re.compile(rf"\b({bare})s\b(?!['’])", re.I), re.compile(rf"\b({names})\b", re.I))
    return _BARE_STATE


def asserted(text: str) -> str:
    """The claim without the words that only dress it up, and with "nevadas
    unemployment" as "Nevada's unemployment"."""
    text = re.sub(r"\bnot\s+(?:just|only|merely)\s+(?=(?:about\s+|around\s+)?[$€£]?\d)", "more than ", text or "", flags=re.I)
    t = _RHETORIC.sub("", text or "") if _RHETORIC.search(text or "") else (text or "")
    t = _states()[0].sub(lambda m: f"{m.group(1).title()}'s", t)
    return t if len(t.split()) >= 3 else (text or "")


# The rules that answer with a figure for a place. A state in the claim and the
# nation's figure in the answer means the state was not read.
_PLACED = frozenset(("figure", "record", "whole_record", "direction", "change_since", "item_change", "jobs_in_term", "census_count",
                     "national_income", "public_debt", "context", "causes", "health", "crime"))


def place_missed(text: str, verdict) -> Optional[str]:
    """The state a claim names, when every figure in the answer is the nation's."""
    rule = (verdict.rule or "figure").split("+")[0]
    if rule not in _PLACED or not verdict.evidence:
        return None
    levels = {getattr(getattr(d, "geography", None), "level", "nation") for d in verdict.evidence}
    if levels - {"nation"}:
        return None
    m = next((m for m in _states()[1].finditer(text or "") if m.group(1).lower() not in ("washington", "district of columbia")), None)
    # A computed answer may label its evidence as national and still be the state's.
    shown = " ".join([getattr(verdict, "headline", "") or ""] + [str(getattr(d, "label", "") or "") for d in verdict.evidence])
    return m.group(0) if m and m.group(1).lower() not in shown.lower() else None


_FORMER = r"(?:hoover|roosevelt|fdr|truman|eisenhower|kennedy|jfk|johnson|lbj|nixon|ford|carter|reagan|bush|dubya|clinton|obama|biden)"
# A past time named by who or what was going on, with no date: "the Reagan
# years", "his first term", "the week the House impeached Clinton".
_PAST_TIME = re.compile(
    rf"\bunder\s+(?:president\s+)?(?:\w+\s+)?{_FORMER}\b"
    rf"|\b{_FORMER}(?:['’]s|s['’]?)?\s+(?:\w+\s+){{0,2}}?(?:years?|era|terms?|presidency|administration|time in office|tenure|watch|"
    rf"days|recession|boom)\b"
    rf"|(?:\b(?:gerald|president)\s+ford|\b(?!ford\b|johnson\b){_FORMER})\s+(?:was|went|left|took|had|spent|served|ran|presided|oversaw|inherited|became|won|lost|got|handed)\b"
    rf"|\b(?:when|while|before|after|until)\s+(?:president\s+)?(?:\w+\s+)?{_FORMER}\b"
    r"|\btrump['’]?s\s+(?:\w+\s+)?first\s+(?:term|presidency|administration)\b|\btrump\s+(?:1\.0|45)\b"
    r"|\bhis\s+(?:first|second|final|last|whole|entire)\s+(?:term|(?:\w+\s+)?(?:year|month|day|week)s?)\b"
    r"|\b(?:the|that)\s+(?:very\s+|same\s+)?(?:day|week|weekend|month|year|quarter|summer|spring|winter)\s+"
    r"(?:that|when|the|we|he|she|they|president|congress|covid)\b"
    r"|\bback\s+when\b|\bin\s+those\s+days\b", re.I)
_NOW = re.compile(r"\b(?:now|today|currently|at the moment|presently)\b", re.I)
_W = re.compile(r"\bW\.?\s+(?:was|went|left|took|had|spent|served|ran|presided|oversaw|inherited|handed)\b")


def past_time(text: str) -> Optional[str]:
    """Words that put a claim in a past time without dating it. Today's figure
    says nothing about it."""
    m = _PAST_TIME.search(text or "") or _W.search(text or "")
    return m.group(0) if m and not _NOW.search(text) else None      # "the debt now, next to when Obama left"


def states_named(text: str) -> List[str]:
    """Every state a claim names, once each."""
    return list(dict.fromkeys(n for m in _states()[1].finditer(text or "")
                              if (n := m.group(1).lower()) not in ("washington", "district of columbia")))


def denied_near(text: str, at: int, end: int, negation) -> bool:
    """Whether the clause holding text[at:end] denies what it says."""
    edges = [m.end() for m in _EDGE.finditer(text, 0, max(at, 0))]
    after = _EDGE.search(text, end)
    return negation.search(text[edges[-1] if edges else 0:after.start() if after else len(text)]) is not None


_EDGE = re.compile(r"[.;:!?–—](?=\s|$)|,\s+(?:and|but|while|although|though|yet|so)\b", re.I)

_ASSERTS = re.compile(
    r"\bthan\b|\b(?:record|never|ever|again|only|unchanged|flat)\b|\b" + _NOT_EST + r"\w{3,}est\b|\b(?:most|least|worst|best)\b"
    r"|\b(?:rose|risen|fell|fallen|dropped|climbed|jumped|surged|soared|plunged|shrank|shrunk|grew|grown|declined|"
    r"increased|decreased|doubled|tripled|halved|gained|lost|topped|hit|passed|crossed|peaked|went|got|ran)\b"
    r"|\b(?:one|two|three|four|five|1|2|3|4|5)\s+(?:in|out of)\s+(?:every\s+)?\w+\b"
    r"|\b(?:half|a third|a quarter|two[- ]thirds|three[- ]quarters|double digits)\b", re.I)
_LOOKS_UP = re.compile(r"^\s*(?:what|how|which|when|where|who|whats|what['’]s)\b", re.I)


def is_question(text: str) -> bool:
    return bool(_LOOKS_UP.search(text or "")) or (text or "").rstrip().endswith("?")


def asserts(text: str) -> bool:
    """Whether words with no figure the rules can see still state something:
    a comparison, a record, a move, a share in words."""
    return not _LOOKS_UP.search(text or "") and bool(_ASSERTS.search(text or ""))
