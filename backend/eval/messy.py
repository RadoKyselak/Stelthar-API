"""How the engine does on what people actually type (eval/messy_queries.jsonl).

The grid (eval/grid.py) proves clean sentences are read right. This measures
the other half: questions, chat, typos, vague words, things with no answer.
Each query is routed the way the extension routes it (a check or a lookup)
and run on agency data alone: no model, no search, no spend.

    python -m eval.messy            # writes eval/results/messy.json
    python -m eval.messy --holdout  # queries the engine was never tuned on
    python -m eval.messy --old      # routed as extension 2.3.0 did

A query passes when it gets the kind of answer its words ask for: the right
verdict where the fact is fixed, any verdict where it moves with the data,
the figure or record where nothing is claimed, a list to pick from where the
words fit several records, and a refusal where no official record answers.
"""
import argparse
import asyncio
import json
import os
import pathlib
import re
import sys
import time
from collections import Counter

HERE = pathlib.Path(__file__).parent
QUERIES = HERE / "messy_queries.jsonl"
# Test runs read BLS series from FRED, so they never use up the day's BLS requests that
# the live service needs. Set BLS_VIA_MIRROR= (empty) to measure against BLS itself.
os.environ.setdefault("BLS_VIA_MIRROR", "1")

OUT = HERE / "results" / "messy.json"
_VERB_OLD = (r"is|isn['’]t|was|wasn['’]t|are|aren['’]t|were|weren['’]t|has|hasn['’]t|have|had|will|"
             r"won['’]t|can|can['’]t|cause[sd]?|won|lost|rose|fell|grew|recalled|banned|approved|signed|passed")
_VERB_NEW = r"did|didn['’]?t|does|doesn['’]?t|do|don['’]?t|" + _VERB_OLD


def intent_of(text: str, old: bool = False) -> str:
    """extension/result-view.js intentOf(), in Python."""
    s = " ".join(str(text or "").split())
    t = re.sub(r"\bq[1-4]\b", " ", re.sub(r"\b(19|20)\d{2}\b", " ", s), flags=re.I)
    if re.search(r"\d", t):
        return "check"
    if re.match(r"^(what|how|which|when|where|who|whats|what['’]s)\b", s, re.I):
        return "find"
    if s.endswith("?") or re.search(rf"\b({_VERB_OLD if old else _VERB_NEW})\b", s, re.I):
        return "check"
    return "check" if len(s.split()) >= 8 else "find"


async def ask(q: str, old: bool) -> dict:
    from services.check_text import check_text
    from services.lookup import lookup
    if intent_of(q, old) == "find":
        r = await lookup(q, deep=True)
        check = getattr(r, "check", None)
        if check:
            d = check["display"]
            return {"route": "find", "label": d["verdict"]["label"], "text": d.get("summary") or "",
                    "choices": len(d.get("choices") or []), "chart": "+".join(c.get("kind", "") for c in d.get("charts") or []) or None}
        label = "Official figure" if r.ok else "Can't verify"
        if r.ok and r.label == "Claim check":
            label = r.value or label
        return {"route": "find", "label": label, "text": f"{r.headline or ''} {r.note or ''}", "choices": 0, "chart": None}
    r = await check_text(q, free_only=True)
    if not r["claims"]:
        return {"route": "check", "label": "Can't verify", "text": "", "choices": 0, "chart": None}
    d = r["claims"][0]["result"]["display"]
    figure = bool(d.get("comparisons")) and d["verdict"]["key"] == "no-verdict"
    label = d["verdict"]["label"]
    if old and figure and label == "Can't verify":
        label = "Official figure"       # 2.3.0 showed the figure under "Can't verify"
    return {"route": "check", "label": label, "text": d.get("summary") or "",
            "choices": len(d.get("choices") or []), "chart": "+".join(c.get("kind", "") for c in d.get("charts") or []) or None}


def passes(want: dict, got: dict) -> bool:
    label, kind = got["label"], want["want"]
    verdicts = ("Supported", "Contradicted", "Mostly accurate", "Misleading", "Accurate when published")
    if kind == "verdict":
        return label == want["is"] or (want["is"] == "Supported" and label == "Accurate when published")
    if kind == "answered":
        return label in verdicts or label in ("Official figure", "Official record")
    if kind == "figure":
        return label in ("Official figure", "Official record") and want.get("has", "").lower() in got["text"].lower()
    if kind == "choices":
        return got["choices"] > 0
    return label in ("Can't verify", "Couldn't check") and not got["choices"]


async def main(old: bool, path: pathlib.Path = QUERIES) -> dict:
    wants = [json.loads(line) for line in path.read_text().splitlines() if line.strip() and not line.startswith("#")]
    rows, started = [], time.monotonic()
    for w in wants:
        try:
            got = await asyncio.wait_for(ask(w["q"], old), 120)
        except Exception as e:  # noqa: BLE001
            got = {"route": "?", "label": f"ERROR {type(e).__name__}", "text": "", "choices": 0, "chart": None}
        rows.append({**w, **got, "ok": passes(w, got)})
    by = Counter(r["want"] for r in rows)
    good = Counter(r["want"] for r in rows if r["ok"])
    out = {"queries": len(rows), "passed": sum(r["ok"] for r in rows),
           "by_kind": {k: [good[k], by[k]] for k in by}, "seconds": round(time.monotonic() - started, 1),
           "charts": sum(1 for r in rows if r["chart"]), "rows": rows}
    if not old:
        OUT.parent.mkdir(exist_ok=True)
        (OUT if path == QUERIES else OUT.with_name("messy_holdout.json")).write_text(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", action="store_true", help="route as extension 2.3.0 did")
    ap.add_argument("--holdout", action="store_true", help="the held-out queries (messy_holdout.jsonl)")
    a = ap.parse_args()
    if str(pathlib.Path.cwd()) not in sys.path:
        sys.path.insert(0, str(pathlib.Path.cwd()))
    s = asyncio.run(main(a.old, HERE / "messy_holdout.jsonl" if a.holdout else QUERIES))
    for r in s["rows"]:
        if not r["ok"]:
            print(f"MISS  {r['q'][:58]:58} want {r['want']:8} {r.get('is', r.get('has', '')):14} got {r['label']:16} {r['text'][:60]}")
    print(f"\n{s['passed']}/{s['queries']} = {100 * s['passed'] / s['queries']:.0f}%   {s['by_kind']}   "
          f"charts on {s['charts']} answers   {s['seconds']}s")
