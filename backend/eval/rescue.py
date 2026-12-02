"""Is a decline ever a dead end? (services/journey.py)

Every line the free engine cannot answer should offer something it can. This
takes the questions other people wrote (the independent sets, and the real
fact-checked claims when that local file is present), keeps the ones that get
no answer, and runs each suggestion offered with them: a suggestion counts
only if it does get an answer.

    python -m eval.rescue        # writes eval/results/rescue.json
"""
import asyncio
import json
import os
import pathlib

os.environ.setdefault("BLS_VIA_MIRROR", "1")
HERE = pathlib.Path(__file__).parent
OUT = HERE / "results" / "rescue.json"
_GENERIC = {"is inflation going down", "is unemployment high", "national debt"}


def _lines():
    for name, key in (("independent_blind.jsonl", "q"), ("independent_blind_2.jsonl", "q"),
                      ("local/real_claims.jsonl", "claim"), ("local/real_claims_2.jsonl", "claim")):
        path = HERE / name
        if path.exists():
            for line in path.read_text().splitlines():
                if line.strip().startswith("{"):
                    row = json.loads(line)
                    if row.get("want") != "none":           # a line that should be declined needs no rescue
                        yield row[key]


async def _declined(q: str):
    """(was it declined, the next steps offered), routed the way the extension routes it."""
    from eval.messy import intent_of
    from services.check_text import check_text
    from services.lookup import lookup, to_response_dict
    if intent_of(q) == "find":
        d = to_response_dict(await lookup(q, deep=True))
        tries = [{"label": x.get("label") or "", "query": x["example"]} for x in d.get("suggestions") or [] if x.get("example")]
        return (not d["ok"] and not d.get("check")), tries[:3]          # the three the "Try:" line shows
    r = await check_text(q, free_only=True)
    if not r["claims"]:
        return True, r.get("next") or []
    res = r["claims"][0]["result"]
    figure = bool(res["display"].get("comparisons"))
    return (res["display"]["verdict"]["key"] == "no-verdict" and not figure and not res.get("evidence")), res.get("next") or []


async def main() -> dict:
    from eval.messy import ask
    declined = specific = offered = working = 0
    dead, broken = [], []
    for q in _lines():
        no_answer, nexts = await _declined(q)
        if not no_answer:
            continue
        declined += 1
        mine = [n for n in nexts if n["query"] not in _GENERIC]
        specific += bool(mine)
        if not mine:
            dead.append(q)
        for n in mine:
            offered += 1
            got = await ask(n["query"], False)
            ok = got["label"] not in ("Can't verify", "Couldn't check") and not got["label"].startswith("ERROR")
            working += ok
            if not ok:
                broken.append({"for": q, "offered": n["query"], "got": got["label"]})
    out = {"declined": declined, "with_a_specific_next_step": specific, "suggestions": offered,
           "suggestions_that_answer": working, "broken": broken, "nothing_specific_for": dead}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    s = asyncio.run(main())
    for b in s["broken"][:15]:
        print(f"BROKEN  {b['offered'][:60]:60} ({b['got']}) for: {b['for'][:60]}")
    print(f"\n{s['declined']} lines got no answer | {s['with_a_specific_next_step']} of them offer a specific next step | "
          f"{s['suggestions_that_answer']} of {s['suggestions']} suggestions answer")
    for q in s["nothing_specific_for"][:14]:
        print("   nothing specific for:", q[:100])
