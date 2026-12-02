"""Are the repairs sound? (services/depth.py)

A repair is "the closest statement the record does support", offered as the
first "Keep going" button under a claim that failed. It is only worth offering if it is true by this service's
own standard, so each one is put through the whole check as a user would type
it, and must come back Supported.

    python -m eval.repairs        # writes eval/results/repairs.json

Claims are made wrong on purpose (the official figure plus a third, or three
points for a small rate) for each measure, year and form below.
"""
import asyncio
import json
import os
import pathlib

os.environ.setdefault("BLS_VIA_MIRROR", "1")
OUT = pathlib.Path(__file__).parent / "results" / "repairs.json"
SUBJECTS = [("The unemployment rate", "%"), ("The unemployment rate in Texas", "%"), ("The unemployment rate in Ohio", "%"),
            ("Inflation", "%"), ("Core inflation", "%"), ("Gas", "$"), ("A dozen eggs", "$"), ("A gallon of milk", "$"),
            ("Average hourly earnings", "$")]
YEARS = (2016, 2019, 2021, 2022, 2023, 2024)
GOOD = ("Supported", "Accurate when published", "Supported, with a catch")


async def main() -> dict:
    from services.verify_v2 import to_response_dict, verify
    rows, offered, sound, with_stress = [], 0, 0, 0
    claims = []
    for subject, unit in SUBJECTS:
        for y in YEARS:
            for wrong in ((7.3, 11.0) if unit == "%" else (9.75, 1.15)):
                value = f"{wrong}%" if unit == "%" else f"${wrong}"
                verb = "cost" if unit == "$" and "earnings" not in subject else "was"
                if "earnings" in subject:
                    verb = "were"
                claims.append(f"{subject} {verb} {value} in {y}.")
        claims.append(f"{subject} {'is' if 'earnings' not in subject else 'are'} "
                      f"{'17.5%' if unit == '%' else '$19.75'}.")
    for claim in claims:
        v = await verify(claim, allow_grounding=False)
        with_stress += any(c.startswith("Read another way") for c in v.caveats)
        for r in [n for n in v.next if n.get("kind") == "repair"]:
            offered += 1
            again = to_response_dict(await verify(r["query"], allow_grounding=False))
            label = again["display"]["verdict"]["label"]
            ok = label in GOOD
            sound += ok
            if not ok:
                rows.append({"claim": claim, "repair": r["query"], "got": label, "summary": again["display"]["summary"]})
    out = {"claims": len(claims), "with_reading_note": with_stress, "repairs_offered": offered, "repairs_sound": sound,
           "unsound": rows}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    s = asyncio.run(main())
    for r in s["unsound"][:20]:
        print(f"UNSOUND  {r['claim'][:44]:44} -> {r['repair'][:58]:58} got {r['got']}: {r['summary'][:70]}")
    print(f"\n{s['claims']} wrong claims | a reading note on {s['with_reading_note']} | "
          f"repairs offered {s['repairs_offered']}, sound {s['repairs_sound']}")
