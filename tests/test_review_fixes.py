"""Regression tests for bugs found in the full-repo code review."""
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

import linkedin_scraper
from linkedin_scraper.core.exceptions import (
    AuthenticationError,
    RateLimitError,
    ScrapingError,
)
from linkedin_scraper.core.utils import detect_rate_limit
from linkedin_scraper.scrapers.base import BaseScraper
from linkedin_scraper.scrapers.job import JobScraper
from linkedin_scraper.scrapers.job_feed import JobFeedScraper, SavedSearch
from linkedin_scraper.scrapers.person import PersonScraper, _normalize_profile_url

from test_job_feed import NOW, _FakeDetail, _card_html, _fragment
from test_utils import _FakePage


# --- job feed: block-text scan must not fire on real results ---------------

@pytest.mark.unit
@pytest.mark.parametrize(
    "title, company",
    [
        ("Product Design Intern", "Co"),  # "design intern" contains "sign in"
        ("Catalog Integration Specialist", "Co"),  # "catalog in" contains "log in"
        ("Engineer", "Checkpoint Systems"),
        ("Rate Limiting Platform Engineer", "Co"),
    ],
)
async def test_feed_does_not_flag_legit_results_as_blocked(title, company):
    page = _fragment(_card_html("1", title, company, "L", "2026-11-26", "1 hour ago"))

    async def fetch(url, timeout_ms):
        start = int(parse_qs(urlparse(url).query).get("start", ["0"])[0])
        return page if start == 0 else ""

    detail = _FakeDetail()
    scraper = JobFeedScraper(page=None, detail_scraper=detail, fetch_page=fetch)
    result = await scraper.collect(
        [SavedSearch("x")],
        NOW - timedelta(hours=24),
        timeout=60,
        page_delay=0,
        detail_delay=0,
        now=NOW,
    )
    assert [i["title"] for i in result.items] == [title]


# --- job feed: overlapping searches keep paging ----------------------------

@pytest.mark.unit
async def test_feed_second_search_pages_past_already_collected_jobs():
    pages = {
        ("a", 0): _fragment(_card_html("1", "One", "Co", "L", "2026-11-26", "1 hour ago")),
        ("b", 0): _fragment(_card_html("1", "One", "Co", "L", "2026-11-26", "1 hour ago")),
        ("b", 1): _fragment(_card_html("2", "Two", "Co", "L", "2026-11-26", "2 hours ago")),
    }

    async def fetch(url, timeout_ms):
        qs = parse_qs(urlparse(url).query)
        return pages.get((qs["keywords"][0], int(qs["start"][0])), "")

    scraper = JobFeedScraper(page=None, detail_scraper=_FakeDetail(), fetch_page=fetch)
    result = await scraper.collect(
        [SavedSearch("a"), SavedSearch("b")],
        NOW - timedelta(hours=24),
        timeout=60,
        page_delay=0,
        detail_delay=0,
        now=NOW,
    )
    assert sorted(i["title"] for i in result.items) == ["One", "Two"]
    assert result.reason is None


# --- detect_rate_limit: content pages mentioning rate limits ---------------

@pytest.mark.unit
async def test_detect_rate_limit_ignores_long_content_pages():
    description = (
        "About the job. We are hiring a backend engineer with experience in "
        "rate limiting, caching and queueing. Please slow down and read. "
    ) * 60
    page = _FakePage(url="https://www.linkedin.com/jobs/view/1/", visible_text=description)
    await detect_rate_limit(page)


# --- person scraper: URL normalisation and fatal error propagation ---------

@pytest.mark.unit
@pytest.mark.parametrize(
    "raw",
    [
        "https://www.linkedin.com/in/johndoe",
        "https://www.linkedin.com/in/johndoe/",
        "https://www.linkedin.com/in/johndoe?trk=abc",
        "https://www.linkedin.com/in/johndoe/#about",
    ],
)
def test_normalize_profile_url(raw):
    assert _normalize_profile_url(raw) == "https://www.linkedin.com/in/johndoe/"


class _NavScraper(PersonScraper):
    """PersonScraper whose navigation raises a configurable error."""

    def __init__(self, error):
        super().__init__(page=None)
        self._error = error
        self.navigations = []

    async def navigate_and_wait(self, url, wait_until="domcontentloaded", timeout=60000):
        self.navigations.append(url)
        raise self._error


@pytest.mark.unit
@pytest.mark.parametrize("error_cls", [AuthenticationError, RateLimitError])
async def test_person_scrape_keeps_fatal_error_type(error_cls):
    scraper = _NavScraper(error_cls("blocked"))
    with pytest.raises(error_cls):
        await scraper.scrape("https://www.linkedin.com/in/johndoe")
    assert scraper.navigations == ["https://www.linkedin.com/in/johndoe/"]


@pytest.mark.unit
async def test_person_scrape_wraps_other_errors():
    scraper = _NavScraper(RuntimeError("boom"))
    with pytest.raises(ScrapingError):
        await scraper.scrape("https://www.linkedin.com/in/johndoe/")


@pytest.mark.unit
@pytest.mark.parametrize(
    "method",
    ["_get_experiences", "_get_educations", "_get_interests", "_get_accomplishments", "_get_contacts"],
)
async def test_person_sections_propagate_rate_limit(method):
    scraper = _NavScraper(RateLimitError("slow"))
    with pytest.raises(RateLimitError):
        await getattr(scraper, method)("https://www.linkedin.com/in/johndoe/")
    assert len(scraper.navigations) == 1


# --- base scraper: safe_click retries --------------------------------------

class _FlakyLocator:
    def __init__(self, failures):
        self.failures = failures
        self.calls = 0

    @property
    def first(self):
        return self

    async def click(self, timeout):
        self.calls += 1
        if self.calls <= self.failures:
            raise PlaywrightTimeoutError("not yet")


class _ClickPage:
    def __init__(self, locator):
        self._locator = locator

    def locator(self, selector):
        return self._locator


@pytest.mark.unit
async def test_safe_click_retries_timeouts(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr("linkedin_scraper.core.utils.asyncio.sleep", no_sleep)

    flaky = _FlakyLocator(failures=2)
    assert await BaseScraper(_ClickPage(flaky)).safe_click("button") is True
    assert flaky.calls == 3

    dead = _FlakyLocator(failures=99)
    assert await BaseScraper(_ClickPage(dead)).safe_click("button") is False
    assert dead.calls == 3


# --- job scraper: company URL normalisation --------------------------------

@pytest.mark.unit
@pytest.mark.parametrize(
    "href",
    [
        "/company/acme/life/?trk=job",
        "/company/acme/",
        "https://www.linkedin.com/company/acme/jobs/",
        "https://www.linkedin.com/company/acme/?trk=x#top",
    ],
)
def test_job_company_url_normalized(href):
    assert JobScraper._normalize_company_url(href) == "https://www.linkedin.com/company/acme/"


# --- packaging ---------------------------------------------------------------

@pytest.mark.unit
def test_version_matches_pyproject():
    import pathlib
    import re

    pyproject = pathlib.Path(__file__).resolve().parents[1] / "pyproject.toml"
    declared = re.search(r'^version = "(.*)"', pyproject.read_text(), re.M).group(1)
    assert linkedin_scraper.__version__ == declared
