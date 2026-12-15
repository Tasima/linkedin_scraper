"""Async command execution for the linkedin-scraper CLI."""

import json
import os
import sys
from datetime import datetime, timezone
from argparse import Namespace
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, TextIO

from ..callbacks import ProgressCallback, SilentCallback
from ..core.auth import (
    is_logged_in,
    login_with_cookie,
    login_with_credentials,
    wait_for_manual_login,
)
from ..core.browser import BrowserManager
from ..core.exceptions import AuthenticationError
from ..models import (
    Business,
    Company,
    CompanySearchResult,
    Job,
    JobFeedItem,
    Person,
    Post,
    ShortlistEntry,
)
from ..scrapers import (
    CompanyPostsScraper,
    CompanyScraper,
    CompanySearchScraper,
    JobFeedScraper,
    JobScraper,
    JobSearchScraper,
    PersonScraper,
)
from ..scrapers.company_search import GEO_ALIASES, INDUSTRY_ALIASES, resolve_facet
from ..scrapers.job_feed import (
    load_saved_searches,
    parse_search_spec,
    resolve_cutoff,
)
from .callbacks import StderrProgressCallback
from .errors import EXIT_AUTH, EXIT_OK, EXIT_PARTIAL, EXIT_RATE_LIMIT, CliUsageError
from .session import (
    STDIN_COOKIE,
    AuthSource,
    default_session_save_path,
    read_cookie_from_stdin,
    resolve_auth_source,
    validate_target_url,
)

_LITERAL_COOKIE_WARNING = (
    "Warning: passing the li_at cookie as a command-line value exposes it to other "
    "local users (e.g. via `ps`) and to shell history. Use $LINKEDIN_LI_AT, "
    "`auth login --cookie-env`, or `--cookie -` to read it from stdin."
)

_SCHEMA_MODELS = {
    "person": Person,
    "company": Company,
    "company_search": CompanySearchResult,
    "post": Post,
    "job": Job,
    "feed": JobFeedItem,
    "business": Business,
    "shortlist": ShortlistEntry,
}

_SCRAPER_DEFAULTS = {
    "person": PersonScraper,
    "company": CompanyScraper,
    "posts": CompanyPostsScraper,
    "job": JobScraper,
    "job_search": JobSearchScraper,
    "company_search": CompanySearchScraper,
    "job_feed": JobFeedScraper,
}


def write_json_output(data: Any, output_path: Optional[str], compact: bool) -> None:
    """Serialize data as JSON to stdout or to a file."""
    text = json.dumps(data, indent=None if compact else 2, ensure_ascii=False)
    if output_path:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()


def _warn_if_literal_cookie(value: Optional[str]) -> None:
    """Warn on stderr when an li_at value was passed directly in argv."""
    if value and value != STDIN_COOKIE:
        print(_LITERAL_COOKIE_WARNING, file=sys.stderr)


def _resolve_source(
    args: Namespace,
    env: Mapping[str, str],
    cwd: Optional[Path],
    home: Optional[Path],
    stdin: Optional[TextIO],
) -> Optional[AuthSource]:
    cookie_arg = getattr(args, "cookie", None)
    _warn_if_literal_cookie(cookie_arg)
    return resolve_auth_source(
        getattr(args, "session", None),
        cookie_arg,
        env,
        cwd=cwd,
        home=home,
        stdin=stdin,
    )


def _browser_kwargs(args: Namespace, force_headed: bool = False) -> dict:
    return {
        "headless": False if (force_headed or getattr(args, "headed", False)) else True,
        "engine": getattr(args, "engine", "chromium"),
        "stealth": not getattr(args, "no_stealth", False),
    }


async def _apply_auth(
    browser: Any,
    source: AuthSource,
    login_cookie_fn: Callable[..., Any],
) -> None:
    if source.kind == "session":
        await browser.load_session(source.value)
    elif source.kind == "cookie":
        await login_cookie_fn(browser.page, source.value)


