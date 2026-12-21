"""Official releases pasted as a reader would paste them.

The agencies' own words are an answer key nobody here wrote: a claim from a
release that comes back Contradicted is a bug to explain (or a revision), and
one that comes back Can't verify is coverage still missing. Free data only,
no model call.

    python -m eval.releases [--set dev|holdout] [--dated]
"""
import argparse
import asyncio
import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from services.check_text import check_text

HERE = Path(__file__).parent
# The first figure of a sentence, moved well past rounding: "8.6 percent" to
# "11.6 percent". The same sentence, now false.
_FIGURE = re.compile(r"(?<![\w.,/-])(\d{1,3}(?:,\d{3})+|\d+\.\d+)(?![\d,]*\d)")


def falsify(claim: str) -> list:
    """The claim once per figure it states, with that figure made false."""
    return [_wrong(claim, m) for m in _FIGURE.finditer(claim)]


def _wrong(claim: str, m) -> str:
    raw = m.group(1)
    if "," in raw:
        wrong = f"{int(int(raw.replace(',', '')) * 1.2):,}"
    else:
        places = len(raw.split(".")[1])
        wrong = f"{float(raw) * 1.2 + 1:.{places}f}"
    return claim[:m.start()] + wrong + claim[m.end():]


async def mutate(which: str):
    """Every answered claim with one figure falsified, the year written in.
    None of them may come back Supported."""
    from services.verify_v2 import verify
    items = [json.loads(line) for line in (HERE / "releases.jsonl").read_text().splitlines() if line.strip()]
    tally, bad = Counter(), []
    for item in (i for i in items if i["set"] == which):
        kwargs = {"as_of": date.fromisoformat(item["as_of"])}
        for e in (await check_text(item["text"], free_only=True, **kwargs))["claims"]:
            if e["result"]["verdict"] != "Supported":
                continue
            for wrong in falsify(e["claim"]):
                wrong = re.sub(r"\bin (January|February|March|April|May|June|July|August|September|October|November|"
                               r"December)\b(?! \d{4})", r"in \1 2026", wrong, count=1)
                v = await verify(wrong, allow_grounding=False)
                tally[v.verdict] += 1
                if v.verdict == "Supported":
                    bad.append((item["id"], wrong, v.headline))
    return tally, bad


async def run(which: str, dated: bool):
    items = [json.loads(line) for line in (HERE / "releases.jsonl").read_text().splitlines() if line.strip()]
    items = [i for i in items if i["set"] == which]
    tally, rows = Counter(), []
    for item in items:
        kwargs = {"as_of": date.fromisoformat(item["as_of"])} if dated else {}
        out = await check_text(item["text"], free_only=True, **kwargs)
        for e in out["claims"]:
            r = e["result"]
            tally[r["verdict"]] += 1
            rows.append((item["id"], r["verdict"], r.get("reason") or "", e["claim"], r.get("headline") or ""))
    return tally, rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--set", default="dev")
    p.add_argument("--dated", action="store_true", help="tell the checker the release date")
    p.add_argument("--mutate", action="store_true", help="falsify a figure in each answered claim")
    a = p.parse_args()
    if a.mutate:
        tally, bad = asyncio.run(mutate(a.set))
        for ident, claim, headline in bad:
            print(f"WRONGLY SUPPORTED [{ident}] {claim[:150]}\n    {headline[:150]}")
        print("falsified:", sum(tally.values()), dict(tally))
        return
    tally, rows = asyncio.run(run(a.set, a.dated))
    for ident, verdict, reason, claim, headline in rows:
        print(f"{verdict[:12]:12} [{ident}] {claim[:120]}")
        if verdict != "Supported":
            print(f"{'':12}   {reason} | {headline[:190]}")
    print(dict(tally), "claims:", sum(tally.values()))


if __name__ == "__main__":
    sys.exit(main())
