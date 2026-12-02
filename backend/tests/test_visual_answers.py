"""The visuals on the design sheet that came last (docs/design/mirador-visuals-mock.png):
a measure across the states as a grid of the country, a passage with each
checked claim underlined, a chamber's seats filling in, and "my senators".
All offline: the state table and the engine are stood in for."""
import json
import pathlib
import re
import shutil
import subprocess
from datetime import date

import pytest

from claims.parser import parse_claim
from claims.verdict import NO_VALUE_IN_CLAIM, NO_VERDICT, SUPPORTED
from services import charts, check_text as ct, derived, states, votes, whole_record
from services.presentation import _clean_chart, build_display
from services.verify_v2 import VerificationV2, verify

ROOT = pathlib.Path(__file__).resolve().parents[2]
VIEW = ROOT / "extension" / "result-view.js"
JS = VIEW.read_text()
node = pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")


# ------------------------------------------------------------------ the state map

def _table(monkeypatch, top="NV", missing=()):
    """Every state at 3.0% and upward by a tenth in postal order, `top` at 6.0; D.C. at 5.5."""
    rates = {ab: round(3.0 + i * 0.01, 2) for i, ab in enumerate(sorted(states.NAMES))}
    rates.update({"SD": 1.9, "DC": 5.5, top: 6.0})
    asked = []

    async def figures(annual=False):
        asked.append(annual)
        first = date(2023, 1, 1) if annual else date(2026, 10, 1)
        earlier = date(2022, 1, 1) if annual else date(2026, 9, 1)
        return {ab: [(earlier, v + 0.2), (first, v)] for ab, v in rates.items() if ab not in missing}

    async def rows(s, start=None, end=None, vintage=None):
        return [(date(2026, 10, 1), 4.1)] if s.sid == "UNRATE" else []
    monkeypatch.setattr(states, "figures", figures)
    monkeypatch.setattr(derived, "_rows", rows)
    return rates, asked


@pytest.mark.parametrize("q,kind", [
    ("unemployment rate by state", "all"),
    ("unemployment in each state", "all"),
    ("jobless rate across the states", "all"),
    ("which state has the highest unemployment", "highest"),
    ("what state has the lowest unemployment rate", "lowest"),
    ("states with the highest unemployment", "highest"),
    ("which state had the worst unemployment in 2023", "highest"),
    # One state, a claim with a figure, another group, another kind of place: not this table.
    ("unemployment rate in ohio", None),
    ("Unemployment in Texas was 4.1% in 2023", None),
    ("Nevada has the highest unemployment at 5.4%", None),
    ("black unemployment by state", None),
    ("which country has the highest unemployment", None),
    ("which county has the highest unemployment", None),
    ("which state has the highest minimum wage", None),
])
def test_what_asks_for_every_state(q, kind):
    assert states.asks(q) == kind
    assert whole_record.asks(q) or kind is None


async def test_the_highest_state_comes_with_the_whole_country(monkeypatch):
    rates, _ = _table(monkeypatch)
    q = "which state has the highest unemployment"
    v = await whole_record.check(q, parse_claim(q))
    assert v.verdict == NO_VERDICT and v.reason == NO_VALUE_IN_CLAIM
    assert v.headline.startswith("Nevada has the highest unemployment rate: 6.0% in October 2026.")
    assert "The lowest is South Dakota, 1.9%." in v.headline and v.headline.endswith("The U.S. rate was 4.1%.")
    chart = v.evidence[0].extra["chart"]
    assert chart["kind"] == "states" and len(chart["cells"]) == 51 and chart["pick"] == ["NV"] and chart["us"] == 4.1
    assert ["OH", "Ohio", rates["OH"]] in chart["cells"] and ["DC", "District of Columbia", 5.5] in chart["cells"]
    assert v.evidence[0].geography.name == "Nevada" and v.official_display == "6.0%"


