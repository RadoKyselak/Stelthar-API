"""What people type is rarely a clean claim.

    "did the fda ban red dye"          a question about a record
    "is the national debt 36 trillion" a question about a figure
    "is inflation going down rn"       a question about a direction
    "are egg prices still crazy"       a question with a judgment in it
    "inflaton rate 2023"               a typo
    "is it true that crime is up?"     chat around a claim

Every checker downstream reads statements. This turns the question into the
statement it asks about ("the fda banned red dye"), strips the chat around
it, and says what kind of answer the words ask for: a verdict, a direction,
or just the figure with its context (nobody can check "crazy").

Rules only: no model, no network. A text this cannot read is returned
unchanged, so nothing that worked before reads differently.
"""
import difflib
import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

# Chat before a claim.
_LEAD = re.compile(
    r"^\s*(?:(?:ok(?:ay)?|so|wait|hey|um+|well|but|and|yo|bro|lol|honestly|question)[\s,:]+)*"
    r"(?:(?:is|was)\s+it\s+(?:really\s+|actually\s+)?true\s+(?:that\s+)?|true\s+or\s+false[\s,:]+|"
    r"fact[\s-]?check(?:\s+this)?[\s,:]+|is\s+this\s+true[\s,:]+|"
    r"(?:i|we)\s+(?:heard|read|saw|was\s+told)\s+(?:that\s+)?|"
    r"(?:someone|somebody|people|they|he|she|my\s+\w+)\s+(?:said|says|say|told\s+me|claims?|claimed)\s+(?:that\s+)?|"
    r"apparently[\s,]+|supposedly[\s,]+|did\s+you\s+know\s+(?:that\s+)?|i\s+think\s+(?:that\s+)?)?", re.I)
# Chat after it.
_TAIL = re.compile(
    r"(?:[\s,]+(?:rn|lol|lmao|tho|though|fr|tbh|ngl|or\s+not|or\s+nah|or\s+no|y/n|yes\s+or\s+no|right|huh|yes|correct|"
    r"is\s+(?:this|that)\s+true|true\s+or\s+false))*[\s?!.]*$", re.I)
_WH = re.compile(r"^(what|whats|what['’]s|how|which|when|where|who|whose|why)\b", re.I)
_AUX = re.compile(r"^(did|does|do|is|are|was|were|has|have|had)(n['’]?t)?\s+(?:(not)\s+)?(.+)$", re.I)

# Verbs a "did/does" question is asked with, and their past.
_PAST = {
    "ban": "banned", "pass": "passed", "sign": "signed", "approve": "approved", "vote": "voted",
    "create": "created", "lower": "lowered", "raise": "raised", "cut": "cut", "add": "added", "lose": "lost",
    "veto": "vetoed", "recall": "recalled", "confirm": "confirmed", "block": "blocked", "reject": "rejected",
    "repeal": "repealed", "win": "won", "enact": "enacted", "withdraw": "withdrew", "fall": "fell",
    "rise": "rose", "grow": "grew", "drop": "dropped", "increase": "increased", "decrease": "decreased",
    "go": "went", "hit": "hit", "reach": "reached", "spend": "spent", "pay": "paid", "become": "became",
    "have": "had", "get": "got", "make": "made", "shrink": "shrank", "double": "doubled", "triple": "tripled",
    "decline": "declined", "climb": "climbed", "jump": "jumped", "peak": "peaked", "top": "topped",
    "exceed": "exceeded", "end": "ended", "start": "started", "issue": "issued", "order": "ordered",
    "introduce": "introduced", "sponsor": "sponsored", "support": "supported", "oppose": "opposed",
    "authorize": "authorized", "extend": "extended", "expire": "expired", "ratify": "ratified",
    "pardon": "pardoned", "nominate": "nominated", "appoint": "appointed", "fire": "fired", "declare": "declared",
    "impose": "imposed", "lift": "lifted", "remove": "removed", "eliminate": "eliminated", "cost": "cost",
    "average": "averaged", "stay": "stayed", "remain": "remained", "fund": "funded", "defund": "defunded",
    "send": "sent", "give": "gave", "receive": "received", "deport": "deported", "say": "said",
    "happen": "happened", "change": "changed", "improve": "improved", "worsen": "worsened", "slow": "slowed",
    "cool": "cooled", "soar": "soared", "surge": "surged", "plunge": "plunged", "tank": "tanked",
    "break": "broke", "set": "set", "close": "closed", "open": "opened", "shut": "shut", "leave": "left",
    "join": "joined", "exit": "exited", "restrict": "restricted", "allow": "allowed", "legalize": "legalized",
}
_THIRD = {"have": "has", "do": "does", "go": "goes", "pass": "passes"}
_PARTICIPLES = frozenset(
    "gone risen fallen grown been hit cut passed signed banned approved voted created lowered raised added lost "
    "vetoed recalled confirmed blocked rejected repealed won enacted withdrawn dropped increased decreased "
    "reached spent paid become had gotten made shrunk doubled tripled declined climbed jumped peaked topped "
    "exceeded ended started issued ordered changed improved slowed cooled soared surged plunged come cost".split())