async def _run_auth(
    args: Namespace,
    env: Mapping[str, str],
    cwd: Optional[Path],
    home: Optional[Path],
    browser_factory: Callable[..., Any],
    auth: Mapping[str, Callable[..., Any]],
    stdin: Optional[TextIO] = None,
) -> int:
    if args.auth_command == "status":
        source = _resolve_source(args, env, cwd, home, stdin)
        if source is None:
            write_json_output(
                {"logged_in": False, "auth_source": None, "url": None},
                getattr(args, "output", None),
                getattr(args, "compact", False),
            )
            return EXIT_AUTH

        async with browser_factory(**_browser_kwargs(args)) as browser:
            if source.kind == "session":
                await browser.load_session(source.value)
                await browser.page.goto(
                    "https://www.linkedin.com/feed/", wait_until="domcontentloaded"
                )
                logged_in = await auth["is_logged_in"](browser.page, wait_timeout=5000)
            else:
                try:
                    await auth["login_with_cookie"](browser.page, source.value)
                    logged_in = True
                except AuthenticationError:
                    logged_in = False

            # Redact raw cookie values from the JSON payload.
            public_source = {
                "kind": source.kind,
                "value": source.value if source.kind == "session" else "<redacted>",
            }
            write_json_output(
                {
                    "logged_in": logged_in,
                    "auth_source": public_source,
                    "url": browser.page.url,
                },
                getattr(args, "output", None),
                getattr(args, "compact", False),
            )
            return EXIT_OK if logged_in else EXIT_AUTH

    if args.auth_command == "login":
        save_path = default_session_save_path(
            getattr(args, "session", None), env, cwd=cwd
        )
        force_headed = bool(getattr(args, "manual", False))

        # Resolve the cookie before launching a browser so bad input fails fast.
        login_cookie: Optional[str] = None
        raw_cookie = getattr(args, "login_cookie", None)
        if raw_cookie:
            _warn_if_literal_cookie(raw_cookie)
            login_cookie = (
                read_cookie_from_stdin(stdin)
                if raw_cookie == STDIN_COOKIE
                else raw_cookie
            )
        elif getattr(args, "login_cookie_env", False):
            login_cookie = env.get("LINKEDIN_LI_AT")
            if not login_cookie:
                raise CliUsageError(
                    "--cookie-env was given but $LINKEDIN_LI_AT is not set or is empty."
                )

        async with browser_factory(
            **_browser_kwargs(args, force_headed=force_headed)
        ) as browser:
            if login_cookie:
                await auth["login_with_cookie"](browser.page, login_cookie)
                mode = "cookie"
            elif getattr(args, "env", False):
                await auth["login_with_credentials"](browser.page)
                mode = "env"
            else:
                await browser.page.goto(
                    "https://www.linkedin.com/login", wait_until="domcontentloaded"
                )
                await auth["wait_for_manual_login"](
                    browser.page, timeout=args.timeout * 1000
                )
                mode = "manual"

            await browser.save_session(save_path)
            write_json_output(
                {"logged_in": True, "mode": mode, "saved_session": save_path},
                getattr(args, "output", None),
                getattr(args, "compact", False),
            )
            return EXIT_OK

    raise NotImplementedError(f"Unknown auth action: {args.auth_command}")



def _resolve_company_filters(args: Namespace):
    """Turn --industry/--location values into numeric facet ids (fails fast, exit 2)."""
    try:
        industries = [
            resolve_facet(v, INDUSTRY_ALIASES) for v in getattr(args, "industry", None) or []
        ]
        locations = [
            resolve_facet(v, GEO_ALIASES) for v in getattr(args, "location", None) or []
        ]
    except ValueError as exc:
        raise CliUsageError(str(exc)) from exc
    if not (getattr(args, "keywords", None) or industries or locations):
        raise CliUsageError(
            "companies needs KEYWORDS, --industry, or --location "
            "(e.g. --industry mining --location zimbabwe)."
        )
    if getattr(args, "limit", 1) < 1 or getattr(args, "max_pages", 1) < 1:
        raise CliUsageError("--limit and --max-pages must be at least 1.")
    return industries, locations


