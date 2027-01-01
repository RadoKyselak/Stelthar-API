import asyncio
import hmac
import json
import pathlib
import re
from typing import Dict, Any
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

import config
from config import check_api_keys_on_startup, logger
from models import VerifyRequest, LookupRequest
from models.verdicts import VerificationResponse
from services.verification_service import VerificationService
from services.verify_v2 import to_response_dict, verify as verify_v2
from services.lookup import lookup, to_response_dict as lookup_to_response_dict
from services import share_cards, verify_compat
from utils import usage as _usage
from utils import gemini_models, spend_guard
from utils.request_limits import client_ip as _client_ip, limit
from utils.validation import ValidationError
from middleware.context import RequestContextMiddleware, get_request_id
from middleware.security import SecurityMiddleware
from middleware.scrub import KeyScrubMiddleware
from exceptions import MiradorException, CircuitBreakerOpenException

_DOCS = config.ENABLE_API_DOCS
app = FastAPI(
    title="Stelthar API",
    description="Government data-backed fact-checking API for Project Mirador",
    version="2.1.0",
    # The docs pages map every endpoint for anyone probing the API: off by default.
    docs_url="/docs" if _DOCS else None,
    redoc_url="/redoc" if _DOCS else None,
    openapi_url="/openapi.json" if _DOCS else None,
)

@app.on_event("startup")
async def startup_event():
    check_api_keys_on_startup()
    logger.info("Stelthar API started successfully")

app.add_middleware(RequestContextMiddleware)

# Other websites may not call this API from their visitors' browsers. The web
# page is same-origin and needs no CORS; the extension calls from its own
# pages and service worker, which have host permission. Extension origins
# are still allowed, so no installed version can be cut off.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_origin_regex=r"^chrome-extension://[a-p]{32}$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)
# Near the outside: security headers and the body-size cap apply to every response,
# including errors and CORS preflights.
app.add_middleware(SecurityMiddleware)
# Outermost, so it sees every response as it leaves: no configured key goes out.
app.add_middleware(KeyScrubMiddleware)

verification_service = VerificationService()

@app.exception_handler(ValidationError)
async def validation_exception_handler(request: Request, exc: ValidationError):
    request_id = get_request_id()
    logger.warning(
        f"Validation error",
        extra={
            "request_id": request_id,
            "error": str(exc),
            "path": request.url.path
        }
    )
    return JSONResponse(
        status_code=422,
        content={
            "detail": str(exc),
            "type": "validation_error",
            "request_id": request_id
        }
    )

@app.exception_handler(CircuitBreakerOpenException)
async def circuit_breaker_exception_handler(request: Request, exc: CircuitBreakerOpenException):
    request_id = get_request_id()
    logger.error(
        f"Circuit breaker open",
        extra={
            "request_id": request_id,
            "service": exc.details.get("service"),
            "failure_count": exc.details.get("failure_count")
        }
    )
    return JSONResponse(
        status_code=503,
        content={
            "detail": exc.message,
            "type": "service_unavailable",
            "request_id": request_id,
            "retry_after": 60
        },
        headers={"Retry-After": "60"}
    )

@app.exception_handler(MiradorException)
async def mirador_exception_handler(request: Request, exc: MiradorException):
    request_id = get_request_id()
    logger.error(
        f"Application error",
        extra={
            "request_id": request_id,
            "error_type": exc.__class__.__name__,
            "error": exc.message,
            "details": exc.details
        }
    )
    # Internal details stay in the log; the caller gets the message only.
    return JSONResponse(
        status_code=500,
        content={
            "detail": exc.message,
            "request_id": request_id,
        }
    )

@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    request_id = get_request_id()
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": exc.detail,
            "request_id": request_id
        },
        headers=getattr(exc, "headers", None),  # e.g. Retry-After on a 429
    )