# Where the thing asked about ends and what is asked of it begins.
_PREDICATE = re.compile(
    r"^(?:[$€£]?\d[\d,.]*\w*%?|over|under|above|below|more|less|fewer|at|around|about|nearly|almost|roughly|up|down|"
    r"higher|lower|approved|banned|signed|passed|recalled|legal|illegal|true|real|safe|going|rising|falling|"
    r"increasing|decreasing|dropping|climbing|coming|getting|growing|shrinking|slowing|cooling|still|really|"
    r"actually|too|so|very|high|low|bad|good|great|terrible|crazy|insane|expensive|cheap|worse|better|fda|"
    r"federally|officially|currently|now|out|a|an|the\s+(?:highest|lowest|worst|best|biggest|largest)|"
    r"between|not|n['’]t|equal|worth|required|allowed|available|in\s+a\s+recession|at\s+a|negative|positive|"
    r"bigger|smaller|larger|greater|cheaper|pricier)$", re.I)
_TITLE = re.compile(r"\b(sen(?:ator)?|rep(?:resentative)?|congress(?:man|woman)|president|gov(?:ernor)?|"
                    r"justice|judge|speaker|leader)\.?\s+([a-z][a-z'’-]+)(\s+[a-z][a-z'’-]+)?", re.I)
_NOT_A_NAME = frozenset("vote voted votes voting for against on in the a an of to and or who that is was did does "
                        "said say says sign signed pass passed from at by with broke breaks cast casts has had will "
                        "would vetoed veto announced announces issued ordered pardoned fired nominated".split())

# What the words ask for, when they state no figure.
_DOWN = (r"going down|coming down|falling|dropping|declining|decreasing|slowing(?: down)?|cooling(?: off)?|"
         r"easing|shrinking|getting (?:lower|cheaper|better)|gone down|come down|fallen|dropped|down")
_UP = (r"going up|rising|increasing|climbing|growing|surging|soaring|spiking|skyrocketing|getting (?:higher|worse|"
       r"more expensive|pricier)|gone up|risen|up")
_TREND = re.compile(rf"\b(?:(?P<down>{_DOWN})|(?P<up>{_UP}))\b(?!\s*(?:to|by|from|\d|[$€£]))", re.I)
_JUDGMENT = re.compile(
    r"\b(high|low|bad|good|great|terrible|awful|crazy|insane|wild|nuts|expensive|cheap|out of control|"
    r"a lot|too much|too high|too low|huge|massive|normal|okay|ok|fine|strong|weak|healthy)\b", re.I)


# Names typed in lower case that the record readers know only as written.
_PROPER = (
    (re.compile(r"\b(fda|ftc|usda|cdc|fbi|epa|irs|bls|bea|hud|eia|doj|dhs|nato|nafta|usmca)\b"),
     lambda m: m.group(1).upper()),
    (re.compile(r"\b(chips|cares|pact|genius|save|patriot)(\s+and\s+science)?\s+act\b", re.I),
     lambda m: f"{m.group(1).upper()}{' and Science' if m.group(2) else ''} Act"),
    (re.compile(r"\btake it down act\b", re.I), lambda m: "TAKE IT DOWN Act"),
    (re.compile(r"\bthe ira\b"), lambda m: "the IRA"),
    (re.compile(r"\b(senate|house|congress|democrats?|republicans?|gop)\b"),
     lambda m: m.group(1).upper() if m.group(1) == "gop" else m.group(1).capitalize()),
    (re.compile(r"\b(trump|biden|obama|harris|vance|pence|cheney|gore|bush|clinton|reagan|pelosi|schumer|mcconnell|sanders|"
                r"manchin|ozempic|wegovy|tiktok)\b"),
     lambda m: "TikTok" if m.group(1) == "tiktok" else "McConnell" if m.group(1) == "mcconnell"
     else m.group(1).capitalize()),
)


_CIVIC = ("senate", "senator", "senators", "congress", "congressional", "congressman", "congresswoman",
          "representative", "representatives", "republican", "republicans", "democrat", "democrats", "democratic",
          "president", "nomination", "nominee", "confirmed", "confirmation", "filibuster", "legislation",
          "impeachment", "impeached", "acquitted", "unanimous", "unanimously", "appropriations", "shutdown")
