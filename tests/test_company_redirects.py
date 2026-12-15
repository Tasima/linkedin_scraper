"""Deleted (/company/unavailable/) and moved company pages (no browser)."""

import pytest

from linkedin_scraper.core.exceptions import AuthenticationError, ProfileNotFoundError
from linkedin_scraper.scrapers.company import CompanyScraper, classify_company_url

pytestmark = pytest.mark.unit

REQUESTED = "https://www.linkedin.com/company/washup-zimbabwe/"


@pytest.mark.parametrize(
    "final_url, expected",
    [
        (
            "https://www.linkedin.com/company/washup-zimbabwe/about/",
            ("ok", "https://www.linkedin.com/company/washup-zimbabwe/"),
        ),
        (
            "https://www.linkedin.com/company/WashUp-Zimbabwe/",
            ("ok", "https://www.linkedin.com/company/WashUp-Zimbabwe/"),
        ),
        (
            "https://www.linkedin.com/company/washup-africa/about/?trk=x",
            ("moved", "https://www.linkedin.com/company/washup-africa/"),
        ),
        ("https://www.linkedin.com/company/unavailable/", ("deleted", None)),
        ("https://www.linkedin.com/404/", ("deleted", None)),
    ],
)
def test_classify_company_url(final_url, expected):
    assert classify_company_url(REQUESTED, final_url) == expected


def test_classify_url_decodes_slugs():
    status, _ = classify_company_url(
        "https://www.linkedin.com/company/16m-m-&-e-limited/",
        "https://www.linkedin.com/company/16m-m-%26-e-limited/about/",
    )
    assert status == "ok"


@pytest.mark.parametrize(
    "final_url",
    [
        "https://www.linkedin.com/login?session_redirect=x",
        "https://www.linkedin.com/authwall?trk=x",
        "https://www.linkedin.com/checkpoint/challenge/abc",
    ],
)
def test_classify_login_pages_raise_instead_of_deleted(final_url):
    with pytest.raises(AuthenticationError):
        classify_company_url(REQUESTED, final_url)


class FakePage:
    def __init__(self, final_url):
        self.url = "about:blank"
        self._final_url = final_url

    async def content(self):
        return "<html><body><main></main></body></html>"


def _scraper(final_url, monkeypatch):
    page = FakePage(final_url)
    scraper = CompanyScraper(page)

    async def navigate(url, *args, **kwargs):
        page.url = page._final_url

    async def nothing(*args, **kwargs):
        return None

    async def name():
        return "WashUp"

    async def overview():
        return {}

    monkeypatch.setattr(scraper, "navigate_and_wait", navigate)
    monkeypatch.setattr(scraper, "check_rate_limit", nothing)
    monkeypatch.setattr(scraper, "scroll_page_to_bottom", nothing)
    monkeypatch.setattr(scraper, "_get_name", name)
    monkeypatch.setattr(scraper, "_get_about", nothing)
    monkeypatch.setattr(scraper, "_get_overview", overview)
    return scraper


async def test_scrape_raises_for_deleted_company(monkeypatch):
    scraper = _scraper("https://www.linkedin.com/company/unavailable/", monkeypatch)
    with pytest.raises(ProfileNotFoundError):
        await scraper.scrape(REQUESTED)


async def test_scrape_reports_moved_company_url(monkeypatch):
    scraper = _scraper("https://www.linkedin.com/company/washup-africa/about/", monkeypatch)
    company = await scraper.scrape(REQUESTED)
    assert company.linkedin_url == "https://www.linkedin.com/company/washup-africa/"


async def test_scrape_keeps_requested_url_when_not_redirected(monkeypatch):
    scraper = _scraper("https://www.linkedin.com/company/washup-zimbabwe/about/", monkeypatch)
    company = await scraper.scrape(REQUESTED)
    assert company.linkedin_url == REQUESTED


async def test_resolve_classifies_without_scraping(monkeypatch):
    scraper = _scraper("https://www.linkedin.com/company/unavailable/", monkeypatch)

    async def must_not_run():
        raise AssertionError("resolve must not scrape")

    monkeypatch.setattr(scraper, "_get_name", must_not_run)
    assert await scraper.resolve(REQUESTED) == ("deleted", None)
