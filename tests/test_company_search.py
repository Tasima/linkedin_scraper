"""Unit tests for CompanySearchScraper (no network: fixtures + fake fetch)."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from linkedin_scraper.core.exceptions import (
    AuthenticationError,
    RateLimitError,
    ScrapingError,
)
from linkedin_scraper.models import CompanySearchResult
from linkedin_scraper.scrapers.company_search import (
    GEO_ALIASES,
    INDUSTRY_ALIASES,
    CompanySearchScraper,
    build_company_search_url,
    parse_company_results,
    resolve_facet,
    should_stop_paging,
)

pytestmark = pytest.mark.unit


def _card(slug, name, subtitle="Mining · Harare, Harare", followers="1K followers"):
    return f"""
    <li class="reusable-search__result-container">
      <div class="entity-result">
        <a href="https://www.linkedin.com/company/{slug}/?trk=logo"><img alt=""></a>
        <div class="entity-result__content">
          <span class="entity-result__title-text">
            <a class="app-aware-link" href="https://www.linkedin.com/company/{slug}/">{name}</a>
          </span>
          <div class="entity-result__primary-subtitle">{subtitle}</div>
          <div class="entity-result__secondary-subtitle">{followers}</div>
        </div>
      </div>
    </li>"""


def _page(*cards, extra=""):
    return f"""<html><body>
      <header><a href="https://www.linkedin.com/company/setup/new/">Create a company page</a></header>
      <main><ul class="reusable-search__entity-result-list">{''.join(cards)}</ul>{extra}</main>
    </body></html>"""


# --- aliases -----------------------------------------------------------------

def test_resolve_facet_aliases_and_ids():
    assert resolve_facet("mining", INDUSTRY_ALIASES) == INDUSTRY_ALIASES["mining"]
    assert resolve_facet("Zimbabwe", GEO_ALIASES) == GEO_ALIASES["zimbabwe"]
    assert resolve_facet(" 56 ", INDUSTRY_ALIASES) == "56"


def test_resolve_facet_rejects_unknown_names():
    with pytest.raises(ValueError, match="mining"):
        resolve_facet("minnig", INDUSTRY_ALIASES)
    with pytest.raises(ValueError):
        resolve_facet("", GEO_ALIASES)


# --- URL builder -------------------------------------------------------------

def test_build_url_encodes_facets_as_json_lists():
    url = build_company_search_url(None, ["56"], ["101367137"], page=1)
    parts = urlsplit(url)
    assert parts.scheme == "https"
    assert parts.netloc == "www.linkedin.com"
    assert parts.path == "/search/results/companies/"
    q = parse_qs(parts.query)
    assert json.loads(q["industryCompanyVertical"][0]) == ["56"]
    assert json.loads(q["companyHqGeo"][0]) == ["101367137"]
    assert "keywords" not in q
    assert "page" not in q  # page 1 is the default


def test_build_url_keywords_multiple_facets_and_paging():
    url = build_company_search_url("gold mine", ["56", "57"], [], page=3)
    q = parse_qs(urlsplit(url).query)
    assert q["keywords"] == ["gold mine"]
    assert json.loads(q["industryCompanyVertical"][0]) == ["56", "57"]
    assert "companyHqGeo" not in q
    assert q["page"] == ["3"]


# --- parser ------------------------------------------------------------------

def test_parse_extracts_canonical_fields():
    html = _page(
        _card("zimplats", "Zimplats"),
        _card("caledonia-mining", "Caledonia Mining Corporation",
              subtitle="Mining · Gwanda", followers="12,345 followers"),
    )
    results = parse_company_results(html)
    assert [r.linkedin_url for r in results] == [
        "https://www.linkedin.com/company/zimplats/",
        "https://www.linkedin.com/company/caledonia-mining/",
    ]
    first, second = results
    assert isinstance(first, CompanySearchResult)
    assert first.name == "Zimplats"
    assert first.industry == "Mining"
    assert first.location == "Harare, Harare"
    assert first.followers == "1K"
    assert second.name == "Caledonia Mining Corporation"
    assert second.location == "Gwanda"
    assert second.followers == "12,345"


def _live_card(slug, name, industry, location, followers, social=""):
    """Card shaped like LinkedIn's 2026 markup: one link wraps the whole card,
    the name appears twice, industry/location are separate spans, and the
    description is highlighted one character per <strong>."""
    desc = "".join(f"<strong>{ch}</strong>" for ch in "Gold miner") + " in Zimbabwe"
    proof = f"<span>{social}</span>" if social else ""
    return f"""
    <div><div><section><div>
      <a href="https://www.linkedin.com/company/{slug}/">
        <div><span>{name}</span></div>
        <div><span><span>{name}</span></span>
          <div><span>{industry}</span><span>{location}</span></div>
        </div>
        <div><button><span>Follow</span></button></div>
        <p>{desc}</p>
        <div><span>{proof}<span></span> · {followers} followers</span></div>
      </a>
    </div></section></div></div>"""


def test_parse_current_linkedin_card_markup():
    html = (
        "<html><body><main><div>"
        + _live_card("mutapa-gold-resources", "Mutapa Gold Resources", "Mining",
                     "Harare, Zimbabwe", "51,460",
                     social="3 people from your school were hired here")
        + _live_card("mine-jobs-zimbabwe", "Mines jobs Zimbabwe", "Mining", "Harare, ", "5,935")
        + "</div></main></body></html>"
    )
    first, second = parse_company_results(html)
    assert first.linkedin_url == "https://www.linkedin.com/company/mutapa-gold-resources/"
    assert first.name == "Mutapa Gold Resources"
    assert first.industry == "Mining"
    assert first.location == "Harare, Zimbabwe"
    assert first.followers == "51,460"
    assert second.name == "Mines jobs Zimbabwe"
    assert second.location == "Harare"
    assert second.followers == "5,935"


def test_parse_dedupes_and_ignores_non_result_links():
    html = _page(_card("zimplats", "Zimplats"), _card("zimplats", "Zimplats"))
    results = parse_company_results(html)
    assert [r.linkedin_url for r in results] == [
        "https://www.linkedin.com/company/zimplats/"
    ]


def test_parse_handles_missing_subtitle_and_followers():
    html = _page(_card("acme-minerals", "Acme Minerals", subtitle="", followers=""))
    (result,) = parse_company_results(html)
    assert result.name == "Acme Minerals"
    assert result.industry is None
    assert result.location is None
    assert result.followers is None


def test_parse_empty_and_garbage():
    assert parse_company_results("") == []
    assert parse_company_results("<html><body><main>No results found</main></body></html>") == []


# --- stop rule: invariants every implementation must keep --------------------

def test_stop_rule_hard_invariants():
    # empty page -> nothing further to page through
    assert should_stop_paging(page_count=0, new_count=0, pages_fetched=1,
                              total=0, limit=100, max_pages=100)
    # limit reached
    assert should_stop_paging(page_count=10, new_count=10, pages_fetched=1,
                              total=10, limit=10, max_pages=100)
    # page cap reached
    assert should_stop_paging(page_count=10, new_count=10, pages_fetched=5,
                              total=50, limit=100, max_pages=5)
    # a full page of new companies with room to spare -> keep going
    assert not should_stop_paging(page_count=10, new_count=10, pages_fetched=1,
                                  total=10, limit=100, max_pages=100)


def test_stop_rule_repeated_page_stops_but_partial_overlap_continues():
    assert should_stop_paging(page_count=10, new_count=0, pages_fetched=4,
                              total=30, limit=100, max_pages=100)
    assert not should_stop_paging(page_count=10, new_count=3, pages_fetched=4,
                                  total=33, limit=100, max_pages=100)


async def test_search_stops_when_linkedin_repeats_the_last_page():
    calls = []
    p1 = _page(*[_card(f"co-{i}", f"Co {i}") for i in range(10)])
    scraper = _scraper([p1, p1, p1, p1], calls)
    results = await scraper.search(industries=["56"], limit=100, page_delay=0)
    assert len(results) == 10
    assert len(calls) == 2  # second fetch had nothing new


# --- search() with a fake fetch ------------------------------------------------

class _FakePage:
    url = "https://www.linkedin.com/search/results/companies/"


def _scraper(pages, calls=None):
    """Build a scraper whose fetch serves ``pages`` in order (then empty)."""
    queue = list(pages)

    async def fetch(url, timeout_ms):
        if calls is not None:
            calls.append(url)
        return queue.pop(0) if queue else _page()

    return CompanySearchScraper(_FakePage(), fetch_page=fetch)


async def test_search_pages_and_dedupes_across_pages():
    calls = []
    p1 = _page(*[_card(f"co-{i}", f"Co {i}") for i in range(10)])
    p2 = _page(_card("co-9", "Co 9"), *[_card(f"co-{i}", f"Co {i}") for i in range(10, 14)])
    scraper = _scraper([p1, p2], calls)
    results = await scraper.search(industries=["56"], locations=["101367137"],
                                   limit=100, page_delay=0)
    assert [r.name for r in results] == [f"Co {i}" for i in range(14)]
    assert "page=2" in calls[1]


async def test_search_respects_limit():
    p1 = _page(*[_card(f"co-{i}", f"Co {i}") for i in range(10)])
    scraper = _scraper([p1, p1])
    results = await scraper.search(industries=["56"], limit=3, page_delay=0)
    assert len(results) == 3


async def test_search_respects_max_pages():
    calls = []
    pages = [_page(*[_card(f"p{n}-{i}", f"P{n} {i}") for i in range(10)]) for n in range(5)]
    scraper = _scraper(pages, calls)
    results = await scraper.search(industries=["56"], limit=1000, max_pages=2, page_delay=0)
    assert len(calls) == 2
    assert len(results) == 20


async def test_search_no_results_is_empty_success():
    no_results = "<html><body><main><h2>No results found</h2>" + ("x" * 6000) + "</main></body></html>"
    scraper = _scraper([no_results])
    assert await scraper.search(industries=["56"], page_delay=0) == []


async def test_search_unparseable_first_page_raises():
    junk = "<html><body><main>" + ("<div>layout</div>" * 2000) + "</main></body></html>"
    scraper = _scraper([junk])
    with pytest.raises(ScrapingError):
        await scraper.search(industries=["56"], page_delay=0)


@pytest.mark.parametrize("page", [
    "<html><body><main><p>Something went wrong.</p></main></body></html>",
    "",
])
async def test_search_short_unrecognized_first_page_raises(page):
    scraper = _scraper([page])
    with pytest.raises(ScrapingError):
        await scraper.search(industries=["56"], page_delay=0)


async def test_search_unrecognized_later_page_just_ends_paging():
    p1 = _page(*[_card(f"co-{i}", f"Co {i}") for i in range(10)])
    odd = "<html><body><main><p>Something went wrong.</p></main></body></html>"
    scraper = _scraper([p1, odd])
    results = await scraper.search(industries=["56"], page_delay=0)
    assert len(results) == 10


async def test_search_authwall_text_raises_auth_error():
    wall = "<html><body><main>Sign in to see who you already know</main></body></html>"
    scraper = _scraper([wall])
    with pytest.raises(AuthenticationError):
        await scraper.search(industries=["56"], page_delay=0)


async def test_search_rate_limit_text_raises():
    throttled = "<html><body><main>Too many requests. Please slow down.</main></body></html>"
    scraper = _scraper([throttled])
    with pytest.raises(RateLimitError):
        await scraper.search(industries=["56"], page_delay=0)


async def test_search_login_redirect_raises_auth_error():
    class _LoginPage:
        url = "https://www.linkedin.com/login?session_redirect=x"

    async def fetch(url, timeout_ms):
        return _page(_card("zimplats", "Zimplats"))

    scraper = CompanySearchScraper(_LoginPage(), fetch_page=fetch)
    with pytest.raises(AuthenticationError):
        await scraper.search(industries=["56"], page_delay=0)


async def test_search_requires_a_filter():
    scraper = _scraper([])
    with pytest.raises(ValueError):
        await scraper.search(page_delay=0)
