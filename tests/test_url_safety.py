"""Unit tests for LinkedIn-only navigation and session-file permissions."""
import json
import logging
import os
import stat

import pytest

from linkedin_scraper.cli.errors import EXIT_USAGE, classify_error
from linkedin_scraper.core.browser import BrowserManager
from linkedin_scraper.core.exceptions import ScrapingError, UnsafeURLError
from linkedin_scraper.core.utils import ensure_on_linkedin, is_linkedin_url
from linkedin_scraper.scrapers.base import BaseScraper

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")


@pytest.mark.unit
@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.linkedin.com/in/x/", True),
        ("https://linkedin.com/company/x/", True),
        ("https://ca.linkedin.com/jobs/view/1/", True),
        ("https://www.linkedin.com/authwall?trk=x", True),
        ("http://www.linkedin.com/in/x/", False),
        ("https://linkedin.com.evil.com/", False),
        ("https://notlinkedin.com/", False),
        ("https://evil.com\\@www.linkedin.com/in/x/", False),
        ("https://www.linkedin.com/in/x/\n", False),
        ("https://user:pw@www.linkedin.com/", False),
        ("https://www.linkedin.com:8080/", False),
        ("https://www.linkedin.com:notaport/", False),
        ("file:///etc/passwd", False),
        ("about:blank", False),
        ("", False),
        (None, False),
    ],
)
def test_is_linkedin_url(url, expected):
    assert is_linkedin_url(url) is expected


class _RedirectingPage:
    """Fake page whose navigation ends up wherever `land_on` says."""

    def __init__(self, land_on=None):
        self.url = "about:blank"
        self.land_on = land_on
        self.visited = []

    async def goto(self, url, **kwargs):
        self.visited.append(url)
        self.url = self.land_on or url


@pytest.mark.unit
@pytest.mark.asyncio
async def test_navigate_refuses_non_linkedin_target_before_any_request():
    page = _RedirectingPage()
    scraper = BaseScraper(page)
    with pytest.raises(UnsafeURLError):
        await scraper.navigate_and_wait("file:///etc/passwd#linkedin.com/jobs/")
    assert page.visited == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_navigate_refuses_page_that_landed_off_linkedin():
    page = _RedirectingPage(land_on="https://evil.com/phish")
    scraper = BaseScraper(page)
    with pytest.raises(UnsafeURLError, match="evil.com"):
        await scraper.navigate_and_wait("https://www.linkedin.com/in/x/")
    assert page.visited == ["https://www.linkedin.com/in/x/"]


@pytest.mark.unit
def test_ensure_on_linkedin_accepts_linkedin_page():
    page = _RedirectingPage()
    page.url = "https://www.linkedin.com/feed/"
    ensure_on_linkedin(page)  # does not raise


@pytest.mark.unit
def test_unsafe_url_error_is_usage_error_not_dom_failure():
    exc = UnsafeURLError("left linkedin")
    assert isinstance(exc, ScrapingError)  # still catchable as before
    code, payload = classify_error(exc)
    assert code == EXIT_USAGE
    assert "linkedin.com" in payload["hint"]


class _FakeContext:
    async def storage_state(self):
        return {"cookies": [{"name": "li_at", "value": "secret"}], "origins": []}

    async def close(self):
        return None


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


@pytest.mark.unit
@posix_only
@pytest.mark.asyncio
async def test_save_session_creates_owner_only_file(tmp_path):
    bm = BrowserManager()
    bm._context = _FakeContext()
    target = tmp_path / "new_dir" / "session.json"

    old_umask = os.umask(0o022)
    try:
        await bm.save_session(str(target))
    finally:
        os.umask(old_umask)

    assert _mode(target) == 0o600
    assert _mode(target.parent) == 0o700
    assert json.loads(target.read_text())["cookies"][0]["name"] == "li_at"


@pytest.mark.unit
@posix_only
@pytest.mark.asyncio
async def test_save_session_tightens_existing_world_readable_file(tmp_path):
    target = tmp_path / "session.json"
    target.write_text("{}")
    os.chmod(target, 0o644)
    os.chmod(tmp_path, 0o755)

    bm = BrowserManager()
    bm._context = _FakeContext()
    await bm.save_session(str(target))

    assert _mode(target) == 0o600
    assert _mode(tmp_path) == 0o755  # an existing parent dir is left untouched


@pytest.mark.unit
@posix_only
@pytest.mark.asyncio
async def test_load_session_warns_on_world_readable_file(tmp_path, caplog):
    target = tmp_path / "session.json"
    target.write_text("{}")
    os.chmod(target, 0o644)

    bm = BrowserManager()  # not started: load_session stops after the check
    with caplog.at_level(logging.WARNING, logger="linkedin_scraper.core.browser"):
        with pytest.raises(RuntimeError, match="Browser not started"):
            await bm.load_session(str(target))

    assert "chmod 600" in caplog.text
    assert _mode(target) == 0o644  # warns only, never modifies the file


@pytest.mark.unit
@posix_only
@pytest.mark.asyncio
async def test_load_session_silent_on_owner_only_file(tmp_path, caplog):
    target = tmp_path / "session.json"
    target.write_text("{}")
    os.chmod(target, 0o600)

    bm = BrowserManager()
    with caplog.at_level(logging.WARNING, logger="linkedin_scraper.core.browser"):
        with pytest.raises(RuntimeError):
            await bm.load_session(str(target))

    assert "chmod 600" not in caplog.text
