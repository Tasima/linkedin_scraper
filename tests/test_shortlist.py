"""Unit tests for the site-creation / audit shortlists (no Postgres needed)."""

import csv
import json

import pytest

from linkedin_scraper.cli.errors import CliUsageError
from linkedin_scraper.cli.parser import build_parser
from linkedin_scraper.cli.runner import run_command
from linkedin_scraper.core.exceptions import (
    AuthenticationError,
    ProfileNotFoundError,
    RateLimitError,
    ScrapingError,
)
from linkedin_scraper.db.repository import build_find_query
from linkedin_scraper.db.shortlist import (
    AddResult,
    build_from_db,
    build_shortlist_query,
    shortlist_companies,
    write_csv,
)
from linkedin_scraper.models import (
    Business,
    Company,
    CompanySearchResult,
    Shortlist,
    ShortlistEntry,
    ShortlistSource,
    VerifiedStatus,
)
from linkedin_scraper.models.shortlist import (
    entry_from_business,
    entry_from_company,
    shortlist_for,
)


def _business(slug, **kw):
    return Business(id=slug, linkedin_url=f"linkedin.com/company/{slug}", name=slug, **kw)


def _company(slug, website=None, **kw):
    return Company(linkedin_url=f"https://www.linkedin.com/company/{slug}/", name=slug,
                   website=website, **kw)


def _result(slug):
    return CompanySearchResult(linkedin_url=f"https://www.linkedin.com/company/{slug}/", name=slug)


def _entry(slug, website=None, source=ShortlistSource.DB):
    return ShortlistEntry(linkedin_url=f"linkedin.com/company/{slug}", website=website, source=source)


async def _no_sleep(_seconds):
    return None


# --- model ------------------------------------------------------------------

@pytest.mark.parametrize("website", [None, "", "   ", "\t\n"])
def test_no_website_goes_to_site_creation(website):
    entry = _entry("a", website)
    assert entry.website is None
    assert shortlist_for(entry) is Shortlist.SITE_CREATION


@pytest.mark.parametrize(
    "website", ["https://acme.co.zw", "acme.co.zw", "https://www.facebook.com/acme", "  http://x.com  "]
)
def test_any_website_goes_to_audit(website):
    entry = _entry("a", website)
    assert entry.website == website.strip()
    assert entry.shortlist is Shortlist.AUDIT


def test_entry_canonicalises_url_and_fills_id():
    entry = _entry("WashUp-Zimbabwe")
    assert entry.linkedin_url == "https://www.linkedin.com/company/WashUp-Zimbabwe/"
    assert entry.id == "WashUp-Zimbabwe"


def test_entry_rejects_non_company_url():
    with pytest.raises(ValueError):
        ShortlistEntry(linkedin_url="https://www.linkedin.com/in/someone/", source="db")


def test_shortlist_tables():
    assert Shortlist.SITE_CREATION.table == "site_creation_shortlist"
    assert Shortlist.AUDIT.table == "audit_shortlist"
    assert Shortlist.AUDIT.other is Shortlist.SITE_CREATION


def test_entry_from_business_maps_columns():
    business = _business("acme", industry="Mining", size="11-50", city="harare",
                         region="harare", website=" https://acme.co.zw ")
    entry = entry_from_business(business)
    assert entry.id == entry.business_id == "acme"
    assert entry.source is ShortlistSource.DB
    assert entry.location == "harare"  # city and region are the same: said once
    assert entry.website == "https://acme.co.zw"
    assert (entry.industry, entry.size) == ("Mining", "11-50")


def test_entry_from_business_joins_city_and_region():
    entry = entry_from_business(_business("a", city="gweru", region="midlands"))
    assert entry.location == "gweru, midlands"
    assert entry_from_business(_business("b")).location is None


