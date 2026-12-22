"""The parts of a claim that are not about a series: a recorded vote, which of
two drugs came first, which of two foods has more of something.

Each takes a small structured part (services/reader.py) and answers from the
record: Senate and House roll calls, Drugs@FDA, FoodData Central. Like
services/compute.py, nothing here calls a model, and what the record does not
settle comes back as unknown.
"""
import asyncio
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from claims.verdict import CONTRADICTED, MISLEADING, MOSTLY_ACCURATE, SUPPORTED, Verdict
from evidence.excerpt import row as ex_row
from evidence.sources import congress, openfda, rollcall
from services import votes as V
from services.compute import ASKED, Result, amount, part_of
from services.regulatory import fact


def from_verdict(v: Optional[Verdict]) -> Optional[Result]:
    if v is None or v.verdict not in (SUPPORTED, CONTRADICTED, MOSTLY_ACCURATE, MISLEADING):
        return None
    return Result(v.verdict, v.headline, list(v.evidence), list(v.caveats), v.claimed_display or "",
                  v.official_display or "", v.comparator or "equals")


# ------------------------------------------------------------------ votes

@dataclass
class Vote:
    about: str                      # nominee | bill | override
    subject: str                    # "Ketanji Brown Jackson", "Affordable Care Act", "H.R. 1"
    check: str                      # outcome | member | party | party_line | tie
    chamber: str = ""               # Senate | House | ""
    year: Optional[int] = None
    who: str = ""                   # a member's name, "Republicans", "Democrats", "members"
    position: str = ""              # for | against | absent
    how_many: str = ""              # all none some most few exactly at_least at_most more_than fewer_than
    number: Optional[int] = None
    result: str = ""                # passed | failed
    tally: Optional[Tuple[int, int]] = None
    strict: bool = True             # "strictly along party lines"; False: "largely"
    number_of_bill: str = ""        # "H.R. 6395", checked against the bill's own title
    congress: Optional[int] = None
    negated: bool = False
    asked: bool = False             # "how many Republicans backed it": the count is the answer


FEW = 10        # "a handful of Republicans": one to ten


def _override_votes(acts) -> Dict[str, str]:
    """The roll call each chamber took on passing a bill over a veto."""
    out: Dict[str, str] = {}
    for a in acts:
        t = a.get("text") or ""
        if not a.get("recordedVotes") or not re.search(r"\bover veto\b|\bobjections of the President\b", t, re.I) \
                or re.search(r"\bcloture\b|\bmotion to\b", t, re.I):
            continue
        for v in a["recordedVotes"]:
            ch = V.UPPER if str(v.get("chamber") or "").lower().startswith("s") else V.LOWER
            if v.get("url"):
                out[ch] = v["url"]
    return out


async def _find(p: Vote) -> Optional[Tuple[List[dict], str, List[str]]]:
    """(roll calls, what they were on, caveats)."""
    if p.about == "nominee":
        # "Justice Jackson" is not enough to tell one Jackson from another.
        if len(V._tokens(p.subject)) < 2:
            return None
        found = await V._confirmation(V.Read("confirm", nominee=p.subject, year=p.year))
        if found is None and p.year:
            found = await V._confirmation(V.Read("confirm", nominee=p.subject))
        if found is None:
            return None
        menu, several = found
        v = await rollcall.vote(rollcall.senate_vote_url(menu["congress"], menu["session"], menu["number"]))
        note = [f"The Senate held {several} confirmation votes matching this name; this is the most recent."] \
            if several > 1 else []
        return ([v], f"the nomination of {V._post(menu['title'])}", note) if v else None
    from services import bills
    ref = bills._ref(p.subject)
    by_number = None
    if ref is None and p.number_of_bill and p.congress:
        by_number = ref = bills._ref(p.number_of_bill)
        if ref is not None:
            ref.congress, ref.congress_from = p.congress, "reader"
    if ref is None:
        try:
            ref = await asyncio.wait_for(bills.resolve(p.subject), 8.0)
        except asyncio.TimeoutError:
            return None
    if ref is None or ref.level != "federal":
        return None
    if ref.congress is None and p.year and not ref.name:
        ref.congress, ref.congress_from = bills.congress_of(p.year), "year"
    rec, notes = await bills._federal(ref)
    if rec is None:
        return None
    if by_number is not None and not _titled(rec.title, p.subject):
        return None                 # a number that belongs to some other bill
    acts = await congress.actions(ref.congress, ref.kind, ref.number)
    files = _override_votes(acts) if p.about == "override" else V._passage_votes(acts)
    want = [p.chamber] if p.chamber else [V.UPPER, V.LOWER]
    got = [v for v in await asyncio.gather(*(rollcall.vote(files[c]) for c in want if c in files)) if v]
    if not got:
        return None
    name = f"{rec.label}, the {rec.title}" if rec.title and len(rec.title) <= 90 else rec.label
    return got, f"overriding the veto of {name}" if p.about == "override" else name, notes


