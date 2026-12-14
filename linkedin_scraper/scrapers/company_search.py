"""Company search scraper for LinkedIn.

Drives the authenticated company search page
(``/search/results/companies/``) with industry and headquarters-location
facets, pages through the results, and returns one
:class:`CompanySearchResult` per company card.

LinkedIn caps search at roughly 100 pages of 10 results, so this gets "as
many as LinkedIn will show", not a guaranteed complete list. The page markup
changes often: parsing lives in :func:`parse_company_results`, which keys on
``/company/<slug>`` links and visible text rather than CSS class names, and
an unparseable results page raises :class:`ScrapingError` instead of
returning an empty list.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Awaitable, Callable, Dict, List, Mapping, Optional, Sequence
from urllib.parse import urlencode

from lxml import html as lxml_html
from playwright.async_api import Page

from ..callbacks import ProgressCallback, SilentCallback
from ..core.exceptions import AuthenticationError, RateLimitError, ScrapingError
from ..models.company import CompanySearchResult
from .base import BaseScraper

logger = logging.getLogger(__name__)

SEARCH_URL = "https://www.linkedin.com/search/results/companies/"
CANONICAL_COMPANY_URL = "https://www.linkedin.com/company/{slug}/"

# Human-friendly names for LinkedIn's numeric facet ids. Confirm an id by
# applying the filter in LinkedIn's UI and reading the resulting URL.
INDUSTRY_ALIASES: Dict[str, str] = {"mining": "56"}
GEO_ALIASES: Dict[str, str] = {"zimbabwe": "101367137"}

# /company/<slug> paths that are LinkedIn features, not companies.
_RESERVED_SLUGS = {"setup", "admin", "unavailable"}
_COMPANY_HREF_RE = re.compile(r"linkedin\.com/company/([^/?#]+)", re.IGNORECASE)
_RELATIVE_HREF_RE = re.compile(r"^/company/([^/?#]+)", re.IGNORECASE)
_FOLLOWERS_RE = re.compile(r"([\d.,]+\s*[KkMm]?)\s+followers?\b")
_SUBTITLE_SEPARATORS = re.compile(r"\s+[·•]\s+")

_RATE_LIMIT_PHRASES = (
    "too many requests",
    "rate limit",
    "slow down",
    "exceeded the limit",
    "reached the limit",
)
_CHALLENGE_PHRASES = (
    "security verification",
    "security challenge",
    "verify your identity",
    "captcha",
    "checkpoint",
)
_AUTH_PHRASES = ("sign in", "join linkedin", "authwall", "log in")
_NO_RESULTS_PHRASES = ("no results found", "no matching results")

FetchPage = Callable[[str, int], Awaitable[str]]


def resolve_facet(value: str, aliases: Mapping[str, str]) -> str:
    """Return the numeric LinkedIn facet id for an id or a known alias."""
    cleaned = (value or "").strip()
    if cleaned.isdigit():
        return cleaned
    key = cleaned.lower()
    if key in aliases:
        return aliases[key]
    known = ", ".join(sorted(aliases)) or "none"
    raise ValueError(
        f"Unknown filter value {value!r}: pass a numeric LinkedIn id or one of: {known}."
    )


def build_company_search_url(
    keywords: Optional[str],
    industries: Sequence[str],
    locations: Sequence[str],
    page: int = 1,
) -> str:
    """Build a company search URL; facets are JSON lists, as LinkedIn's UI sends them."""
    params: Dict[str, str] = {}
    if keywords:
        params["keywords"] = keywords
    if industries:
        params["industryCompanyVertical"] = json.dumps(list(industries), separators=(",", ":"))
    if locations:
        params["companyHqGeo"] = json.dumps(list(locations), separators=(",", ":"))
    if page > 1:
        params["page"] = str(page)
    return f"{SEARCH_URL}?{urlencode(params)}" if params else SEARCH_URL


def _slug_of(href: str) -> Optional[str]:
    match = _COMPANY_HREF_RE.search(href) or _RELATIVE_HREF_RE.search(href)
    if not match:
        return None
    slug = match.group(1).strip()
    if not slug or slug.lower() in _RESERVED_SLUGS:
        return None
    return slug


_SOCIAL_PROOF_MARKERS = (
    "your school",
    "follows this page",
    "follow this page",
    "connection",
    "work here",
    "works here",
    "hired here",
)
_FOLLOW_LABELS = {"follow", "following", "visit website", "message"}


def _norm(text: Optional[str]) -> str:
    return " ".join((text or "").split())


