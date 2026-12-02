"""Congress.gov: the Library of Congress's record of every federal bill, read
from api.congress.gov (v3).

  bill/{congress}/{type}/{number}            title, sponsor, latest action, laws
  bill/{congress}/{type}/{number}/actions    every action, with roll-call votes
  bill/{congress}/{type}/{number}/titles     short and popular titles
  bill/{congress}/{type}/{number}/cosponsors

Types: hr, s, hjres, sjres, hconres, sconres, hres, sres. Bill numbers
restart each Congress, so a bill is always (congress, type, number).

Any api.data.gov key works: CONGRESS_API_KEY, else DATA_GOV_API_KEY (5,000
requests an hour). It is sent as a header, which keeps it out of URLs and
logs. Congress.gov has no title search; names are found elsewhere.
"""
from typing import Any, Dict, List, Optional

import httpx

import config
from config import logger
from evidence.cache import cached
from evidence.sources import SourceUnavailable

_HOUR = 3600
_TYPES = ("hr", "s", "hjres", "sjres", "hconres", "sconres", "hres", "sres")


def _key() -> str:
    return config.CONGRESS_API_KEY or config.DATA_GOV_API_KEY or "DEMO_KEY"


async def _get(path: str, **params) -> Optional[Dict[str, Any]]:
    """The JSON at `path`, or None when Congress.gov has no such record."""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(25.0, connect=5.0)) as c:
            r = await c.get(f"{config.CONGRESS_API_BASE}/{path}",
                            params={"format": "json", **params}, headers={"X-Api-Key": _key()})
    except httpx.HTTPError as e:
        raise SourceUnavailable("Congress.gov", f"request failed: {type(e).__name__} {e}") from e
    if r.status_code == 404:
        return None
    if r.status_code == 429:
        raise SourceUnavailable("Congress.gov", "rate limit reached (set CONGRESS_API_KEY)")
    if r.status_code >= 400:
        raise SourceUnavailable("Congress.gov", f"HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError:
        return None


async def _read(path: str, ttl: int, **params) -> Optional[Dict[str, Any]]:
    async def load():
        return await _get(path, **params)
    try:
        return await cached("congress", f"{path}|{sorted(params.items())}", ttl, load)
    except SourceUnavailable:
        raise
    except Exception:  # noqa: BLE001 — an odd payload is "not found", not a crash
        logger.exception("Congress.gov %s failed", path)
        return None


def _path(congress: int, kind: str, number: int) -> str:
    if kind not in _TYPES:
        raise ValueError(kind)
    return f"bill/{int(congress)}/{kind}/{int(number)}"


async def bill(congress: int, kind: str, number: int) -> Optional[Dict[str, Any]]:
    """The bill record, or None if that Congress has no such bill."""
    d = await _read(_path(congress, kind, number), 6 * _HOUR)
    return (d or {}).get("bill") or None


async def actions(congress: int, kind: str, number: int) -> List[Dict[str, Any]]:
    """Every action on the bill, newest first."""
    d = await _read(_path(congress, kind, number) + "/actions", 6 * _HOUR, limit=250)
    return list((d or {}).get("actions") or [])


async def titles(congress: int, kind: str, number: int) -> List[Dict[str, str]]:
    """Every title: {"titleType": "Popular Title" | "Short Title(s) as Enacted" | ..., "title": ...}."""
    d = await _read(_path(congress, kind, number) + "/titles", 7 * 24 * _HOUR, limit=250)
    return [{"titleType": t.get("titleType") or "", "title": t.get("title") or ""}
            for t in (d or {}).get("titles") or []]


async def cosponsors(congress: int, kind: str, number: int) -> List[Dict[str, Any]]:
    d = await _read(_path(congress, kind, number) + "/cosponsors", 6 * _HOUR, limit=250)
    return list((d or {}).get("cosponsors") or [])


async def house_votes_newest(congress: int, session: int, n: int = 20) -> List[Dict[str, Any]]:
    """The House's newest recorded votes in a session, newest first:
    {"number", "date", "result", "legislation", "url"} (url: the Clerk's XML).
    The Clerk publishes no list a program can read; Congress.gov does."""
    path = f"house-vote/{congress}/{session}"
    head = await _read(path, 600, limit=1)
    count = int(((head or {}).get("pagination") or {}).get("count") or 0)
    if not count:
        return []
    page = await _read(path, 600, limit=n, offset=max(0, count - n))
    out = []
    for v in (page or {}).get("houseRollCallVotes") or []:
        if not v.get("sourceDataURL"):
            continue
        out.append({"number": int(v.get("rollCallNumber") or 0), "date": (v.get("startDate") or "")[:10],
                    "time": (v.get("startDate") or "")[11:16], "result": v.get("result") or "",
                    "legislation": " ".join(x for x in (v.get("legislationType"), v.get("legislationNumber")) if x),
                    "url": v["sourceDataURL"].replace("http://", "https://")})
    return sorted(out, key=lambda x: (x["date"], x["number"]), reverse=True)


async def house_votes_all(congress: int, session: int) -> List[Dict[str, Any]]:
    """Every House recorded vote in a session (Congress.gov's list): number and the bill it was on."""
    path = f"house-vote/{congress}/{session}"
    out, offset = [], 0
    while offset < 2000:
        page = await _read(path, 3 * _HOUR, limit=250, offset=offset)
        rows = (page or {}).get("houseRollCallVotes") or []
        out += [{"number": int(v.get("rollCallNumber") or 0), "legislation_type": v.get("legislationType") or "",
                 "legislation_number": v.get("legislationNumber") or ""} for v in rows]
        if len(rows) < 250:
            break
        offset += 250
    return out


async def law_count(congress: int) -> Optional[int]:
    """How many public laws a Congress enacted, as Congress.gov lists them."""
    d = await _read(f"law/{congress}/pub", _HOUR, limit=1)
    n = ((d or {}).get("pagination") or {}).get("count")
    return n if isinstance(n, int) else None