def test_entry_from_company_maps_scraped_fields():
    company = _company("acme", website="https://acme.co.zw", industry="Mining",
                       company_size="51-200 employees", headquarters="Harare, Harare")
    entry = entry_from_company(company, source_detail="companies keywords=gold")
    assert entry.id == "acme"
    assert entry.business_id is None
    assert entry.source is ShortlistSource.LINKEDIN_SCRAPE
    assert entry.size == "51-200 employees"
    assert entry.location == "Harare, Harare"
    assert entry.source_detail == "companies keywords=gold"
    assert entry.shortlist is Shortlist.AUDIT


# --- queries ----------------------------------------------------------------

def test_shortlist_query_without_filters():
    query, params = build_shortlist_query("audit")
    assert query.startswith("SELECT id, linkedin_url")
    assert "FROM audit_shortlist ORDER BY id LIMIT %s" in query
    assert params == [50]


def test_shortlist_query_filters_are_parameters():
    query, params = build_shortlist_query(
        Shortlist.SITE_CREATION, source="linkedin_scrape", name="acme'; DROP TABLE x;--",
        location="harare", industry="Mining", size="11-50", limit=None, offset=10,
    )
    assert "FROM site_creation_shortlist WHERE" in query
    assert "DROP" not in query
    assert "source = %s" in query
    assert "lower(industry) = lower(%s)" in query and "lower(size) = lower(%s)" in query
    assert "name ILIKE %s" in query and "location ILIKE %s" in query
    assert "LIMIT" not in query and query.endswith("OFFSET %s")
    assert params == ["linkedin_scrape", "Mining", "11-50", "%acme'; DROP TABLE x;--%", "%harare%", 10]


def test_shortlist_query_count():
    query, params = build_shortlist_query("audit", source="db", count=True)
    assert query == "SELECT count(*) AS n FROM audit_shortlist WHERE source = %s"
    assert params == ["db"]


def test_shortlist_query_rejects_unknown_list_and_source():
    with pytest.raises(ValueError):
        build_shortlist_query("businesses")
    with pytest.raises(ValueError):
        build_shortlist_query("audit", source="csv")


def test_find_query_exclude_verified_keeps_unchecked_rows():
    query, params = build_find_query(
        exclude_verified=[VerifiedStatus.DELETED, "MOVED"], limit=None
    )
    assert "(verified IS NULL OR verified <> ALL(%s))" in query
    assert params == [["DELETED", "MOVED"]]


# --- build_from_db ----------------------------------------------------------

class FakeBusinessRepo:
    def __init__(self, businesses=()):
        self.businesses = {b.id: b for b in businesses}
        self.find_kwargs = None

    def find(self, **kwargs):
        self.find_kwargs = kwargs
        excluded = {VerifiedStatus(v) for v in kwargs.get("exclude_verified") or ()}
        return [b for b in self.businesses.values() if b.verified not in excluded]

    def get(self, business_id):
        return self.businesses.get(business_id)


class FakeShortlistRepo:
    """Keeps the one-list-per-company and scrape-precedence rules in memory."""

    def __init__(self):
        self.rows = {}  # id -> (Shortlist, ShortlistEntry)

    def add(self, entry, *, overwrite_scrape=True):
        target = shortlist_for(entry)
        existing = self.rows.get(entry.id)
        if existing and not overwrite_scrape and existing[1].source is ShortlistSource.LINKEDIN_SCRAPE:
            return AddResult.SKIPPED, existing[0]
        result = AddResult.ADDED
        if existing:
            result = AddResult.UPDATED if existing[0] is target else AddResult.MOVED
        self.rows[entry.id] = (target, entry)
        return result, target