def _chunks(element) -> List[str]:
    """Visible text pieces of a card, in order.

    Skips <strong> runs (LinkedIn highlights the description one character
    per <strong>) and the description text between them.
    """
    out: List[str] = []

    def add(text: Optional[str]) -> None:
        cleaned = _norm(text).strip(" \u00b7\u2022")
        if cleaned:
            out.append(cleaned)

    def walk(node, in_strong: bool) -> None:
        if not isinstance(node.tag, str):
            return  # comments, processing instructions
        strong = in_strong or node.tag == "strong"
        if not strong:
            add(node.text)
        for child in node:
            walk(child, strong)
            if not strong and child.tag != "strong":
                add(child.tail)

    walk(element, False)
    return out


def _is_follow_or_social(chunk: str) -> bool:
    lowered = chunk.lower()
    return (
        lowered in _FOLLOW_LABELS
        or bool(_FOLLOWERS_RE.search(chunk))
        or any(marker in lowered for marker in _SOCIAL_PROOF_MARKERS)
    )


def _card_of(anchor, slug: str):
    """The largest element around ``anchor`` that holds only this company.

    Current LinkedIn wraps the whole card in the link itself; older markup
    puts a title link inside an <li>. Climbing until another company's link
    appears handles both without trusting class names.
    """
    card = anchor
    for ancestor in anchor.iterancestors():
        if ancestor.tag in ("main", "body", "html"):
            break
        slugs = {_slug_of(a.get("href", "")) for a in ancestor.iter("a") if a.get("href")}
        slugs.discard(None)
        if slugs - {slug}:
            break
        card = ancestor
    return card


def _card_fields(card) -> Dict[str, Optional[str]]:
    chunks = _chunks(card)
    name = chunks[0] if chunks else None
    rest = chunks[1:]
    while rest and rest[0] == name:  # visible + screen-reader copy of the name
        rest = rest[1:]

    followers = None
    for chunk in chunks:
        found = _FOLLOWERS_RE.search(chunk)
        if found:
            followers = found.group(1).replace(" ", "")
            break

    # Industry and location come right after the name, before Follow /
    # followers / "N people from your school ..." lines.
    subtitle: List[str] = []
    for chunk in rest:
        if _is_follow_or_social(chunk) or len(subtitle) == 2:
            break
        subtitle.append(chunk)
    if len(subtitle) == 1:
        # Older markup: one "Industry · Location" line.
        subtitle = [p for p in _SUBTITLE_SEPARATORS.split(subtitle[0]) if p]
        if len(subtitle) > 2:
            subtitle = [subtitle[0], " · ".join(subtitle[1:])]
    industry = subtitle[0] if subtitle else None
    location = subtitle[1].rstrip(", ").strip() or None if len(subtitle) > 1 else None
    return {"name": name, "industry": industry, "location": location, "followers": followers}


def parse_company_results(html_text: str) -> List[CompanySearchResult]:
    """Parse rendered search-results HTML into ordered, deduped company cards."""
    if not html_text or not html_text.strip():
        return []
    try:
        doc = lxml_html.fromstring(html_text)
    except Exception:
        return []

    mains = doc.xpath("//main")
    root = mains[0] if mains else doc

    order: List[str] = []
    anchors: Dict[str, object] = {}
    for anchor in root.xpath(".//a[@href]"):
        slug = _slug_of(anchor.get("href", ""))
        if slug and slug not in anchors:
            order.append(slug)
            anchors[slug] = anchor

    results = []
    for slug in order:
        fields = _card_fields(_card_of(anchors[slug], slug))
        results.append(
            CompanySearchResult(
                linkedin_url=CANONICAL_COMPANY_URL.format(slug=slug), **fields
            )
        )
    return results


def should_stop_paging(
    page_count: int,
    new_count: int,
    pages_fetched: int,
    total: int,
    limit: int,
    max_pages: int,
) -> bool:
    """Decide whether to stop after a results page.

    Args:
        page_count: companies parsed from the page just fetched
        new_count: how many of those were not seen on earlier pages
        pages_fetched: pages fetched so far, including this one
        total: companies collected so far
        limit: the caller's maximum number of results
        max_pages: the caller's maximum number of pages

    Returns:
        True to stop, False to fetch the next page.
    """
    if page_count == 0:
        return True  # past the last page (or nothing matched)
    if total >= limit or pages_fetched >= max_pages:
        return True
    # Past the end LinkedIn tends to repeat the last page rather than return
    # an empty one, so a page with nothing new means the results are used up.
    # A partly-new page keeps paging: overlap between pages is normal.
    return new_count == 0


