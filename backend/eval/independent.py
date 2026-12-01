"""Questions written by someone who had not seen this code (eval/independent_blind.jsonl).

Ninety things people might type, each with the answer its author checked on
the web. Written 2026-12-01 by a separate agent given only a description of
what the service covers. Half (by a hash of the question) was used to find
and fix faults that day; the other half was scored once, unseen:

                 before    after
    seen half    33/48     43/48
    unseen half  26/42     30/42

So it is no longer blind. Use it as a regression set; for a fresh measure,
have new questions written the same way.

    python -m eval.independent            # all 90
    python -m eval.independent unseen     # the half that was scored once
"""
import asyncio, hashlib, json, pathlib, sys
from collections import Counter
from eval.messy import ask

HERE = pathlib.Path(__file__).parent
rows = [json.loads(l) for l in (HERE / "independent_blind.jsonl").read_text().splitlines() if l.strip().startswith("{")]
which = sys.argv[1] if len(sys.argv) > 1 else ""
if which in ("seen", "unseen"):
    rows = [r for r in rows if (int(hashlib.sha256(r["q"].encode()).hexdigest(), 16) % 2 == 0) == (which == "seen")]
quiet = False
V = ("Supported", "Contradicted", "Mostly accurate", "Misleading", "Accurate when published", "Supported, with a catch")
SHOWN = ("Official figure", "Official record", "Which one?")
def grade(w, g):
    lab, text, kind = g["label"], g["text"], w["want"]
    declined = lab in ("Can't verify", "Couldn't check") or lab.startswith("ERROR")
    if kind == "verdict":
        if lab == w["is"] or (w["is"] == "Supported" and lab in ("Accurate when published", "Supported, with a catch")): return "right"
        if lab in V: return "WRONG"
        return "no yes/no" if lab in SHOWN else "declined"
    if kind == "figure":
        if declined: return "declined"
        return "right" if all(h.lower() in text.lower() for h in w.get("has") or []) else "figure, key words missing"
    if kind == "answered": return "declined" if declined else "right"
    if declined: return "right"
    return "WRONG" if lab in V else "answered, should decline"
async def main():
    out = []
    for w in rows:
        try: g = await asyncio.wait_for(ask(w["q"], False), 90)
        except Exception as e: g = {"label": f"ERROR {type(e).__name__}", "text": "", "chart": None}
        out.append({**w, **g, "grade": grade(w, g)})
    (HERE / "results").mkdir(exist_ok=True)
    json.dump(out, open(HERE / "results" / "independent.json", "w"), indent=1)
    c = Counter(r["grade"] for r in out)
    print(f"{len(out)} scored: {c['right']} right ({100*c['right']/len(out):.0f}%) | {dict(c)}")
    if quiet: return
    for r in out:
        if r["grade"] != "right":
            print(f"{r['grade']:26} {r['q'][:60]:60} | want {str(r.get('is') or r.get('has') or r['want'])[:22]:22} | got {r['label'][:16]:16} {r['text'][:110]}\n{'':26} fact: {r.get('fact','')[:150]}")
asyncio.run(main())
