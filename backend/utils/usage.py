"""How many checks the service has made: counts by day and kind, nothing else.

There was no way to say how many claims had been checked. The only counters
were the spend guard's, which count paid AI calls, expire in two days, and
live in each server instance's memory unless a shared store is connected.
Runtime logs on the hosting plan are kept for an hour.

So each finished check adds one to two counters in the same store the spend
guard uses: one for its day, kept 400 days, and one running total. A key
names a kind of check and nothing about it:

    claim            one claim, through /v2/verify, /verify or /v1/verify
    passage          a pasted or highlighted passage, through /v2/check
    page             a page checked by its link
    claims           the claims inside passages and pages, one per claim
    verdict:<key>    how each claim came out (supported, contradicted, ...)
    lookup           a figure looked up
    share            a shared check's page opened
    tap:claim        a shared claim opened in a web browser (not by a preview's fetcher)
    tap:<card>       a link to the site opened in a web browser, by the picture it carried
    mcp:<tool>       an assistant's tool call
    ai_calls, ai_spend_micro   paid model calls and their cost in millionths of a dollar

Each check is also counted by where it came from, as a country and a kind of
client, so traffic from one place can be told apart as people or scripts:

    where:<CC>:extension   from the Chrome extension (its Origin is chrome-extension://)
    where:<CC>:browser     from a web browser (the web app, a shared page)
    where:<CC>:other       anything else: a script, a scraper, an assistant's tool call

The country is the two letters Vercel's edge derives from the address
(x-vercel-ip-country); the address itself is never read here. A VPN user is
counted where the VPN exits, so a country's share can be a VPN's, not its people's.

No claim's text, no address, no visitor is recorded. Counting never fails a
request: a store that cannot be reached loses the count, not the answer.

The counts are reliable only with the shared store (Upstash Redis, through
UPSTASH_REDIS_REST_URL/TOKEN or Vercel's KV_REST_API_URL/TOKEN). Without it
each instance counts alone and forgets when it stops; the report says so.
"""
import re
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Iterable, List

from config import logger

_KEEP_DAYS = 400 * 24 * 3600
_FOREVER = 10 * 365 * 24 * 3600
KINDS = ("claim", "passage", "page", "claims", "lookup", "share", "ai_calls", "ai_spend_micro")
VERDICT_KEYS = ("supported", "mostly-accurate", "contradicted", "misleading", "no-verdict", "unavailable")
CARDS = ("capitol", "whitehouse", "lincoln", "hello", "camera", "gumball")    # services/share_cards.py
MCP_TOOLS = ("check_text", "check_page", "check_claim", "find_figure")


def _day(d: date = None) -> str:
    return (d or datetime.now(timezone.utc).date()).isoformat()


async def count(kind: str, n: int = 1) -> None:
    """Add `n` to today's count and the running total for `kind`. Never raises."""
    if n <= 0:
        return
    from utils import spend_guard
    try:
        store = spend_guard.get_store()
        await store.incr(f"use:{_day()}:{kind}", n, ttl=_KEEP_DAYS)
        await store.incr(f"use:all:{kind}", n, ttl=_FOREVER)
    except Exception as e:  # noqa: BLE001 — a count is never worth a failed answer
        logger.debug("Usage count for %s lost: %s", kind, e)


async def count_verdicts(keys: Iterable[str]) -> None:
    tally: Dict[str, int] = {}
    for k in keys:
        k = k if k in VERDICT_KEYS else "no-verdict"
        tally[k] = tally.get(k, 0) + 1
    for k, n in tally.items():
        await count(f"verdict:{k}", n)


_CC = re.compile(r"^[A-Z]{2}$")


def where(request) -> str:
    """"RO:extension": the caller's country and kind of client, nothing else."""
    h = getattr(request, "headers", None) or {}
    cc = (h.get("x-vercel-ip-country") or "").strip().upper()
    cc = cc if _CC.match(cc) else "XX"            # XX: unknown (local runs, missing header)
    origin = (h.get("origin") or "").lower()
    agent = h.get("user-agent") or ""
    if origin.startswith("chrome-extension://"):
        client = "extension"
    elif agent.startswith("Mozilla/") and _BOT.search(agent) is None:
        client = "browser"
    else:
        client = "other"
    return f"{cc}:{client}"


