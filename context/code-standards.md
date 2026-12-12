# Code standards

These describe the code **as it is**, taken from the source rather than
aspirations. Match the surrounding code. Where the codebase is inconsistent,
the note says which way new code should go.

## Language and runtime
- Python ≥ 3.8 is declared in `setup.py` and `pyproject.toml`. Don't use
  3.10+ syntax (`X | Y` unions, `match`) unless the module has
  `from __future__ import annotations` (as `job_feed.py` and `person.py` do).
  Prefer `typing.Optional` / `List` / `Dict`, as the rest of the package does.
- Everything that touches a page is `async`, using the Playwright async API.
  There is no sync API.

## Structure
- New page types are a `BaseScraper` subclass in `scrapers/<name>.py`,
  exported from `scrapers/__init__.py` and `linkedin_scraper/__init__.py`, and
  registered in `cli/runner.py:_SCRAPER_DEFAULTS` if the CLI should reach them.
- Results are pydantic v2 `BaseModel` classes in `models/`. Top-level models
  have:
  - `to_dict()`, which is `model_dump()`
  - `to_json(**kwargs)`
  - a `field_validator` on `linkedin_url` that checks the URL shape
  - `Optional[...] = None` for scraped fields, and
    `Field(default_factory=list)` for lists
- Internal value objects that are not part of the output schema are
  `@dataclass` (`SavedSearch`, `FeedCard`, `FeedResult`, `AuthSource`).

## Errors
- Raise the most specific subclass of `LinkedInScraperException`
  (`core/exceptions.py`): `AuthenticationError`, `RateLimitError` (with
  `suggested_wait_time`), `ProfileNotFoundError`, `ElementNotFoundError`,
  `NetworkError`, `ScrapingError`. The CLI's exit codes depend on this.
- Optional fields missing from the DOM are `None`, not exceptions. Raise only
  when the page as a whole is wrong: not logged in, rate-limited, or a
  structure change that leaves nothing to parse.
- `RateLimitError` and `AuthenticationError` must propagate out of loops.
  Other per-item failures become warnings; see `JobFeedScraper.collect`.

## DOM access
- Go through `BaseScraper` helpers and `core/utils.py`
  (`extract_text_safe`, `wait_for_element_smart`, `retry_async`,
  `click_see_more_buttons`, `handle_modal_close`).
- LinkedIn A/B-tests its DOM. Where a selector is fragile, try several
  selectors or use structural/URL-based detection; `is_logged_in` was moved to
  URL-based detection for this reason (commit 55f2305).
- Pure parsing of HTML strings uses `lxml` (`job_feed.py`) so it can be unit
  tested without a browser. Prefer that split for new parsing logic.

## Progress and logging
- Report user-visible progress through `self.callback` (`on_start`,
  `on_progress(message, percent)`, `on_complete`, `on_error`).
- Diagnostics go to `logger = logging.getLogger(__name__)`.
- Don't `print` in library code. The only existing prints are in docstring
  examples and in `ConsoleCallback`, whose job is printing.

## Tests
- pytest with `asyncio_mode = auto` (`pytest.ini`), so `async def test_...`
  needs no decorator. Markers are strict: `slow`, `integration`, `e2e`,
  `unit`.
- Anything that needs a live LinkedIn session is `@pytest.mark.integration`.
  Anything that launches a browser should also be marked; 5 existing tests
  aren't (see progress-tracker).
- CLI tests inject fakes through `run_command(..., browser_factory=,
  scraper_factories=, auth_funcs=, env=, cwd=, home=)`; see
  `tests/test_cli_scrapers.py`. Feed tests inject `fetch_page` and
  `detail_scraper`, and feed fixed HTML to `parse_search_fragment`.
- One test file per module, named `tests/test_<module>.py` (CLI modules use
  `test_cli_<module>.py`).
