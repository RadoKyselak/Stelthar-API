"""Grounded search — one Gemini call that retrieves and answers together.

This is the coverage tier. The structured sources answer a few dozen metrics
exactly; everything else used to fall through a planner that had to guess a
table and line code before any evidence existed, and returned "Inconclusive"
when it guessed wrong. Here a claim that no wired-up series matches goes to
Google Search through Gemini's `google_search` tool, which retrieves and reads
in the same request.

Why one call and not a pipeline: the free tier allows roughly 500 grounded
requests a day, and the old flow spent four to eight model calls per claim on
internal deliberation before answering anything. Retrieval, reading and drafting
happen together here, so a claim costs one request.

Two constraints, both verified against the docs rather than assumed:

  * `google_search` cannot be combined with `responseSchema`. Asking for both
    returns empty `groundingChunks` and `groundingSupports`, which would throw
    away every citation. So the model is asked for a delimited plain-text block
    and it is parsed deterministically here — no second model call.
  * Using grounding carries a Terms of Service obligation to display the Google
    Search Suggestions markup in `searchEntryPoint.renderedContent`. It is
    returned so the extension can render it; dropping it is a compliance
    problem, not a cosmetic one.

`groundingSupports` maps spans of the answer to the sources backing them. That
is the part that makes this checkable rather than merely fluent: a sentence with
no supporting chunk is flagged as ungrounded instead of being presented as
sourced.
"""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from config import GEMINI_API_KEY, logger
from config.constants import LLM_CONFIG
from utils import gemini_models

# Domains whose figures are primary rather than reported second-hand.
_OFFICIAL_HINTS = (".gov", ".mil", ".fed.us")
_REPUTABLE_HINTS = (
    "reuters.com", "apnews.com", "oecd.org", "imf.org", "worldbank.org",
    "who.int", "un.org", "europa.eu", "bankofengland.co.uk",
)


@dataclass
class Citation:
    title: str
    uri: str
    domain: str = ""
    official: bool = False
    # Indices of answer segments this citation supports.
    supports: List[int] = field(default_factory=list)
    # The page's own words the answer relied on (Claude's cited_text), when given.
    quote: str = ""


@dataclass
class GroundedSegment:
    text: str
    citation_indices: List[int]

    @property
    def is_grounded(self) -> bool:
        return bool(self.citation_indices)


@dataclass
class GroundedAnswer:
    ok: bool
    answer_text: str = ""
    verdict: str = ""
    official_value: str = ""
    period: str = ""
    source_org: str = ""
    explanation: str = ""
    # Whether a true claim leaves out something that changes the conclusion:
    # "yes", "" for no, None when the answer carried no CATCH line at all.
    catch: Optional[str] = None
    citations: List[Citation] = field(default_factory=list)
    segments: List[GroundedSegment] = field(default_factory=list)
    search_queries: List[str] = field(default_factory=list)
    # ToS: must be rendered by any UI showing this answer.
    search_suggestions_html: str = ""
    error: str = ""
    # Accounting. model_calls is 0 for a cache hit or a request that was
    # refused before anything was sent.
    model_calls: int = 1
    model: str = ""
    cost_usd: float = 0.0
    # True when no AI call was attempted on purpose (limits, input gate) —
    # distinct from an outage.
    skipped: bool = False
    # Set when a spend/rate limit refused the call.
    limited: bool = False
    # False when the provider does not map answer spans to sources (Claude
    # answering in the fixed field format). grounded_fraction is then
    # meaningless and must not be read as "0% backed".
    span_attribution: bool = True
    # The one page the answer says its figure came from (SOURCE_URL), when it
    # was among the pages the search returned, and how far it can be trusted
    # (evidence.source_quality: official | reliable | other; "" when none).
    source_url: str = ""
    source_title: str = ""
    source_tier: str = ""
    # Published fact-checks of similar claims the model was given as leads.
    leads: List[Dict[str, str]] = field(default_factory=list)

    @property
    def grounded_fraction(self) -> float:
        """Share of the answer's characters backed by at least one source."""
        if not self.segments:
            return 0.0
        total = sum(len(s.text) for s in self.segments) or 1
        backed = sum(len(s.text) for s in self.segments if s.is_grounded)
        return backed / total

    @property
    def has_official_source(self) -> bool:
        return any(c.official for c in self.citations)