_BOT = re.compile(r"bot|crawl|spider|slurp|facebookexternalhit|preview|embed|headless|python|curl|wget|httpx|axios|node-fetch|go-http", re.I)


async def count_tap(request, card: str) -> None:
    """A shared link opened by a person: `card` is "claim" or one of CARDS.

    Apps fetch a link to draw its preview; those are not taps, so only a web
    browser's request counts. Like every count, it holds nothing else."""
    if getattr(request, "method", "") != "GET" or (card != "claim" and card not in CARDS):
        return
    if where(request).endswith(":browser"):
        await count(f"tap:{card}")


async def count_where(request) -> None:
    """One check from this country and kind of client. Never raises."""
    from utils import spend_guard
    try:
        field = where(request)
        store = spend_guard.get_store()
        await store.hincr(f"use:{_day()}:where", field, 1, ttl=_KEEP_DAYS)
        await store.hincr("use:all:where", field, 1, ttl=_FOREVER)
    except Exception as e:  # noqa: BLE001
        logger.debug("Where count lost: %s", e)


def _by_country(fields: Dict[str, int]) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    for field, n in fields.items():
        cc, _, client = field.partition(":")
        row = out.setdefault(cc, {"total": 0})
        row[client] = row.get(client, 0) + n
        row["total"] += n
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["total"]))


def _all_kinds() -> List[str]:
    return (list(KINDS) + [f"verdict:{k}" for k in VERDICT_KEYS] + [f"mcp:{t}" for t in MCP_TOOLS]
            + [f"tap:{c}" for c in ("claim",) + CARDS])


async def report(days: int = 30) -> Dict[str, object]:
    """Counts for the last `days` days and since counting began."""
    from utils import spend_guard
    store = spend_guard.get_store()
    kinds = _all_kinds()
    today = datetime.now(timezone.utc).date()
    out: Dict[str, object] = {
        "store": store.kind,
        "reliable": store.kind.startswith("redis"),
        "note": ("" if store.kind.startswith("redis") else
                 "No shared store is connected: these are one server instance's counts since it started, "
                 "not the service's. Connect Upstash Redis in Vercel for real totals."),
    }
    try:
        totals = {k: await store.get(f"use:all:{k}") for k in kinds}
        by_day = []
        for i in range(days):
            d = _day(today - timedelta(days=i))
            row = {k: await store.get(f"use:{d}:{k}") for k in kinds}
            row = {k: v for k, v in row.items() if v}
            if row:
                by_day.append({"day": d, **row})
    except Exception as e:  # noqa: BLE001
        out["error"] = f"the store could not be read: {type(e).__name__}"
        return out
    totals = {k: v for k, v in totals.items() if v}
    if "ai_spend_micro" in totals:
        totals["ai_spend_usd"] = round(totals.pop("ai_spend_micro") / 1e6, 4)
    for row in by_day:
        if "ai_spend_micro" in row:
            row["ai_spend_usd"] = round(row.pop("ai_spend_micro") / 1e6, 4)
    out["totals"] = totals
    out["by_day"] = by_day
    try:
        window: Dict[str, int] = {}
        for i in range(days):
            for f, n in (await store.hgetall(f"use:{_day(today - timedelta(days=i))}:where")).items():
                window[f] = window.get(f, 0) + n
        out["countries"] = {"window": _by_country(window), "all_time": _by_country(await store.hgetall("use:all:where")),
                            "note": "Checks by the country Vercel derives from each request (a VPN counts where it "
                                    "exits) and by client: extension, browser or other (scripts and tools)."}
    except Exception as e:  # noqa: BLE001
        out["countries"] = {"error": f"the store could not be read: {type(e).__name__}"}
    out["claims_checked"] = totals.get("claim", 0) + totals.get("claims", 0)
    return out