def test_build_from_db_sorts_by_website_and_skips_gone_pages():
    businesses = FakeBusinessRepo([
        _business("no-site"),
        _business("has-site", website="https://x.co.zw"),
        _business("checked", website="https://y.co.zw", verified=VerifiedStatus.VERIFIED),
        _business("gone", verified=VerifiedStatus.DELETED),
        _business("moved", verified=VerifiedStatus.MOVED),
    ])
    shortlists = FakeShortlistRepo()
    report = build_from_db(businesses, shortlists, city="harare")

    assert businesses.find_kwargs["city"] == "harare"
    assert businesses.find_kwargs["limit"] is None
    assert set(businesses.find_kwargs["exclude_verified"]) == {VerifiedStatus.DELETED, VerifiedStatus.MOVED}
    assert {k: v[0] for k, v in shortlists.rows.items()} == {
        "no-site": Shortlist.SITE_CREATION,
        "has-site": Shortlist.AUDIT,
        "checked": Shortlist.AUDIT,
    }
    assert report.to_dict() == {
        "site-creation": 1, "audit": 2, "added": 3, "updated": 0, "moved": 0, "skipped": 0,
        "failed": [], "stopped_reason": None,
    }


def test_build_from_db_does_not_override_a_scraped_row():
    shortlists = FakeShortlistRepo()
    scraped = _entry("acme", "https://acme.co.zw", source=ShortlistSource.LINKEDIN_SCRAPE)
    shortlists.add(scraped)

    report = build_from_db(FakeBusinessRepo([_business("acme")]), shortlists)
    assert report.results["skipped"] == 1
    assert report.lists == {"site-creation": 0, "audit": 0}
    assert shortlists.rows["acme"] == (Shortlist.AUDIT, scraped)


def test_build_from_db_rerun_updates_and_moves():
    shortlists = FakeShortlistRepo()
    build_from_db(FakeBusinessRepo([_business("a"), _business("b")]), shortlists)
    report = build_from_db(
        FakeBusinessRepo([_business("a"), _business("b", website="https://b.co.zw")]), shortlists
    )
    assert report.results["updated"] == 1 and report.results["moved"] == 1
    assert shortlists.rows["b"][0] is Shortlist.AUDIT


# --- shortlist_companies ----------------------------------------------------

def _scraper(outcomes, calls=None):
    """A CompanyScraper.scrape fake: slug -> Company, or an exception to raise."""

    async def scrape(url):
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        if calls is not None:
            calls.append(slug)
        outcome = outcomes[slug]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return scrape


async def test_shortlist_companies_routes_by_website_and_links_businesses():
    shortlists = FakeShortlistRepo()
    report = await shortlist_companies(
        [_result("known"), _result("new")],
        _scraper({"known": _company("known"), "new": _company("new", website="https://n.co.zw")}),
        shortlists,
        FakeBusinessRepo([_business("known")]),
        source_detail="companies keywords=gold",
        sleep=_no_sleep,
    )
    known = shortlists.rows["known"]
    new = shortlists.rows["new"]
    assert known[0] is Shortlist.SITE_CREATION and known[1].business_id == "known"
    assert new[0] is Shortlist.AUDIT and new[1].business_id is None
    assert new[1].source is ShortlistSource.LINKEDIN_SCRAPE
    assert new[1].source_detail == "companies keywords=gold"
    assert report.lists == {"site-creation": 1, "audit": 1}


async def test_shortlist_companies_moved_page_uses_new_slug():
    shortlists = FakeShortlistRepo()
    moved = Company(linkedin_url="https://www.linkedin.com/company/new-name/", name="x")
    await shortlist_companies([_result("old-name")], _scraper({"old-name": moved}), shortlists,
                              sleep=_no_sleep)
    assert list(shortlists.rows) == ["new-name"]


async def test_shortlist_companies_scrape_overrides_db_row():
    shortlists = FakeShortlistRepo()
    shortlists.add(_entry("acme"))  # from the DB, no website
    report = await shortlist_companies(
        [_result("acme")], _scraper({"acme": _company("acme", website="https://a.co.zw")}),
        shortlists, sleep=_no_sleep,
    )
    assert report.results["moved"] == 1
    assert shortlists.rows["acme"][0] is Shortlist.AUDIT


