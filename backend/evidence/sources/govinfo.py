"""GovInfo: the texts of every bill since 1993, searchable by title.

Congress.gov's own API has no search by name, so finding "the bill letting
9/11 families sue Saudi Arabia, the Justice Against Sponsors of Terrorism
Act" meant reading hundreds of titles one by one. GovInfo answers it in one
request. The same api.data.gov key works.

A name is matched whole, never loosely, and one name is often introduced in
several Congresses. The one meant is the one that went furthest: enrolled
(passed by both chambers), else passed by one. Among bills that were only
introduced nothing is chosen.
"""
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx

import config
from evidence.cache import cached
from evidence.sources import SourceUnavailable

_URL = "https://api.govinfo.gov/search"
_WEEK = 7 * 24 * 3600
_PACKAGE = re.compile(r"BILLS-(\d{2,3})(hr|s|hjres|sjres)(\d+)([a-z]+)", re.I)
# Text versions, by how far the bill had got: enrolled; passed or received by
# the other chamber; anything earlier.
_PASSED = ("eh", "es", "eah", "eas", "rds", "rfs", "rdh", "rfh", "pcs", "cph", "cps", "pp")


def _key() -> str:
    return config.CONGRESS_API_KEY or config.DATA_GOV_API_KEY or "DEMO_KEY"


def _plain(title: str) -> str:
    t = re.sub(r"[^a-z0-9 ]", " ", re.sub(r"['’]", "", (title or "").lower()))
    t = re.sub(r"\bof (?:19|20)\d\d\b", " ", t)
    return " ".join(w for w in t.split() if w != "the")


async def _search(name: str) -> List[Dict[str, Any]]:
    quoted = re.sub(r'["\\]', " ", name).strip()
    body = {"query": f'collection:(BILLS) and title:("{quoted}")', "pageSize": 40, "offsetMark": "*",
            "sorts": [{"field": "relevancy", "sortOrder": "DESC"}]}

    async def load():
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as c:
                r = await c.post(_URL, json=body, headers={"X-Api-Key": _key()})
        except httpx.HTTPError as e:
            raise SourceUnavailable("GovInfo", f"request failed: {type(e).__name__} {e}") from e
        if r.status_code >= 400:
            raise SourceUnavailable("GovInfo", f"HTTP {r.status_code}")
        try:
            rows = r.json().get("results") or []
        except ValueError:
            return []
        return [{"packageId": x.get("packageId"), "title": x.get("title")} for x in rows]
    return await cached("govinfo", _plain(name), _WEEK, load) or []


async def bill_named(name: str, congress: Optional[int] = None) -> Optional[Tuple[int, str, int, str]]:
    """(Congress, kind, number, title) of the one bill with this name that a
    chamber passed, or None when there is none or more than one fits equally."""
    want = _plain(name)
    if len(want.split()) < 2:
        return None
    best: Dict[Tuple[int, str, int], Tuple[int, str]] = {}
    for x in await _search(name):
        m = _PACKAGE.fullmatch(str(x.get("packageId") or ""))
        title = _plain(x.get("title"))
        # "William M. (Mac) Thornberry National Defense Authorization Act for
        # Fiscal Year 2021": a long name with its year may carry an honoree's.
        if not m or not (title == want or (len(want.split()) >= 6 and re.search(r"\d{4}$", want)
                                           and title.endswith(" " + want))):
            continue
        cong, kind, number, version = int(m.group(1)), m.group(2).lower(), int(m.group(3)), m.group(4).lower()
        if congress and cong != congress:
            continue
        stage = 2 if version == "enr" else 1 if version in _PASSED else 0
        key = (cong, kind, number)
        if stage and stage > best.get(key, (0, ""))[0]:
            best[key] = (stage, str(x.get("title")))
    if not best:
        return None
    top = max(s for s, _ in best.values())
    fits = [k for k, (s, _) in best.items() if s == top]
    if len(fits) > 1:                       # the newest Congress, when only one bill in it fits
        newest = max(k[0] for k in fits)
        fits = [k for k in fits if k[0] == newest]
    return (*fits[0], best[fits[0]][1]) if len(fits) == 1 else None
