"""The grid: every figure the engine can fetch, said every way, with the answer known.

The hand-written evals (v2_claims.jsonl: 30 claims, all passing) find what
their author thought to ask. This generates the questions from the data:

  1. For every wired measure, place and period, read the official figure
     once, through the engine's own lookup (a cell).
  2. Say it many ways (templates, every alias of the measure) and bend it in
     ways whose answer follows from the figure:

        the figure itself            Supported
        the figure x 1.4             Contradicted      (and "around" it: still Contradicted)
        "more than" 0.8x / 1.3x      Supported / Contradicted
        "less than" 1.3x / 0.8x      Supported / Contradicted
        "was not" the figure         Contradicted      (and "was not" 1.4x: Supported)
        "between" 0.9x and 1.1x      Supported         (1.2x to 1.5x: Contradicted)
        the measure named, no value  the official figure, no verdict

  3. Check each through the free engine (no model, no search) and report
     accuracy by transform, template, measure and failure reason.

A failure is one of three things, each worth knowing: the engine misread the
sentence, the engine answered from another figure than the cell's, or the
expectation here is too strict. The report groups them so each is one fix.

    python -m eval.grid                 # full run, writes eval/results/grid.json
    python -m eval.grid --only unemployment_rate,egg_price

What this does not measure: whether the agency figure is right (the cell is
read through the same adapters), or claims people word in ways no template
here says. It measures reading, and reading is where the errors have been.
"""
import argparse
import asyncio
import json
import os
import pathlib
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# Test runs read BLS series from FRED, so they never use up the day's BLS requests that
# the live service needs. Set BLS_VIA_MIRROR= (empty) to measure against BLS itself.
os.environ.setdefault("BLS_VIA_MIRROR", "1")

OUT = pathlib.Path(__file__).parent / "results" / "grid.json"

S, C, FIG = "Supported", "Contradicted", "Official figure"
_VARIANTS = ("period_format", "place_format", "number_format", "typing", "hedged", "present", "passage", "state")
STATES = ("Texas", "Ohio")
YEARS = (2023, 2019)
MONTH = ("June", 2022)
EXTRA_METRICS = ("median_household_income", "population", "poverty_rate", "gdp")
_VERB_END = (" rose", " grew", " was", " is", " cost", " costs", " averaged", " added", " increased")
# Aliases that are what people did, not a name for the rate: "lacked health insurance".
_PREDICATE = ("without", "lack", "lacked", "lacks", "no", "not", "didn't", "don't", "doesn't", "had", "have",
              "has", "with", "covered", "living", "lived", "live", "lives")
# A threshold or range may be met by the year's other official reading (the
# 12 months to December); the engine says which it used. Not an error.
_SECOND_READING_OK = ("over_low", "over_high", "under_high", "under_low", "between_in", "between_out")


@dataclass
class Cell:
    metric: str
    phrase: str
    aliases: Tuple[str, ...]
    family: str
    place: str            # "" for the nation
    period: str           # "in 2023", "in June 2022", "in fiscal year 2023"
    value: float
    shown: str            # the agency figure as the engine displays it
    period_label: str
    light: bool = False   # one of fifty states: only the plain statements, to keep the run short


@dataclass
class Case:
    cell: Cell
    text: str
    expect: str
    transform: str
    template: str
    got: str = ""
    why: str = ""
    ok: bool = False
    declined: bool = False      # no verdict where one was expected: a gap, not an error
    note: str = ""


def _be(phrase: str) -> str:
    return "were" if phrase.endswith("s") and not phrase.endswith("ss") else "was"


def _fmt(v: float, family: str) -> str:
    from evidence.units import humanize
    return humanize(v, family)