def _classify_domain(uri: str, title: str) -> tuple:
    """Return (domain, is_official).

    Grounding chunk URIs are `vertexaisearch.cloud.google.com` redirects, so the
    real host is usually only visible in the title. Both are checked rather than
    trusting the redirect URL, which would classify every source identically.
    """
    host = (urlparse(uri).netloc or "").lower()
    title_l = (title or "").lower().strip()

    candidate = host
    if "vertexaisearch" in host or not host:
        # Gemini puts the source domain in the title for redirect chunks.
        candidate = title_l

    official = any(h in candidate for h in _OFFICIAL_HINTS)
    if not official:
        official = any(h in candidate for h in _REPUTABLE_HINTS) and False  # reputable != official
    return candidate or host, official


def _build_prompt(claim: str, context_hint: str = "") -> str:
    """Ask for a delimited block, because responseSchema is unavailable here."""
    hint = f"\nCONTEXT: {context_hint}\n" if context_hint else ""
    return f"""You are a fact-checking research assistant. Search for the authoritative
figure or evidence behind the claim below, then answer in the exact format given.

Rules:
- Rely on the publisher of the figure: the agency, statistics office or official
  report itself. Put that agency's name in your search query (e.g. "BLS", "CDC",
  "USDA FoodData Central"). Only if no official page has it, rely on a
  professional fact-checker (PolitiFact, FactCheck.org, AP, Reuters), a research
  institute, a peer-reviewed journal or a major newspaper. Never rely on apps,
  calorie counters, blogs, content farms, aggregators or forums, even if they
  quote an agency. Name the publisher in SOURCE_ORG and give its page in SOURCE_URL.
- A claim without a number (an event, a law, a ruling, a scientific finding) is
  checked against the official record (the agency, court or legislature) or the
  position of the relevant scientific body (CDC, NIH, NASA, the National
  Academies), and professional fact-checks of it.
- A claim about a person, a work, an event, a record, a discovery, a company or
  nature usually has no official publisher. For it, reliable sources are major
  news outlets, encyclopedias such as Britannica, Guinness World Records,
  peer-reviewed studies, universities, museums, and the subject's own site.
- A claim about what a law, ballot measure, constitution, regulation, ordinance,
  program rule or court ruling says or does is checked against its own text, or
  the government that enacted or administers it: the legislature's code site, the
  official voter guide, the legislative analyst, the agency, the court. This holds
  for a state, county or city exactly as for Congress: search that government's
  own site (for California, leginfo.legislature.ca.gov, sos.ca.gov and lao.ca.gov;
  for a city or county, its own official site) and put its name in your query. A
  think tank, advocacy group, campaign or news summary of the law is relied on
  only when no government page gives the provision. A federal figure with a
  similar name (the federal minimum wage for a state or local one) is not the
  record of a state or local law.
- A claim phrased as a yes/no question is checked as the statement it asks about.
- Report what the source actually says, including the period it covers. If the
  claim names a year and the best source covers a different period, say so in
  PERIOD and treat that as a mismatch rather than a match.
- A figure "in 2025" with no month is the figure for the whole year as the
  publisher states it: the annual average, the full-year total, or the change
  over the year. Search for that. One month's figure (December's rate) is a
  different period: never set CONTRADICTED from it. If no figure for the whole
  year can be found, set VERDICT to NO_EVIDENCE.
- A claim about a contract, grant, order, award or budget line is checked against
  that same record: the same parties, the date it was signed and the period it
  covers. Last year's order, or one that ended when the claim's began, is a
  different record. Find the right one or set VERDICT to NO_EVIDENCE; never
  compare the claim with another record's figure.
- Compare like with like. A ceiling or potential value ("worth up to", "could
  reach", "maximum", "all options") is not money obligated, spent or paid, and a
  budget request is not an appropriation. Use the source's figure of the same
  kind, and name the kind in OFFICIAL_VALUE.
- A claim in the present tense is about now. Check whether what it describes has
  since ended or been replaced (a product no longer made, a program closed). If it
  has, say so first in EXPLANATION: an old figure does not make the claim current.
- Rest the verdict only on what an official or reliable page in your results says.
  If the fact that decides it is only in a summary you could not confirm, set
  VERDICT to NO_EVIDENCE.
- If the claim is not empirically checkable (opinion, prediction, value judgement),
  set VERDICT to NOT_EMPIRICAL.
- If reliable sources cover the claim's subject but none supports its specific
  detail (a name, number, place, date or event), and they describe it differently
  or the detail appears nowhere, set VERDICT to CONTRADICTED and say what the
  sources do say. Set VERDICT to NO_EVIDENCE only when the searches find nothing
  reliable about the subject at all. Do not guess a number.
- When reliable sources support the substance of the claim, answer SUPPORTED even
  if they add caveats, use a reasonable different count, or the evidence is not
  conclusive (for "has documented effects", studies documenting the effects are
  enough).
- Be brief, most of all when the claim is right. A SUPPORTED claim gets one plain
  sentence saying what the source confirms. Do not restate, qualify or expand on
  details the claim itself states correctly, and do not add background, critics'
  views or consequences the claim does not speak to.
- CATCH is YES only for the rare true claim that leaves out one fact which would
  change what a reader concludes ("was a Democrat": yes, but only until 1962). A
  condition or limit the claim itself states is never a catch, nor is extra
  detail, context or a different way of putting the same thing. If in doubt,
  CATCH is NO.
- If the claim matches an official figure as it was first published, and the
  agency has since revised it, answer SUPPORTED and say in EXPLANATION what the
  figure was revised to. A revision is not the claimant's error.
- If the claim's figure is close to the official one (the same measure in the
  same record) but not equal at the precision it was written - off by one step in its last digit, such as 4.1%
  against an official 4.0%, and within 5% of it - set VERDICT to MOSTLY_ACCURATE.
  A figure that is off by more than that is CONTRADICTED.
- A claim can be numerically accurate yet misleading through a cherry-picked
  baseline, a nominal-vs-inflation-adjusted comparison, a raw count where a rate
  is the meaningful measure, or a subgroup presented as the whole. If that is the
  case set VERDICT to MISLEADING and explain the framing in EXPLANATION. Use
  MISLEADING only for framing that changes what the claim means, never for a
  caveat or a small difference in wording.

CLAIM: '''{claim}'''{hint}

Answer in exactly this format, one field per line, nothing before or after:

VERDICT: SUPPORTED | MOSTLY_ACCURATE | CONTRADICTED | MISLEADING | NO_EVIDENCE | NOT_EMPIRICAL
OFFICIAL_VALUE: only the authoritative figure and its unit, e.g. "4.9% annual rate" (at most 10 words), or NONE
PERIOD: the period the figure covers, or NONE
SOURCE_ORG: the organisation that published it, or NONE
SOURCE_URL: the exact URL, copied from your search results, of the single page the figure or finding comes from, or NONE
CATCH: YES | NO
EXPLANATION: one sentence saying what the source says about the claim; a second only to say what the catch is, or what the claim gets wrong"""