class CompanySearchScraper(BaseScraper):
    """
    Scraper for LinkedIn company search results.

    Example:
        async with BrowserManager() as browser:
            scraper = CompanySearchScraper(browser.page)
            companies = await scraper.search(
                industries=["56"],          # Mining
                locations=["101367137"],    # Zimbabwe
                limit=200,
            )
    """

    def __init__(
        self,
        page: Page,
        callback: Optional[ProgressCallback] = None,
        fetch_page: Optional[FetchPage] = None,
    ):
        super().__init__(page, callback or SilentCallback())
        self._fetch_page = fetch_page or self._default_fetch

    async def _default_fetch(self, url: str, timeout_ms: int) -> str:
        await self.navigate_and_wait(url, timeout=timeout_ms)
        try:
            await self.page.wait_for_selector(
                'main a[href*="/company/"]', timeout=10000
            )
        except Exception:
            # No results, a block page, or changed markup: the caller decides.
            pass
        await self.scroll_page_to_bottom(pause_time=1, max_scrolls=3)
        return await self.page.content()

    def _check_blocked_url(self) -> None:
        url = (getattr(self.page, "url", "") or "").lower()
        if "/login" in url or "authwall" in url or "uas/login" in url:
            raise AuthenticationError(
                "LinkedIn redirected the company search to a login/authwall page."
            )
        if "checkpoint" in url or "challenge" in url:
            raise AuthenticationError(
                "LinkedIn security challenge (checkpoint) blocked the company search."
            )

    @staticmethod
    def _visible_text(html_text: str) -> str:
        try:
            text = lxml_html.fromstring(html_text).text_content()
        except Exception:
            text = html_text
        return " ".join(text.split()).lower()

    def _classify_empty_page(self, html_text: str, first_page: bool) -> None:
        """Raise if a page with no company cards is a block page or broken markup."""
        text = self._visible_text(html_text) if html_text and html_text.strip() else ""
        # Only scanned when there are no cards: real results can contain
        # these words (e.g. a company called "Sign In Mining").
        if any(p in text for p in _AUTH_PHRASES + _CHALLENGE_PHRASES):
            raise AuthenticationError(
                "LinkedIn presented an authentication/security challenge for the company search."
            )
        if any(p in text for p in _RATE_LIMIT_PHRASES):
            raise RateLimitError(
                "LinkedIn rate-limited the company search.", suggested_wait_time=1800
            )
        if any(p in text for p in _NO_RESULTS_PHRASES):
            return
        # A first page with no cards and no recognised message is a failure,
        # however short: reporting it as zero matches would hide the error.
        # On later pages it just means the results ran out.
        if first_page:
            raise ScrapingError(
                "Could not parse company search results; LinkedIn's page markup may have changed."
            )

    async def search(
        self,
        keywords: Optional[str] = None,
        industries: Sequence[str] = (),
        locations: Sequence[str] = (),
        limit: int = 100,
        max_pages: int = 100,
        page_delay: float = 2.0,
        page_timeout_ms: int = 60000,
    ) -> List[CompanySearchResult]:
        """
        Search companies and return the result cards in LinkedIn's order.

        Args:
            keywords: Optional free-text keywords
            industries: Numeric industry ids (``industryCompanyVertical``)
            locations: Numeric geo ids for headquarters (``companyHqGeo``)
            limit: Maximum number of companies to return
            max_pages: Maximum result pages to fetch (LinkedIn stops near 100)
            page_delay: Seconds to wait between pages
            page_timeout_ms: Navigation timeout per page

        Raises:
            ValueError: If no keywords or filters are given
            AuthenticationError / RateLimitError / ScrapingError
        """
        if not (keywords or industries or locations):
            raise ValueError("Give keywords, at least one industry, or at least one location.")
        limit = max(0, int(limit))
        max_pages = max(1, int(max_pages))

        first_url = build_company_search_url(keywords, industries, locations, page=1)
        await self.callback.on_start("CompanySearch", first_url)

        collected: Dict[str, CompanySearchResult] = {}
        for page_number in range(1, max_pages + 1):
            url = build_company_search_url(keywords, industries, locations, page=page_number)
            logger.debug(f"Fetching company search page {page_number}: {url}")
            html_text = await self._fetch_page(url, page_timeout_ms)
            self._check_blocked_url()

            page_results = parse_company_results(html_text)
            if not page_results:
                self._classify_empty_page(html_text, first_page=page_number == 1)

            new_count = 0
            for result in page_results:
                if result.linkedin_url in collected or len(collected) >= limit:
                    continue
                collected[result.linkedin_url] = result
                new_count += 1

            await self.callback.on_progress(
                f"Page {page_number}: {len(page_results)} companies "
                f"({new_count} new, {len(collected)} total)",
                min(95, int(100 * page_number / max_pages)),
            )

            if should_stop_paging(
                page_count=len(page_results),
                new_count=new_count,
                pages_fetched=page_number,
                total=len(collected),
                limit=limit,
                max_pages=max_pages,
            ):
                break
            if page_delay:
                await asyncio.sleep(page_delay)

        results = list(collected.values())
        await self.callback.on_progress("Search complete", 100)
        await self.callback.on_complete("CompanySearch", results)
        logger.info(f"Company search complete: found {len(results)} companies")
        return results
