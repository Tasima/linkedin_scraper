"""Argparse specification with verbose, agent-discoverable --help text."""

import argparse
from textwrap import dedent

from .. import __version__

_ROOT_EPILOG = dedent(
    """
    WORKFLOW (recommended for agents & scripts):
      1. Check session health:  linkedin-scraper auth status
      2. If not logged in:      linkedin-scraper auth login --cookie-env   (reads $LINKEDIN_LI_AT)
                                (or --env using LINKEDIN_EMAIL/LINKEDIN_PASSWORD; --manual needs a GUI)
      3. Inspect output schema: linkedin-scraper schema person
      4. Scrape pure JSON:      linkedin-scraper person https://www.linkedin.com/in/williamhgates/
      5. Time-windowed feed:    linkedin-scraper feed --search "software engineer @ Toronto" --since-hours 24
      6. Find companies:        linkedin-scraper companies --industry mining --location zimbabwe
      7. Business database:     linkedin-scraper db find --city harare --verified verified
      8. Shortlists:            linkedin-scraper db shortlist build && linkedin-scraper db shortlist list audit

    AUTH PRECEDENCE (first match wins):
      1. --session PATH            Explicit Playwright storage_state JSON file
      2. $LINKEDIN_SESSION_PATH    Environment variable pointing to a session file
      3. --cookie -                li_at cookie read from stdin (--cookie VALUE also works
                                   but exposes the token to other local users via `ps`)
      4. $LINKEDIN_LI_AT           Environment variable containing li_at cookie (preferred)
      5. ./linkedin_session.json   Default session file in current directory
      6. ~/.config/linkedin-scraper/session.json

    OUTPUT CONTRACT:
      - stdout ALWAYS receives pure JSON (never logs or progress bars).
      - stderr receives errors, hints, and optional --verbose progress.
      - Pass --json-error for machine-parseable JSON error objects on stderr.

    EXIT CODES:
      0  Complete success (feed command: complete run, including zero matches)
      2  Invalid arguments, missing explicit session file, or malformed URL
      3  Authentication / challenge (missing or expired session, authwall, checkpoint)
      4  Rate limit (Too many requests / CAPTCHA; inspect suggested_wait_seconds)
      5  ProfileNotFoundError / ElementNotFoundError
      6  NetworkError or missing Playwright Chromium binary (`playwright install chromium`)
      7  Parse/scraping failure (DOM changed; retry with --headed)
      8  Partial feed run (stopped by --timeout, --max-results, or --max-pages;
         stderr carries {"partial":true,"reason":...,"count":N})
    """
).strip()


def _build_common_parent(
    suppress_defaults: bool, include_cookie: bool = True
) -> argparse.ArgumentParser:
    """Shared options accepted both before and after subcommands."""
    default_none = argparse.SUPPRESS if suppress_defaults else None
    default_false = argparse.SUPPRESS if suppress_defaults else False
    default_engine = argparse.SUPPRESS if suppress_defaults else "chromium"

    p = argparse.ArgumentParser(add_help=False)
    g_auth = p.add_argument_group("authentication & browser options")
    g_auth.add_argument(
        "--session",
        default=default_none,
        metavar="PATH",
        help="Path to Playwright session JSON (overrides $LINKEDIN_SESSION_PATH and defaults).",
    )
    if include_cookie:
        g_auth.add_argument(
            "--cookie",
            default=default_none,
            metavar="LI_AT",
            help=(
                "LinkedIn li_at cookie; '-' reads it from stdin (overrides $LINKEDIN_LI_AT). "
                "Prefer $LINKEDIN_LI_AT or '-': a literal value is visible to other "
                "local users in the process list."
            ),
        )
    g_auth.add_argument(
        "--headed",
        action="store_true",
        default=default_false,
        help="Run a visible browser window (useful if LinkedIn challenges headless mode).",
    )
    g_auth.add_argument(
        "--engine",
        choices=["chromium", "firefox", "webkit"],
        default=default_engine,
        help="Playwright browser engine (default: chromium).",
    )
    g_auth.add_argument(
        "--no-stealth",
        action="store_true",
        default=default_false,
        help="Disable BrowserManager anti-detection launch args and init scripts.",
    )

    g_out = p.add_argument_group("output & diagnostics")
    g_out.add_argument(
        "-o",
        "--output",
        default=default_none,
        metavar="FILE",
        help="Write JSON output to FILE instead of stdout.",
    )
    g_out.add_argument(
        "--compact",
        action="store_true",
        default=default_false,
        help="Emit single-line compact JSON instead of pretty-printed JSON.",
    )
    g_out.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=default_false,
        help="Stream scraping progress to stderr (stdout remains pure JSON).",
    )
    g_out.add_argument(
        "--json-error",
        action="store_true",
        default=default_false,
        help="Emit errors on stderr as JSON objects {error_type, message, hint, ...}.",
    )
    return p