def _sentences(c: Cell, value: str, phrase: Optional[str] = None) -> Dict[str, str]:
    """One statement of `value`, every way the templates say it."""
    p = phrase or c.phrase
    pl = f" in {c.place}" if c.place else ""
    be = _be(p)
    out = {
        "plain": f"The {p}{pl} {be} {value} {c.period}.",
        "front": f"{c.period[0].upper()}{c.period[1:]}, the {p}{pl} {be} {value}.",
        "stood": f"The {p}{pl} stood at {value} {c.period}.",
        "came_in": f"The {p}{pl} came in at {value} {c.period}.",
        "attributed": f"According to official data, the {p}{pl} {be} {value} {c.period}.",
        "quoted": f"“The {p}{pl} {be} {value} {c.period}.”",
        "bare": f"{p}{pl} {be} {value} {c.period}",
    }
    if c.place:
        out["possessive"] = f"{c.place}'s {p} {be} {value} {c.period}."
    if value.endswith("%"):
        out["percent_word"] = f"The {p}{pl} {be} {value[:-1]} percent {c.period}."
    return out


_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")
_ABBR = {"Texas": ("TX", "Tex."), "Ohio": ("OH", None)}


def _periods(period: str) -> List[Tuple[str, str]]:
    words = period.split()
    year = words[-1]
    if "fiscal" in period:
        return [("FY2023", f"in FY{year}"), ("FY 2023", f"in FY {year}"), ("FY23", f"in FY{year[2:]}"),
                ("fiscal 2023", f"in fiscal {year}"), ("the 2023 fiscal year", f"in the {year} fiscal year")]
    if len(words) == 3:          # "in June 2022"
        m = words[1]
        return [("Jun 2022", f"in {m[:3]} {year}"), ("Jun. 2022", f"in {m[:3]}. {year}"),
                ("June of 2022", f"in {m} of {year}"), ("June, 2022", f"in {m}, {year}"),
                ("for June 2022", f"for {m} {year}"), ("as of June 2022", f"as of {m} {year}"),
                ("6/2022", f"in {_MONTHS.index(m) + 1}/{year}"), ("during June 2022", f"during {m} {year}")]
    return [("during 2023", f"during {year}"), ("for 2023", f"for {year}"), ("in the year 2023", f"in the year {year}"),
            ("back in 2023", f"back in {year}"), ("throughout 2023", f"throughout {year}"),
            ("for all of 2023", f"for all of {year}"), ("(2023)", f"({year})")]


def _places(place: str) -> List[Tuple[str, str]]:
    if not place:
        return [("in the U.S.", "in the U.S."), ("in the United States", "in the United States"),
                ("in America", "in America"), ("nationwide", "nationwide"), ("nationally", "nationally"),
                ("in the US", "in the US"), ("across the country", "across the country")]
    usps, ap = _ABBR.get(place, (None, None))
    out = [("the state of", f"in the state of {place}"), ("for Texas", f"for {place}")]
    if usps:
        out.append(("TX", f"in {usps}"))
    if ap:
        out.append(("Tex.", f"in {ap}"))
    return out


def _numbers(shown: str) -> List[Tuple[str, str]]:
    out = []
    if shown.endswith("%"):
        n = shown[:-1]
        out += [("percent", f"{n} percent"), ("per cent", f"{n} per cent"), ("pct", f"{n} pct"), ("% spaced", f"{n} %")]
    if shown.startswith("$"):
        body = shown[1:]
        for word, short, tiny in (("trillion", "tn", "T"), ("billion", "bn", "B"), ("million", "mn", "M")):
            if body.endswith(" " + word):
                n = body[: -len(word) - 1]
                out += [("tn", f"${n}{short}"), ("T", f"${n}{tiny}"), ("dollars", f"{n} {word} dollars"),
                        ("USD", f"USD {n} {word}"), ("no space", f"${n}{word}")]
        if " " not in body:
            out += [("dollars", f"{body} dollars"), ("USD", f"USD {body}")]
            if "," in body:
                out.append(("no commas", f"${body.replace(',', '')}"))
    elif shown.endswith((" million", " billion")):
        n, word = shown.rsplit(" ", 1)
        out += [("M", f"{n}{word[0].upper()}"), ("mn", f"{n}{'mn' if word == 'million' else 'bn'}")]
    return out