@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    request_id = get_request_id()
    logger.exception(
        f"Unhandled exception",
        extra={
            "request_id": request_id,
            "error": str(exc),
            "path": request.url.path
        }
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "An unexpected error occurred",
            "request_id": request_id
        }
    )

_STATIC = pathlib.Path(__file__).parent / "static"
# A fixed allow-list: no request can name any other file on disk.
_STATIC_TYPES = {
    "app.js": "text/javascript; charset=utf-8",
    "result-view.js": "text/javascript; charset=utf-8",
    "site.css": "text/css; charset=utf-8",
    # Drops the query from the address before a page view is counted. It was
    # missing here, so the page asked for it and got a 404.
    "insights.js": "text/javascript; charset=utf-8",
    "logo.png": "image/png",
    "favicon.png": "image/png",
    "og.png": "image/png",
    # The picture in a shared check's link preview: one per verdict (routes/share.py).
    "og-supported.png": "image/png",
    "og-mostly-accurate.png": "image/png",
    "og-contradicted.png": "image/png",
    "og-misleading.png": "image/png",
    "og-published.png": "image/png",
    # The pictures a link to the site itself takes turns showing.
    **{name: "image/jpeg" for name in share_cards.FILES.values()},
}

# Link-preview, search and assistant crawlers don't ask for text/html, but
# they need the page itself; monitors and API clients still get JSON.
_PREVIEW_BOTS = re.compile(
    r"facebookexternalhit|facebot|twitterbot|slackbot|linkedinbot|discordbot|whatsapp|"
    r"telegrambot|skypeuripreview|pinterest|redditbot|embedly|applebot|iframely|"
    r"vkshare|google-inspectiontool|googlebot|bingbot|mastodon|bluesky|cardyb|"
    r"duckduckbot|yandex|baiduspider|gptbot|oai-searchbot|chatgpt-user|claudebot|claude-user|"
    r"claude-searchbot|perplexitybot|perplexity-user|ccbot|google-extended|amazonbot|bytespider|"
    r"meta-externalagent|mistralai-user|kagibot|bravebot",
    re.IGNORECASE)


def _wants_page(request: Request) -> bool:
    return ("text/html" in request.headers.get("accept", "")
            or bool(_PREVIEW_BOTS.search(request.headers.get("user-agent", ""))))


@app.api_route("/", methods=["GET", "HEAD"])
async def home(request: Request, card: str = ""):
    """The web page for browsers and link previews; a status line for API clients
    and monitors. `card` names the preview's picture (services/share_cards.py)."""
    if not _wants_page(request):
        return {"status": "ok", "message": "Stelthar-API is running :)"}
    html = (_STATIC / "index.html").read_text(encoding="utf-8")
    if config.SHARE_CARDS:
        html = share_cards.with_card(html, card)
        await _usage.count_tap(request, card)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/privacy")
async def privacy():
    """The privacy policy the Chrome Web Store listing links to."""
    return HTMLResponse((_STATIC / "privacy.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-cache"})


@app.api_route("/about", methods=["GET", "HEAD"])
async def about():
    """What the project is, its sources and common questions: the page search
    engines and assistants read to describe it."""
    return HTMLResponse((_STATIC / "about.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-cache"})


_CRAWLER_FILES = {
    "robots.txt": "text/plain; charset=utf-8",
    "sitemap.xml": "application/xml; charset=utf-8",
    "llms.txt": "text/plain; charset=utf-8",
    # Google Search Console ownership check; must stay for the site to remain verified.
    "googleb5ef9942613b66ba.html": "text/html; charset=utf-8",
    # IndexNow key (Bing, Yandex, Seznam, Naver): proves a URL submission is ours.
    "1c008d11c7ba75cfa5507734063fa160.txt": "text/plain; charset=utf-8",
}


def _crawler_file(name: str):
    async def serve():
        return FileResponse(_STATIC / name, media_type=_CRAWLER_FILES[name],
                            headers={"Cache-Control": "public, max-age=3600"})
    return serve