_PLAIN = frozenset("the a an of for and to in on act bill law resolution fiscal year legislation package".split())


def _titled(title: str, subject: str) -> bool:
    """Whether a bill's title shares the words the claim calls it by."""
    stem = lambda s: {w[:6] for w in re.findall(r"[a-z]{3,}", (s or "").lower()) if w not in _PLAIN}
    want = stem(subject)
    return bool(want) and len(want & stem(title)) >= min(2, len(want))


def _passed(v: dict) -> Optional[bool]:
    r = (v["result"] or "").lower()
    if re.search(r"\bnot\b|reject|fail|sustain", r):
        return False
    if re.search(r"pass|agree|confirm|adopt|overrid", r):
        return True
    return None


async def judge_vote(p: Vote) -> Optional[Result]:
    found = await _find(p)
    if found is None:
        return None
    calls, subject, notes = found
    if p.check == "member":
        r = V.Read("member", direction={"for": V.FOR, "against": V.AGAINST, "absent": V.ABSENT}.get(p.position, ""),
                   name=p.who, chamber=p.chamber)
        out = from_verdict(V._judge_member(r, calls, subject)) if r.direction and p.who else None
    elif p.check == "party":
        out = _count(p, calls, subject)
    elif p.check == "party_line":
        out = _party_line(p, calls, subject)
    elif p.check == "tie":
        out = _tie(p, calls, subject)
    else:
        out = _outcome(p, calls, subject)
    if out is None:
        return None
    if p.negated:
        out.outcome = {SUPPORTED: CONTRADICTED, CONTRADICTED: SUPPORTED}.get(out.outcome)
    out.caveats += [n for n in notes if n not in out.caveats]
    return out


def _party_of(who: str) -> str:
    w = who.lower()
    return "R" if re.search(r"republican|gop", w) else "D" if "democrat" in w else "I" if "independent" in w \
        else V.EVERYONE if re.search(r"member|senator|representative|lawmaker|anyone|nobody", w) else ""


def _count(p: Vote, calls: List[dict], subject: str) -> Optional[Result]:
    party = _party_of(p.who)
    side = {"for": V.FOR, "against": V.AGAINST}.get(p.position)
    if not party or not side:
        return None
    if p.asked and p.number is None and p.how_many in ("", "some", "exactly") and calls:
        who = {"R": "Republicans", "D": "Democrats", "I": "independents"}.get(party, "members")
        n = lambda v: V._counts(v, party)[rollcall.YEA if side == V.FOR else rollcall.NAY]
        did = "for" if side == V.FOR else "against"
        lines = [f"{n(v)} {who} voted {did} {subject} in the {v['chamber']} on {V._show_day(v['date'])}." for v in calls]
        dps = [V._vote_fact(v, f"{v['chamber']} vote on {subject}"[:140], f"{n(v)} {who} {did}") for v in calls]
        return Result(ASKED, " ".join(lines), dps, [V.ONLY_ROLL_CALL], "", f"{n(calls[0])} {who}")
    ops = {"exactly": "eq", "at_least": "ge", "at_most": "le", "more_than": "gt", "fewer_than": "lt"}
    r = V.Read("party", direction=side, party=party, chamber=p.chamber)
    if p.how_many in ("all", "none", "most"):
        r.quantity = {"all": V.ALL, "none": V.NONE, "most": V.MOST}[p.how_many]
    elif p.how_many in ("some", "few"):
        r.quantity, r.op, r.number = V.COUNT, "ge", 1
    elif p.how_many in ops and p.number is not None:
        r.quantity, r.op, r.number = V.COUNT, ops[p.how_many], p.number
    else:
        return None
    out = from_verdict(V._judge_party(r, calls, subject))
    if out and p.how_many == "few" and out.outcome == SUPPORTED:
        most = max(V._counts(v, party)[rollcall.YEA if side == V.FOR else rollcall.NAY] for v in calls)
        if most > FEW:
            out.outcome = CONTRADICTED
    return out