async def test_shortlist_companies_continues_past_failed_pages():
    shortlists = FakeShortlistRepo()
    seen = []
    report = await shortlist_companies(
        [_result("a"), _result("deleted"), _result("broken"), _result("b")],
        _scraper({
            "a": _company("a"),
            "deleted": ProfileNotFoundError("gone"),
            "broken": ScrapingError("markup changed"),
            "b": _company("b"),
        }),
        shortlists,
        sleep=_no_sleep,
        on_result=lambda url, result, shortlist: seen.append((url, result)),
    )
    assert report.failed == ["deleted", "broken"]
    assert set(shortlists.rows) == {"a", "b"}
    assert report.stopped_reason is None
    assert [r for _, r in seen] == [AddResult.ADDED, None, None, AddResult.ADDED]


@pytest.mark.parametrize("exc", [RateLimitError("slow down"), AuthenticationError("authwall")])
async def test_shortlist_companies_stops_on_rate_limit_or_auth(exc):
    shortlists = FakeShortlistRepo()
    calls = []
    report = await shortlist_companies(
        [_result("a"), _result("b"), _result("c")],
        _scraper({"a": _company("a"), "b": exc, "c": _company("c")}, calls),
        shortlists,
        sleep=_no_sleep,
    )
    assert calls == ["a", "b"]
    assert set(shortlists.rows) == {"a"}
    assert report.stopped_reason.startswith(type(exc).__name__)


async def test_shortlist_companies_pauses_between_pages_with_jitter():
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    await shortlist_companies(
        [_result("a"), _result("b"), _result("c")],
        _scraper({s: _company(s) for s in "abc"}),
        FakeShortlistRepo(),
        delay=4,
        sleep=sleep,
    )
    assert len(pauses) == 2
    assert all(4 <= p <= 6 for p in pauses)


# --- CSV --------------------------------------------------------------------

def test_write_csv(tmp_path):
    path = tmp_path / "audit.csv"
    entries = [_entry("a", "https://a.co.zw"), _entry("b", "https://b.co.zw")]
    assert write_csv(entries, path) == 2
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["id"] for r in rows] == ["a", "b"]
    assert rows[0]["website"] == "https://a.co.zw"
    assert rows[0]["source"] == "db"
    assert rows[0]["linkedin_url"] == "https://www.linkedin.com/company/a/"


# --- CLI --------------------------------------------------------------------

class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class StubShortlistRepo:
    calls = {}
    entries = [_entry("a", "https://a.co.zw")]

    def __init__(self, conn):
        pass

    def find(self, shortlist, **kwargs):
        StubShortlistRepo.calls = {"shortlist": shortlist, **kwargs}
        return list(self.entries)


async def test_cli_shortlist_list_prints_json(monkeypatch, capsys):
    monkeypatch.setattr("linkedin_scraper.db.shortlist.ShortlistRepository", StubShortlistRepo)
    args = build_parser().parse_args(
        ["db", "shortlist", "list", "audit", "--source", "db", "--location", "harare", "--limit", "0"]
    )
    assert await run_command(args, db_connect=lambda dsn: FakeConn()) == 0
    out = json.loads(capsys.readouterr().out)
    assert out[0]["website"] == "https://a.co.zw"
    assert StubShortlistRepo.calls["shortlist"] == "audit"
    assert StubShortlistRepo.calls["source"] == "db"
    assert StubShortlistRepo.calls["location"] == "harare"
    assert StubShortlistRepo.calls["limit"] is None  # 0 means no limit


