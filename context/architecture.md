# Architecture

The diagram is `docs/architecture.drawio`. Pages 2, 3 and 6 are generated from
the AST by `tools/gen_drawio.py`. Pages 1, 4 and 5 are hand-laid in that same
script, and its `verify()` step fails if a function they name disappears. After
changing modules, classes, imports, `cli/runner.py` dispatch or
`JobFeedScraper.collect`, run `python3 tools/gen_drawio.py`.

## Layers (callers above callees)
| Layer | Path | Responsibility |
|---|---|---|
| Package entry | `linkedin_scraper/__init__.py`, `__main__.py` | Re-export the public API; `python -m linkedin_scraper` runs the CLI |
| CLI | `cli/` | argparse (`parser.py`), dispatch + JSON output (`runner.py`), auth-source resolution + URL validation (`session.py`), exception → exit code (`errors.py`), stderr progress (`callbacks.py`) |
| Scrapers | `scrapers/` | One class per LinkedIn page type, all extending `BaseScraper` |
| Core | `core/` | `BrowserManager` (Playwright lifecycle, session save/load), `auth` (login methods, `is_logged_in`), `utils` (retry, rate-limit detection, scrolling, "see more"), `exceptions` |
| Models | `models/` | pydantic v2 result types |
| Callbacks | `callbacks.py` | `ProgressCallback` hooks: `on_start`, `on_progress`, `on_complete`, `on_error` |

Dependencies point downward only: CLI → Scrapers → Core / Models / Callbacks.
Core never imports Scrapers or CLI.

## The scraper contract
```python
scraper = PersonScraper(page, callback=SilentCallback())  # page = browser.page
person: Person = await scraper.scrape("https://www.linkedin.com/in/<user>/")
```
- Constructor: `(page: playwright Page, callback: ProgressCallback | None)`.
- Entry method: `scrape(url)` returns a pydantic model (`Person`, `Company`,
  `Job`), or `list[Post]` for `CompanyPostsScraper`.
- Two exceptions to that:
  - `JobSearchScraper.search(keywords, location, limit)` returns `list[str]`
    URLs.
  - `JobFeedScraper.collect(searches, cutoff, ...)` returns a `FeedResult`
    dataclass whose `items` are dicts matching the `JobFeedItem` schema.
- Shared helpers live on `BaseScraper` (`scrapers/base.py`):
  `navigate_and_wait`, `ensure_logged_in`, `check_rate_limit`,
  `safe_extract_text`, `safe_click`, scrolling. Use them rather than calling
  Playwright directly.
- `PersonScraper` (1,260 LOC) is the largest module and does most of the DOM
  parsing.

## Authentication flow
1. The caller creates `BrowserManager(headless, engine, stealth)` as an async
   context manager.
2. Then it does one of:
   - `browser.load_session(path)`
   - `login_with_cookie(page, li_at)`, which sets the cookie, opens /feed and
     polls `is_logged_in`
   - `login_with_credentials(page)`, which reads `.env`
   - `wait_for_manual_login(page)`, which needs a headed browser
3. `browser.save_session(path)` persists cookies and storage for reuse.
4. Scrapers call `ensure_logged_in()` and raise `AuthenticationError` if the
   page is not authenticated.

The CLI decides which source to use with `cli/session.py:resolve_auth_source`.
The precedence is in ui-context.md.

## Job feed pipeline (`scrapers/job_feed.py`)
This uses LinkedIn's **guest** search fragment endpoint
(`jobs-guest/jobs/api/seeMoreJobPostings/search`), not the logged-in search
page, because it:
- honours the location filter
- exposes `<time datetime>` absolute dates
- supports `start=` paging, `f_TPR=` recency and `sortBy=DD`

The flow:
1. `_parse_feed_searches`: `--search "KW@LOC"` and `--search-file` are parsed
   into `SavedSearch` values and deduped.
2. `resolve_cutoff` turns `--since`, `--since-hours` or `--since-days` into a
   UTC lower bound (default: 24h).
3. Per search, per page: guards (`max_pages`, deadline, `max_results`) →
   `build_search_url` → fetch → `_check_blocked` (URL) →
   `parse_search_fragment` (lxml) into `FeedCard` values.
4. Zero cards: `_scan_blocked_text` and `_classify_empty_response` decide
   whether the page was blocked or simply empty.
5. Per card:
   - older than the cutoff → skip
   - already seen → `_merge_card`
   - otherwise `JobScraper.scrape` fills in the description
     (`RateLimitError`/`AuthenticationError` propagate; any other failure
     becomes a warning)
6. The search stops when a whole page is older than the cutoff, there are no
   new ids, or there are 0 raw cards.
7. `finalize_items` dedupes by job id and sorts newest first, giving
   `FeedResult(items, reason, warnings, ...)`. `reason` is `timeout`,
   `max-results` or `max-pages`; when it is set, the result is partial
   (exit 8).

Date semantics: `postedAt` is the original post date, treated as end of day
UTC. A repost does not re-enter the window. This is documented in
`_posted_timestamp`.

## Testability seams
`cli/runner.py:run_command` takes `env`, `cwd`, `home`, `browser_factory`,
`scraper_factories` and `auth_funcs` as keyword arguments, so CLI tests inject
fakes and never start a browser. `JobFeedScraper` takes `fetch_page` and
`detail_scraper` for the same reason. New CLI behaviour should go through
these seams instead of patching.