async def test_the_district_on_top_is_said_apart_from_the_fifty_states(monkeypatch):
    _table(monkeypatch, top="DC")
    q = "which state has the highest unemployment"
    v = await whole_record.check(q, parse_claim(q))
    assert v.headline.startswith("The District of Columbia has the highest unemployment rate: 6.0% in October 2026. "
                                 "Among the 50 states, ")
    assert v.evidence[0].extra["chart"]["pick"] == ["DC"]


async def test_by_state_picks_nobody_and_a_year_reads_annual_averages(monkeypatch):
    _, asked = _table(monkeypatch)
    q = "unemployment rate by state"
    v = await whole_record.check(q, parse_claim(q))
    assert v.headline == ("Unemployment rate by state, October 2026: from 1.9% in South Dakota to 6.0% in Nevada. "
                          "The U.S. rate was 4.1%.")
    assert v.evidence[0].extra["chart"]["pick"] == [] and asked == [False]
    q = "which state had the lowest unemployment rate in 2023"
    v = await whole_record.check(q, parse_claim(q))
    assert v.headline.startswith("South Dakota has the lowest annual average unemployment rate: 1.9% in 2023.")
    chart = v.evidence[0].extra["chart"]
    assert asked[-1] is True and chart["pick"] == ["SD"] and chart["us"] is None and "2023" in chart["title"]


async def test_a_table_with_states_missing_is_not_drawn(monkeypatch):
    _table(monkeypatch, missing=("TX", "CA"))
    q = "unemployment rate by state"
    assert await states.check(q, parse_claim(q)) is None
    _table(monkeypatch)
    q = "which state had the highest unemployment in 1960"          # before the series: no period for every state
    assert await states.check(q, parse_claim(q)) is None


def test_only_a_well_formed_map_reaches_the_client():
    values = {ab: 3.0 + i / 100 for i, ab in enumerate(charts.STATE_GRID)}
    drawn = charts.states(values, states.NAMES, "Unemployment rate by state", "percent", "October 2026", "BLS",
                          pick=["OH", "ZZ"], us=4.1)
    clean = _clean_chart(drawn)
    assert clean["kind"] == "states" and len(clean["cells"]) == 51 and clean["pick"] == ["OH"] and clean["unit"] == "%"
    assert charts.states({"OH": 3.7}, states.NAMES, "x", "percent", "", "BLS") is None      # one state is not the country
    assert _clean_chart({"kind": "states", "cells": [["OH", "Ohio", 3.7]] * 5}) is None
    assert _clean_chart(dict(drawn, cells=[["OH", "Ohio", "n/a"]] * 51)) is None
    assert len(charts.STATE_GRID) == 51 and len(set(charts.STATE_GRID.values())) == 51        # no two share a square


def test_the_renderer_places_the_same_states_as_the_server():
    grid = JS[JS.index("const STATE_GRID = {"):JS.index("};", JS.index("const STATE_GRID = {"))]
    got = {ab: (int(r), int(c)) for ab, r, c in re.findall(r"([A-Z]{2}): \[(\d+), (\d+)\]", grid)}
    assert got == charts.STATE_GRID
    chart = JS[JS.index("function statesChart"):JS.index("const CHARTS = {")]
    assert 's.setAttribute("aria-label"' in chart and "All, highest first" in chart     # the same facts in words
    assert "states: statesChart" in JS


# ------------------------------------------------------------------ the passage

PASSAGE = ("Inflation hit 9.1% in June 2022, the highest in four decades. Unemployment was 3.6% that month, "
           "and the economy added 372,000 jobs in June 2022.")


async def test_a_pasted_passage_comes_back_marked_claim_by_claim(monkeypatch):
    async def fake(claim, allow_grounding=True, client_ip=None, **_):
        return VerificationV2(claim=claim, verdict=SUPPORTED, confidence="high", headline="It matches.")
    monkeypatch.setattr(ct, "verify", fake)
    got = await ct.check_text(PASSAGE)
    parts = got["passage"]["parts"]
    assert got["count"] >= 2 and got["passage"]["kind"] == "passage"
    assert "".join(p["text"] for p in parts) == PASSAGE                      # the words are never changed
    marked = [p for p in parts if "claim" in p]
    assert [p["claim"] for p in marked] == [e["index"] for e in got["claims"]]
    assert all(p["text"] == got["claims"][p["claim"]]["span"] and p["verdict"] == "supported" for p in marked)
    # One claim is its own card; a page is never marked.
    assert (await ct.check_text("Unemployment was 3.6% in June 2022."))["passage"] is None
    assert (await ct.check_text(PASSAGE, mode=ct.PAGE))["passage"] is None


