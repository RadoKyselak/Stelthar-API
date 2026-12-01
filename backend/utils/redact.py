"""Keys never leave in text.

An upstream error can quote the request that failed, and a request can carry an
access key. So error text is treated as unsafe to show or log as it arrives.

    redact()  for error text: every configured secret, secret query
              parameters, long tokens, and the query string of any URL.
    scrub()   for a whole answer on its way out: configured secrets and secret
              query parameters only, so a citation link keeps the parameters
              that identify its data.
"""
import re
from typing import Any, List

from utils.urls import is_secret_param

HIDDEN = "[hidden]"
_PARAM = re.compile(r"([?&])([A-Za-z0-9_\-]+)=([^&\s\"'<>)]+)")
_NAMED = re.compile(r"((?:registration|api|access|subscription)[ _-]?key\s*[:=]?\s+)([A-Za-z0-9\-]{12,})", re.I)
_LONG = re.compile(r"\b(?:[0-9a-fA-F]{32,}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\b")
_QUERY = re.compile(r"(https?://[^\s\"'?<>]+)\?[^\s\"'<>)]*")


def _secrets() -> List[str]:
    import config
    out = []
    for name in dir(config):
        if name.isupper() and name.endswith(("_KEY", "_TOKEN", "_SECRET")):
            value = getattr(config, name, None)
            if isinstance(value, str) and len(value.strip()) >= 8:
                out.append(value.strip())
    return sorted(set(out), key=len, reverse=True)      # longest first, so no tail survives


def _known(text: str) -> str:
    for value in _secrets():
        text = text.replace(value, HIDDEN)
    text = _NAMED.sub(lambda m: m.group(1) + HIDDEN, text)
    return _PARAM.sub(lambda m: f"{m.group(1)}{m.group(2)}={HIDDEN}" if is_secret_param(m.group(2)) else m.group(0), text)


def redact(text: Any) -> str:
    """Error text with nothing secret left in it."""
    out = _known(str(text if text is not None else ""))
    out = _QUERY.sub(lambda m: m.group(1), out)
    return _LONG.sub(HIDDEN, out)


def scrub(value: Any) -> Any:
    """An answer (dicts, lists, strings) with configured secrets blanked."""
    if isinstance(value, str):
        return _known(value)
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(v) for v in value]
    return value