def build_question_prompt(question: str) -> str:
    """A question someone typed ("how many senators voted for the bill?"),
    answered from what an official body publishes, in the same fields as a
    claim so the same checks apply to the answer."""
    return f"""You are a research assistant for a service that answers questions from
official records. Search for the answer to the question below, then answer in the
exact format given.

Rules:
- Only answer questions about facts or figures that a government, legislature,
  court, agency, statistics office or other official public body publishes or
  records: statistics, votes, laws, rulings, office-holders, budgets, contracts,
  official programs. Use that body's own page (congress.gov, senate.gov, an
  agency site) and put its name in your search query. A state, county or city
  question is answered from that government's own site (its legislature's code,
  official voter guide, clerk, elections office or agency), not a federal one.
- Only if no official page has it, rely on a professional fact-checker, a
  research institute or a major news outlet.
- A question that is not about such facts (advice, opinion, a prediction, a
  request to write, translate or explain something) gets VERDICT NOT_EMPIRICAL,
  with no search.
- "Latest", "current" or "most recent" means the newest the sources show; give
  its date in PERIOD.
- If the search finds no reliable page that answers it, set VERDICT to
  NO_EVIDENCE. Do not answer from memory and do not guess a number.

QUESTION: '''{question}'''

Answer in exactly this format, one field per line, nothing before or after:

VERDICT: SUPPORTED (a reliable page in the results answers it) | NO_EVIDENCE | NOT_EMPIRICAL
OFFICIAL_VALUE: the answer itself, at most 10 words, e.g. "52 yeas, 47 nays", or NONE
PERIOD: the date or period the answer is for, or NONE
SOURCE_ORG: the organisation that published it, or NONE
SOURCE_URL: the exact URL, copied from your search results, of the page the answer comes from, or NONE
EXPLANATION: two sentences: the answer in context, and what it is based on"""