# Served from the site root, where crawlers look. Fixed paths only.
for _name in _CRAWLER_FILES:
    app.add_api_route(f"/{_name}", _crawler_file(_name), methods=["GET", "HEAD"],
                      include_in_schema=False)


@app.api_route("/static/{name}", methods=["GET", "HEAD"])
async def static_file(name: str):
    if name not in _STATIC_TYPES:
        raise HTTPException(status_code=404, detail="Not found")
    # no-cache = revalidate each time (cheap: ETag), so a deploy shows at once.
    return FileResponse(_STATIC / name, media_type=_STATIC_TYPES[name],
                        headers={"Cache-Control": "no-cache"})


def _health_details_allowed(request: Request) -> bool:
    token = request.headers.get("x-health-token", "")
    return bool(config.HEALTH_TOKEN) and hmac.compare_digest(token, config.HEALTH_TOKEN)


@app.get("/usage")
async def usage_report(request: Request, days: int = 30):
    """How many checks have been made: by day and kind, and in total. For the
    operator only (X-Health-Token). Counts, never claims or visitors."""
    if not _health_details_allowed(request):
        raise HTTPException(status_code=404, detail="Not found")
    return await _usage.report(max(1, min(days, 400)))


@app.get("/health")
async def detailed_health_check(request: Request):
    """What the service will actually use — so a retired model or a missing key
    shows up here, not as a week of silent "Inconclusive" answers.

    Public callers get the status line only: which keys are set and how much
    of today's AI budget is left are for the operator (X-Health-Token)."""
    if not _health_details_allowed(request):
        return {"status": "healthy", "service": "stelthar-api", "version": app.version}
    sources = {
        "gemini": bool(config.GEMINI_API_KEY),
        "anthropic": bool(config.ANTHROPIC_API_KEY),
        "bls": bool(config.BLS_API_KEY),
        "bea": bool(config.BEA_API_KEY),
        "census": bool(config.CENSUS_API_KEY),
        "treasury": True,
        "usaspending": True,
    }
    return {
        "status": "healthy",
        "service": "stelthar-api",
        "version": app.version,
        "llm_model": gemini_models.active_model(),
        "llm_model_candidates": gemini_models.candidates(),
        "sources_configured": sources,
        "ai_search": await spend_guard.status(),
        "legacy_v1_enabled": config.ENABLE_LEGACY_V1,
        "timestamp": asyncio.get_event_loop().time(),
    }

# Newer features, one router each (see routes/__init__.py).
from routes import (  # noqa: E402
    check as _check_routes, mcp as _mcp_routes, pages as _page_routes, share as _share_routes,
)

app.include_router(_check_routes.router)
app.include_router(_share_routes.router)
app.include_router(_page_routes.router)
app.include_router(_mcp_routes.router)


@app.post("/v2/verify", dependencies=[Depends(limit("verify"))])
async def verify_v2_endpoint(req: VerifyRequest, request: Request) -> Dict[str, Any]:
    """Evidence-first verification: exact number, stated period, direct link.

    Added alongside `/verify` rather than replacing it, so the extension already
    published to the Chrome Web Store keeps working while it migrates.

    Differences that matter to a caller:
      * `verdict` is Supported / Contradicted / Misleading / No verdict.
        "Inconclusive" is gone — a non-verdict always carries a `reason` naming
        what would have to change for an answer to exist, because a dead
        adapter and a genuinely unanswerable question are not the same problem.
      * `confidence` is a coarse tier, not a percentage. The old score's largest
        component had been returning a constant since its embedding model was
        retired, so the decimals were decoration.
      * `tier` and `model_calls` are reported, so the cost of an answer is
        visible rather than inferred. Most claims resolve at zero model calls.
      * `search_suggestions_html`, when present, MUST be rendered by any UI that
        shows the citations. That is a condition of using Google Search
        grounding, not a display preference.
    """
    claim = req.claim.strip()
    if not claim:
        raise HTTPException(status_code=400, detail="Claim cannot be empty.")

    from evidence import ai_search, fact_checks
    ai_search.FRESH.set(bool(req.fresh))
    related = fact_checks.start(claim)
    result = await verify_v2(claim, client_ip=_client_ip(request))
    result.fact_checks = await fact_checks.finish(related)
    out = to_response_dict(result)
    await _usage.count("claim")
    await _usage.count_where(request)
    await _usage.count_verdicts([out["display"]["verdict"]["key"]])
    logger.info(
        "v2 verification complete",
        extra={
            "request_id": get_request_id(),
            "tier": result.tier,
            "model_calls": result.model_calls,
            "verdict": result.verdict,
        },
    )
    return out