def _party_line(p: Vote, calls: List[dict], subject: str) -> Optional[Result]:
    """Every member of each party on its own side; "largely" allows a tenth to cross."""
    lines, dps, good = [], [], True
    for v in calls:
        r, d = V._counts(v, "R"), V._counts(v, "D")
        ry, rn, dy, dn = r[rollcall.YEA], r[rollcall.NAY], d[rollcall.YEA], d[rollcall.NAY]
        if ry + rn == 0 or dy + dn == 0:
            return None
        rfor = ry >= rn
        crossed = (rn if rfor else ry) + (dy if rfor else dn)
        opposed = rfor != (dy > dn)
        if not opposed:
            crossed = min(ry + dn, rn + dy)
        good = good and opposed and (crossed == 0 if p.strict else crossed <= (ry + rn + dy + dn) * 0.1)
        lines.append(f"In the {v['chamber']} roll call of {V._show_day(v['date'])} on {subject}, Republicans voted "
                     f"{ry}–{rn} and Democrats {dy}–{dn}: "
                     + ("no one crossed party lines." if opposed and crossed == 0 else
                        f"{crossed} crossed party lines." if opposed else "both parties were mostly on the same side."))
        dps.append(V._vote_fact(v, f"{v['chamber']} vote on {subject}"[:140], f"R {ry}–{rn}, D {dy}–{dn}"))
    return Result(SUPPORTED if good else CONTRADICTED, " ".join(lines), dps, [V.ONLY_ROLL_CALL], "",
                  dps[0].extra.get("display", ""))


def _tie(p: Vote, calls: List[dict], subject: str) -> Optional[Result]:
    v = next((x for x in calls if x["chamber"] == V.UPPER), None)
    if v is None or not v.get("date"):
        return None
    from datetime import date
    day = date.fromisoformat(v["date"])
    vp = next(((short, full) for start, short, full in V._VICE_PRESIDENTS if day >= start), None)
    tied = v["yea"] == v["nay"] and bool((v.get("tie_breaker") or "").strip())
    line = f"The Senate's vote on {subject} on {V._show_day(v['date'])} was {v['yea']}–{v['nay']}"
    if tied:
        good = not p.who or "vice president" in p.who.lower() or \
            (vp is not None and V._tokens(p.who)[-1:] == V._tokens(vp[0]))
        line += f", and Vice President {vp[1] if vp else ''} broke the tie."
    else:
        good = False
        line += ". It was not tied, so no tie-breaking vote was cast."
    dp = V._vote_fact(v, f"Senate vote on {subject}"[:140], V._tally(v))
    return Result(SUPPORTED if good else CONTRADICTED, line, [dp], [V.ONLY_ROLL_CALL], "", V._tally(v))


def _outcome(p: Vote, calls: List[dict], subject: str) -> Optional[Result]:
    lines, dps, good = [], [], []
    for v in calls:
        passed = _passed(v)
        if passed is None:
            return None
        ok = passed == (p.result != "failed")
        yea = v["yea"] + (1 if v["yea"] == v["nay"] and (v.get("tie_breaker") or "").lower().startswith("yea") else 0)
        if ok and p.tally:
            ok = tuple(p.tally) in ((v["yea"], v["nay"]), (yea, v["nay"]))
        if ok and p.year and v["date"] and p.chamber:
            ok = int(v["date"][:4]) == p.year
        good.append(ok)
        what = {True: "approved", False: "did not approve"}[passed] if p.about != "nominee" else \
            {True: "confirmed", False: "did not confirm"}[passed]
        lines.append(f"The {v['chamber']} {what} {subject} on {V._show_day(v['date'])}, {V._tally(v)}.")
        dps.append(V._vote_fact(v, f"{v['chamber']} vote on {subject}"[:140], V._tally(v)))
    # With a tally and no chamber named, one chamber's count is the claim's.
    ok = any(good) if p.tally and not p.chamber else all(good)
    if ok and p.year and not p.chamber and all(v["date"] for v in calls):
        # Congress has passed a bill once its second chamber has.
        ok = int(max(v["date"] for v in calls)[:4]) == p.year
        if not ok and p.about != "nominee" and (len(calls) < 2 or p.year in {int(v["date"][:4]) for v in calls}):
            return None
    return Result(SUPPORTED if ok else CONTRADICTED, " ".join(lines), dps, [V.ONLY_ROLL_CALL],
                  f"{p.tally[0]}–{p.tally[1]}" if p.tally else "", dps[0].extra.get("display", ""))