def _parse_feed_searches(args: Namespace):
    """Merge --search specs and --search-file entries (deduped, order-preserving)."""
    searches = []
    for spec in getattr(args, "search", None) or []:
        try:
            searches.append(parse_search_spec(spec))
        except ValueError as exc:
            raise CliUsageError(str(exc)) from exc

    for path in getattr(args, "search_file", None) or []:
        try:
            searches.extend(load_saved_searches(path))
        except (ValueError, OSError) as exc:
            raise CliUsageError(str(exc)) from exc

    unique = []
    seen = set()
    for search in searches:
        key = (search.keywords, search.location)
        if key in seen:
            continue
        seen.add(key)
        unique.append(search)

    if not unique:
        raise CliUsageError(
            "No searches provided. Use --search 'KEYWORDS[@LOCATION]' and/or "
            "--search-file FILE."
        )
    return unique


async def _run_feed(
    args: Namespace,
    env: Mapping[str, str],
    cwd: Optional[Path],
    home: Optional[Path],
    browser_factory: Callable[..., Any],
    scrapers: Mapping[str, Callable[..., Any]],
    auth: Mapping[str, Callable[..., Any]],
    stdin: Optional[TextIO] = None,
) -> int:
    searches = _parse_feed_searches(args)

    now = datetime.now(timezone.utc)
    try:
        cutoff = resolve_cutoff(
            now,
            since=getattr(args, "since", None),
            since_hours=getattr(args, "since_hours", None),
            since_days=getattr(args, "since_days", None),
        )
    except ValueError as exc:
        raise CliUsageError(str(exc)) from exc

    source = _resolve_source(args, env, cwd, home, stdin)
    if source is None:
        raise AuthenticationError(
            "No LinkedIn session or li_at cookie found. "
            "Run `linkedin-scraper auth status` or `linkedin-scraper auth login --help`."
        )

    callback: ProgressCallback = (
        StderrProgressCallback()
        if getattr(args, "verbose", False)
        else SilentCallback()
    )

    async with browser_factory(**_browser_kwargs(args)) as browser:
        await _apply_auth(browser, source, auth["login_with_cookie"])

        detail_scraper = scrapers["job"](browser.page, callback=callback)
        feed_factory = scrapers.get("job_feed", JobFeedScraper)
        feed = feed_factory(
            browser.page, callback=callback, detail_scraper=detail_scraper
        )

        result = await feed.collect(
            searches,
            cutoff,
            timeout=getattr(args, "timeout", 600),
            max_results=getattr(args, "max_results", 200),
            max_pages=getattr(args, "max_pages", 20),
            page_delay=getattr(args, "page_delay", 2.0),
            detail_delay=getattr(args, "detail_delay", 1.0),
            now=now,
        )

    for warning in result.warnings:
        print(json.dumps({"warning": warning}), file=sys.stderr)

    write_json_output(
        result.items,
        getattr(args, "output", None),
        getattr(args, "compact", False),
    )

    if result.reason:
        print(
            json.dumps(
                {
                    "partial": True,
                    "reason": result.reason,
                    "count": len(result.items),
                }
            ),
            file=sys.stderr,
        )
        return EXIT_PARTIAL
    return EXIT_OK


_VERIFIED_CHOICES = {
    "verified": "VERIFIED",
    "not_found": "NOT_FOUND",
    "deleted": "DELETED",
    "moved": "MOVED",
    "unchecked": None,
}