_CIVIC_CUE = re.compile(r"\bvot|\bbill\b|\bact\b|\bpass|\bconfirm|\bnominat|\broll\s*call|\bveto|\blaw\b|\bsign", re.I)


def _one_slip(a: str, b: str) -> bool:
    """One letter added, dropped, changed, or two swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]]
                                  and a[diff[1]] == b[diff[0]])
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def civic_spelling(text: str) -> str:
    """"latest sentate vote" -> "latest senate vote": a word about Congress
    typed with one slip, in a line that is about a vote or a bill."""
    if not _CIVIC_CUE.search(text or ""):
        return text

    def fix(m):
        w = m.group(0)
        low = w.lower()
        if len(low) < 5 or low in _CIVIC:
            return w
        hits = [c for c in _CIVIC if c[0] == low[0] and _one_slip(low, c)]
        if len(hits) != 1:
            return w
        right = hits[0]
        return right.capitalize() if w[0].isupper() else right
    return re.sub(r"[A-Za-z]+", fix, text)


def proper(text: str) -> str:
    """"the fda", "the chips act", "senate": as the record readers expect them."""
    text = civic_spelling(text)
    for rx, fix in _PROPER:
        text = rx.sub(fix, text)
    return text


@dataclass
class Asked:
    statement: str            # the text as a claim; the input itself when nothing was changed
    question: bool = False    # it was asked, not stated
    negative: bool = False    # "didn't the senate pass ..."
    changed: bool = False

    @property
    def yes_no(self) -> bool:
        return self.question and not self.negative


def _name_case(text: str) -> str:
    """"senator manchin" -> "Senator Manchin": the roll-call reader finds a
    member by a capitalised name, and people type in lower case."""
    def fix(m):
        words = [m.group(2)] + ([m.group(3).strip()] if m.group(3) else [])
        if words[0].lower() in _NOT_A_NAME:
            return m.group(0)
        kept = [words[0].capitalize()]
        if len(words) > 1:
            kept.append(words[1].capitalize() if words[1].lower() not in _NOT_A_NAME else words[1])
        dot = "." if m.group(0)[len(m.group(1)):len(m.group(1)) + 1] == "." else ""
        return f"{m.group(1).capitalize()}{dot} {' '.join(kept)}"
    return _TITLE.sub(fix, text)


_NAMED_AFTER = re.compile(r"\b(confirm(?:ed|s)?|nominated?|appointed|rejected)\s+((?:[a-z][a-z'’.-]+\s+){1,2}[a-z][a-z'’-]+)\b")


def _nominee_case(text: str) -> str:
    """"confirmed ketanji brown jackson" -> "confirmed Ketanji Brown Jackson"."""
    def fix(m):
        words = m.group(2).split()
        if any(w in _NOT_A_NAME or w in ("bill", "act", "nominee", "nomination", "judge", "justice") for w in words):
            return m.group(0)
        return f"{m.group(1)} {' '.join(w.capitalize() for w in words)}"
    return _NAMED_AFTER.sub(fix, text)


# "ted cruz voted against ...": a member typed in lower case, with no title.
_VOTER = re.compile(r"^(?P<name>(?:[A-Za-z][A-Za-z'’.-]*\s+){0,3}?[A-Za-z][A-Za-z'’.-]*)"
                    r"(?P<verb>\s+(?:(?:has|have|had|also|then|ever|actually|really)\s+){0,2}"
                    r"(?:voted|votes|never\s+voted|did(?:n['’]t|\s+not)\s+vote)\b)")
_NOT_A_VOTER = frozenset(
    "the a an any anyone anybody someone somebody no nobody none everyone everybody all every each most many some several "
    "both few only just not one two three who what how why when where which people americans voters citizens "
    "congress senate house republicans republican democrats democrat gop lawmakers senators senator "
    "representatives representative members member lawmaker he she they we i you it his her their my our your "
    "this that these those president governor party of in on and or but if has have had did does do was is "
    "are were states state county city court justices judges".split())
_NICKNAMES = {"aoc": "Alexandria Ocasio-Cortez", "mtg": "Marjorie Taylor Greene", "bernie": "Bernie Sanders"}


def _voter_case(text: str) -> str:
    """"mitt romney voted for" -> "Mitt Romney voted for"; "aoc voted" -> the
    member's name. The roll-call reader finds a member by a capitalised name."""
    m = _VOTER.match(text)
    if not m:
        return text
    name = m.group("name")
    low = name.lower()
    if low in _NICKNAMES:
        name = _NICKNAMES[low]
    else:
        words = name.split()
        if any(w.lower().strip(".") in _NOT_A_VOTER for w in words):
            return text
        name = " ".join(w if any(c.isupper() for c in w) else
                        "-".join(p[:1].upper() + p[1:] for p in w.split("-")) for w in words)
    return name + text[m.start("verb"):]