# ------------------------------------------------------------------ FDA

@dataclass
class Drug:
    check: str                      # before | over_the_counter
    product: str
    than: str = ""
    year: Optional[int] = None
    negated: bool = False


async def _first_approval(name: str) -> Optional[Tuple[str, dict]]:
    from services import fda
    apps = await openfda.applications(name)
    brand = [a for a in apps if fda._brand_match(a, name) and str(a.get("application_number")).startswith(("NDA", "BLA"))]
    use = brand or [a for a in apps if fda._ingredient_match(a, name)
                    and str(a.get("application_number")).startswith(("NDA", "BLA"))]
    first = fda._originals(use)
    # Applications this old often began under another product's name.
    return first[0] if first and first[0][0] >= "19850101" else None


async def judge_drug(p: Drug) -> Optional[Result]:
    from services import fda
    if p.check == "before":
        a, b = await asyncio.gather(_first_approval(p.product), _first_approval(p.than))
        if a is None or b is None or a[0] == b[0]:
            return None
        good = a[0] < b[0]
        dps = [fact("FDA", f"{n}: FDA approval", f"Approved {fda._fmt(d)}", fda._drugsfda_url(app["application_number"]),
                    year=fda._year_of(d), record_date=d, basis="Drugs@FDA original approval",
                    series_id=app["application_number"],
                    rows=[ex_row("Application", app["application_number"]),
                          ex_row("Original approval", fda._fmt(d), cited=True)])
               for n, (d, app) in ((p.product, a), (p.than, b))]
        head = f"FDA approved {p.product} on {fda._fmt(a[0])} and {p.than} on {fda._fmt(b[0])}."
        out = Result(SUPPORTED if good else CONTRADICTED, head, dps, [], "", fda._fmt(a[0]))
    else:
        apps = [a for a in await openfda.applications(p.product)
                if fda._brand_match(a, p.product) or fda._ingredient_match(a, p.product)]
        otc = [a for a in apps if any("over-the-counter" in str(x.get("marketing_status")).lower()
                                      for x in a.get("products") or [])]
        if not apps:
            return None
        if not otc:
            # Sudafed, Benadryl and Neosporin are sold under FDA's rules for old
            # ingredients and have no application of their own. Only a newer
            # drug whose own listing says prescription is known to need one.
            rx = [a for a in apps if fda._brand_match(a, p.product) and any(
                str(x.get("marketing_status")).lower() == "prescription" for x in a.get("products") or [])]
            if not rx or await _first_approval(p.product) is None:
                return None
            apps = rx
        if p.year:
            otc = [a for a in otc if any(str(s.get("submission_status_date") or "").startswith(str(p.year))
                                         and s.get("submission_status") == "AP" for s in a.get("submissions") or [])]
            if not otc:
                return None             # the switch's year is not something this record states
        a = (otc or apps)[0]
        app_no = a.get("application_number", "")
        head = (f"{p.product} is sold over the counter ({app_no})." if otc else
                f"FDA lists no over-the-counter {p.product}; it needs a prescription.")
        dp = fact("FDA", f"{p.product}: how it is sold", "Over the counter" if otc else "Prescription",
                  fda._drugsfda_url(app_no), basis="Drugs@FDA", series_id=app_no,
                  rows=[ex_row("Application", app_no), ex_row("Marketing status", "Over-the-counter" if otc else "Prescription",
                                                              cited=True)])
        out = Result(SUPPORTED if otc else CONTRADICTED, head, [dp], [], "", dp.extra["display"])
    if p.negated:
        out.outcome = {SUPPORTED: CONTRADICTED, CONTRADICTED: SUPPORTED}[out.outcome]
    return out


# ------------------------------------------------------------------ foods