def cases_for(c: Cell) -> List[Case]:
    v, fam = c.value, c.family
    out: List[Case] = []

    def add(text, expect, transform, template="plain"):
        out.append(Case(c, text, expect, transform, template))

    if not c.period:
        # No period said: the newest figure, in the present tense.
        pl = f" in {c.place}" if c.place else ""
        is_ = "are" if _be(c.phrase) == "were" else "is"
        for name, text in (("is", f"The {c.phrase}{pl} {is_} {c.shown}."),
                           ("is currently", f"The {c.phrase}{pl} {is_} currently {c.shown}."),
                           ("now stands at", f"The {c.phrase}{pl} now stands at {c.shown}."),
                           ("right now", f"Right now, the {c.phrase}{pl} {is_} {c.shown}."),
                           ("today", f"The {c.phrase}{pl} {is_} {c.shown} today.")):
            add(text, S, "present", name)
        if v > 0:
            w = _fmt(v + 3 if fam == "percent" and v < 7.5 else v * 1.4, fam)
            add(f"The {c.phrase}{pl} {is_} {w}.", C, "present_wrong", "is")
        return out
    for name, text in _sentences(c, c.shown).items():
        if c.light and name not in ("plain", "possessive", "front"):
            continue
        add(text, S, "state" if c.light else "exact", name)
    if c.light:
        w = _fmt(v + 3 if fam == "percent" and v < 7.5 else v * 1.4, fam)
        add(f"The {c.phrase} in {c.place} was {w} {c.period}.", C, "state_wrong", "plain")
        add(f"{c.phrase} {c.place} {c.period.split()[-1]}", FIG, "state_named", "search box")
        return out
    for alias in c.aliases:
        if alias == c.phrase:
            continue
        pl = f" in {c.place}" if c.place else ""
        if alias.split()[0] in _PREDICATE:
            who = f"people in {c.place}" if c.place else "Americans"
            add(f"{c.shown} of {who} {alias} {c.period}.", S, "alias", "alias_predicate")
            add(f"The share of {who} who {alias} was {c.shown} {c.period}.", S, "alias", "alias_who")
        elif alias.endswith(_VERB_END):
            add(f"{alias[0].upper()}{alias[1:]} {c.shown}{pl} {c.period}.", S, "alias", "alias_verb")
        else:
            add(_sentences(c, c.shown, alias)["plain"], S, "alias", "alias_noun")
    pl0 = f" in {c.place}" if c.place else ""
    be0 = _be(c.phrase)
    # The same true claim with its period, place, number and case written other ways.
    for name, period in _periods(c.period):
        add(f"The {c.phrase}{pl0} {be0} {c.shown} {period}.", S, "period_format", name)
    for name, place in _places(c.place):
        add(f"The {c.phrase} {place} {be0} {c.shown} {c.period}.", S, "place_format", name)
    for name, value in _numbers(c.shown):
        add(f"The {c.phrase}{pl0} {be0} {value} {c.period}.", S, "number_format", name)
    plain = f"The {c.phrase}{pl0} {be0} {c.shown} {c.period}."
    add(plain.lower(), S, "typing", "lowercase")
    add(plain.upper(), S, "typing", "uppercase")
    add("  " + plain.replace(" ", "  ") + " ", S, "typing", "double_spaces")
    add(plain[:-1] + "!!", S, "typing", "exclaimed")
    add(f"Fact: {plain}", S, "typing", "prefixed")
    add(f"{plain} That's a fact.", S, "typing", "trailing_sentence")
    for hedge in ("about", "roughly", "around", "approximately"):
        add(f"The {c.phrase}{pl0} {be0} {hedge} {c.shown} {c.period}.", S, "hedged", hedge)
    if v <= 0:
        return out          # thresholds on a negative figure flip; left to the hand-written tests
    wrong = v + 3 if fam == "percent" and v < 7.5 else v * 1.4
    lo, hi = v * 0.8, v * 1.3
    if fam == "percent" and v < 2:
        lo, hi = max(v - 1, 0.05), v + 1.5
    w, lo_s, hi_s = _fmt(wrong, fam), _fmt(lo, fam), _fmt(hi, fam)
    pl = f" in {c.place}" if c.place else ""
    be = _be(c.phrase)
    base = f"The {c.phrase}{pl} {be}"
    add(f"{base} {w} {c.period}.", C, "wrong")
    # A hedge is not a licence: "around" the wrong figure is still the wrong figure.
    # ("Unemployment was around 5 percent" for 3.6% came back Supported until 2026-12-01.)
    for hedge in ("about", "around"):
        add(f"{base} {hedge} {w} {c.period}.", C, "hedged_wrong", hedge)
    add(f"{base} more than {lo_s} {c.period}.", S, "over_low")
    add(f"{base} more than {hi_s} {c.period}.", C, "over_high")
    add(f"{base} less than {hi_s} {c.period}.", S, "under_high")
    add(f"{base} below {lo_s} {c.period}.", C, "under_low")
    add(f"{base} not {c.shown} {c.period}.", C, "not_exact")
    add(f"{base} not {w} {c.period}.", S, "not_wrong")
    if not c.metric.startswith("fed_funds"):     # itself a range: a range against a range has no one answer
        add(f"{base} between {_fmt(v * 0.9, fam)} and {_fmt(v * 1.1, fam)} {c.period}.", S, "between_in")
        add(f"{base} between {_fmt(v * 1.2, fam)} and {_fmt(v * 1.5, fam)} {c.period}.", C, "between_out")
    add(f"{c.phrase}{pl} {c.period}", FIG, "named")
    return out