_BEFORE_A_NOUN = frozenset("the a an this that its their our national annual monthly yearly weekly daily average total "
                           "federal state record big huge sharp steep price rate tax".split())

# What has not happened yet is on no record.
_FUTURE = re.compile(r"\bwill\b|\bwon['’]t\b|\bgoing to\b|\bgonna\b|\bnext (?:week|month|quarter|year)\b|"
                     r"\bby (?:next|the end)\b|\bsoon\b|\bforecast|\bpredict|\bexpected to\b|\babout to\b", re.I)
# A judgment or a cause, asked about a figure: no figure settles it.
_JUDGED = re.compile(
    r"\b(?:an?\s+)?(?:good|bad|great|terrible|smart|stupid|dumb|fair|unfair)\s+(?:idea|thing|policy|plan|move|deal)\b|"
    r"\bshould(?:n['’]t)?\b|\bought to\b|\bworth it\b|\b(?:good|bad|better|worse|best|worst)\s+(?:for|at|on|with)\b|"
    r"\b(?:to blame|at fault|responsible)\b|\b(?:fault|blame)\b|\bdeserves?\b|"
    r"\bdo(?:ing|es|ne)?\s+an?\s+(?:good|bad|great|terrible)\s+job\b", re.I)


def asks_future(text: str) -> bool:
    return bool(_FUTURE.search(text or ""))


def asks_judgment(text: str) -> bool:
    """"Is raising the minimum wage a good idea", "are Democrats better for the economy"."""
    return bool(_JUDGED.search(text or ""))


def _split_subject(rest: str) -> Tuple[str, str]:
    """("the national debt", "36 trillion") for "the national debt 36 trillion"."""
    words = rest.split()
    for i in range(1, len(words)):
        two = " ".join(words[i:i + 3])
        if _PREDICATE.match(words[i]) or (len(words[i]) > 5 and words[i].lower().endswith("ing")) or re.match(r"the\s+(?:highest|lowest|worst|best|biggest|largest)\b", two, re.I) \
                or re.match(r"in\s+a\s+recession\b", two, re.I):
            if words[i].lower() in ("a", "an") and i < 2 and words[0].lower() not in ("there",):
                continue        # "is a big mac ..." : the article opens the subject
            return " ".join(words[:i]), " ".join(words[i:])
    cut = 2 if words and words[0].lower() in ("the", "a", "an", "this", "that", "my", "our") and len(words) > 2 else 1
    return " ".join(words[:cut]), " ".join(words[cut:])


_QUOTES = "\"“”„«»"
_SAID = re.compile(
    r"^(?P<who>(?:(?:President|Vice President|Sen\.|Senator|Rep\.|Representative|Gov\.|Governor|Speaker|Secretary)\s+)?"
    r"[A-Z][\w.'’-]+(?:\s+[A-Z][\w.'’-]+){0,3})\s+(?:said|says|claimed|claims|stated|states|wrote|tweeted|posted|"
    r"argued|insisted|boasted|bragged)\s+(?:that\s+)?(?:(?P<pron>he|she|they)\s+)?(?=[" + _QUOTES + r"])")


def unquoted(text: str) -> str:
    """The claim inside a quotation: 'Trump said he "inherited the worst
    inflation in American history."' -> "Trump inherited the worst inflation
    in American history." Text without quotation marks is returned as it is."""
    if not any(q in text for q in _QUOTES):
        return text
    m = _SAID.match(text)
    if m:
        who = m.group("who").split()[-1] if m.group("pron") else ""
        text = (who + " " if who else "") + text[m.end():]
    out = re.sub(rf"\s*[{_QUOTES}]\s*", " ", text)
    out = re.sub(r"\s*(?:\.\.\.|…)\s*", " ", out)
    out = re.sub(r"\s+([.,;?!])", r"\1", " ".join(out.split()))
    return re.sub(r"\.\.$", ".", out).strip()


def as_statement(text: str) -> Asked:
    """The claim a typed line asks about. Unchanged when it is already one."""
    typed = " ".join((text or "").split())
    if not typed:
        return Asked(typed)
    said = unquoted(typed)
    raw = proper(said)
    if said != typed:
        got = as_statement_(raw)
        named = _voter_case(got.statement)
        got.statement, got.changed = named, True
        return got
    got = as_statement_(raw)
    named = _voter_case(got.statement)
    if named != got.statement:
        got.statement, got.changed = named, True
    if raw != typed:
        got.changed = True
    return got


