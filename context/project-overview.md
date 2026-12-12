# Project overview

## What this is
`linkedin_scraper` is an async Python library, plus a `linkedin-scraper` CLI,
that drives a real browser (Playwright) to read LinkedIn pages and return them
as typed data (pydantic models, or JSON on stdout).

It can scrape:
- person profiles (experience, education, interests, accomplishments, contacts)
- company pages
- company posts
- single job postings
- job search results (URLs, optionally with details)
- a time-windowed **job feed**: several saved searches merged, deduped, sorted
  newest first, with descriptions

## Provenance
This is a fork of `joeyism/linkedin_scraper` at version 3.1.4 (Apache 2.0).
The CLI and job-feed work came from upstream (Nov 2026). This fork's own
changes start at PR #1 (review fixes, 12 Dec 2026). The upstream URLs in
`setup.py` / `pyproject.toml` still point at joeyism.

## Who uses it
- **Python callers:** `from linkedin_scraper import PersonScraper, BrowserManager, ...`
- **Shell callers and AI agents:** `linkedin-scraper <command> ...`. The CLI is
  built for machine use: stdout is pure JSON, failures carry a stable exit code
  and a hint.

## Scope
- Read-only scraping of pages the authenticated account can already see.
- Authentication by saved Playwright session, `li_at` cookie, `.env`
  credentials, or a manual (headed) login.

## Non-goals
- No writes to LinkedIn (messaging, connecting, posting).
- No storage layer. `requirements.txt` lists sqlalchemy, psycopg2 and py2neo,
  but nothing imports them; see progress-tracker.
- No evasion of LinkedIn's security challenges. A detected challenge raises
  an error rather than being bypassed. Stealth means basic launch flags only
  (`core/browser.py`).

## Key commands
```bash
pip install -e .            # package + console script
playwright install chromium # browser binary
pytest -m "not integration" # unit tests (some still need Chromium, see progress-tracker)
python3 tools/gen_drawio.py # regenerate docs/architecture.drawio
```