async def _cell(spec, place: str, period: str, want_year: int) -> Tuple[Optional[Cell], str]:
    """The official figure for one measure, place and period, or why not."""
    from services.verify_v2 import verify
    phrase = spec.phrases[0]
    pl = f" in {place}" if place else ""
    v = await verify(f"{phrase}{pl} {period}", allow_grounding=False)
    ev = (v.evidence or [None])[0]
    if not ev:
        return None, f"no figure ({v.reason})"
    if ev.get("metric") != spec.metric:
        return None, f"another measure answered: {ev.get('metric')}"
    if (ev.get("geography") or "") != (place or "United States"):
        return None, f"another place answered: {ev.get('geography')}"
    if want_year and ev.get("period_year") != want_year:
        return None, f"another period answered: {ev.get('period_label')}"
    if ev.get("value") is None:
        return None, "no value"
    return Cell(spec.metric, phrase, tuple(spec.phrases), ev.get("unit") or spec.family, place, period,
                float(ev["value"]), ev.get("value_display") or "", ev.get("period_label") or ""), ""


def passages(cells: List[Cell]) -> List[Case]:
    """Two figures for the same period in one passage: each sentence must be
    judged against its own figure, and "that year" must carry the period."""
    by_period = defaultdict(list)
    for c in cells:
        if not c.place and c.period and not c.light and c.value > 0:
            by_period[c.period].append(c)
    out = []
    for period, group in by_period.items():
        for a, b in zip(group, group[1:]):
            if a.metric.split("_")[0] == b.metric.split("_")[0]:
                continue        # two readings of one thing in one passage are their own problem
            wb = _fmt(b.value + 3 if b.family == "percent" and b.value < 7.5 else b.value * 1.4, b.family)
            A = f"The {a.phrase} {_be(a.phrase)} {a.shown}"
            when = "that month" if len(period.split()) == 3 and "fiscal" not in period else "that year"
            for name, text, expect in (
                    ("two sentences", f"{A} {period}. The {b.phrase} {_be(b.phrase)} {wb} {period}.", f"{S}+{C}"),
                    ("that year", f"{A} {period}. The {b.phrase} {_be(b.phrase)} {wb} {when}.", f"{S}+{C}"),
                    ("and", f"{A}, and the {b.phrase} {_be(b.phrase)} {b.shown} {period}.", f"{S}+{S}")):
                k = Case(a, text, expect, "passage", name)
                k.note = b.metric
                out.append(k)
    return out


