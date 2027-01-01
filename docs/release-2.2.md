# Release 2.2: passages, revisions, shareable checks

Branch `feat/number-one`, cut from `main` at `e80cf10`. What changed, how to turn each part off, and how
to take it back out.

## What changed

| # | Change | Where | Commit |
|---|---|---|---|
| 1 | "Inflation is 3%" is read against the newest month that has a 12-month rate, not last year's average | `evidence/sources/bls.py`, `cpi_local.py` | `6ef21c6` |
| 2 | `POST /v2/check`: a passage is cut into its claims and each is checked on its own | `claims/splitter.py`, `services/check_text.py`, `routes/check.py` | `d43a38c` |
| 3 | A claim that matches a figure since revised is labelled "Accurate when published"; a year's real GDP growth joins the first-release check | `services/derived.py`, `services/presentation.py` | `939875c` |
| 4 | The result card shows a passage claim by claim, how each claim was read, confidence, the date, and "Copy link"; `GET /c?claim=` is a check's own page | `extension/result-view.js`, `routes/share.py`, `static/app.js` | `686478e` |
| 5 | Extension 2.2.0 checks every claim in highlighted text; no new permission | `extension/` | `3392e08` |
| 6 | Home page sections; `/methodology` and `/developers`; privacy policy updated | `backend/static/`, `routes/pages.py` | `1a7529f` |
| 7 | `POST /mcp`: the checks as tools for assistants | `routes/mcp.py` | `f703451` |
| 8 | `make eval-live`: the eval set against the deployed service, free | `eval/remote.py` | `6229bf8` |
| 9 | Text nobody typed as a claim is held to more: a figure must be written as its measure is written, a bare figure is not run through the engine, and a figure 20x off gets no verdict on free data | `claims/splitter.py`, `services/check_text.py`, `services/verify_v2.py` | `d319f35` |
| 10 | Four misreadings fixed (a year that names an event, a month without its year, an age word dropped, one industry's jobs); "fell to X in a year" is checked month by month; a year's 12-month change (inflation, wages) is also read as December on December | `claims/parser.py`, `services/verify_v2.py` | `d7e517d` |
| 11 | Check a page by its link: `{"url": ...}` to `/v2/check`, on the site, in the side panel and as the `check_page` tool | `utils/safe_fetch.py`, `claims/article.py`, `services/check_link.py` | `af2552c` |
| 12 | CDC: deaths from COVID-19, firearms and homicide, national or by state | `services/health.py`, `evidence/sources/cdc.py` | `159b0f8` |
| 13 | "Wages are up X%": the 12-month change in average hourly earnings | `claims/metrics.py` | `934b74c` |
| 14 | News wording read as written: the jobs report's and the GDP release's own sentences, a quarter named by its months, "rose 0.1 point to 4.2%" (the level is 4.2%). Six misreadings fixed: how far a rate moved taken for the rate, a date a change is counted from taken for its period, a one-month change taken for a 12-month one, "the number of people working part time" taken for the population, a wire dateline taken for a place, "its lowest going back to 2022" taken for the year | `claims/parser.py`, `claims/geography.py`, `claims/metrics.py` | see `git log` |
| 15 | A page's own date dates what it names without a year ("in October", "last month", "the third quarter"); pages on sites whose layout hid the story are now read; "READ MORE" lines are not; a figure must sit near its measure; a figure stated twice is checked once | `claims/article.py`, `claims/splitter.py`, `services/check_text.py`, `services/check_link.py` | see `git log` |
| 16 | A month's jobs count is held to the report that first gave it, and to the two after it, before it is called wrong; GDP's second and third estimates count the same way. A story of 2 October 2026 saying 29,000 jobs were added in September was "Contradicted" by the revised 60,000 | `services/derived.py` | see `git log` |
| 17 | "92% had health insurance coverage" is the insured share, which Census publishes; it was read as the uninsured rate and marked Contradicted against 8.2% | `claims/metrics.py` | see `git log` |
| 18 | A shared check's link preview shows a picture that says its verdict (five fixed images, nothing drawn per request; since replaced by a true-or-false picture of the claim, `SHARE_CARDS=off` returns to these) | `routes/share.py`, `static/og-*.png` | see `git log` |
| 19 | Declined, where each was given a verdict on something it does not say: a target or a forecast ("the 2% inflation target"), how far a level moved ("added $1 trillion to the national debt"), GDP as a denominator ("debt to GDP rose to 99%"), a share of a change, another measure (natural rate, Supplemental Poverty Measure), more subgroups, a U.S. territory or another country's state read as the nation, a newspaper or university read as its state | `claims/parser.py`, `claims/geography.py` | see `git log` |
| 20 | On a page: a sentence that names no place, after text about another country or a state, is listed only if the official figure agrees; sentences about what would, could or is proposed to happen are skipped | `claims/splitter.py` | see `git log` |
| 21 | A claim that states a figure is no longer answered as a claim about direction ("private payrolls rose by 150,000" was Supported because total payrolls rose) | `services/derived.py` | see `git log` |
| 22 | `make eval-news`: 34 real sentences from releases, wire stories and encyclopedia articles, 13 of which must be declined; two known gaps are kept as misses | `eval/news_claims.jsonl`, `eval/remote.py` | see `git log` |
| 23 | A year's GDP in dollars is held to the figure published at the time before it is called wrong (2011 was $15.09 trillion when written, $15.60 trillion today); a mid-year estimate of a year is not that year's figure | `services/derived.py`, `claims/parser.py` | see `git log` |
| 24 | Declined in a typed claim too: what would, could or might happen, a conditional ("if"), a proposed figure ("raising the minimum wage to $10.10"), and an amount something was changed by ("reduced the uninsured by 10 percent") | `claims/parser.py` | see `git log` |
| 25 | `said_on`: the day a claim was made. A claim with no period is then held to the figure that was newest that day; a mismatch gives no verdict. Without it, the answer says today's figure was assumed. On the site (a date box), in `/v2/check` and in the `check_claim` tool | `services/verify_v2.py`, `routes/check.py`, `static/` | see `git log` |

Nothing that existed was removed. `/verify`, `/v2/verify` and `/v2/lookup` answer as before, so every
installed extension keeps working.

## What it costs

Nothing new. A passage of two or more claims, a shared link and every `/mcp` tool run on free
government data only: no dataset picker, no interpreter, no web search. One claim on its own still gets
the full pipeline, behind the same daily caps as before (`utils/spend_guard.py`). The paid step for one
claim of a passage runs only when a person presses "Search further".

Change #3 removes a paid call: "real GDP grew 2.5% in 2023" used to go to web search and is now settled
from the Federal Reserve's archive.

A page checked by its link is downloaded by the server. The fetcher refuses anything not on the public
web (private and reserved addresses, non-standard ports, bare IP addresses), checks every redirect the
same way, and identifies itself honestly, so sites that refuse automated readers (AP, Reuters, NPR and
others) cannot be read; the answer says so. Government sites, Wikipedia, PBS and PolitiFact can.

Each claim of a passage is one request to an agency, so `/v2/check` has its own, smaller allowance per
visitor (6 a minute, 60 a day) and checks at most 12 claims per request.

## Switches (Vercel environment variables, no deploy needed beyond a restart)

| Variable | Default | Effect when changed |
|---|---|---|
| `MULTI_CLAIM` | `on` | `off`: `/v2/check` treats any text as one claim, exactly as `/v2/verify` does. The site and extension keep working. Use this first if the splitter misreads real text. |
| `MCP_ENABLED` | `on` | `off`: `/mcp` answers 404. |
| `CHECK_LINKS` | `on` | `off`: no page is fetched; a link is refused with a message to paste the text. Use this if the page fetcher ever misbehaves. |
| `CHECK_MAX_CLAIMS` | `12` | Claims checked per request (1–25). |
| `CHECK_MAX_CHARS` | `8000` | Longest passage (600–12,000). |
| `CHECK_PER_MINUTE`, `CHECK_PER_DAY` | `6`, `60` | Passage checks per visitor. |
| `CHECK_CONCURRENCY` | `4` | Claims of one passage checked at once (1–8). |
| `PUBLIC_BASE_URL` | the Vercel address | Where "Copy link" points. Set it when the site moves to its own domain. |

## Rolling back

From least to most drastic:

1. **One behaviour:** flip its switch above.
2. **One feature:** revert its commit. Each row of the first table is one commit that can be reverted on
   its own, newest first: `git revert <sha>`. Reverting #4 also needs #5 and #6 reverted (they use its
   card). Reverting #2 needs #4–#8 reverted.