_FIELD_RE = {
    "verdict": re.compile(r"^\s*VERDICT:\s*(.+?)\s*$", re.MULTILINE),
    "official_value": re.compile(r"^\s*OFFICIAL_VALUE:\s*(.+?)\s*$", re.MULTILINE),
    "period": re.compile(r"^\s*PERIOD:\s*(.+?)\s*$", re.MULTILINE),
    "source_org": re.compile(r"^\s*SOURCE_ORG:\s*(.+?)\s*$", re.MULTILINE),
    "source_url": re.compile(r"^\s*SOURCE_URL:\s*<?(\S+?)>?\s*$", re.MULTILINE),
    "catch": re.compile(r"^\s*CATCH:[ \t]*(.*?)\s*$", re.MULTILINE),
    "explanation": re.compile(r"^\s*EXPLANATION:\s*(.+?)\s*$", re.MULTILINE | re.DOTALL),
}

_VALID_VERDICTS = {
    "SUPPORTED", "MOSTLY_ACCURATE", "CONTRADICTED", "MISLEADING", "NO_EVIDENCE",
    "NOT_EMPIRICAL",
}


# The answer saying it could not confirm what it rests on. Live on 2026-12-21, a
# penny claim was "Misleading, high confidence" on a figure that "I could not
# confirm on an official page". "Auditors could not verify $2 billion" is a
# finding, not this, so it takes "I" or words about the search's own sources.
_UNCONFIRMED_RE = re.compile(
    r"(?<!War )\bI\s+(?:could\s+not|couldn['’]t|cannot|can['’]t|did\s+not|didn['’]t|have\s+not|haven['’]t|"
    r"(?:was|am)\s+(?:unable|not\s+able)\s+to)\b[^.;]{0,40}?\b(?:confirm|verify|find|locate|access|open|check)"
    r"|\bnot\s+(?:be\s+|been\s+)?(?:independently\s+)?(?:confirm|verif)(?:ied|ed|y)?\s+(?:it\s+)?"
    r"(?:on|against|from|with)\s+(?:an?\s+|the\s+|any\s+)?(?:official|primary)\b"
    r"|\b(?:per|from|via|according to)\s+(?:an?\s+)?secondary\s+(?:summary|source|report|account)",
    re.IGNORECASE,
)
UNCONFIRMED = ("The search could not confirm the figure or fact this turns on from an official or reliable "
               "page, so no verdict is given. The pages it found are listed below.")


