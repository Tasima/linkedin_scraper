# UI context: the interface contract

This project has no graphical UI. Its user interfaces are the **CLI** and the
**public Python API**, and their callers are often scripts or AI agents that
parse the output. So this file covers the contract those callers depend on.
Changing anything here is a breaking change: treat it the way you would a
redesign of a screen people already use.

## CLI: `linkedin-scraper <command>`
| Command | Input | stdout (JSON) |
|---|---|---|
| `auth status` | auth flags | `{logged_in, auth_source:{kind, value (cookie redacted)}, url}` |
| `auth login` | `--cookie LI_AT` / `--env` / `--manual`, `--timeout` | `{logged_in, mode, saved_session}` |
| `person URL` | `linkedin.com/in/...` | `Person` |
| `company URL` | `linkedin.com/company/...` | `Company` |
| `posts URL` | company URL, `--limit` (10) | `[Post]` |
| `job URL` | `linkedin.com/jobs/view/...` | `Job` |
| `jobs KEYWORDS` | `--location`, `--limit` (10), `--details` | `[url]`, or `[Job]` with `--details` |
| `feed` | `--search KW[@LOC]`…, `--search-file F`…, `--since`/`--since-hours`/`--since-days`, `--timeout` (600 s), `--max-results` (200), `--max-pages` (20), `--page-delay` (2), `--detail-delay` (1) | `[JobFeedItem]` |
| `schema MODEL` | `person`/`company`/`post`/`job`/`feed`/`all` | JSON Schema; no browser, no auth |

Common flags (`cli/parser.py:_build_common_parent`):
- `--session FILE`, `--cookie LI_AT`
- `--headed`, `--engine chromium|firefox|webkit` (default chromium; stealth launch args apply to chromium only), `--no-stealth`
- `-o/--output FILE`, `--compact`, `-v/--verbose`, `--json-error`

## Stream rules
- **stdout carries only the JSON result.** Never print anything else to stdout
  from CLI code paths.
- stderr carries progress (`-v`, via `StderrProgressCallback`), errors, and for
  `feed`, one `{"warning": ...}` line per warning, plus
  `{"partial": true, "reason", "count"}` when the result is partial.
- Errors go to stderr as text by default. With `--json-error` (always on for
  `feed`) they are a JSON object: `{error_type, message, hint, ...}`.

## Exit codes (`cli/errors.py`)
| Code | Meaning |
|---|---|
| 0 | OK |
| 1 | Unclassified error |
| 2 | Usage: `CliUsageError` (bad flags, bad URL shape, bad `--since`) |
| 3 | `AuthenticationError` |
| 4 | `RateLimitError` (payload includes `suggested_wait_seconds`) |
| 5 | `ProfileNotFoundError` / `ElementNotFoundError` |
| 6 | `NetworkError`, including a missing Playwright browser binary |
| 7 | `ScrapingError` (usually means LinkedIn's DOM changed) |
| 8 | Partial `feed` result |
| 130 | Ctrl-C |

Every classified error carries an actionable `hint`. A new exception type needs
a branch in `classify_error` and a test in `tests/test_cli_errors.py`.

## Auth source precedence (`cli/session.py:resolve_auth_source`)
1. `--session FILE` (must exist)
2. `$LINKEDIN_SESSION_PATH` (must exist)
3. `--cookie`
4. `$LINKEDIN_LI_AT`
5. `./linkedin_session.json`
6. `~/.config/linkedin-scraper/session.json`

If none is found, the command fails with exit 3. URLs are validated before
Playwright starts, so a bad URL fails fast with exit 2.

## Public Python API
Everything in `linkedin_scraper/__init__.py:__all__`:
- `BrowserManager` and the auth functions
- the six scrapers and `SavedSearch`
- the seven exception classes
- the five callbacks
- the twelve models

Renaming or removing any of these is a breaking change.