async def _run_passage(case: Case, gate: asyncio.Semaphore) -> None:
    from services.check_text import check_text
    async with gate:
        try:
            r = await asyncio.wait_for(check_text(case.text, free_only=True), 120)
        except Exception as e:  # noqa: BLE001
            case.got, case.why = "ERROR", type(e).__name__
            return
    case.got = "+".join(e["result"]["verdict"] for e in r["claims"])
    case.ok = case.got == case.expect
    case.declined = not case.ok and "No verdict" in case.got and len(r["claims"]) == 2
    case.note = f"with {case.note}"


async def _run(case: Case, gate: asyncio.Semaphore) -> None:
    from claims.verdict import NO_VALUE_IN_CLAIM
    from services.verify_v2 import verify
    async with gate:
        try:
            v = await asyncio.wait_for(verify(case.text, allow_grounding=False), 90)
        except Exception as e:  # noqa: BLE001
            case.got, case.why = "ERROR", type(e).__name__
            return
    ev = (v.evidence or [None])[0] or {}
    case.got, case.why = v.verdict, v.reason or ""
    same_figure = (ev.get("metric") == case.cell.metric and ev.get("period_label") == case.cell.period_label
                   and (ev.get("geography") or "") == (case.cell.place or "United States"))
    if case.expect == FIG:
        case.ok = v.reason == NO_VALUE_IN_CLAIM and same_figure
    else:
        case.ok = v.verdict == case.expect
    if not same_figure and ev:
        case.note = f"answered from {ev.get('metric')} / {ev.get('geography')} / {ev.get('period_label')}"
        december = (ev.get("metric") == case.cell.metric and str(ev.get("period_label", "")).startswith("December")
                    and str(case.cell.period_label) in str(ev.get("period_label")))
        if december and case.transform in _SECOND_READING_OK and v.verdict in (S, C):
            case.ok, case.note = True, "second official reading (12 months to December)"
        elif case.ok and case.expect != FIG:
            case.ok = False     # the right word for another figure is luck, not a pass
    case.declined = not case.ok and v.verdict == "No verdict" and case.expect != FIG


def _table(cases: List[Case], key) -> List[Tuple[str, int, int]]:
    n, good = Counter(), Counter()
    for c in cases:
        n[key(c)] += 1
        good[key(c)] += c.ok
    return sorted(((k, good[k], n[k]) for k in n), key=lambda r: (r[1] / r[2], r[0]))