@app.post("/v2/lookup", dependencies=[Depends(limit("lookup"))])
async def lookup_endpoint(req: LookupRequest, request: Request) -> Dict[str, Any]:
    """Retrieval, not verification: the number and every citation form for it.

    `/v2/verify` answers "is this claim true", which needs the caller to
    already suspect something. This answers "what is the official figure", which
    is what someone writing with data needs many times a day.

    The rules answer for free. With `deep` (an explicit search, never a
    keystroke), a miss goes to Claude, which looks the figure up in the same
    government datasets through tools; `model_calls` says when it did. Never
    a web search: that cannot return a series id and a stated period, which
    is the point of the citation.

    On a miss, `suggestions` names fetchable metrics rather than only reporting
    the failure: coverage here is narrow on purpose, so the boundary has to be
    visible to be usable.
    """
    result = await lookup(req.query.strip(), deep=req.deep, client_ip=_client_ip(request))
    if req.deep or result.ok:
        await _usage.count("lookup")      # a keystroke that found nothing is not a lookup
    logger.info(
        "lookup complete",
        extra={
            "request_id": get_request_id(),
            "ok": result.ok,
            "reason": result.reason,
            "metric": result.metric,
        },
    )
    return lookup_to_response_dict(result)


@app.post("/verify", dependencies=[Depends(limit("verify"))])
async def verify(req: VerifyRequest, request: Request) -> Dict[str, Any]:
    """The endpoint every installed extension calls.

    Runs the v2 engine and answers in the v1 field layout, so the Chrome Web
    Store build gets exact, sourced answers without a store update. See
    services/verify_compat.py.
    """
    claim = req.claim.strip()
    if not claim:
        raise HTTPException(status_code=400, detail="Claim cannot be empty.")
    result = await verify_compat.verify(claim, client_ip=_client_ip(request))
    await _usage.count("claim")
    await _usage.count_where(request)
    await _usage.count_verdicts([((result.get("display") or {}).get("verdict") or {}).get("key", "no-verdict")])
    logger.info(
        "verification complete",
        extra={
            "request_id": get_request_id(),
            "tier": result.get("tier"),
            "model_calls": result.get("model_calls"),
            "verdict": result.get("verdict_detail"),
        },
    )
    return result


@app.post("/v1/verify", response_model=VerificationResponse, dependencies=[Depends(limit("verify"))])
async def verify_legacy(req: VerifyRequest) -> VerificationResponse:
    """The original multi-pass planner, kept for comparison and rollback.

    Off by default: it spends 4-8 model calls per request and sits outside the
    AI spend limits. Set ENABLE_LEGACY_V1=true to turn it back on."""
    if not config.ENABLE_LEGACY_V1:
        raise HTTPException(status_code=404, detail="Not found")
    claim = req.claim.strip()
    if not claim:
        raise HTTPException(status_code=400, detail="Claim cannot be empty.")

    request_id = get_request_id()
    logger.info(
        f"Processing legacy verification request",
        extra={
            "request_id": request_id,
            "claim_length": len(claim)
        }
    )

    return await verification_service.verify_claim(claim)