async def _run_db(
    args: Namespace,
    env: Mapping[str, str],
    cwd: Optional[Path],
    home: Optional[Path],
    browser_factory: Callable[..., Any],
    scrapers: Mapping[str, Callable[..., Any]],
    auth: Mapping[str, Callable[..., Any]],
    db_connect: Optional[Callable[..., Any]],
    stdin: Optional[TextIO],
) -> int:
    """`linkedin-scraper db ...`: only `verify` needs a browser and a session."""
    from ..db import BusinessRepository, apply_migrations, import_csv
    from ..db import ANY as ANY_VERIFIED
    from ..db.verify import search_with, verify_businesses

    if db_connect is None:
        from ..db import connect as db_connect

    out = getattr(args, "output", None)
    compact = getattr(args, "compact", False)
    sub = args.db_command

    if sub == "find" and args.limit < 1:
        raise CliUsageError("--limit must be 1 or more.")
    if sub == "verify" and (args.limit < 1 or args.delay < 0):
        raise CliUsageError("--limit must be 1 or more and --delay 0 or more.")
    if sub == "import" and not Path(args.csv).is_file():
        raise CliUsageError(f"CSV file not found: {args.csv}")
    if sub == "shortlist" and args.shortlist_command == "list":
        if args.limit < 0 or args.offset < 0:
            raise CliUsageError("--limit and --offset must be 0 or more.")
        if args.csv and not Path(args.csv).resolve().parent.is_dir():
            raise CliUsageError(f"Directory for --csv does not exist: {args.csv}")

    source = None
    if sub == "verify":
        source = _resolve_source(args, env, cwd, home, stdin)
        if source is None:
            raise AuthenticationError(
                "No LinkedIn session or li_at cookie found. "
                "Run `linkedin-scraper auth status` or `linkedin-scraper auth login --help`."
            )

    with db_connect(args.dsn) as conn:
        repo = BusinessRepository(conn)
        if sub == "migrate":
            write_json_output({"applied": apply_migrations(conn)}, out, compact)
            return EXIT_OK
        if sub == "import":
            imported = import_csv(conn, args.csv)
            write_json_output({"imported": imported, "total": repo.count()}, out, compact)
            return EXIT_OK
        if sub == "find":
            verified = _VERIFIED_CHOICES.get(args.verified, ANY_VERIFIED)
            businesses = repo.find(
                id=args.id, name=args.name, city=args.city, region=args.region,
                industry=args.industry, size=args.size, verified=verified,
                founded_from=args.founded_from, founded_to=args.founded_to,
                limit=args.limit, offset=args.offset,
            )
            write_json_output([b.model_dump(mode="json") for b in businesses], out, compact)
            return EXIT_OK
        if sub == "shortlist":
            return _run_db_shortlist(args, conn, repo, out, compact)

        # verify
        verbose = getattr(args, "verbose", False)

        def report_progress(business: Any, status: Any) -> None:
            if verbose:
                state = status.value if status is not None else "check failed"
                print(f"[db verify] {business.id}: {state}", file=sys.stderr, flush=True)

        async with browser_factory(**_browser_kwargs(args)) as browser:
            await _apply_auth(browser, source, auth["login_with_cookie"])
            scraper = scrapers["company_search"](browser.page, callback=SilentCallback())
            resolve = None
            if not args.no_direct_check:
                resolve = scrapers["company"](browser.page, callback=SilentCallback()).resolve
            report = await verify_businesses(
                repo,
                search_with(scraper),
                resolve=resolve,
                limit=args.limit,
                ids=args.ids,
                delay=args.delay,
                recheck=args.recheck,
                on_result=report_progress,
            )
        write_json_output(report.to_dict(), out, compact)
        if report.stopped_reason and report.stopped_reason.startswith("RateLimitError"):
            return EXIT_RATE_LIMIT
        if report.stopped_reason:
            return EXIT_AUTH
        return EXIT_OK


def _run_db_shortlist(args: Namespace, conn: Any, repo: Any, out: Optional[str], compact: bool) -> int:
    """`db shortlist build|list`: no browser needed."""
    from ..db import ANY as ANY_VERIFIED
    from ..db.shortlist import ShortlistRepository, build_from_db, write_csv

    shortlists = ShortlistRepository(conn)
    if args.shortlist_command == "build":
        verbose = getattr(args, "verbose", False)

        def report_progress(entry: Any, result: Any, shortlist: Any) -> None:
            if verbose:
                print(
                    f"[db shortlist] {entry.id}: {result.value} ({shortlist.value})",
                    file=sys.stderr, flush=True,
                )

        report = build_from_db(
            repo, shortlists, on_result=report_progress,
            id=args.id, name=args.name, city=args.city, region=args.region,
            industry=args.industry, size=args.size,
            verified=_VERIFIED_CHOICES.get(args.verified, ANY_VERIFIED),
            founded_from=args.founded_from, founded_to=args.founded_to,
        )
        write_json_output(report.to_dict(), out, compact)
        return EXIT_OK

    # list
    entries = shortlists.find(
        args.shortlist, source=args.source, name=args.name, location=args.location,
        industry=args.industry, size=args.size,
        limit=args.limit or None, offset=args.offset,
    )
    if args.csv:
        written = write_csv(entries, args.csv)
        write_json_output({"written": written, "path": str(Path(args.csv).resolve())}, out, compact)
    else:
        write_json_output([e.model_dump(mode="json") for e in entries], out, compact)
    return EXIT_OK


