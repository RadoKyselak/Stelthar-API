"""The reader's own date.

The server's clock is UTC, where it is already tomorrow from 4 p.m. in
California: an answer checked on the evening of December 1 said "Checked Dec 2".
Our host works out each request's time zone (x-vercel-ip-timezone); it is used
to write the date and is not kept. Without one, the U.S. East.
"""
import re
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ZONE: ContextVar[str] = ContextVar("reader_zone", default="")
_NAME = re.compile(r"[A-Za-z]+(?:/[A-Za-z0-9_+\-]+){1,2}")


def today() -> date:
    for name in (ZONE.get(), "America/New_York"):
        if name and _NAME.fullmatch(name):
            try:
                return datetime.now(ZoneInfo(name)).date()
            except Exception:  # noqa: BLE001 — an unknown zone, or no zone data on this machine
                continue
    return (datetime.now(timezone.utc) - timedelta(hours=5)).date()