@dataclass
class Foods:
    food: str
    than: str
    nutrient: str
    relation: str = "higher"        # higher | lower | same
    figure: str = ""                # "twice", "three times"
    portion: str = ""               # "a cup of"; empty: ounce for ounce
    than_portion: str = ""
    negated: bool = False


_PORTION = r"(?:\d+(?:[.,/]\d+)?|an?|one|two|three|half\s+an?|a\s+single)[\s-]*(?:(?:\d+[\s-]*(?:ounce|oz|gram|g|inch)\b|\d+|large|small|medium|single|whole|tall)[\s-]*)*" \
           r"(?:g|grams?|oz|ounces?|cups?|tablespoons?|tbsp|teaspoons?|tsp|slices?|cans?|bottles?|glass(?:es)?|pounds?|lbs?|" \
           r"servings?|pieces?|bowls?|handfuls?)?\b"


def portion_said(text: str, food: str) -> str:
    """The portion a claim gives of a food: "100g of raw almonds", "a banana"."""
    word = max(re.findall(r"[A-Za-z]{3,}", food), key=len, default="")
    if not word:
        return ""
    m = re.search(rf"\b({_PORTION})\s+(?:of\s+)?(?:[a-z-]+\s+){{0,2}}?{re.escape(word[:5])}", text, re.I)
    return m.group(1).strip() if m else ""


async def _contents(food: str, portion: str, nutrient: str) -> List[tuple]:
    """[(amount, unit, how the portion reads, USDA entry, nutrient)] from each
    of USDA's two sets: foods as eaten, and the reference entries."""
    from services import nutrition as N
    hit = next(((label, ids) for pattern, label, ids in N._NUTRIENTS if re.match(pattern, nutrient.strip(), re.I)), None)
    if hit is None:
        return []
    label, ids = hit
    said = re.sub(r"[^\w'’ -]", " ", food.lower())             # "red bell pepper, raw"
    food = " ".join(w for w in said.split() if w not in ("raw", "fresh", "plain")) or said.strip()
    food = N._BRANDS.get(food, food)
    if re.fullmatch(r"(?:an?\s+|one\s+|per\s+)?(?:ounce|oz|gram|g|pound|lb)s?(?:\s+(?:of|for\s+\w+))?", portion.strip(), re.I):
        portion = ""                        # "ounce for ounce": by weight
    if portion:
        r = N.read(f"{portion} {food} has 100 {'calories' if label == 'calories' else 'mg of ' + label}")
        if r is None:
            return []
        r.text = f"{portion} {said}"
    else:
        r = N.Read(food=food.lower(), nutrient=label, ids=ids, amount=0.0, unit="kcal" if label == "calories" else "g",
                   grams=100.0, weight="100 g", stated_portion=True, text=" ".join(said.split()))
    out = []
    for d, (grams, how_, _assumed) in await N._pick(r):
        per100, unit, _ = d["nutrients"][next(i for i in r.ids if i in d["nutrients"])]
        out.append((per100 * grams / 100.0, "kcal" if unit == "kcal" else {"µg": "mcg", "ug": "mcg"}.get(unit, unit),
                    how_, d, label))
    return out


_COUNTED = r"\b(?:two|three|four|five|six|seven|eight|nine|ten|dozen|third|quarter)\b"     # not "way more"


def _more(x: float, y: float) -> str:
    """Foods vary: within a tenth of each other, neither has "more"."""
    return "same" if abs(x - y) <= 0.1 * max(x, y) else "higher" if x > y else "lower"