def _parse_fields(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, rx in _FIELD_RE.items():
        m = rx.search(text or "")
        if m:
            out[key] = m.group(1).strip()
    verdict = (out.get("verdict") or "").upper().strip().replace(" ", "_")
    # Tolerate decoration like "**SUPPORTED**" or "SUPPORTED (high confidence)".
    for v in _VALID_VERDICTS:
        if v in verdict:
            out["verdict"] = v
            break
    else:
        out["verdict"] = "NO_EVIDENCE" if verdict else ""
    for k in ("official_value", "period", "source_org", "source_url"):
        if (out.get(k) or "").upper().strip(".") in ("NONE", "N/A", "-"):
            out[k] = ""
    if "catch" in out:      # a yes or a no, nothing written: "yes" or ""
        out["catch"] = "yes" if re.match(r"\W*yes\b", out["catch"], re.I) else ""
    if _UNCONFIRMED_RE.search(out.get("explanation") or ""):
        if out["verdict"] != "NOT_EMPIRICAL":
            out["verdict"] = "NO_EVIDENCE"
        out.update(official_value="", period="", explanation=UNCONFIRMED)
        if "catch" in out:
            out["catch"] = ""
    # Output caps. Only these parsed fields ever reach a caller, and each is
    # short — so the endpoint cannot be used to get free long-form text out
    # of the model, whatever the claim asks for.
    for k, cap in _FIELD_CAPS.items():
        if out.get(k) and len(out[k]) > cap:
            out[k] = out[k][:cap].rstrip() + "…"
    return out


_FIELD_CAPS = {"official_value": 120, "period": 120, "source_org": 160, "explanation": 500}


def _extract_grounding(candidate: Dict[str, Any], answer: str) -> tuple:
    """Turn groundingMetadata into citations plus per-segment attribution."""
    gm = candidate.get("groundingMetadata") or {}
    chunks = gm.get("groundingChunks") or []
    supports = gm.get("groundingSupports") or []

    citations: List[Citation] = []
    for ch in chunks:
        web = (ch or {}).get("web") or {}
        uri = web.get("uri", "") or ""
        title = web.get("title", "") or ""
        domain, official = _classify_domain(uri, title)
        citations.append(Citation(title=title, uri=uri, domain=domain, official=official))

    segments: List[GroundedSegment] = []
    for sup in supports:
        seg = (sup or {}).get("segment") or {}
        text = seg.get("text")
        if text is None:
            start, end = seg.get("startIndex", 0), seg.get("endIndex", 0)
            text = answer[start:end] if isinstance(answer, str) else ""
        idxs = [i for i in (sup.get("groundingChunkIndices") or [])
                if isinstance(i, int) and 0 <= i < len(citations)]
        for i in idxs:
            citations[i].supports.append(len(segments))
        segments.append(GroundedSegment(text=text or "", citation_indices=idxs))

    return citations, segments, (gm.get("webSearchQueries") or []), \
        ((gm.get("searchEntryPoint") or {}).get("renderedContent") or "")


async def ground_claim(
    claim: str,
    context_hint: str = "",
    model: Optional[str] = None,
) -> GroundedAnswer:
    """Search and answer in a single grounded Gemini call."""
    if not GEMINI_API_KEY:
        return GroundedAnswer(ok=False, error="GEMINI_API_KEY not configured")
    if not claim or not claim.strip():
        return GroundedAnswer(ok=False, error="empty claim")

    body = {
        "contents": [{"role": "user", "parts": [{"text": _build_prompt(claim, context_hint)}]}],
        "tools": [{"google_search": {}}],
        # No responseSchema: it silently empties groundingChunks/Supports.
        # Temperature/thinking are tuned per model family in gemini_models.
        "generationConfig": {"temperature": 0.0},
    }

    try:
        async with httpx.AsyncClient(timeout=LLM_CONFIG.REQUEST_TIMEOUT) as client:
            r, used = await gemini_models.generate(
                client, body, {"x-goog-api-key": GEMINI_API_KEY}, preferred=model,
            )
            if r is None or r.status_code != 200:
                status = getattr(r, "status_code", "no response")
                logger.warning("Grounded search HTTP %s (%s): %s", status, used,
                               (getattr(r, "text", "") or "")[:300])
                if status == 429:
                    return GroundedAnswer(ok=False, error="Search quota reached; try again later")
                return GroundedAnswer(ok=False, error=f"HTTP {status}")
            payload = r.json()
    except httpx.HTTPError as e:
        logger.warning("Grounded search request failed: %s", e)
        return GroundedAnswer(ok=False, error=f"request failed: {e}")
    except ValueError as e:
        # A 200 whose body is not JSON (proxy error page, truncated stream).
        logger.warning("Grounded search returned a non-JSON body: %s", e)
        return GroundedAnswer(ok=False, error="non-JSON response")

    candidates = payload.get("candidates") or []
    if not candidates:
        reason = (payload.get("promptFeedback") or {}).get("blockReason", "no candidates")
        return GroundedAnswer(ok=False, error=str(reason))

    cand = candidates[0]
    answer = gemini_models.response_text(payload)
    if not answer.strip():
        return GroundedAnswer(ok=False, error="empty answer text")

    fields = _parse_fields(answer)
    citations, segments, queries, suggestions = _extract_grounding(cand, answer)

    return GroundedAnswer(
        ok=True,
        answer_text=answer,
        verdict=fields.get("verdict", ""),
        official_value=fields.get("official_value", ""),
        period=fields.get("period", ""),
        source_org=fields.get("source_org", ""),
        explanation=fields.get("explanation", ""),
        catch=fields.get("catch"),
        citations=citations,
        segments=segments,
        search_queries=queries,
        search_suggestions_html=suggestions,
    )