3. **A route only:** delete its `include_router` line in `backend/main.py`. Each new route is its own
   module in `backend/routes/`.
4. **The whole release:** in Vercel, promote the previous production deployment (instant, no code
   change), or `git revert` the merge commit.

The extension is separate from the server:

- Extension 2.2 falls back to `/verify` when `/v2/check` is missing, so rolling the server back does not
  break it.
- To roll the extension back, upload the 2.1.3 package again with a higher version number (the Chrome Web
  Store does not accept a lower one). The 2.1.3 source is the `extension/` folder at `e80cf10`.

## Verified

- 1,648 tests pass (`make test`); 1,154 before this branch.
- By hand, against live agency data, on a local server without agency keys: the passage check, the
  revision label, the shared page and its link preview tags, the home page, both new pages, and a full
  `/mcp` exchange (initialize, tools/list, tools/call).
- The side panel's layout, in a browser harness that stands in for Chrome's extension APIs.
- Link checks against real pages (a BLS news release, a Wikipedia article) and against addresses that must
  be refused (a cloud metadata address, localhost, a video site).
- The new CDC checks against the live data.cdc.gov service: eight claims, all answered with no model call.
- On the preview build, with the real agency keys: wage growth, the CDC checks, "fell to 3.9% in 2021" and
  "inflation hit 9.1% in 2022" answered from live data with no model call; the two sentences that must not
  get a verdict did not.