def build_parser() -> argparse.ArgumentParser:
    """Build the root CLI ArgumentParser."""
    fmt = argparse.RawDescriptionHelpFormatter
    root_common = _build_common_parent(suppress_defaults=False)
    sub_common = _build_common_parent(suppress_defaults=True)
    login_common = _build_common_parent(suppress_defaults=True, include_cookie=False)

    parser = argparse.ArgumentParser(
        prog="linkedin-scraper",
        description=(
            "Scrape LinkedIn profiles, companies, company search, company posts, and jobs as structured JSON.\n"
            "Run `linkedin-scraper <command> --help` for examples, flags, and output contracts."
        ),
        epilog=_ROOT_EPILOG,
        formatter_class=fmt,
        parents=[root_common],
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = parser.add_subparsers(dest="command", required=True)

    # --- auth ---
    p_auth = subparsers.add_parser(
        "auth",
        help="Inspect session status or create/refresh a LinkedIn session.",
        description="Manage LinkedIn authentication sessions.",
        formatter_class=fmt,
        parents=[sub_common],
    )
    auth_sub = p_auth.add_subparsers(dest="auth_command", required=True)

    auth_sub.add_parser(
        "status",
        help="Verify whether the resolved session/cookie is currently logged in.",
        description="Preflight check: opens linkedin.com/feed/ and verifies authenticated status.",
        epilog=dedent(
            """
            OUTPUT:
              JSON object: {"logged_in": bool, "auth_source": {"kind": ..., "value": ...} | null, "url": str | null}
              Exits 0 if logged_in is true, 3 (EXIT_AUTH) if not logged in.

            EXAMPLES:
              linkedin-scraper auth status
              linkedin-scraper auth status --session ./linkedin_session.json
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common],
    )

    p_login = auth_sub.add_parser(
        "login",
        help="Authenticate and save a reusable Playwright session file.",
        description=(
            "Authenticate to LinkedIn and save cookies/storage to --session "
            "(default: $LINKEDIN_SESSION_PATH or ./linkedin_session.json)."
        ),
        epilog=dedent(
            """
            NON-INTERACTIVE MODES (safe for headless agents):
              --cookie-env     Authenticate with the li_at cookie in $LINKEDIN_LI_AT (recommended)
              --cookie -       Authenticate with an li_at cookie read from stdin
              --env            Use LINKEDIN_EMAIL (or LINKEDIN_USERNAME) + LINKEDIN_PASSWORD from env/.env

              --cookie VALUE still works but puts the token in the process list,
              where other local users can read it; a warning is printed.

            INTERACTIVE MODE (requires human + display):
              --manual         Opens a visible browser window and waits up to --timeout seconds for login/2FA

            EXAMPLES:
              linkedin-scraper auth login --cookie-env --session ./linkedin_session.json
              pass show linkedin/li_at | linkedin-scraper auth login --cookie -
              linkedin-scraper auth login --env
              linkedin-scraper auth login --manual --timeout 300
            """
        ).strip(),
        formatter_class=fmt,
        parents=[login_common],
    )
    mode = p_login.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--cookie",
        dest="login_cookie",
        metavar="LI_AT",
        help="Login using an li_at cookie; '-' reads it from stdin.",
    )
    mode.add_argument(
        "--cookie-env",
        dest="login_cookie_env",
        action="store_true",
        help="Login using the li_at cookie in $LINKEDIN_LI_AT (keeps it out of argv).",
    )
    mode.add_argument(
        "--env", action="store_true", help="Login using credentials from env / .env."
    )
    mode.add_argument(
        "--manual", action="store_true", help="Open headed browser for manual login/2FA."
    )
    p_login.add_argument(
        "--timeout",
        type=int,
        default=300,
        metavar="SECONDS",
        help="Timeout in seconds for --manual login (default: 300).",
    )

    # --- person ---
    p_person = subparsers.add_parser(
        "person",
        help="Scrape a LinkedIn person profile as JSON.",
        description=(
            "Scrape name, location, about, experiences, educations, interests, "
            "accomplishments, and contacts.\n"
            "Note: visits multiple detail subpages (~12 navigations); space out batch runs "
            "to avoid rate limits."
        ),
        epilog=dedent(
            """
            OUTPUT:
              JSON object conforming to `linkedin-scraper schema person`.

            EXAMPLES:
              linkedin-scraper person https://www.linkedin.com/in/williamhgates/
              linkedin-scraper person https://www.linkedin.com/in/williamhgates/ -o gates.json --verbose
              linkedin-scraper person https://www.linkedin.com/in/williamhgates/ | jq '.experiences[].position_title'
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common],
    )
    p_person.add_argument(
        "url", help="LinkedIn profile URL (must contain linkedin.com/in/)."
    )

    # --- company ---
    p_company = subparsers.add_parser(
        "company",
        help="Scrape a LinkedIn company page as JSON.",
        description=(
            "Scrape company name, about_us, industry, company_size, headquarters, "
            "website, overview fields, headcount and related (showcase/affiliated) pages; "
            "with --employees N, also employees from the People tab."
        ),
        epilog=dedent(
            """
            OUTPUT:
              JSON object conforming to `linkedin-scraper schema company`.
              headcount is LinkedIn's "associated members" count. Related pages are the
              (up to ~3) pages LinkedIn shows in its "Affiliated pages" rail; followers is
              null there because LinkedIn doesn't show it. employees is [] unless
              --employees is given.

            EXAMPLES:
              linkedin-scraper company https://www.linkedin.com/company/microsoft/
              linkedin-scraper company https://www.linkedin.com/company/microsoft/ --employees 50
              linkedin-scraper company https://www.linkedin.com/company/microsoft/ --compact
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common],
    )
    p_company.add_argument(
        "url", help="LinkedIn company URL (must contain linkedin.com/company/)."
    )
    p_company.add_argument(
        "--employees",
        type=int,
        default=0,
        metavar="N",
        help="Also collect up to N employees (name, title, profile link) from the "
        "People tab (default: 0 = skip; slower).",
    )

    # --- posts ---
    p_posts = subparsers.add_parser(
        "posts",
        help="Scrape recent posts from a LinkedIn company page as a JSON array.",
        description="Scrape posts from a company's /posts/ feed.",
        epilog=dedent(
            """
            OUTPUT:
              JSON array of objects conforming to `linkedin-scraper schema post`.

            EXAMPLES:
              linkedin-scraper posts https://www.linkedin.com/company/microsoft/ --limit 5
              linkedin-scraper posts https://www.linkedin.com/company/microsoft/ --limit 10 -o posts.json
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common],
    )
    p_posts.add_argument(
        "url", help="LinkedIn company URL (must contain linkedin.com/company/)."
    )
    p_posts.add_argument(
        "--limit", type=int, default=10, help="Max posts to scrape (default: 10)."
    )

    # --- job ---
    p_job = subparsers.add_parser(
        "job",
        help="Scrape a single LinkedIn job posting as JSON.",
        description=(
            "Scrape job_title, company, location, posted_date, applicant_count, "
            "and job_description."
        ),
        epilog=dedent(
            """
            OUTPUT:
              JSON object conforming to `linkedin-scraper schema job`.

            EXAMPLES:
              linkedin-scraper job https://www.linkedin.com/jobs/view/4457057735/
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common],
    )
    p_job.add_argument(
        "url", help="LinkedIn job URL (must contain linkedin.com/jobs/view/)."
    )

    # --- jobs ---
    p_jobs = subparsers.add_parser(
        "jobs",
        help="Search LinkedIn jobs (returns URLs by default, or full Job objects with --details).",
        description="Search LinkedIn job postings by keywords and optional location.",
        epilog=dedent(
            """
            OUTPUT:
              Default:        JSON array of job URL strings.
              With --details: JSON array of objects conforming to `linkedin-scraper schema job`.

            EXAMPLES:
              linkedin-scraper jobs "software engineer" --location "Toronto" --limit 5
              linkedin-scraper jobs "ml engineer" --location "Seattle" --limit 3 --details
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common],
    )
    p_jobs.add_argument(
        "keywords", help="Search keywords (e.g. 'software engineer')."
    )
    p_jobs.add_argument(
        "--location", default=None, help="Optional location filter (e.g. 'Toronto')."
    )
    p_jobs.add_argument(
        "--limit", type=int, default=10, help="Max job postings to return (default: 10)."
    )
    p_jobs.add_argument(
        "--details",
        action="store_true",
        help="Scrape full Job details for each matched URL (slower; 1 navigation per job).",
    )

    # --- companies ---
    p_companies = subparsers.add_parser(
        "companies",
        help="Search LinkedIn companies by industry / HQ location (JSON array of company cards).",
        description=(
            "Page through LinkedIn's company search with industry and headquarters-location "
            "filters and return one object per company card.\n"
            "LinkedIn shows at most ~100 pages of 10 results per search; narrow the filters "
            "or add keywords if you hit that ceiling."
        ),
        epilog=dedent(
            """
            FILTERS (repeatable; at least one filter or KEYWORDS is required):
              --industry ID|ALIAS   LinkedIn industry id, e.g. 56 (alias: mining)
              --location ID|ALIAS   LinkedIn geo id of the HQ location, e.g. 101367137 (alias: zimbabwe)
              Find other ids by applying the filter in LinkedIn's UI and reading
              industryCompanyVertical / companyHqGeo in the page URL.

            OUTPUT:
              Default:        JSON array of {linkedin_url, name, industry, location, followers}
                              (`linkedin-scraper schema company_search`); missing fields are null.
              With --details: JSON array of objects conforming to `linkedin-scraper schema company`
                              (1 extra navigation per company; slow).
              --details --employees N also adds up to N employees per company
                              (1 more navigation plus paging per company; slower still).

            EXAMPLES:
              linkedin-scraper companies --industry mining --location zimbabwe --limit 500
              linkedin-scraper companies "gold" --industry 56 --location 101367137 --limit 20 --details
              linkedin-scraper companies "gold" --industry mining --limit 5 --details --employees 25
              linkedin-scraper companies --industry mining --location zimbabwe -o zim_mining.json --verbose
              linkedin-scraper companies "gold" --industry mining --location zimbabwe --limit 20 --shortlist

            SHORTLISTS (--shortlist):
              Each company page is opened and saved to site_creation_shortlist (no website) or
              audit_shortlist (has one) with source=linkedin_scrape, one at a time. A page that
              fails is listed in "failed"; a rate limit or expired session stops the run
              (exit 4 / 3) keeping what was saved. Read them back with `db shortlist list`.
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common],
    )
    p_companies.add_argument(
        "keywords", nargs="?", default=None, help="Optional search keywords."
    )
    p_companies.add_argument(
        "--industry",
        action="append",
        default=None,
        metavar="ID|ALIAS",
        help="Industry filter; repeat for several (e.g. 56 or 'mining').",
    )
    p_companies.add_argument(
        "--location",
        action="append",
        default=None,
        metavar="ID|ALIAS",
        help="Headquarters location filter; repeat for several (e.g. 101367137 or 'zimbabwe').",
    )
    p_companies.add_argument(
        "--limit", type=int, default=100, help="Max companies to return (default: 100)."
    )
    p_companies.add_argument(
        "--max-pages",
        type=int,
        default=100,
        metavar="N",
        help="Max result pages to fetch (default: 100, LinkedIn's ceiling).",
    )
    p_companies.add_argument(
        "--page-delay",
        type=float,
        default=2.0,
        metavar="SECONDS",
        help="Pause between result pages (default: 2.0).",
    )
    p_companies.add_argument(
        "--details",
        action="store_true",
        help="Scrape the full Company page for each result (slower; 1 navigation per company).",
    )
    p_companies.add_argument(
        "--employees",
        type=int,
        default=0,
        metavar="N",
        help="With --details: also collect up to N employees per company (default: 0 = skip).",
    )
    g_shortlist = p_companies.add_argument_group(
        "shortlists (needs the [db] extra and a migrated database)"
    )
    g_shortlist.add_argument(
        "--shortlist",
        action="store_true",
        help=(
            "Open each result's About page and save it to site_creation_shortlist (no website) "
            "or audit_shortlist (has one). Prints a report instead of the companies. "
            "Implies --details; not with --employees."
        ),
    )
    g_shortlist.add_argument(
        "--dsn", default=None, metavar="URL", help="Postgres connection URL (overrides $DATABASE_URL)."
    )
    g_shortlist.add_argument(
        "--delay",
        type=float,
        default=8.0,
        metavar="SECONDS",
        help="With --shortlist: base pause between company pages, plus up to 50%% jitter (default: 8).",
    )

    # --- feed ---
    p_feed = subparsers.add_parser(
        "feed",
        help="Emit a deduped, time-windowed job feed across saved searches.",
        description=(
            "Run one or more saved job searches, page through all results, keep "
            "postings inside a time window, and print one flat JSON array.\n"
            "Uses date-descending order and canonical https://www.linkedin.com/jobs/view/<id> URLs."
        ),
        epilog=dedent(
            """
            SEARCHES (repeatable):
              --search KEYWORDS[@LOCATION]   Inline saved search (repeatable)
              --search-file FILE             JSON file: ["kw @ loc", ...] or
                                             [{"keywords": ..., "location": ...}] or {"searches": [...]}

            TIME WINDOW (choose at most one; default: last 24 hours):
              --since-hours N   --since-days N   --since 2026-11-25[THH:MM:SSZ]

            BEHAVIOUR:
              - Sorted by posting date descending; paged by offset until the
                window boundary is crossed or results are exhausted.
              - Deduplicated across searches by posting id.
              - Description is plain text scraped from each posting page.
              - postedAt is the ORIGINAL first-posted date (ISO 8601 date, day
                resolution) from the search card's <time datetime>. Reposts/re-lists
                do not change it; the posting is deduped by id and the "Reposted ..."
                label is ignored for the window. If <time datetime> is missing, the
                relative label is used (months=30d, years=365d); otherwise omitted.
              - On --timeout, returns partial results and prints a warning to stderr.

            OUTPUT:
              JSON array of {title, url, company, location, postedAt, description}
              (fields omitted when genuinely unavailable). Empty array = zero matches.

            EXIT CODES:
              0  Complete run (including zero matches -> [])
              8  Partial run: stopped by --timeout, --max-results, or --max-pages.
                 stdout still holds the flat array; stderr carries
                 {"partial":true,"reason":"timeout"|"max-results"|"max-pages","count":N}
              2  Invalid arguments / malformed search or window
              3  Authentication or security challenge
              4  Rate limit / CAPTCHA
              7  Parse failure (DOM changed)

            ERRORS:
              Failures emit a JSON object {error_type, message, hint, ...} on stderr.

            EXAMPLES:
              linkedin-scraper feed --search "software engineer @ Toronto" --since-hours 24
              linkedin-scraper feed --search-file saved_searches.json --since-days 7 --max-results 100
              linkedin-scraper feed --search "ml engineer" --since-hours 12 --timeout 300 --compact -o feed.json
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common],
    )
    p_feed.add_argument(
        "--search",
        action="append",
        metavar="KEYWORDS[@LOCATION]",
        help="Inline saved search; repeat for multiple searches.",
    )
    p_feed.add_argument(
        "--search-file",
        action="append",
        dest="search_file",
        metavar="FILE",
        help="JSON file with one or more saved searches (repeatable).",
    )
    window = p_feed.add_mutually_exclusive_group()
    window.add_argument(
        "--since-hours",
        type=float,
        default=None,
        metavar="N",
        help="Only include jobs posted within the last N hours (default: 24).",
    )
    window.add_argument(
        "--since-days",
        type=float,
        default=None,
        metavar="N",
        help="Only include jobs posted within the last N days.",
    )
    window.add_argument(
        "--since",
        default=None,
        metavar="ISO8601",
        help="Only include jobs posted at/after this ISO date or datetime.",
    )
    p_feed.add_argument(
        "--timeout",
        type=int,
        default=600,
        metavar="SECONDS",
        help="Overall runtime limit in seconds (default: 600); returns partial results.",
    )
    p_feed.add_argument(
        "--max-results",
        type=int,
        default=200,
        metavar="N",
        help="Stop after N postings (default: 200).",
    )
    p_feed.add_argument(
        "--max-pages",
        type=int,
        default=20,
        metavar="N",
        help="Maximum search-result pages per saved search (default: 20).",
    )
    p_feed.add_argument(
        "--page-delay",
        type=float,
        default=2.0,
        metavar="SECONDS",
        help="Pause between search-result pages (default: 2.0).",
    )
    p_feed.add_argument(
        "--detail-delay",
        type=float,
        default=1.0,
        metavar="SECONDS",
        help="Pause between job-detail scrapes (default: 1.0).",
    )

    # --- db ---
    p_db = subparsers.add_parser(
        "db",
        help="Local Postgres business list: migrate, import a CSV, verify on LinkedIn, find, shortlist.",
        description=(
            "Manage the local business database (needs `pip install linkedin_scraper[db]` "
            "and `docker compose up -d`).\n"
            "Connects to --dsn, else $DATABASE_URL (env or .env), else "
            "postgresql://linkedin:linkedin@localhost:5432/linkedin."
        ),
        formatter_class=fmt,
        parents=[sub_common],
    )
    db_common = argparse.ArgumentParser(add_help=False)
    db_common.add_argument(
        "--dsn", default=None, metavar="URL", help="Postgres connection URL (overrides $DATABASE_URL)."
    )
    db_sub = p_db.add_subparsers(dest="db_command", required=True)

    db_sub.add_parser(
        "migrate",
        help="Apply pending schema migrations.",
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )

    p_db_import = db_sub.add_parser(
        "import",
        help="Insert or refresh businesses from a CSV export (keeps verification results).",
        epilog=dedent(
            """
            CSV columns: id, linkedin_url, name, industry, size, founded, locality (or city),
            region, country, website. Rows are matched on id (the LinkedIn slug); re-importing
            refreshes the descriptive columns and never resets verified / verified_at.

            OUTPUT: {"imported": N, "total": N}
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )
    p_db_import.add_argument("csv", help="Path to the CSV export.")

    p_db_verify = db_sub.add_parser(
        "verify",
        help="Search LinkedIn for each unchecked business and record whether its page appears.",
        epilog=dedent(
            """
            Searches LinkedIn companies for the business name (HQ: Zimbabwe). If the
            business's own /company/<slug> page is in the results, verified = VERIFIED.
            Otherwise its page is opened directly (skip with --no-direct-check):
              NOT_FOUND  the page exists but the search missed it
              DELETED    the page redirects to /company/unavailable/
              MOVED      the page redirects to another slug (stored in resolved_linkedin_url)
            Each result is saved immediately; a rate limit or expired session stops the
            run (exit 4 / 3) and the next run resumes from there. LinkedIn limits
            searches per account, so verify in batches.

            OUTPUT: {"checked", "VERIFIED", "NOT_FOUND", "DELETED", "MOVED",
                     "failed": [ids], "stopped_reason"}

            EXAMPLES:
              linkedin-scraper db verify --limit 50
              linkedin-scraper db verify --limit 200 --delay 12 --verbose
              linkedin-scraper db verify --id 14thavenuedigital --id 24carats-bridal
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )
    p_db_verify.add_argument(
        "--limit", type=int, default=100, help="Max businesses to check this run (default: 100)."
    )
    p_db_verify.add_argument(
        "--delay",
        type=float,
        default=8.0,
        metavar="SECONDS",
        help="Base pause between LinkedIn requests, plus up to 50%% jitter (default: 8).",
    )
    p_db_verify.add_argument(
        "--recheck",
        action="store_true",
        help="Also re-check businesses already checked, oldest check first.",
    )
    p_db_verify.add_argument(
        "--id",
        dest="ids",
        action="append",
        default=None,
        metavar="SLUG",
        help="Check this business whatever its current state; repeat for several (ignores --limit).",
    )
    p_db_verify.add_argument(
        "--no-direct-check",
        action="store_true",
        help="On a search miss, record NOT_FOUND without opening the page.",
    )

    p_db_find = db_sub.add_parser(
        "find",
        help="Print businesses matching filters as a JSON array (no browser needed).",
        epilog=dedent(
            """
            Text filters are case-insensitive exact matches; --name matches any part of the name.
            Each object has a canonical linkedin_url ready for `linkedin-scraper company`.

            EXAMPLES:
              linkedin-scraper db find --id washup-zimbabwe
              linkedin-scraper db find --city harare --size 11-50 --verified verified
              linkedin-scraper db find --verified deleted
              linkedin-scraper db find --region midlands --verified unchecked --limit 20
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )
    p_db_find.add_argument("--id", default=None, help="LinkedIn slug, e.g. washup-zimbabwe.")
    p_db_find.add_argument("--name", default=None, help="Part of the business name.")
    p_db_find.add_argument("--city", default=None)
    p_db_find.add_argument("--region", default=None)
    p_db_find.add_argument("--industry", default=None)
    p_db_find.add_argument("--size", default=None, help="LinkedIn size bucket, e.g. 11-50.")
    p_db_find.add_argument(
        "--verified",
        choices=["verified", "not_found", "deleted", "moved", "unchecked", "any"],
        default="any",
        help="Verification state (default: any).",
    )
    p_db_find.add_argument("--founded-from", type=int, default=None, metavar="YEAR")
    p_db_find.add_argument("--founded-to", type=int, default=None, metavar="YEAR")
    p_db_find.add_argument("--limit", type=int, default=50, help="Max results (default: 50).")
    p_db_find.add_argument("--offset", type=int, default=0)

    p_db_shortlist = db_sub.add_parser(
        "shortlist",
        help="Site-creation (no website) and audit (has website) shortlists: build from the DB, list.",
        description=(
            "Two lists keyed by LinkedIn slug: site_creation_shortlist holds companies with no "
            "website, audit_shortlist those with one. A company is on at most one list and "
            "moves when its website appears or goes away.\n"
            "Rows come from the businesses table (`db shortlist build`, source=db) or from a "
            "LinkedIn search (`companies ... --shortlist`, source=linkedin_scrape)."
        ),
        formatter_class=fmt,
        parents=[sub_common],
    )
    shortlist_sub = p_db_shortlist.add_subparsers(dest="shortlist_command", required=True)

    p_sl_build = shortlist_sub.add_parser(
        "build",
        help="Shortlist businesses from the DB by their stored website (no browser needed).",
        epilog=dedent(
            """
            Reads the businesses table (filters as in `db find`), skips businesses whose
            LinkedIn page was found DELETED or MOVED, and puts each one on a list by its
            stored website: none or blank -> site-creation, anything else -> audit.
            A company last written by a LinkedIn scrape is left as it is: the scrape read
            the live page.

            OUTPUT: {"site-creation": N, "audit": N, "added", "updated", "moved", "skipped",
                     "failed": [], "stopped_reason": null}

            EXAMPLES:
              linkedin-scraper db shortlist build
              linkedin-scraper db shortlist build --city harare --verified verified
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )
    p_sl_build.add_argument("--id", default=None, help="LinkedIn slug, e.g. washup-zimbabwe.")
    p_sl_build.add_argument("--name", default=None, help="Part of the business name.")
    p_sl_build.add_argument("--city", default=None)
    p_sl_build.add_argument("--region", default=None)
    p_sl_build.add_argument("--industry", default=None)
    p_sl_build.add_argument("--size", default=None, help="LinkedIn size bucket, e.g. 11-50.")
    p_sl_build.add_argument(
        "--verified",
        choices=["verified", "not_found", "unchecked", "any"],
        default="any",
        help="Verification state (default: any; DELETED and MOVED are always left out).",
    )
    p_sl_build.add_argument("--founded-from", type=int, default=None, metavar="YEAR")
    p_sl_build.add_argument("--founded-to", type=int, default=None, metavar="YEAR")

    p_sl_list = shortlist_sub.add_parser(
        "list",
        help="Print a shortlist as a JSON array, or write it to a CSV file.",
        epilog=dedent(
            """
            --industry and --size match exactly (ignoring case); --name and --location match
            any part. Location is "city, region" for DB rows and LinkedIn's headquarters
            text for scraped rows.

            EXAMPLES:
              linkedin-scraper db shortlist list site-creation --limit 20
              linkedin-scraper db shortlist list audit --source linkedin_scrape --location harare
              linkedin-scraper db shortlist list audit --limit 0 --csv audit.csv
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )
    p_sl_list.add_argument("shortlist", choices=["site-creation", "audit"])
    p_sl_list.add_argument("--source", choices=["db", "linkedin_scrape"], default=None)
    p_sl_list.add_argument("--name", default=None, help="Part of the company name.")
    p_sl_list.add_argument("--location", default=None, help="Part of the location.")
    p_sl_list.add_argument("--industry", default=None)
    p_sl_list.add_argument("--size", default=None, help="LinkedIn size bucket, e.g. 11-50.")
    p_sl_list.add_argument(
        "--limit", type=int, default=50, help="Max rows (default: 50; 0 = no limit)."
    )
    p_sl_list.add_argument("--offset", type=int, default=0)
    p_sl_list.add_argument(
        "--csv",
        default=None,
        metavar="PATH",
        help='Write the rows to this CSV file and print {"written": N, "path": ...} instead.',
    )

    # --- discovery ---
    p_discovery = subparsers.add_parser(
        "discovery",
        help="Answer OpenOutFind's discovery searches (Lead Finder's API) from a local index.",
        description=(
            "A local discovery source for OpenOutFind: a Postgres index of people and their "
            "employers, filled from LinkedIn company pages, and a loopback HTTP service that "
            "answers OpenOutFind's Lead Finder searches from it.\n"
            "Needs Python 3.11+, `pip install linkedin_scraper[discovery]`, and a migrated "
            "database (`linkedin-scraper db migrate`). Field mapping and gaps: "
            "docs/discovery-adapter.md."
        ),
        epilog=dedent(
            """
            WORKFLOW:
              1. linkedin-scraper discovery index --city harare --limit 20     (fill: People tabs)
              2. linkedin-scraper discovery profiles --limit 50                 (refine titles, places)
              3. linkedin-scraper discovery stats                               (what a search can reach)
              4. LINKEDIN_DISCOVERY_TOKEN=... linkedin-scraper discovery serve  (answer OpenOutFind)

            OpenOutFind side: OPENOUTFIND_LEAD_FINDER_URL=http://127.0.0.1:8765/api/v2/lead_finder/async
            and OPENOUTFIND_LEAD_FINDER_KEY=<the same token>. Rows from this source are never
            shared with the OpenOutFind hub.
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common],
    )
    disc_sub = p_discovery.add_subparsers(dest="discovery_command", required=True)

    p_disc_index = disc_sub.add_parser(
        "index",
        help="Scrape company pages and their People tabs into the discovery index.",
        epilog=dedent(
            """
            COMPANIES (one source per run):
              default          the businesses table (filters as in `db find`; DELETED and
                               MOVED pages skipped; --limit counts companies not indexed yet)
              --url URL        these company pages (repeatable)
              --search / --industry-id / --location-id
                               a LinkedIn company search (aliases as in `companies`:
                               mining, zimbabwe); results found in businesses are linked to them

            Each company page is opened with its People tab (up to --employees cards). A card
            gives a name, a headline and a profile link: the title is read from the headline,
            the seniority from that title, and the country taken from the company
            (businesses.country, else a headquarters naming a listed country, else --country).
            Member-id links (/in/ACoA...) are skipped. Companies indexed before are skipped
            unless --recheck. Each company is saved as it is scraped; a rate limit or expired
            session stops the run (exit 4 / 3) and the next run carries on.

            OUTPUT: {"targets", "companies", "people_added", "people_updated", "skipped_indexed",
                     "skipped_member_ids", "failed": [urls], "stopped_reason"}

            EXAMPLES:
              linkedin-scraper discovery index --city harare --limit 20
              linkedin-scraper discovery index --url https://www.linkedin.com/company/econet-wireless/
              linkedin-scraper discovery index --search gold --industry-id mining --location-id zimbabwe --search-limit 10 --country Zimbabwe
              linkedin-scraper discovery index --id washup-zimbabwe --recheck --employees 200 -v
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )
    g_from_db = p_disc_index.add_argument_group("from the businesses table (default)")
    g_from_db.add_argument("--id", default=None, help="LinkedIn slug, e.g. washup-zimbabwe.")
    g_from_db.add_argument("--name", default=None, help="Part of the business name.")
    g_from_db.add_argument("--city", default=None)
    g_from_db.add_argument("--region", default=None)
    g_from_db.add_argument("--industry", default=None)
    g_from_db.add_argument("--size", default=None, help="LinkedIn size bucket, e.g. 11-50.")
    g_from_db.add_argument(
        "--verified",
        choices=["verified", "not_found", "unchecked", "any"],
        default="any",
        help="Verification state (default: any; DELETED and MOVED are always left out).",
    )
    g_from_db.add_argument(
        "--limit", type=int, default=20, help="Max companies to scrape this run (default: 20)."
    )
    g_from_url = p_disc_index.add_argument_group("from URLs")
    g_from_url.add_argument(
        "--url", action="append", default=None, metavar="URL",
        help="A LinkedIn company page; repeat for several.",
    )
    g_from_search = p_disc_index.add_argument_group("from a LinkedIn company search")
    g_from_search.add_argument("--search", default=None, metavar="KEYWORDS", help="Search keywords.")
    g_from_search.add_argument(
        "--industry-id", action="append", default=None, metavar="ID|ALIAS",
        help="Industry filter; repeat for several (e.g. 56 or 'mining').",
    )
    g_from_search.add_argument(
        "--location-id", action="append", default=None, metavar="ID|ALIAS",
        help="Headquarters location filter; repeat for several (e.g. 101367137 or 'zimbabwe').",
    )
    g_from_search.add_argument(
        "--search-limit", type=int, default=20, metavar="N",
        help="Max search results to scrape (default: 20).",
    )
    p_disc_index.add_argument(
        "--country", default=None, metavar="NAME",
        help="Country for companies whose businesses row and headquarters name none, e.g. Zimbabwe.",
    )
    p_disc_index.add_argument(
        "--employees", type=int, default=100, metavar="N",
        help="Max People-tab cards per company (default: 100).",
    )
    p_disc_index.add_argument(
        "--recheck", action="store_true", help="Scrape companies indexed before again."
    )
    p_disc_index.add_argument(
        "--delay", type=float, default=8.0, metavar="SECONDS",
        help="Base pause between company pages, plus up to 50%% jitter (default: 8).",
    )

    p_disc_profiles = disc_sub.add_parser(
        "profiles",
        help="Visit indexed people's profiles to replace guessed titles and places.",
        epilog=dedent(
            """
            Visits people not visited yet, longest-waiting first (top card and experience,
            about two page loads each), and writes:
              headline   the profile's
              job_title  the first experience at the indexed company (else the headline guess stays)
              place      state and country from the profile's location (else the company's stays)
            A profile that no longer exists is removed; one found under a new URL is re-keyed.
            A rate limit or expired session stops the run (exit 4 / 3); the next run carries on.

            OUTPUT: {"visited", "titles_from_profile", "places_from_profile", "rekeyed",
                     "removed": [urls], "failed": [urls], "stopped_reason"}

            EXAMPLES:
              linkedin-scraper discovery profiles --limit 50
              linkedin-scraper discovery profiles --country Zimbabwe --limit 200 --delay 12 -v
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )
    p_disc_profiles.add_argument(
        "--limit", type=int, default=50, help="Max profiles to visit this run (default: 50)."
    )
    p_disc_profiles.add_argument(
        "--country", default=None, metavar="NAME", help="Only people filed under this country."
    )
    p_disc_profiles.add_argument(
        "--delay", type=float, default=8.0, metavar="SECONDS",
        help="Base pause between profiles, plus up to 50%% jitter (default: 8).",
    )

    p_disc_serve = disc_sub.add_parser(
        "serve",
        help="Answer Lead Finder submit/poll requests from the index over HTTP.",
        epilog=dedent(
            """
            API (what OpenOutFind's bettercontact.search_and_poll expects):
              POST /api/v2/lead_finder/async        {"filters", "limit", "offset"} -> {"request_id"}
              GET  /api/v2/lead_finder/async/<id>   -> {"status": "terminated", "leads": [rows],
                                                        "summary": {"leads_found": N},
                                                        "credits_consumed": 0, "source": "linkedin_scraper"}
            Every request needs X-API-Key: $LINKEDIN_DISCOVERY_TOKEN (env or .env).
            Refusals: 401 wrong key, 422 bad filters (the reason as text), 400 bad JSON,
            404 unknown or expired search, 503 the database is down.
            Rows conform to `linkedin-scraper schema discovery-row`.

            Binds 127.0.0.1 unless --allow-remote. Refuses to start while rows were written by
            another analyzer version (run `discovery reindex`). -v logs one line per search
            (filters, count, time), never the key or row contents.

            EXAMPLES:
              LINKEDIN_DISCOVERY_TOKEN=$(openssl rand -hex 24) linkedin-scraper discovery serve -v
              linkedin-scraper discovery serve --port 9000
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )
    p_disc_serve.add_argument("--host", default="127.0.0.1", help="Address to bind (default: 127.0.0.1).")
    p_disc_serve.add_argument("--port", type=int, default=8765, help="Port (default: 8765).")
    p_disc_serve.add_argument(
        "--allow-remote", action="store_true",
        help="Allow a --host other than loopback (the index holds scraped personal data).",
    )

    p_disc_search = disc_sub.add_parser(
        "search",
        help="Run one Lead Finder search against the index and print the finished body.",
        epilog=dedent(
            """
            FILTERS (Lead Finder's keys; each holds one include value):
              lead_job_title       {"include": ["procurement manager"]}   all words, any order
              company_keywords     {"include": ["mining"]}                a phrase inside one tag
              lead_location        {"include": ["Harare, Zimbabwe"]}      "[state, ]country" (list spelling)
              lead_seniority       {"include": ["director"]}              one of the 12 seniorities
              company_linkedin_url {"include": ["https://www.linkedin.com/company/<slug>"]}
              company_headcount_min / company_headcount_max   integers (band overlap)

            OUTPUT: {"status": "terminated", "leads": [rows], "summary": {"leads_found": N},
                     "credits_consumed": 0, "source": "linkedin_scraper"}; rows conform to
                     `linkedin-scraper schema discovery-row`.

            EXAMPLES:
              linkedin-scraper discovery search --filters '{"lead_location": {"include": ["Zimbabwe"]}}'
              linkedin-scraper discovery search --filters '{"lead_job_title": {"include": ["engineer"]}, "lead_location": {"include": ["Harare, Zimbabwe"]}}' --limit 5
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )
    p_disc_search.add_argument("--filters", required=True, metavar="JSON", help="The filters object.")
    p_disc_search.add_argument("--limit", type=int, default=200, help="Rows per page, 1-200 (default: 200).")
    p_disc_search.add_argument("--offset", type=int, default=0, help="Rows to skip (default: 0).")

    disc_sub.add_parser(
        "stats",
        help="Print what the index holds: people, companies, coverage by field and country.",
        epilog=dedent(
            """
            OUTPUT: {"people": {...counts}, "companies": {...counts},
                     "live_people_by_country", "live_people_by_seniority",
                     "companies_by_source", "stale_rows", "analyzer_version"}

            EXAMPLES:
              linkedin-scraper discovery stats
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )

    disc_sub.add_parser(
        "reindex",
        help="Recompute every analyzed column (after the analyzers or seniority rules change).",
        epilog=dedent(
            """
            OUTPUT: {"companies": N, "people": N}

            EXAMPLES:
              linkedin-scraper discovery reindex
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common, db_common],
    )

    # --- schema ---
    p_schema = subparsers.add_parser(
        "schema",
        help="Print Pydantic JSON Schema for output models (no browser or auth needed).",
        description=(
            "Emit JSON Schema so agents can inspect exact output field names "
            "and types offline."
        ),
        epilog=dedent(
            """
            EXAMPLES:
              linkedin-scraper schema person
              linkedin-scraper schema company
              linkedin-scraper schema all
            """
        ).strip(),
        formatter_class=fmt,
        parents=[sub_common],
    )
    p_schema.add_argument(
        "model",
        choices=[
            "person", "company", "company_search", "post", "job", "feed", "business",
            "shortlist", "discovery-row", "all",
        ],
        help="Model schema to print.",
    )

    return parser
