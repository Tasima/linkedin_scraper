"""`linkedin-scraper discovery ...`: help contracts and the runner with fakes."""

import importlib.util
import json
from contextlib import asynccontextmanager, contextmanager

import pytest

from linkedin_scraper.cli.errors import CliUsageError
from linkedin_scraper.cli.parser import build_parser
from linkedin_scraper.cli.runner import run_command

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "cmd_path,expected_snippets",
    [
        (["discovery"], ["WORKFLOW", "OPENOUTFIND_LEAD_FINDER_URL", "never", "hub"]),
        (["discovery", "index"], ["EXAMPLES", "OUTPUT", "--url", "--search", "--country", "--recheck"]),
        (["discovery", "profiles"], ["EXAMPLES", "OUTPUT", "--limit", "--country"]),
        (["discovery", "serve"], ["EXAMPLES", "LINKEDIN_DISCOVERY_TOKEN", "X-API-Key", "schema discovery-row", "422"]),
        (["discovery", "search"], ["EXAMPLES", "OUTPUT", "lead_job_title", "company_linkedin_url"]),
        (["discovery", "stats"], ["EXAMPLES", "OUTPUT"]),
        (["discovery", "reindex"], ["EXAMPLES", "OUTPUT"]),
    ],
)
def test_discovery_help_has_examples_and_contract(cmd_path, expected_snippets, capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(cmd_path + ["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for snippet in expected_snippets:
        assert snippet in out, f"Missing {snippet!r} in `{' '.join(cmd_path)} --help`"


async def test_schema_discovery_row(capsys):
    assert await run_command(build_parser().parse_args(["schema", "discovery-row"])) == 0
    schema = json.loads(capsys.readouterr().out)
    assert "contact_linkedin_profile_url" in schema["properties"]


# Everything below runs the discovery commands, which need icu4py (Python 3.11+).
needs_icu4py = pytest.mark.skipif(
    importlib.util.find_spec("icu4py") is None, reason="needs icu4py (Python 3.11+)"
)


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @contextmanager
    def transaction(self):
        yield


def _connect(dsn):
    return FakeConn()


async def _run(argv, **kwargs):
    kwargs.setdefault("db_connect", _connect)
    return await run_command(build_parser().parse_args(argv), **kwargs)


@needs_icu4py
@pytest.mark.parametrize(
    "argv,message",
    [
        (["discovery", "index", "--url", "https://www.linkedin.com/in/jane"], "Not a LinkedIn company URL"),
        (["discovery", "index", "--url", "https://www.linkedin.com/company/a", "--search", "gold"], "not both"),
        (["discovery", "index", "--employees", "0"], "--employees"),
        (["discovery", "index", "--country", "Narnia"], "not on OpenOutFind's country list"),
        (["discovery", "index", "--industry-id", "basket weaving"], "basket weaving"),
        (["discovery", "profiles", "--limit", "0"], "--limit"),
        (["discovery", "serve", "--host", "0.0.0.0"], "not loopback"),
        (["discovery", "search", "--filters", "{nope"], "not JSON"),
        (["discovery", "search", "--filters", '{"lead_location": {"include": ["Narnia"]}}'], "not a listed country"),
        (["discovery", "search", "--filters", "{}", "--limit", "500"], "limit"),
    ],
)
async def test_usage_errors_fail_fast(argv, message, tmp_path):
    with pytest.raises(CliUsageError, match=message):
        await _run(argv, env={}, cwd=tmp_path, home=tmp_path, db_connect=None)


@needs_icu4py
async def test_serve_needs_a_token(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no .env here
    with pytest.raises(CliUsageError, match="LINKEDIN_DISCOVERY_TOKEN"):
        await _run(["discovery", "serve"], env={})


@needs_icu4py
async def test_serve_refuses_stale_rows(monkeypatch):
    class StaleIndex:
        def __init__(self, conn):
            pass

        def stale_rows(self):
            return 3

    monkeypatch.setattr("linkedin_scraper.discovery.index.DiscoveryIndex", StaleIndex)
    with pytest.raises(RuntimeError, match="discovery reindex"):
        await _run(["discovery", "serve"], env={"LINKEDIN_DISCOVERY_TOKEN": "t"})


@needs_icu4py
async def test_search_prints_the_finished_body(monkeypatch, capsys):
    seen = {}

    class Index:
        def __init__(self, conn):
            pass

        def search(self, query):
            seen["query"] = query
            return [{"contact_linkedin_profile_url": "https://www.linkedin.com/in/x", "contact_headline": "CEO"}], 7

    monkeypatch.setattr("linkedin_scraper.discovery.index.DiscoveryIndex", Index)
    code = await _run(["discovery", "search", "--filters",
                       '{"lead_seniority": {"include": ["c_suite"]}}', "--limit", "5", "--compact"])
    assert code == 0
    body = json.loads(capsys.readouterr().out)
    assert body["summary"] == {"leads_found": 7} and body["status"] == "terminated"
    assert seen["query"].seniority == "c_suite" and seen["query"].limit == 5


class Browser:
    page = object()


@asynccontextmanager
async def browser_factory(**kwargs):
    yield Browser()


async def login_with_cookie(page, cookie, **kwargs):
    return True


@needs_icu4py
async def test_index_from_search_runs_end_to_end_with_fakes(monkeypatch, capsys, tmp_path):
    from linkedin_scraper.models import Company, CompanySearchResult, Employee

    searched = {}
    upserted = []

    class SearchScraper:
        def __init__(self, page, callback=None):
            pass

        async def search(self, **kwargs):
            searched.update(kwargs)
            return [CompanySearchResult(linkedin_url="https://www.linkedin.com/company/acme/")]

    class CompanyScraper:
        def __init__(self, page, callback=None):
            pass

        async def scrape(self, url, employee_limit=0):
            return Company(linkedin_url=url, name="Acme", headquarters="Harare",
                           employees=[Employee(name="Jane", designation="CEO at Acme",
                                               linkedin_url="https://www.linkedin.com/in/jane/")])

    class Index:
        def __init__(self, conn):
            self.conn = conn

        def company_scraped(self, slug):
            return False

        def upsert_company(self, record):
            upserted.append(record)

        def retire_company(self, old, new):
            pass

        def upsert_person(self, record):
            upserted.append(record)
            return True

    class Repo:
        def __init__(self, conn):
            pass

        def get(self, slug):
            return None

    monkeypatch.setattr("linkedin_scraper.discovery.index.DiscoveryIndex", Index)
    monkeypatch.setattr("linkedin_scraper.db.BusinessRepository", Repo)
    code = await _run(
        ["discovery", "index", "--search", "gold", "--industry-id", "mining", "--location-id", "zimbabwe",
         "--search-limit", "3", "--country", "zimbabwe", "--delay", "0"],
        env={"LINKEDIN_LI_AT": "test-cookie"}, cwd=tmp_path, home=tmp_path,
        browser_factory=browser_factory,
        scraper_factories={"company_search": SearchScraper, "company": CompanyScraper},
        auth_funcs={"login_with_cookie": login_with_cookie},
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["targets"] == 1 and out["companies"] == 1 and out["people_added"] == 1
    assert searched == {"keywords": "gold", "industries": ["56"], "locations": ["101367137"], "limit": 3}
    company, person = upserted
    assert company.source == "search" and company.hq_country == "Zimbabwe"
    assert company.source_detail == "discovery index keywords=gold industry=mining location=zimbabwe"
    assert person.country == "Zimbabwe" and person.job_title == "CEO"


@needs_icu4py
async def test_index_from_businesses_skips_indexed_and_stops_on_rate_limit(monkeypatch, capsys, tmp_path):
    from linkedin_scraper.core.exceptions import RateLimitError
    from linkedin_scraper.models import Business

    found = {}

    class Repo:
        def __init__(self, conn):
            pass

        def find(self, **filters):
            found.update(filters)
            return [Business(id=s, linkedin_url=f"https://www.linkedin.com/company/{s}/") for s in ("a", "b", "c")]

    class Index:
        def __init__(self, conn):
            self.conn = conn

        def scraped_at_by_slug(self):
            return {"a": object()}

        def company_scraped(self, slug):
            return slug == "a"

    class CompanyScraper:
        def __init__(self, page, callback=None):
            pass

        async def scrape(self, url, employee_limit=0):
            raise RateLimitError("slow down")

    monkeypatch.setattr("linkedin_scraper.discovery.index.DiscoveryIndex", Index)
    monkeypatch.setattr("linkedin_scraper.db.BusinessRepository", Repo)
    code = await _run(
        ["discovery", "index", "--city", "harare", "--limit", "1", "--delay", "0"],
        env={"LINKEDIN_LI_AT": "test-cookie"}, cwd=tmp_path, home=tmp_path,
        browser_factory=browser_factory, scraper_factories={"company": CompanyScraper},
        auth_funcs={"login_with_cookie": login_with_cookie},
    )
    assert code == 4
    out = json.loads(capsys.readouterr().out)
    assert out["targets"] == 1 and out["stopped_reason"].startswith("RateLimitError")
    assert found["city"] == "harare" and found["limit"] is None
    assert [s.value for s in found["exclude_verified"]] == ["DELETED", "MOVED"]


@needs_icu4py
async def test_profiles_with_nobody_waiting_opens_no_browser(monkeypatch, capsys, tmp_path):
    class Index:
        def __init__(self, conn):
            pass

        def unprofiled(self, limit, country=None):
            return []

    @asynccontextmanager
    async def no_browser(**kwargs):
        raise AssertionError("no browser should open")
        yield

    monkeypatch.setattr("linkedin_scraper.discovery.index.DiscoveryIndex", Index)
    code = await _run(["discovery", "profiles"], env={"LINKEDIN_LI_AT": "c"}, cwd=tmp_path, home=tmp_path,
                      browser_factory=no_browser)
    assert code == 0
    assert json.loads(capsys.readouterr().out)["visited"] == 0
