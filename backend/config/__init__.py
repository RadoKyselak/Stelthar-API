import os
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


class _RedactKeys(logging.Filter):
    """httpx logs every request URL, and several sources authenticate by
    query parameter (Census key, BEA UserID, api.data.gov api_key). Blank
    those values before a log line is written anywhere."""
    import re as _re
    _SECRET = _re.compile(r"([?&](?:userid|key|api_key|apikey|api-key|registrationkey|token|access_token|"
                          r"subscription-key|subscription_key|auth|password|secret|signature|sig)=)[^&\s\"']+",
                          _re.IGNORECASE)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 — never lose a log line over this
            return True
        clean = self._SECRET.sub(r"\1REDACTED", msg)
        if clean != msg:
            record.msg, record.args = clean, ()
        return True


class _RedactErrors(logging.Filter):
    """The service's own log lines quote errors, and a traceback quotes the
    request that failed, keys and all (utils/redact.py)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            from utils.redact import redact
            msg = record.getMessage()
            record.msg, record.args = redact(msg), ()
            if record.exc_info and not record.exc_text:
                record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
        except Exception:  # noqa: BLE001 — never lose a log line over this
            pass
        return True


for _name in ("httpx", "httpcore", "urllib3"):
    logging.getLogger(_name).addFilter(_RedactKeys())
logger.addFilter(_RedactErrors())

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
BEA_API_KEY = os.getenv("BEA_API_KEY")
CENSUS_API_KEY = os.getenv("CENSUS_API_KEY")
CONGRESS_API_KEY = os.getenv("CONGRESS_API_KEY")
DATA_GOV_API_KEY = os.getenv("DATA_GOV_API_KEY")
BLS_API_KEY = os.getenv("BLS_API_KEY")
# HUD USER API (income limits, Area Median Income). Free token:
# https://www.huduser.gov/hudapi/public/register
HUD_API_TOKEN = os.getenv("HUD_API_TOKEN")
HUD_API_BASE = os.getenv("HUD_API_BASE", "https://www.huduser.gov/hudapi/public")
# openFDA works without a key (1,000 requests a day per address); a free key
# from https://open.fda.gov/apis/authentication/ raises that to 120,000.
OPENFDA_API_KEY = os.getenv("OPENFDA_API_KEY")
OPENFDA_BASE = os.getenv("OPENFDA_BASE", "https://api.fda.gov")
# Congress.gov takes any api.data.gov key; CONGRESS_API_KEY, else DATA_GOV_API_KEY.
CONGRESS_API_BASE = os.getenv("CONGRESS_API_BASE", "https://api.congress.gov/v3")
# LegiScan (state bills): free key at https://legiscan.com/legiscan-register,
# 30,000 queries a month. Without it, state bill claims go to search.
LEGISCAN_API_KEY = os.getenv("LEGISCAN_API_KEY")
LEGISCAN_BASE = os.getenv("LEGISCAN_BASE", "https://api.legiscan.com/")

# search.gov (search.usa.gov) — free federal-site search, the research harness
# for anything the structured sources below can't answer. Sign up at
# https://search.gov/ to get these.
SEARCH_GOV_AFFILIATE = os.getenv("SEARCH_GOV_AFFILIATE")
SEARCH_GOV_API_KEY = os.getenv("SEARCH_GOV_API_KEY")

# gemini-2.5-flash was retired for this project's key in 2026-10 and every call
# 404'd, silently degrading the whole service. GEMINI_MODEL is now a preference,
# not a single point of failure: utils.gemini_models walks the fallback list
# when a model reports itself gone. Override either via env without a deploy.
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_MODEL = (os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
GEMINI_FALLBACK_MODELS = [
    m.strip() for m in os.getenv(
        "GEMINI_FALLBACK_MODELS", f"{DEFAULT_GEMINI_MODEL},gemini-flash-latest"
    ).split(",") if m.strip()
]
GEMINI_ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
# text-embedding-004 was shut down 2026-01-14; gemini-embedding-001 replaces it.
EMBEDDING_MODEL_NAME = (os.getenv("GEMINI_EMBEDDING_MODEL") or "gemini-embedding-001").strip()
GEMINI_EMBED_ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{EMBEDDING_MODEL_NAME}:embedContent"
GEMINI_BATCH_EMBED_ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{EMBEDDING_MODEL_NAME}:batchEmbedContents"

# ---------------------------------------------------------------------------
# AI search tier (claims no official series covers) — and its spend limits.
#
# Every number below is a HARD cap enforced in code before a request is sent.
# Values are clamped to a safe range, so a typo in Vercel cannot lift a cap
# to something dangerous. The Anthropic Console workspace spend limit is the
# backstop above all of these.
# ---------------------------------------------------------------------------
def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(str(os.getenv(name, default)).strip())
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(str(os.getenv(name, default)).strip())
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
# "claude" | "gemini" | "off". Default: Claude when its key is set, else off.
# Gemini is only used when chosen explicitly.
AI_SEARCH_PROVIDER = (os.getenv("AI_SEARCH_PROVIDER") or ("claude" if ANTHROPIC_API_KEY else "off")).strip().lower()
CLAUDE_SEARCH_MODEL = (os.getenv("CLAUDE_SEARCH_MODEL") or "claude-haiku-5-5").strip()

# Per-call caps.
AI_MAX_SEARCHES_PER_CALL = _env_int("AI_MAX_SEARCHES_PER_CALL", 2, 1, 3)
AI_MAX_OUTPUT_TOKENS = _env_int("AI_MAX_OUTPUT_TOKENS", 1500, 512, 4000)
AI_MAX_CLAIM_CHARS = _env_int("AI_MAX_CLAIM_CHARS", 300, 40, 600)
AI_REQUEST_TIMEOUT_SECONDS = _env_float("AI_REQUEST_TIMEOUT_SECONDS", 45.0, 5.0, 90.0)

# Daily caps (UTC day). Shared across all instances when Upstash Redis is
# configured; otherwise per serverless instance (weaker — see spend_guard).
AI_MAX_CALLS_PER_DAY = _env_int("AI_MAX_CALLS_PER_DAY", 100, 0, 5000)
AI_MAX_CALLS_PER_CLIENT_PER_DAY = _env_int("AI_MAX_CALLS_PER_CLIENT_PER_DAY", 10, 0, 500)
AI_MAX_SPEND_USD_PER_DAY = _env_float("AI_MAX_SPEND_USD_PER_DAY", 1.00, 0.0, 50.0)
# A temporary raise of the daily dollar cap: three UTC days, 2 to 4 December
# 2026, after which the cap above applies again with nothing to undo.
AI_RAISED_SPEND_USD_PER_DAY = 3.00
AI_RAISED_DAYS = ("20261202", "20261203", "20261204")

# Dataset matching: one tiny model call (no web search, ~1,500 tokens) that
# picks which real government series a claim is about. About 1/50th the cost
# of a web search, so it has its own, larger call caps; its spend counts
# against the same daily dollar cap above.
AI_PICK_MAX_CALLS_PER_DAY = _env_int("AI_PICK_MAX_CALLS_PER_DAY", 1000, 0, 20000)
AI_PICK_MAX_CALLS_PER_CLIENT_PER_DAY = _env_int("AI_PICK_MAX_CALLS_PER_CLIENT_PER_DAY", 60, 0, 2000)

# Dataset finder: when the rules cannot read a claim or a search, Claude reads
# it and looks the figure up in the government datasets through tools (no web
# search). A few short rounds, about $0.002. Its own call caps; its spend
# counts against the same daily dollar cap. "off" turns it off.
AI_FINDER = (os.getenv("AI_FINDER") or "on").strip().lower() not in ("0", "off", "false", "no")
# The interpreter (services/interpret.py): one small call that reads a claim
# the rules could not into a structured query. Same caps as the finder.
AI_INTERPRETER = (os.getenv("AI_INTERPRETER") or "on").strip().lower() not in ("0", "off", "false", "no")
# The reader (services/reader.py): the same one call, but the claim comes back as
# parts in a claim language that exact computation judges (comparisons, records,
# rankings, roll calls). "off" goes back to the interpreter's single query.
AI_READER = (os.getenv("AI_READER") or "on").strip().lower() not in ("0", "off", "false", "no")
AI_FINDER_MAX_TURNS = _env_int("AI_FINDER_MAX_TURNS", 5, 2, 6)
AI_FINDER_MAX_CALLS_PER_DAY = _env_int("AI_FINDER_MAX_CALLS_PER_DAY", 500, 0, 10000)
AI_FINDER_MAX_CALLS_PER_CLIENT_PER_DAY = _env_int("AI_FINDER_MAX_CALLS_PER_CLIENT_PER_DAY", 40, 0, 1000)

# FRED (Federal Reserve Bank of St. Louis): 800,000+ series from BLS, BEA,
# Census, the Fed and others. Free key: https://fredaccount.stlouisfed.org/apikeys
FRED_API_KEY = os.getenv("FRED_API_KEY")

# Google Fact Check Tools API: published fact-checks of similar claims, shown
# beside a check (never part of it). Free key, restricted to that one API.
GOOGLE_FACTCHECK_API_KEY = os.getenv("GOOGLE_FACTCHECK_API_KEY")

# Shared counter store (Upstash Redis REST; Vercel's Upstash/KV integration
# sets the KV_* names).
REDIS_REST_URL = os.getenv("UPSTASH_REDIS_REST_URL") or os.getenv("KV_REST_API_URL")
REDIS_REST_TOKEN = os.getenv("UPSTASH_REDIS_REST_TOKEN") or os.getenv("KV_REST_API_TOKEN")

# The old multi-call planner spends 4-8 model calls per request with no caps.
# Off unless explicitly enabled.
ENABLE_LEGACY_V1 = (os.getenv("ENABLE_LEGACY_V1") or "").strip().lower() in ("1", "true", "yes")

# --- Public surface ---------------------------------------------------------
# The interactive API docs list every endpoint and input for anyone probing
# the service. Off unless explicitly turned on (e.g. locally).
ENABLE_API_DOCS = (os.getenv("ENABLE_API_DOCS") or "").strip().lower() in ("1", "true", "yes")
# /health shows its details (which keys are set, today's AI spend) only to a
# caller that sends this token as X-Health-Token. Unset: never shown.
HEALTH_TOKEN = (os.getenv("HEALTH_TOKEN") or "").strip()
# Requests per client IP, checked before any work is done.
VERIFY_PER_MINUTE = _env_int("VERIFY_PER_MINUTE", 20, 1, 1000)
VERIFY_PER_DAY = _env_int("VERIFY_PER_DAY", 300, 1, 100000)
LOOKUP_PER_MINUTE = _env_int("LOOKUP_PER_MINUTE", 60, 1, 1000)
LOOKUP_PER_DAY = _env_int("LOOKUP_PER_DAY", 2000, 1, 100000)

# Where the site is served from: the address a shared result links back to.
PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or "https://getmirador.tech").strip().rstrip("/")

# The pictures on shared links (routes/share.py): a shared claim's preview asks
# "true or false?" and its page has the answer; a link to the site itself shows
# one of six pictures. "off" returns to previews that state the verdict.
SHARE_CARDS = (os.getenv("SHARE_CARDS") or "on").strip().lower() not in ("0", "off", "false", "no")
# Claim pictures per client IP. Link previews for many people are fetched from
# a few addresses, so this is far above what one person needs.
PICTURE_PER_MINUTE = _env_int("PICTURE_PER_MINUTE", 120, 1, 10000)
PICTURE_PER_DAY = _env_int("PICTURE_PER_DAY", 10000, 1, 1000000)

# --- Checking a passage (POST /v2/check) --------------------------------------
# A pasted paragraph or a page holds several claims; each is checked on its
# own, on free government data only. Turning MULTI_CLAIM off makes /v2/check
# treat any text as one claim again, exactly as /v2/verify does: the switch to
# flip if the splitter ever misreads real text.
MULTI_CLAIM = (os.getenv("MULTI_CLAIM") or "on").strip().lower() not in ("0", "off", "false", "no")
# Most claims one request may check. Each is a call to an agency with its own
# daily quota (BLS: 500 a day with a key), so this is a hard cap.
CHECK_MAX_CLAIMS = _env_int("CHECK_MAX_CLAIMS", 12, 1, 25)
CHECK_MAX_CHARS = _env_int("CHECK_MAX_CHARS", 8000, 600, 12000)
# How many of those run at once.
CHECK_CONCURRENCY = _env_int("CHECK_CONCURRENCY", 4, 1, 8)
CHECK_PER_MINUTE = _env_int("CHECK_PER_MINUTE", 6, 1, 1000)
CHECK_PER_DAY = _env_int("CHECK_PER_DAY", 60, 1, 100000)

# Checking a page by its address ({"url": ...} to /v2/check): this server
# downloads a page a visitor named. "off" refuses every address.
CHECK_LINKS = (os.getenv("CHECK_LINKS") or "on").strip().lower() not in ("0", "off", "false", "no")

# POST /mcp: the checks as tools for an assistant (Model Context Protocol).
# Answers from agency data only. "off" takes the endpoint away (404).
MCP_ENABLED = (os.getenv("MCP_ENABLED") or "on").strip().lower() not in ("0", "off", "false", "no")

# Keyless government data endpoints (no API key required)
USASPENDING_BASE_URL = os.getenv("USASPENDING_BASE_URL", "https://api.usaspending.gov")
TREASURY_FISCAL_BASE_URL = os.getenv(
    "TREASURY_FISCAL_BASE_URL",
    "https://api.fiscaldata.treasury.gov/services/api/fiscal_service",
)

from .constants import (
    LLM_CONFIG,
    SOURCE_WEIGHTS,
    CONFIDENCE_CONFIG,
    API_TIMEOUTS,
    BEA_CONFIG,
    AGENT_CONFIG,
    BLS_SERIES_CATALOG,
)

BEA_VALID_TABLES = BEA_CONFIG.VALID_TABLES

REQUIRED_KEYS = [
    "GEMINI_API_KEY",
    "BEA_API_KEY",
    "CENSUS_API_KEY",
    "BLS_API_KEY",
    "CONGRESS_API_KEY",
    "DATA_GOV_API_KEY"
]

def check_api_keys_on_startup():
    """Check for required API keys on startup."""
    missing_keys = []
    for key_name in REQUIRED_KEYS:
        if not globals().get(key_name):
            missing_keys.append(key_name)
    
    if missing_keys:
        logger.warning(f"Missing API keys: {', '.join(missing_keys)}")
    else:
        logger.info("All required API keys are configured.")

__all__ = [
    "logger",
    "GEMINI_API_KEY",
    "BEA_API_KEY",
    "CENSUS_API_KEY",
    "CONGRESS_API_KEY",
    "DATA_GOV_API_KEY",
    "BLS_API_KEY",
    "GEMINI_ENDPOINT",
    "GEMINI_MODEL",
    "DEFAULT_GEMINI_MODEL",
    "GEMINI_FALLBACK_MODELS",
    "GEMINI_EMBED_ENDPOINT",
    "GEMINI_BATCH_EMBED_ENDPOINT",
    "EMBEDDING_MODEL_NAME",
    "BEA_VALID_TABLES",
    "SEARCH_GOV_AFFILIATE",
    "SEARCH_GOV_API_KEY",
    "USASPENDING_BASE_URL",
    "TREASURY_FISCAL_BASE_URL",
    "check_api_keys_on_startup",
    "LLM_CONFIG",
    "SOURCE_WEIGHTS",
    "CONFIDENCE_CONFIG",
    "API_TIMEOUTS",
    "BEA_CONFIG",
    "AGENT_CONFIG",
    "BLS_SERIES_CATALOG",
]
