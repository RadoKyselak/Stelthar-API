"""A neighborhood, found on the map: the ZIP Code area it sits in.

Northridge, Koreatown and Encino are parts of Los Angeles. The Census Bureau
publishes no figure for them, but it does for ZIP Code areas. Two free federal
services, asked when the question is, join the two:

  1. USGS place names (The National Map): where "Northridge, California" is.
  2. The Census geocoder: the ZIP Code area and city at that point.

The answer is that ZIP Code area's figure, named as such. It is used only for
a figure somebody looks up, never to judge a claim about the neighborhood:
the two areas are not the same.
"""
import logging
import re
from typing import Optional, Tuple

import httpx

from evidence.cache import cached

logger = logging.getLogger(__name__)
_NAMES = "https://carto.nationalmap.gov/arcgis/rest/services/geonames/MapServer/3/query"
_POINT = "https://geocoding.geo.census.gov/geocoder/geographies/coordinates"
_MONTH = 30 * 86400


async def _json(url: str, params: dict) -> dict:
    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as c:
        r = await c.get(url, params=params)
    r.raise_for_status()
    return r.json()


def _one_spot(points) -> Optional[Tuple[float, float]]:
    """The point all of these agree on, or None when they are different places
    (two towns of one name in a state). About 3 km."""
    if not points:
        return None
    x, y = points[0][0], points[0][1]
    return (x, y) if all(abs(p[0] - x) < 0.03 and abs(p[1] - y) < 0.03 for p in points) else None


async def zip_area(name: str, state_usps: str) -> Optional[Tuple[str, str]]:
    """(ZIP Code, the city it is in or "") for a named place, or None."""
    name = " ".join((name or "").split()).title()
    if not re.fullmatch(r"[A-Za-z][A-Za-z .'\-]{2,40}", name) or not re.fullmatch(r"[A-Z]{2}", state_usps or ""):
        return None

    async def load():
        quoted = name.replace("'", "''")
        d = await _json(_NAMES, {"f": "json", "outFields": "gaz_name", "returnGeometry": "true", "outSR": "4326",
                                 "where": f"gaz_name='{quoted}' AND state_alpha='{state_usps}'"})
        spot = _one_spot([p for f in d.get("features") or [] for p in (f.get("geometry") or {}).get("points") or []])
        if spot is None:
            return None
        g = await _json(_POINT, {"x": spot[0], "y": spot[1], "benchmark": "Public_AR_Current",
                                 "vintage": "Current_Current", "layers": "all", "format": "json"})
        areas = (g.get("result") or {}).get("geographies") or {}
        z = next((x.get("NAME", "") for k, v in areas.items() if "ZIP Code" in k for x in v), "")
        m = re.search(r"\b(\d{5})\b", z)
        city = next((x.get("NAME", "") for x in areas.get("Incorporated Places") or []), "")
        return [m.group(1), re.sub(r"\s+(city|town|village)$", "", city)] if m else None

    try:
        got = await cached("neighborhood", f"{name}|{state_usps}", _MONTH, load)
    except Exception as e:  # noqa: BLE001 — the place is simply "not found", as before
        logger.info("Neighborhood not located: %s", type(e).__name__)
        return None
    return (got[0], got[1]) if got else None