- The first live test run against production: 28 of 28, recorded in `backend/eval/results/2026-11-17.json`.
- QuanTemp (SIGIR 2024), the 835 U.S. statistical claims of its test split, run on production on
  17 November 2026 before changes #24 and #25: 20 read as checkable, 6 given a verdict, all 6 wrong
  readings. Each kind is held by a test in `tests/test_said_on.py`. With #24 and #25, none of the six is
  given a verdict. The data is licensed CC BY-NC and is not in the repository.
- On the preview build of 17 November 2026, free data only, no model call: the first test set, 28 of 28;
  the news set, 32 of 34, the two misses being the two rows marked as known gaps (the Census Bureau's
  CPS ASEC poverty and coverage rates, which are not wired). Neither set has been run on production
  since these changes: run `make eval-live` and `make eval-news` after the merge.
- Changes #19 and #20 against ten encyclopedia articles on the U.S. economy, the same way: 24 sentences
  that would have been given a wrong or unfounded verdict are each held by a test.
- Changes #14 and #15 against 20 real, dated wire stories and five agency releases, read live. Every
  sentence picked was read by eye; each misreading found became a fix with a test
  (`tests/test_news_wording.py`, `tests/test_page_date.py`).

## Not verified, or not done

- **The extension in Chrome itself.** The panel was exercised in a harness, not loaded as an unpacked
  extension. Load `extension/` at `chrome://extensions` and check: right-click a paragraph, the passage
  list, "Search further", "Copy link", Recent.
- **`/mcp` with a real assistant.** It was driven with hand-written protocol messages only.
- **A published benchmark.** `make eval-live` needs this branch deployed (it calls `/v2/check`). Run it
  after deploy; it writes `backend/eval/results/latest.json` and refuses to print an accuracy figure if a
  source was down. No accuracy number is claimed anywhere on the site.
- **Census and BEA paths locally.** Those need keys that live only on the server. They are covered by
  the existing tests against captured agency payloads.
- **Source stance labels** (supports / contradicts) on web-search answers. That changes the prompt of the
  paid search step and needs a paid evaluation run to prove verdicts do not move.
- **In-page highlighting** ("scan this page"). Decided against: it needs the `activeTab` and `scripting`
  permissions, and the extension deliberately has neither (`tests/test_extension_permissions.py`).
  Highlighting an article and right-clicking, or pasting its link, gives the same answers.
- **Spanish.** The engine reads English only.
- **Terms of use, a custom domain, one brand name.** Decisions for the owner.

## Things to know

- `/c?claim=` puts the claim in a web address. The page is marked `noindex`, escapes everything it
  shows, and takes nothing about the result from the address.
- The eval set's three other-country rows changed from "no verdict" to the World Bank's figures, because
  the engine has answered those since the World Bank adapter was added.
- `README.md` is also modified on the `docs/readme-promo` branch; expect to merge the two by hand.
- Change #14 alters answers for typed claims too, the same way: "the unemployment rate rose 0.3% in 2023",
  "wages are up 3.1% from October 2025" and "wages rose 0.4% in October from September" now get "Can't
  verify" (and the full search) where they were checked against the wrong figure. "Real GDP fell at an
  annual rate of 0.6 percent" was read as a rise and is now read as a fall.
- Change #15 only applies to a page fetched by its link, and only when the page states its date. To turn
  it off without a deploy, `CHECK_LINKS=off` stops page checks altogether; to take it out, revert its
  commit.
- Changes #9 and #10 alter answers for typed claims too, always toward declining rather than guessing:
  a claim dated only by an event ("after the 2008 financial crisis"), a month with no year, an age group
  the series lacks, or one industry's jobs now gets "Can't verify" (and the full search) where it used to
  get a verdict against the wrong figure.