def _shortlist_source_detail(args: Namespace) -> str:
    """How a `companies --shortlist` run searched, stored on each row it writes."""
    parts = []
    if args.keywords:
        parts.append(f"keywords={args.keywords}")
    if args.industry:
        parts.append("industry=" + ",".join(args.industry))
    if args.location:
        parts.append("location=" + ",".join(args.location))
    return "companies " + " ".join(parts)


async def _run_companies_shortlist(
    args: Namespace,
    industries: Any,
    locations: Any,
    source: AuthSource,
    browser_factory: Callable[..., Any],
    scrapers: Mapping[str, Callable[..., Any]],
    auth: Mapping[str, Callable[..., Any]],
    db_connect: Optional[Callable[..., Any]],
) -> int:
    """`companies ... --shortlist`: search, then scrape and shortlist each result."""
    from ..db import BusinessRepository
    from ..db.shortlist import ShortlistRepository, shortlist_companies

    if db_connect is None:
        from ..db import connect as db_connect

    verbose = getattr(args, "verbose", False)
    callback: ProgressCallback = StderrProgressCallback() if verbose else SilentCallback()

    def report_progress(url: str, result: Any, shortlist: Any) -> None:
        if verbose:
            state = f"{result.value} ({shortlist.value})" if result else "scrape failed"
            print(f"[companies --shortlist] {url}: {state}", file=sys.stderr, flush=True)

    # Connect first: a bad DSN should fail before any LinkedIn traffic.
    with db_connect(args.dsn) as conn:
        async with browser_factory(**_browser_kwargs(args)) as browser:
            await _apply_auth(browser, source, auth["login_with_cookie"])
            companies = await scrapers["company_search"](browser.page, callback=callback).search(
                keywords=args.keywords,
                industries=industries,
                locations=locations,
                limit=args.limit,
                max_pages=args.max_pages,
                page_delay=args.page_delay,
            )
            company_scraper = scrapers["company"](browser.page, callback=callback)
            report = await shortlist_companies(
                companies,
                company_scraper.scrape,
                ShortlistRepository(conn),
                BusinessRepository(conn),
                source_detail=_shortlist_source_detail(args),
                delay=args.delay,
                on_result=report_progress,
            )
    payload = {"found": len(companies), **report.to_dict()}
    write_json_output(payload, getattr(args, "output", None), getattr(args, "compact", False))
    if report.stopped_reason and report.stopped_reason.startswith("RateLimitError"):
        return EXIT_RATE_LIMIT
    if report.stopped_reason:
        return EXIT_AUTH
    return EXIT_OK