async def test_cli_shortlist_list_writes_csv(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr("linkedin_scraper.db.shortlist.ShortlistRepository", StubShortlistRepo)
    path = tmp_path / "out.csv"
    args = build_parser().parse_args(["db", "shortlist", "list", "audit", "--csv", str(path)])
    assert await run_command(args, db_connect=lambda dsn: FakeConn()) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["written"] == 1
    assert path.read_text(encoding="utf-8").startswith("id,linkedin_url")


async def test_cli_shortlist_list_rejects_missing_csv_directory(tmp_path):
    args = build_parser().parse_args(
        ["db", "shortlist", "list", "audit", "--csv", str(tmp_path / "nope" / "out.csv")]
    )
    with pytest.raises(CliUsageError):
        await run_command(args, db_connect=lambda dsn: FakeConn())


async def test_cli_shortlist_build_passes_filters(monkeypatch, capsys):
    calls = {}

    def fake_build(repo, shortlists, on_result=None, **filters):
        calls.update(filters)
        from linkedin_scraper.db.shortlist import ShortlistReport
        return ShortlistReport()

    monkeypatch.setattr("linkedin_scraper.db.BusinessRepository", lambda conn: object())
    monkeypatch.setattr("linkedin_scraper.db.shortlist.ShortlistRepository", lambda conn: object())
    monkeypatch.setattr("linkedin_scraper.db.shortlist.build_from_db", fake_build)
    args = build_parser().parse_args(
        ["db", "shortlist", "build", "--city", "harare", "--verified", "unchecked"]
    )
    assert await run_command(args, db_connect=lambda dsn: FakeConn()) == 0
    assert calls["city"] == "harare"
    assert calls["verified"] is None
    assert json.loads(capsys.readouterr().out)["site-creation"] == 0


def test_cli_shortlist_build_cannot_pick_deleted():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["db", "shortlist", "build", "--verified", "deleted"])


async def test_cli_companies_shortlist_rejects_employees(tmp_path):
    args = build_parser().parse_args(
        ["companies", "--industry", "mining", "--shortlist", "--details", "--employees", "5"]
    )
    with pytest.raises(CliUsageError):
        await run_command(args, env={}, cwd=tmp_path, home=tmp_path)


def test_cli_companies_shortlist_defaults():
    args = build_parser().parse_args(["companies", "gold", "--location", "zimbabwe", "--shortlist"])
    assert args.shortlist is True
    assert args.delay == 8.0
    assert args.dsn is None


async def test_cli_companies_shortlist_runs_end_to_end_with_fakes(monkeypatch, capsys, tmp_path):
    from contextlib import asynccontextmanager

    class Browser:
        page = object()

    @asynccontextmanager
    async def browser_factory(**kwargs):
        yield Browser()

    class SearchScraper:
        def __init__(self, page, callback=None):
            pass

        async def search(self, **kwargs):
            return [_result("a"), _result("b")]

    class CompanyScraper:
        def __init__(self, page, callback=None):
            pass

        async def scrape(self, url):
            slug = url.rstrip("/").rsplit("/", 1)[-1]
            return _company(slug, website="https://b.co.zw" if slug == "b" else None)

    shortlists = FakeShortlistRepo()
    monkeypatch.setattr("linkedin_scraper.db.shortlist.ShortlistRepository", lambda conn: shortlists)
    monkeypatch.setattr("linkedin_scraper.db.BusinessRepository", lambda conn: FakeBusinessRepo())

    async def login_with_cookie(page, cookie, **kwargs):
        return True

    args = build_parser().parse_args(
        ["companies", "gold", "--location", "zimbabwe", "--shortlist", "--delay", "0"]
    )
    code = await run_command(
        args,
        env={"LINKEDIN_LI_AT": "test-cookie"},
        cwd=tmp_path,
        home=tmp_path,
        browser_factory=browser_factory,
        scraper_factories={"company_search": SearchScraper, "company": CompanyScraper},
        auth_funcs={"login_with_cookie": login_with_cookie},
        db_connect=lambda dsn: FakeConn(),
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["found"] == 2
    assert out["site-creation"] == 1 and out["audit"] == 1
    assert shortlists.rows["a"][1].source_detail == "companies keywords=gold location=zimbabwe"
