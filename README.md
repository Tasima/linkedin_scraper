# LinkedIn Scraper

[![Tests](https://github.com/Tasima/linkedin_scraper/actions/workflows/tests.yml/badge.svg)](https://github.com/Tasima/linkedin_scraper/actions/workflows/tests.yml)
[![Python 3.8+](https://img.shields.io/badge/python-3.8+-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)

Async LinkedIn scraper built with Playwright for extracting profile, company, post, and job data from LinkedIn, usable as a Python library or as a JSON-emitting command-line tool.

> **This is a fork of [joeyism/linkedin_scraper](https://github.com/joeyism/linkedin_scraper)** (based on upstream v3.1.4) with additional bug fixes and CI. See [What's different in this fork](#whats-different-in-this-fork).

## What's different in this fork

Fixes on top of upstream 3.1.4, each covered by a regression test in `tests/test_review_fixes.py`:

- **`feed` no longer aborts on normal job titles.** Block-page detection used substring matching, so titles like "Product Design Intern" ("sign in") or "Catalog Integration" ("log in") ended the run with an auth error. It now only inspects responses that contain no job cards.
- **No false rate-limit errors from page content.** A job description or profile mentioning "rate limiting" raised `RateLimitError`. The text check now applies only to short, error-like pages.
- **Profile URLs without a trailing slash work.** `https://www.linkedin.com/in/someone` previously produced empty experience/education/interests/accomplishments.
- **Correct errors and exit codes for `person`.** An expired session now exits `3` and a rate limit exits `4` (previously both exited `7`); `PersonScraper` re-raises `AuthenticationError`/`RateLimitError` instead of wrapping them.
- **Rate limits stop a profile scrape.** Section scrapers no longer swallow rate-limit errors and keep loading pages.
- **Overlapping `feed` searches keep paging.** A page of jobs already collected by an earlier search no longer ends the current search.
- **Python 3.8 imports again**, matching `requires-python >=3.8`.
- `--version` reports the real version, `safe_click` actually retries, and job `company_linkedin_url` is always an absolute company URL.
- **CI**: the test suite runs on Python 3.8, 3.11 and 3.13 for every push and pull request, with a Postgres service for the database tests.

## Installation

Install this fork directly from GitHub:

```bash
pip install git+https://github.com/Tasima/linkedin_scraper.git
playwright install chromium
```

> `pip install linkedin-scraper` installs upstream's PyPI release, which does **not** include the fixes above.

For development:

```bash
git clone https://github.com/Tasima/linkedin_scraper.git
cd linkedin_scraper
pip install -e . pytest pytest-asyncio
playwright install chromium
```

## Quick Testing

After installing, create a session and run the samples:

```bash
python samples/create_session.py
python samples/scrape_company.py
python samples/scrape_person.py
```

---

## Features

- **Person Profiles** — name, location, about, open-to-work status, experience, education, interests, accomplishments (certifications, honors, publications, patents, courses, projects, languages, organizations), and contact info
- **Company Pages** — overview, website, industry, size, headquarters, type, founded year, specialties, headcount, showcase/affiliated pages, and (opt-in) employees with name, title and profile link
- **Company Posts** — post text, reactions/comments/reposts counts, posted date, images
- **Jobs** — single postings, keyword/location search, and a time-windowed, deduplicated **job feed** across multiple saved searches
- **CLI** — `linkedin-scraper` command with pure-JSON stdout, JSON Schema output, and semantic exit codes
- **Async/Await**, **Pydantic models**, **progress callbacks**, and **session reuse**

## Command-line interface

Installing the package provides a `linkedin-scraper` command (also available as `python -m linkedin_scraper`). Every command prints **pure JSON on stdout**; errors, hints and `--verbose` progress go to stderr. Run `linkedin-scraper <command> --help` for full details.

### Typical workflow

```bash
# 1. Check whether the resolved session/cookie is logged in
linkedin-scraper auth status

# 2. If not, create a session file (default: ./linkedin_session.json)
linkedin-scraper auth login --cookie "$LINKEDIN_LI_AT"   # li_at cookie from your browser
linkedin-scraper auth login --env                        # LINKEDIN_EMAIL / LINKEDIN_PASSWORD
linkedin-scraper auth login --manual --timeout 300       # opens a browser for login/2FA

# 3. Inspect output fields offline
linkedin-scraper schema person

# 4. Scrape
linkedin-scraper person https://www.linkedin.com/in/williamhgates/ -o gates.json
linkedin-scraper company https://www.linkedin.com/company/microsoft/ --compact
linkedin-scraper posts https://www.linkedin.com/company/microsoft/ --limit 5
linkedin-scraper job https://www.linkedin.com/jobs/view/4457057735/
linkedin-scraper jobs "software engineer" --location "Toronto" --limit 5 --details
linkedin-scraper companies --industry mining --location zimbabwe --limit 500
```

### Company pages

`company` reads the About tab: the overview fields, `headcount` (LinkedIn's "associated members" count, not the `company_size` range), and the related pages LinkedIn shows in its "Affiliated pages" rail. Links to `/showcase/` pages go in `showcase_pages` and links to `/company/` pages go in `affiliated_companies`. Signed in, LinkedIn shows only about 3 of these and no follower counts, so `followers` is `null` there.

`--employees N` also opens the People tab and collects up to N employees as `{name, designation, linkedin_url}`, clicking "Show more results" as needed. `designation` is the headline shown on the card; it comes from the page text, which LinkedIn doesn't truncate, so profiles are never opened. Out-of-network "LinkedIn Member" cards are skipped. The default of 0 skips the People tab.

```bash
linkedin-scraper company https://www.linkedin.com/company/microsoft/ --employees 50
```

### Company search

`companies` pages through LinkedIn's company search with industry and headquarters-location filters and prints a JSON array of `{linkedin_url, name, industry, location, followers}`. `--industry` and `--location` take LinkedIn's numeric ids and can be repeated; `mining` and `zimbabwe` work as shortcuts. To find another id, apply the filter in LinkedIn's UI and read `industryCompanyVertical` or `companyHqGeo` from the page URL. `--details` also scrapes each full company page, one navigation per company; add `--employees N` to collect employees for each one too.

```bash
linkedin-scraper companies --industry mining --location zimbabwe --limit 500 -o zim_mining.json
linkedin-scraper companies "gold" --industry 56 --location 101367137 --limit 20 --details
```

The location filter is looser than "headquartered in": a Zimbabwe search also returns some companies whose listed location is Johannesburg, London or Perth but that operate in Zimbabwe. Check the `location` field if you need HQ only. LinkedIn shows about 100 pages of 10 results per search at most. If a search hits that ceiling, split it with keywords or narrower filters.

### Local business database

`db` keeps a list of businesses in a local Postgres database (the official `postgres:17` image via `docker-compose.yml`) and records whether each one's LinkedIn page turns up in a LinkedIn company search. It needs the `db` extra.

```bash
pip install -e ".[db]"
docker compose up -d                        # creates the schema on first start
linkedin-scraper db migrate                 # applies any newer migrations
linkedin-scraper db import businesses.csv   # insert or refresh by id; keeps verification results
linkedin-scraper db verify --limit 50 -v    # needs a LinkedIn session, like `companies`
linkedin-scraper db find --city harare --size 11-50 --verified verified
```

The connection comes from `--dsn`, then `$DATABASE_URL` (environment or `.env`), then `postgresql://linkedin:linkedin@localhost:5432/linkedin`, which matches the compose defaults. Set `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` or `POSTGRES_PORT` in `.env` to change them.

The CSV needs these columns: `id` (the LinkedIn slug), `linkedin_url`, `name`, `industry`, `size`, `founded`, `locality` (stored as `city`; a `city` column also works), `region`, `country` and `website`. Blank values are stored as NULL, and a `founded` of `0` is stored as NULL.

`verified` is NULL until a business is checked. `db verify` first searches for the business's name with the Zimbabwe HQ filter. When the search misses, it opens the business's page directly to find out why, unless you pass `--no-direct-check`. The result is one of these statuses:

| `verified` | Meaning |
|---|---|
| `VERIFIED` | The search returned the business's `/company/<slug>` page. |
| `NOT_FOUND` | The search missed it, but the page exists. |
| `DELETED` | The page redirects to `/company/unavailable/`. |
| `MOVED` | The page redirects to another slug, which is saved in `resolved_linkedin_url`. |

`verified_at` records when the check ran. `db verify` saves each result as it goes. A rate limit (exit 4) or an expired session (exit 3) stops the run, and the next run carries on from there. LinkedIn caps searches per account, so verify in batches. `--recheck` re-checks rows that were already checked, oldest check first. `--id SLUG` (repeatable) checks specific businesses whatever their state. `db find --verified` takes `verified`, `not_found`, `deleted`, `moved`, `unchecked` or `any`.

`CompanyScraper` (and `linkedin-scraper company`) also recognises these redirects. A deleted page raises `ProfileNotFoundError` (exit 5). For a moved page, the returned `Company` has the new URL in `linkedin_url`.

`db find` prints `Business` objects (`linkedin-scraper schema business`). Their `linkedin_url` is always `https://www.linkedin.com/company/<slug>/`, so it can be passed straight to `linkedin-scraper company` or `CompanyScraper.scrape`:

```python
from linkedin_scraper.db import BusinessRepository, connect

with connect() as conn:
    repo = BusinessRepository(conn)
    business = repo.get("washup-zimbabwe")
    harare = repo.find(city="harare", verified="VERIFIED", limit=20)   # verified=None: not checked yet
    company = await CompanyScraper(browser.page).scrape(business.linkedin_url)
```

### Shortlists: site creation and audit

Two tables sort companies by whether they have a website:

- `site_creation_shortlist`: no website (NULL or blank)
- `audit_shortlist`: has a website (any URL, a Facebook page included)

Rows come from two places, and `source` records which:

```bash
linkedin-scraper db migrate                                   # creates the tables (migration 003)

# From the businesses table, using the stored website (no LinkedIn traffic)
linkedin-scraper db shortlist build                           # filters as in `db find`
linkedin-scraper db shortlist build --city harare --verified verified

# From a LinkedIn search: opens each result's About page for its website
linkedin-scraper companies "gold" --industry mining --location zimbabwe --limit 20 --shortlist -v

# Read them back
linkedin-scraper db shortlist list site-creation --limit 20
linkedin-scraper db shortlist list audit --source linkedin_scrape --location harare
linkedin-scraper db shortlist list audit --limit 0 --csv audit.csv
```

- A company (LinkedIn slug) is on at most one list. Writing it again refreshes its row and moves it if its website appeared or went away. `first_source` and `added_at` survive the move; `source` and `source_detail` show the latest write.
- `db shortlist build` leaves out businesses whose page was found `DELETED` or `MOVED`. It never overrides a row last written by a LinkedIn scrape, because the scrape read the live page.
- `companies --shortlist` writes the scraped pages to the shortlists only; `businesses` is not changed. It links `business_id` when the slug is already in `businesses`. A page that fails is listed in `failed`. A rate limit (exit 4) or an expired session (exit 3) stops the run and keeps what was saved. `--delay` (default 8 s plus jitter) spaces out the page loads.
- Row shape: `linkedin-scraper schema shortlist`. `location` is "city, region" for DB rows and LinkedIn's headquarters text for scraped rows.

What was deliberately left out is listed in [docs/FOLLOWUPS.md](docs/FOLLOWUPS.md).

### Discovery source for OpenOutFind

`discovery` answers OpenOutFind's people searches in BetterContact Lead Finder's API shape, from a local Postgres index filled from LinkedIn company pages. OpenOutFind's walk, qualifier and export run unchanged against it. It needs Python 3.11+ and the `discovery` extra.

```bash
pip install -e ".[discovery]"
linkedin-scraper db migrate                                # migration 004
linkedin-scraper discovery index --city harare --limit 20  # company pages + People tabs
linkedin-scraper discovery index --search gold --industry-id mining --location-id zimbabwe --country Zimbabwe
linkedin-scraper discovery profiles --limit 50             # real titles and places, ~2 page loads each
linkedin-scraper discovery stats
LINKEDIN_DISCOVERY_TOKEN=... linkedin-scraper discovery serve -v
```

- Point the fork at it with `OPENOUTFIND_LEAD_FINDER_URL=http://127.0.0.1:8765/api/v2/lead_finder/async` and `OPENOUTFIND_LEAD_FINDER_KEY` set to the same token. Rows from this source are never shared with the OpenOutFind hub.
- Matching is the fork's own: a copy of its analyzers, checked by a parity test against its `Terms.matches`. Filters it cannot search on are refused with a 422 and the reason, not answered with an empty page.
- `discovery search --filters JSON` runs one search without HTTP. Rows conform to `linkedin-scraper schema discovery-row`.

Field mapping, refusals, and what is still open: [docs/discovery-adapter.md](docs/discovery-adapter.md).

### Job feed

`feed` runs one or more saved searches, pages through results newest-first, keeps postings inside a time window, deduplicates by posting id, and prints one flat JSON array of `{title, url, company, location, postedAt, description}`.

```bash
linkedin-scraper feed --search "software engineer @ Toronto" --since-hours 24
linkedin-scraper feed --search-file saved_searches.json --since-days 7 --max-results 100
linkedin-scraper feed --search "ml engineer" --since 2026-11-25 --timeout 300 --compact -o feed.json
```

`--search-file` accepts `["kw @ loc", ...]`, `[{"keywords": ..., "location": ...}]`, or `{"searches": [...]}`. `postedAt` is the posting's original date (day resolution). If the run stops early on `--timeout`, `--max-results` or `--max-pages`, stdout still holds the partial array, stderr gets `{"partial": true, "reason": ..., "count": N}`, and the exit code is `8`.

### Auth precedence (first match wins)

1. `--session PATH`
2. `$LINKEDIN_SESSION_PATH`
3. `--cookie LI_AT`
4. `$LINKEDIN_LI_AT`
5. `./linkedin_session.json`
6. `~/.config/linkedin-scraper/session.json`

### Exit codes

| Code | Meaning |
|------|---------|
| 0 | Success (for `feed`: complete run, including zero matches) |
| 2 | Invalid arguments, missing explicit session file, or malformed URL |
| 3 | Authentication / challenge (missing or expired session, authwall, checkpoint) |
| 4 | Rate limit or CAPTCHA (`suggested_wait_seconds` in the JSON error) |
| 5 | `ProfileNotFoundError` / `ElementNotFoundError` |
| 6 | Network error or missing Playwright Chromium |
| 7 | Scraping/parse failure (DOM changed; try `--headed`) |
| 8 | Partial `feed` run |

Pass `--json-error` to get errors as JSON objects (`{error_type, message, hint, ...}`) on stderr; `feed` always does this.

## Library usage

### Person

```python
import asyncio
from linkedin_scraper import BrowserManager, PersonScraper

async def main():
    async with BrowserManager(headless=False) as browser:
        await browser.load_session("linkedin_session.json")

        scraper = PersonScraper(browser.page)
        person = await scraper.scrape("https://www.linkedin.com/in/williamhgates/")

        print(f"Name: {person.name}")
        print(f"Location: {person.location}")
        print(f"Open to work: {person.open_to_work}")
        print(f"Current role: {person.job_title} at {person.company}")
        print(f"Experiences: {len(person.experiences)}")
        print(f"Education: {len(person.educations)}")

asyncio.run(main())
```

### Company

```python
import asyncio
from linkedin_scraper import BrowserManager, CompanyScraper

async def scrape_company():
    async with BrowserManager(headless=False) as browser:
        await browser.load_session("linkedin_session.json")

        scraper = CompanyScraper(browser.page)
        company = await scraper.scrape("https://www.linkedin.com/company/microsoft/")

        print(f"Company: {company.name}")
        print(f"Industry: {company.industry}")
        print(f"Size: {company.company_size}")
        print(f"About: {(company.about_us or '')[:200]}...")

asyncio.run(scrape_company())
```

### Job search and job details

`JobSearchScraper.search()` returns a list of job URLs; pass each to `JobScraper` for details.

```python
import asyncio
from linkedin_scraper import BrowserManager, JobScraper, JobSearchScraper

async def search_jobs():
    async with BrowserManager(headless=False) as browser:
        await browser.load_session("linkedin_session.json")

        urls = await JobSearchScraper(browser.page).search(
            keywords="Python Developer",
            location="San Francisco",
            limit=10,
        )

        job_scraper = JobScraper(browser.page)
        for url in urls:
            job = await job_scraper.scrape(url)
            print(f"{job.job_title} at {job.company}")
            print(f"Location: {job.location}")
            print(f"Link: {job.linkedin_url}")
            print("---")

asyncio.run(search_jobs())
```

### Company search

```python
import asyncio
from linkedin_scraper import BrowserManager, CompanySearchScraper

async def find_companies():
    async with BrowserManager(headless=False) as browser:
        await browser.load_session("linkedin_session.json")

        companies = await CompanySearchScraper(browser.page).search(
            industries=["56"],        # Mining
            locations=["101367137"],  # Zimbabwe
            limit=200,
        )
        for company in companies:
            print(company.name, company.location, company.linkedin_url)

asyncio.run(find_companies())
```

### Job feed

```python
import asyncio
from datetime import datetime, timezone
from linkedin_scraper import BrowserManager, JobFeedScraper, SavedSearch
from linkedin_scraper.scrapers import resolve_cutoff

async def job_feed():
    async with BrowserManager() as browser:
        await browser.load_session("linkedin_session.json")

        cutoff = resolve_cutoff(datetime.now(timezone.utc), since_hours=24)
        result = await JobFeedScraper(browser.page).collect(
            [SavedSearch("software engineer", "Toronto"), SavedSearch("data engineer")],
            cutoff,
            max_results=50,
        )

        for item in result.items:  # flat dicts, newest first
            print(item["postedAt"], item.get("title"), item["url"])
        if result.partial:
            print("Stopped early:", result.reason)

asyncio.run(job_feed())
```

### Company posts

```python
import asyncio
from linkedin_scraper import BrowserManager, CompanyPostsScraper

async def scrape_company_posts():
    async with BrowserManager(headless=False) as browser:
        await browser.load_session("linkedin_session.json")

        posts = await CompanyPostsScraper(browser.page).scrape(
            "https://www.linkedin.com/company/microsoft/",
            limit=10,
        )

        for post in posts:
            print(f"Posted: {post.posted_date}")
            print(f"Text: {(post.text or '')[:200]}...")
            print(f"Reactions: {post.reactions_count}")
            print(f"URL: {post.linkedin_url}")
            print("---")

asyncio.run(scrape_company_posts())
```

## Authentication

LinkedIn requires authentication. The simplest route is the CLI (`linkedin-scraper auth login ...`, above). From Python:

### Manual login (supports 2FA/CAPTCHA)

```python
import asyncio
from linkedin_scraper import BrowserManager, wait_for_manual_login

async def create_session():
    async with BrowserManager(headless=False) as browser:
        await browser.page.goto("https://www.linkedin.com/login")
        print("Please log in to LinkedIn...")
        await wait_for_manual_login(browser.page, timeout=300_000)  # milliseconds
        await browser.save_session("linkedin_session.json")

asyncio.run(create_session())
```

### Credentials

```python
import asyncio
import os
from linkedin_scraper import BrowserManager, login_with_credentials

async def login():
    async with BrowserManager(headless=False) as browser:
        await login_with_credentials(
            browser.page,
            email=os.getenv("LINKEDIN_EMAIL"),
            password=os.getenv("LINKEDIN_PASSWORD"),
        )
        await browser.save_session("linkedin_session.json")

asyncio.run(login())
```

If `email`/`password` are omitted, `LINKEDIN_EMAIL` (or `LINKEDIN_USERNAME`) and `LINKEDIN_PASSWORD` are read from the environment or a `.env` file.

### li_at cookie

```python
import os
from linkedin_scraper import BrowserManager, login_with_cookie

async def cookie_login():
    async with BrowserManager() as browser:
        await login_with_cookie(browser.page, os.environ["LINKEDIN_LI_AT"])
        await browser.save_session("linkedin_session.json")
```

## Progress tracking

```python
from linkedin_scraper import BrowserManager, ConsoleCallback, PersonScraper

async def scrape_with_progress():
    async with BrowserManager(headless=False) as browser:
        await browser.load_session("linkedin_session.json")
        scraper = PersonScraper(browser.page, callback=ConsoleCallback())
        await scraper.scrape("https://www.linkedin.com/in/williamhgates/")
```

Other built-ins: `SilentCallback`, `JSONLogCallback(path)`, and `MultiCallback(*callbacks)`.

### Custom callbacks

```python
from typing import Any
from linkedin_scraper import ProgressCallback

class MyCallback(ProgressCallback):
    async def on_start(self, scraper_type: str, url: str) -> None:
        print(f"Starting {scraper_type}: {url}")

    async def on_progress(self, message: str, percent: int) -> None:
        print(f"[{percent}%] {message}")

    async def on_complete(self, scraper_type: str, result: Any) -> None:
        print(f"Completed {scraper_type}")

    async def on_error(self, error: Exception) -> None:
        print(f"Error: {error}")
```

## Data models

Scraped entities (`Person`, `Company`, `Job`, `Post`, `JobFeedItem`) are Pydantic v2 models with `to_dict()` and `to_json()`. Two results are not models: `JobSearchScraper.search()` returns a list of URL strings, and `JobFeedScraper.collect()` returns a `FeedResult` dataclass whose `items` are plain dicts (already serialised `JobFeedItem`s) alongside `reason`, `partial`, `warnings` and `pages_fetched`. The authoritative field list is `linkedin-scraper schema <person|company|post|job|feed|all>`; summary:

```python
class Person(BaseModel):
    linkedin_url: str
    name: Optional[str]
    location: Optional[str]
    about: Optional[str]
    open_to_work: bool
    experiences: List[Experience]        # position_title, institution_name, linkedin_url,
                                         # from_date, to_date, duration, location, description
    educations: List[Education]          # institution_name, degree, linkedin_url, from_date, to_date, description
    interests: List[Interest]            # name, category, linkedin_url
    accomplishments: List[Accomplishment]  # category, title, issuer, issued_date,
                                           # credential_id, credential_url, description
    contacts: List[Contact]              # type, value, label
    # convenience properties: person.company, person.job_title (most recent experience)

class Company(BaseModel):
    linkedin_url: str
    name: Optional[str]
    about_us: Optional[str]
    website: Optional[str]
    phone: Optional[str]
    headquarters: Optional[str]
    founded: Optional[str]
    industry: Optional[str]
    company_type: Optional[str]
    company_size: Optional[str]
    specialties: Optional[str]
    headcount: Optional[int]               # "associated members" count
    showcase_pages: List[CompanySummary]   # linkedin_url, name, followers
    affiliated_companies: List[CompanySummary]
    employees: List[Employee]              # name, designation (headline), linkedin_url;
                                           # filled only with --employees / employee_limit

class Job(BaseModel):
    linkedin_url: str
    job_title: Optional[str]
    company: Optional[str]
    company_linkedin_url: Optional[str]
    location: Optional[str]
    posted_date: Optional[str]
    applicant_count: Optional[str]
    job_description: Optional[str]
    benefits: Optional[str]

class Post(BaseModel):
    linkedin_url: Optional[str]
    urn: Optional[str]
    text: Optional[str]
    posted_date: Optional[str]
    reactions_count: Optional[int]
    comments_count: Optional[int]
    reposts_count: Optional[int]
    image_urls: List[str]
    video_url: Optional[str]
    article_url: Optional[str]

class JobFeedItem(BaseModel):  # one entry of the `feed` output; None fields are omitted
    title: Optional[str]
    url: str
    company: Optional[str]
    location: Optional[str]
    postedAt: Optional[str]
    description: Optional[str]
```

## Advanced usage

### Browser configuration

```python
browser = BrowserManager(
    headless=False,      # show the browser window
    slow_mo=100,         # slow down operations (ms)
    viewport={"width": 1920, "height": 1080},
    user_agent="Custom User Agent",
    engine="chromium",   # or "firefox" / "webkit"
    stealth=True,        # basic anti-bot-detection patches (default)
)
```

### Error handling

```python
from linkedin_scraper import AuthenticationError, RateLimitError, ScrapingError

try:
    person = await scraper.scrape(url)
except AuthenticationError:
    print("Not logged in - session expired")
except RateLimitError as e:
    print(f"Rate limited; wait ~{e.suggested_wait_time}s")
except ScrapingError as e:
    print(f"Scrape failed (page structure may have changed): {e}")
```

`PersonScraper.scrape()` raises `AuthenticationError` and `RateLimitError` unchanged and wraps any other failure in `ScrapingError`.

## Development

```bash
pip install -e . pytest pytest-asyncio
playwright install chromium
pytest
```

This is the same setup CI uses (`.github/workflows/tests.yml`). Tests marked `integration` need a logged-in `linkedin_session.json` in the repo root and skip without one. A few browser tests in `tests/test_browser.py` and `tests/test_auth.py` load google.com, example.com and linkedin.com, so they need network access. See [TESTING.md](TESTING.md) for more.

## Best practices

1. **Rate limiting** — space out requests (`await asyncio.sleep(2)`); a person scrape visits ~12 pages.
2. **Session reuse** — save and reuse sessions instead of logging in each run.
3. **Error handling** — handle `AuthenticationError` and `RateLimitError` explicitly.
4. **Headless mode** — use `headless=False` (or `--headed`) if LinkedIn challenges headless runs.
5. **Respect LinkedIn** — don't scrape aggressively.

## Requirements

- Python 3.8+
- Playwright (with Chromium installed)
- Pydantic 2.0+
- lxml
- python-dotenv (for `.env` credentials)

## License

Apache License 2.0 — see [LICENSE](LICENSE).

## Contributing

Issues and pull requests are welcome on [this fork](https://github.com/Tasima/linkedin_scraper). Fixes that apply to upstream are worth proposing to [joeyism/linkedin_scraper](https://github.com/joeyism/linkedin_scraper) too.

## Disclaimer

This tool is for educational purposes only. Make sure to comply with LinkedIn's Terms of Service and use responsibly. The authors are not responsible for any misuse of this tool.

## Links

- [This fork](https://github.com/Tasima/linkedin_scraper) · [Issues](https://github.com/Tasima/linkedin_scraper/issues)
- [Upstream project](https://github.com/joeyism/linkedin_scraper) · [Upstream PyPI package](https://pypi.org/project/linkedin-scraper/)