def test_marks_that_overlap_or_fall_outside_are_left_out():
    text = "One two three four."
    got = charts.passage(text, [(0, 7, 0, "supported"), (4, 13, 1, "contradicted"), (14, 99, 2, "supported")])
    assert got["parts"] == [{"text": "One two", "claim": 0, "verdict": "supported"}, {"text": " three four."}]
    assert charts.passage(text, []) is None and charts.passage("x" * 7000, [(0, 3, 0, "supported")]) is None


def test_the_underlines_are_drawn_in_the_card_and_nowhere_else():
    """The passage shown is the card's own copy. Nothing in the extension can
    reach the page being read: no content script, no scripting, no host access."""
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text())
    assert sorted(manifest["permissions"]) == ["contextMenus", "sidePanel", "storage"]
    assert "content_scripts" not in manifest and "host_permissions" not in manifest
    for f in (ROOT / "extension").glob("*.js"):
        assert "chrome.scripting" not in f.read_text() and "executeScript" not in f.read_text(), f.name
    draw = JS[JS.index("function renderPassage"):JS.index("/** One official figure (a lookup)")]
    assert 'el("p", "mv-pass")' in draw and "u.dataset.verdict" in draw
    assert 'u.setAttribute("aria-label"' in draw and 'u.setAttribute("role", "button")' in draw
    assert ".mv-pass u {" in JS and "border-bottom: 3px solid var(--tone)" in JS


# ------------------------------------------------------------------ seats filling in

def test_seats_fill_in_once_and_never_for_reduced_motion():
    chart = JS[JS.index("function chamberChart"):JS.index("function rulerChart")]
    assert "DRAWN.has(id)" in chart and 'class", "mv-svg mv-fill"' in chart and "animationDelay" in chart
    assert "880 / Math.max(pos.length, 1)" in chart                         # under a second for 100 seats or 435
    # The end state is the chart's own attributes: the animation only holds a seat back until its turn.
    assert "@keyframes mv-seat-in { from { opacity: 0; } }" in JS
    assert ".mv-fill circle { animation: mv-seat-in 1ms steps(1, end) backwards; }" in JS
    assert "@media (prefers-reduced-motion: reduce) { .mv-fill circle { animation: none; } }" in JS
    assert 's.setAttribute("aria-label", `${c.title}. ${words.join(". ")}.`)' in chart


# ------------------------------------------------------------------ my senators

@pytest.mark.parametrize("q,whose", [
    ("how did my senators vote on the infrastructure bill", True),
    ("did my senators vote for the inflation reduction act", True),
    ("how did my state's two senators vote on the CHIPS act", True),
    ("how did texas senators vote on the infrastructure bill", False),
    ("how did my senators from Ohio vote on the chips act", False),         # the state is already there
    ("my senators are doing a great job", False),
])
def test_whose_senators(q, whose):
    assert votes.asks_whose_senators(q) is whose