async def run_command(
    args: Namespace,
    *,
    env: Optional[Mapping[str, str]] = None,
    cwd: Optional[Path] = None,
    home: Optional[Path] = None,
    browser_factory: Callable[..., Any] = BrowserManager,
    scraper_factories: Optional[Mapping[str, Callable[..., Any]]] = None,
    auth_funcs: Optional[Mapping[str, Callable[..., Any]]] = None,
    stdin: Optional[TextIO] = None,
    db_connect: Optional[Callable[..., Any]] = None,
) -> int:
    """Dispatch a parsed CLI Namespace and return a semantic exit code."""
    resolved_env = os.environ if env is None else env

    if args.command == "schema":
        if args.model == "all":
            payload = {
                name: cls.model_json_schema() for name, cls in _SCHEMA_MODELS.items()
            }
        else:
            payload = _SCHEMA_MODELS[args.model].model_json_schema()
        write_json_output(
            payload,
            getattr(args, "output", None),
            getattr(args, "compact", False),
        )
        return EXIT_OK

    auth = {
        "is_logged_in": is_logged_in,
        "login_with_cookie": login_with_cookie,
        "login_with_credentials": login_with_credentials,
        "wait_for_manual_login": wait_for_manual_login,
        **(auth_funcs or {}),
    }

    if args.command == "auth":
        return await _run_auth(
            args, resolved_env, cwd, home, browser_factory, auth, stdin=stdin
        )

    scrapers = {**_SCRAPER_DEFAULTS, **(scraper_factories or {})}

    if args.command == "db":
        return await _run_db(
            args, resolved_env, cwd, home, browser_factory, scrapers, auth,
            db_connect, stdin,
        )

    if args.command == "feed":
        return await _run_feed(
            args, resolved_env, cwd, home, browser_factory, scrapers, auth,
            stdin=stdin,
        )

    # Fail fast on URL shape before touching auth or Playwright.
    if args.command in ("person", "company", "posts", "job"):
        validate_target_url(args.command, args.url)
    if args.command == "companies":
        industries, locations = _resolve_company_filters(args)
    employee_limit = getattr(args, "employees", 0) or 0
    if employee_limit < 0:
        raise CliUsageError("--employees must be 0 or more.")
    shortlisting = args.command == "companies" and getattr(args, "shortlist", False)
    if shortlisting and employee_limit:
        raise CliUsageError("--shortlist does not collect employees; drop --employees.")
    if shortlisting and args.delay < 0:
        raise CliUsageError("--delay must be 0 or more.")
    if args.command == "companies" and employee_limit and not args.details:
        raise CliUsageError("--employees needs --details (employees come from each company page).")

    source =_resolve_source(args, resolved_env, cwd, home, stdin)
    if source is None:
        raise AuthenticationError(
            "No LinkedIn session or li_at cookie found. "
            "Run `linkedin-scraper auth status` or `linkedin-scraper auth login --help`."
        )

    if shortlisting:
        return await _run_companies_shortlist(
            args, industries, locations, source, browser_factory, scrapers, auth, db_connect
        )

    callback: ProgressCallback = (
        StderrProgressCallback() if getattr(args, "verbose", False) else SilentCallback()
    )

    async with browser_factory(**_browser_kwargs(args)) as browser:
        await _apply_auth(browser, source, auth["login_with_cookie"])

        if args.command == "person":
            result = (
                await scrapers["person"](browser.page, callback=callback).scrape(
                    args.url
                )
            ).to_dict()
        elif args.command == "company":
            result = (
                await scrapers["company"](browser.page, callback=callback).scrape(
                    args.url, employee_limit=employee_limit
                )
            ).to_dict()
        elif args.command == "posts":
            posts = await scrapers["posts"](browser.page, callback=callback).scrape(
                args.url, limit=args.limit
            )
            result = [post.to_dict() for post in posts]
        elif args.command == "job":
            result = (
                await scrapers["job"](browser.page, callback=callback).scrape(args.url)
            ).to_dict()
        elif args.command == "jobs":
            urls = await scrapers["job_search"](
                browser.page, callback=callback
            ).search(
                keywords=args.keywords,
                location=args.location,
                limit=args.limit,
            )
            if args.details:
                job_scraper = scrapers["job"](browser.page, callback=callback)
                result = [(await job_scraper.scrape(url)).to_dict() for url in urls]
            else:
                result = urls
        elif args.command == "companies":
            companies = await scrapers["company_search"](
                browser.page, callback=callback
            ).search(
                keywords=args.keywords,
                industries=industries,
                locations=locations,
                limit=args.limit,
                max_pages=args.max_pages,
                page_delay=args.page_delay,
            )
            if args.details:
                company_scraper = scrapers["company"](browser.page, callback=callback)
                result = [
                    (
                        await company_scraper.scrape(
                            c.linkedin_url, employee_limit=employee_limit
                        )
                    ).to_dict()
                    for c in companies
                ]
            else:
                result = [c.to_dict() for c in companies]
        else:
            raise NotImplementedError(f"Unknown command: {args.command}")

    write_json_output(
        result, getattr(args, "output", None), getattr(args, "compact", False)
    )
    return EXIT_OK