def as_statement_(raw: str) -> Asked:
    asked = raw.rstrip().endswith("?")
    s = _TAIL.sub("", _LEAD.sub("", raw, count=1)).strip() or raw
    lead_cut = s != _TAIL.sub("", raw).strip()
    if s == raw.rstrip(" .!"):
        s = raw                     # a plain statement: nothing but its full stop would change
    s = _name_case(s)
    if _WH.match(s):
        return Asked(raw, question=True)          # a lookup, not a claim: left for the lookup to answer
    m = _AUX.match(s)
    if not m:
        changed = s != raw
        return Asked(s if changed else raw, question=asked or lead_cut, changed=changed)
    aux, negative, rest = m.group(1).lower(), bool(m.group(2) or m.group(3)), m.group(4).strip()
    words = rest.split()
    if len(words) < 2:
        return Asked(raw, question=asked)
    out = ""
    if aux in ("did", "does", "do"):
        for i in range(1, len(words)):
            base = words[i].lower()
            if base in _PAST and words[i - 1].lower() in _BEFORE_A_NOUN:
                continue        # "did the national average ...": the average, not "averaged"
            if base in _PAST:
                verb = _PAST[base] if aux == "did" else (
                    _THIRD.get(base, base + "s") if aux == "does" else base)
                out = " ".join(words[:i] + [verb] + words[i + 1:])
                break
    elif aux in ("has", "have", "had"):
        for i in range(1, len(words)):
            w = words[i].lower()
            if w in _PARTICIPLES or (len(w) > 4 and w.endswith("ed")):
                at = i          # "has unemployment ever been": the verb goes before "ever"
                while at > 1 and words[at - 1].lower() in ("ever", "never", "always", "also", "really", "actually",
                                                           "recently", "still", "not", "just"):
                    at -= 1
                out = " ".join(words[:at] + [aux] + words[at:])
                break
    else:
        subject, predicate = _split_subject(rest)
        if subject and predicate:
            out = f"{subject} {aux} {predicate}"
    if not out:
        return Asked(raw, question=True, negative=negative)
    out = _nominee_case(out)
    return Asked(out[0].upper() + out[1:], question=True, negative=negative, changed=True)


def direction(text: str) -> str:
    """"down" or "up" when a line says which way a figure is moving and
    states no figure for it ("inflation is going down"); else ""."""
    m = _TREND.search(text or "")
    if not m:
        return ""
    return "down" if m.group("down") else "up"


def judgment(text: str) -> str:
    """The judgment word in a line that states no figure ("crazy"), or ""."""
    m = _JUDGMENT.search(text or "")
    return m.group(1).lower() if m else ""


# ------------------------------------------------------------------ typos

def _vocabulary() -> List[str]:
    from claims.geography import _STATE_FIPS
    from claims.metrics import all_metrics
    words = set()
    for spec in all_metrics():
        for phrase in spec.phrases:
            words.update(w for w in re.findall(r"[a-z]+", phrase.lower()) if len(w) >= 5)
    for state in _STATE_FIPS:
        words.update(w for w in state.split() if len(w) >= 5)
    return sorted(words)


_VOCAB: Optional[List[str]] = None


def fix_typos(text: str) -> Tuple[str, List[Tuple[str, str]]]:
    """The text with a misspelt measure or state corrected ("inflaton" ->
    "inflation"), and what was changed. Only a word of five letters or more
    that is one edit or so from exactly one word the engine knows."""
    global _VOCAB
    if _VOCAB is None:
        _VOCAB = _vocabulary()
    known = set(_VOCAB)
    fixes: List[Tuple[str, str]] = []

    def fix(m):
        w = m.group(0)
        low = w.lower()
        if len(low) < 5 or low in known or low.rstrip("s") in known or low + "s" in known:
            return w
        # One slip, not another word: same first letter, a letter more or less at most.
        close = [c for c in difflib.get_close_matches(low, _VOCAB, n=4, cutoff=0.8)
                 if c[0] == low[0] and abs(len(c) - len(low)) <= 1][:2]
        if len(close) == 1 or (len(close) == 2 and difflib.SequenceMatcher(None, low, close[0]).ratio()
                               - difflib.SequenceMatcher(None, low, close[1]).ratio() > 0.05):
            fixes.append((w, close[0]))
            return close[0]
        return w
    return re.sub(r"[A-Za-z]+", fix, text or ""), fixes
