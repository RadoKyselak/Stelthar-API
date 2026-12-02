"""Questions written by someone who had not seen this code.

Two sets, each written by a separate agent given only a description of what
the service covers, each with the answer its author checked on the web. Half
of each (by a hash of the question) was used to find and fix faults; the
other half was scored once, unseen.

    independent_blind.jsonl     90 questions, 1 Dec 2026
                     before    after
        seen half    33/48     43/48
        unseen half  26/42     30/42

    independent_blind_2.jsonl   100 questions, 1 Dec 2026 (after the first set's fixes)
                     before    after
        seen half    29/51     45/51
        unseen half  28/49     29/49

The second unseen half is the number to believe: fixes found on one half
barely carry to the other. Both sets are regression sets now; for a fresh
measure, have new questions written the same way.

    python -m eval.independent              # the first set, all 90
    python -m eval.independent 2            # the second set
    python -m eval.independent 2 unseen     # its half that was scored once
"""
import asyncio, hashlib, json, pathlib, sys
from collections import Counter
from eval.messy import ask

HERE = pathlib.Path(__file__).parent
args = sys.argv[1:]
name = "independent_blind_2.jsonl" if "2" in args else "independent_blind.jsonl"
rows = [json.loads(l) for l in (HERE / name).read_text().splitlines() if l.strip().startswith("{")]
which = next((a for a in args if a in ("seen", "unseen")), "")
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