async def _one_food(p: Foods) -> Optional[Result]:
    """One food: an amount to check, a question, or "a good source of"."""
    from services import nutrition as N
    from services.compute import ASKED
    if p.figure:
        nut = "" if p.nutrient.lower() in p.figure.lower() or p.nutrient.lower() in ("calories", "energy") \
            else f" of {p.nutrient}"
        unit = "" if re.search(r"[a-z]", p.figure, re.I) else " calories"
        r = N.read(" ".join(f"{p.portion} {p.food} has {p.figure}{unit}{nut}".split()))
        if r is None:
            return None
        r.text = f"{p.portion} {p.food}"
        out = from_verdict(await N.run(r))
        if out is not None and out.outcome == CONTRADICTED and not p.portion:
            return Result(None, "")         # the claim does not say how much of it
        if out is not None and p.negated:
            out.outcome = {SUPPORTED: CONTRADICTED, CONTRADICTED: SUPPORTED}.get(out.outcome)
        return out
    got = await _contents(p.food, p.portion or "", p.nutrient)
    if not got:
        return None
    v, unit, how_, d, label = got[-1] if p.portion.lower().startswith("100 g") else got[0]
    what = "" if label == "calories" else f" of {label}"
    shown = N._fmt(v, unit)
    dp = fact("USDA", f"{label.capitalize()} in {how_}", shown,
              f"https://fdc.nal.usda.gov/food-details/{d['fdcId']}/nutrients", magnitude=v,
              basis=f"FoodData Central ({d['dataType']}): {d['description']}", series_id=str(d["fdcId"]),
              rows=[ex_row("Food", d["description"]), ex_row(f"{label.capitalize()} in {how_}", shown, cited=True)])
    head = f"USDA FoodData Central (\u201c{d['description']}\u201d): {how_} has {shown}{what}."
    note = ["Amounts vary with size, variety and preparation."]
    other = next((x for x in got if x[3] is not d), None)
    if other is not None and v and abs(other[0] - v) > 0.05 * v:
        head += f" Its other entry (\u201c{other[3]['description']}\u201d) has {N._fmt(other[0], other[1])}."
    if p.relation == "source" and all(x[0] == 0 for x in got):       # none of it is a source of nothing
        return Result(SUPPORTED if p.negated else CONTRADICTED, head, [dp], [], "", shown)
    return Result(ASKED, head, [dp], note, "", shown)


async def judge_foods(p: Foods, text: str = "") -> Optional[Result]:
    from services import nutrition as N
    if not p.than:
        return await _one_food(p)
    ours, theirs = await asyncio.gather(_contents(p.food, p.portion, p.nutrient),
                                        _contents(p.than, p.than_portion, p.nutrient))
    pairs = [(a, b) for a in ours for b in theirs if a[1] == b[1] and max(a[0], b[0]) > 0]
    # Every pairing of USDA's entries has to say the same thing.
    if not pairs or len({_more(a[0], b[0]) for a, b in pairs}) != 1:
        return None
    a, b = pairs[0]
    x, y = a[0], b[0]
    stands = _more(x, y)
    if stands == "same" and p.relation != "same":
        return None
    outcome = SUPPORTED if stands == p.relation else CONTRADICTED
    label = a[4]
    what = "" if label == "calories" else f" of {label}"
    head = (f"USDA FoodData Central: {a[2]} has {N._fmt(x, a[1])}{what} (“{a[3]['description']}”); "
            f"{b[2]} has {N._fmt(y, b[1])} (“{b[3]['description']}”).")
    claimed = official = ""
    if p.figure and outcome == SUPPORTED and re.search(r"\d|twice|doubl|tripl|half|" + _COUNTED, p.figure, re.I):
        q = amount(p.figure)
        if q is None or q.family not in ("times", "percent") or not min(x, y):
            return None
        ratio = max(x, y) / min(x, y)
        if q.family == "percent" and part_of(p.figure, text):
            if p.relation != "lower" or not q.magnitude:
                return None
            want = 100 / q.magnitude    # "half the sodium of"
        else:
            want = q.magnitude if q.family == "times" else 1 + q.magnitude / 100
        more = re.search(r"\b(?:more than|over|at least)\b", p.figure, re.I)
        outcome = SUPPORTED if (ratio >= want * 0.97 if more else abs(ratio - want) <= 0.2 * want) else CONTRADICTED
        claimed, official = p.figure, f"{ratio:.1f} times"
        head = head[:-1] + f": {ratio:.1f} times as much."
    dps = [fact("USDA", f"{label.capitalize()} in {h}", N._fmt(v, u),
                f"https://fdc.nal.usda.gov/food-details/{d['fdcId']}/nutrients", magnitude=v,
                basis=f"FoodData Central ({d['dataType']}): {d['description']}", series_id=str(d["fdcId"]),
                rows=[ex_row("Food", d["description"]), ex_row(f"{label.capitalize()} in {h}", N._fmt(v, u), cited=True)])
           for v, u, h, d, _ in (a, b)]
    out = Result(outcome, head, dps, ["Amounts vary with size, variety and preparation."], claimed, official)
    if p.negated:
        out.outcome = {SUPPORTED: CONTRADICTED, CONTRADICTED: SUPPORTED}[out.outcome]
    return out