async def test_my_senators_gets_the_record_and_is_asked_which_state(monkeypatch):
    """The Senate's vote is the answer so far; the card asks whose two seats to pick out."""
    from services import verify_v2
    senate = {"kind": "chamber", "chamber": "Senate", "seats": [], "pick": []}

    async def answered(whole, allow_grounding=True, client_ip=None, said_on=None):
        charts_ = [dict(senate, chamber="House")] if "house" in whole.lower() else [senate]
        return VerificationV2(claim=whole, verdict=NO_VERDICT, confidence="high", headline="The record.",
                              reason=NO_VALUE_IN_CLAIM, charts=charts_)

    async def nothing(*a, **k):
        return {}
    monkeypatch.setattr(verify_v2, "_verify_asked", answered)
    monkeypatch.setattr("services.depth.analyse", nothing)
    q = "how did my senators vote on the infrastructure bill"
    v = await verify(q)
    assert v.ask["kind"] == "state" and v.ask["query"] == q and v.headline == "The record."
    d = build_display(v)
    assert d["ask"]["query"] == q and "kept on this device only" in d["ask"]["label"]
    # A state already named, or no Senate roll call to pick seats on: nothing to ask.
    assert (await verify("how did Texas senators vote on the infrastructure bill")).ask is None
    assert (await verify("how did my senators vote on the house bill")).ask is None
    assert build_display(VerificationV2(claim="x", verdict=NO_VERDICT, confidence="low", headline="h"))["ask"] is None
    assert build_display(VerificationV2(claim="x", verdict=NO_VERDICT, confidence="low", headline="h",
                                        ask={"kind": "other", "query": "x"}))["ask"] is None


def test_the_state_is_kept_in_the_page_and_needs_no_permission():
    assert 'const STATE_KEY = "mirador_state";' in JS and "global.localStorage.setItem(STATE_KEY, name)" in JS
    for name in ("result-view.js", "panel.js"):
        src = (ROOT / "extension" / name).read_text()
        assert "chrome.storage.sync" not in src and "mirador_state" not in src.replace('const STATE_KEY = "mirador_state";', "")
    assert "chrome." not in re.sub(r"/\*.*?\*/|//[^\n]*", "", JS, flags=re.S)       # the renderer asks Chrome for nothing
    panel = (ROOT / "extension" / "panel.js").read_text()
    web = (ROOT / "backend" / "static" / "app.js").read_text()
    assert "View.personal(passage)" in panel and "View.personal(query)" in panel
    assert "V.personal(text)" in web and "remember(text)" in web             # the address keeps what was typed
    # Server and renderer read the same words.
    js = re.search(r"const MY_SENATORS = /(.+)/i;", JS).group(1)
    assert js == votes.MY_SENATORS.pattern.replace("’", "\\u2019")


@node
def test_a_remembered_state_goes_in_as_words():
    script = (
        "global.window = {};"
        f"require({json.dumps(str(VIEW))});"
        "const V = window.MiradorView, q = 'how did my senators vote on the infrastructure bill';"
        "const out = [V.personal(q)];"
        "let kept = 'Texas'; window.localStorage = { getItem: () => kept, setItem() {}, removeItem() {} };"
        "out.push(V.personal(q), V.personal('how did my senators from Ohio vote on it'), V.personal('did the senate pass it'));"
        "kept = 'Atlantis'; out.push(V.personal(q));"
        "window.localStorage = { getItem() { throw new Error('blocked'); } }; out.push(V.personal(q));"
        "console.log(JSON.stringify(out));"
    )
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    q = "how did my senators vote on the infrastructure bill"
    assert out[0] == {"text": q, "state": ""}                                 # nothing kept: sent as typed, and asked
    assert out[1] == {"text": "how did Texas senators vote on the infrastructure bill", "state": "Texas"}
    assert out[2]["state"] == "" and out[3] == {"text": "did the senate pass it", "state": ""}
    assert out[4]["state"] == "" and out[5]["state"] == ""                    # not a state; storage switched off
    assert votes.asks_whose_senators(out[1]["text"]) is False                 # and the service does not ask again


def test_the_picker_sits_where_the_choices_go():
    ask = JS[JS.index("function stateAsk"):JS.index("function displayOf")]
    assert 'el("div", "mv-choices")' in ask and "label.htmlFor = select.id" in ask
    assert "setMyState(select.value);" in ask and "opts.onChoose(ask.query);" in ask
    assert "const whose = stateAsk(d.ask, opts);" in JS
    assert "fetch(" not in JS and "XMLHttpRequest" not in JS                 # the renderer requests nothing