async def main(only: Tuple[str, ...] = (), concurrency: int = 3) -> Dict:
    from claims.metrics import BY_METRIC
    from services.lookup import wired_metrics
    started = time.monotonic()
    specs = list(wired_metrics()) + [BY_METRIC[m] for m in EXTRA_METRICS if m in BY_METRIC]
    specs = [s for i, s in enumerate(specs) if s not in specs[:i] and (not only or s.metric in only)]
    asks = []
    for s in specs:
        states = STATES if ("state" in s.geo_levels) else ()
        for place in ("",) + tuple(states):
            for y in YEARS:
                asks.append((s, place, f"in fiscal year {y}" if s.fiscal_year_default else f"in {y}", y))
            asks.append((s, place, f"in {MONTH[0]} {MONTH[1]}", MONTH[1]))
            if not place:
                asks.append((s, "", "", 0))          # the newest figure
        if "state" in s.geo_levels and not only:
            from claims.geography import _STATE_FIPS as STATE_FIPS
            for name in sorted({n.title().replace(" Of ", " of ") for n in STATE_FIPS} - set(STATES)):
                asks.append((s, name, f"in {YEARS[0]}", YEARS[0], True))
    gate = asyncio.Semaphore(concurrency)

    async def one(a):
        async with gate:
            try:
                c, why = await _cell(*a[:4])
                if c is not None and len(a) > 4:
                    c.light = True
                return a, (c, why)
            except Exception as e:  # noqa: BLE001
                return a, (None, f"error: {type(e).__name__}")
    got = await asyncio.gather(*(one(a) for a in asks))
    cells = [c for _, (c, _) in got if c is not None]
    no_cell = [{"metric": a[0].metric, "place": a[1], "period": a[2], "why": why}
               for a, (c, why) in got if c is None]
    cases = [k for c in cells for k in cases_for(c)]
    both = passages(cells)
    await asyncio.gather(*(_run(k, gate) for k in cases), *(_run_passage(k, gate) for k in both))
    cases += both

    fails = [k for k in cases if not k.ok]
    wrong = [k for k in fails if not k.declined]
    summary = {
        "wrong": len(wrong), "declined": len(fails) - len(wrong),
        "wrong_rate": round(len(wrong) / max(len(cases), 1), 4),
        "cells": len(cells), "cells_without_a_figure": len(no_cell), "cases": len(cases),
        "passed": len(cases) - len(fails), "accuracy": round(1 - len(fails) / max(len(cases), 1), 4),
        "seconds": round(time.monotonic() - started, 1),
        "by_transform": _table(cases, lambda k: k.transform),
        "by_template": _table([k for k in cases if k.transform == "exact"], lambda k: k.template),
        "by_variant": _table([k for k in cases if k.transform in _VARIANTS],
                             lambda k: f"{k.transform}: {k.template}"),
        "by_metric": _table(cases, lambda k: k.cell.metric),
        "failure_kinds": Counter(f"{k.transform}: expected {k.expect}, got {k.got}"
                                 + (f" ({k.why})" if k.why else "") for k in fails).most_common(40),
        "no_cell": no_cell,
        "failures": [{"text": k.text, "expect": k.expect, "got": k.got, "why": k.why, "transform": k.transform,
                      "template": k.template, "metric": k.cell.metric, "note": k.note} for k in fails],
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(summary, indent=1))
    return summary


def _print(s: Dict) -> None:
    print(f"\nwrong answers: {s['wrong']}   declined: {s['declined']}")
    print(f"{s['passed']}/{s['cases']} = {100 * s['accuracy']:.1f}%   "
          f"({s['cells']} figures, {s['cells_without_a_figure']} asked for and not found, {s['seconds']}s)")
    for title, key in (("by transform", "by_transform"), ("exact, by template", "by_template")):
        print(f"\n{title}")
        for k, good, n in s[key]:
            print(f"  {k:14} {good:4}/{n:<4} {100 * good / n:5.1f}%")
    print("\nworst variants")
    for k, good, n in s.get("by_variant", [])[:28]:
        print(f"  {k:38} {good:4}/{n:<4} {100 * good / n:5.1f}%")
    print("\nworst measures")
    for k, good, n in s["by_metric"][:15]:
        print(f"  {k:28} {good:4}/{n:<4} {100 * good / n:5.1f}%")
    print("\nfailure kinds")
    for k, n in s["failure_kinds"][:25]:
        print(f"  {n:4}  {k}")
    why = Counter(c["why"].split(":")[0] for c in s["no_cell"])
    print("\nfigures asked for and not found:", dict(why))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--concurrency", type=int, default=3)
    a = ap.parse_args()
    _print(asyncio.run(main(tuple(x for x in a.only.split(",") if x), a.concurrency)))
