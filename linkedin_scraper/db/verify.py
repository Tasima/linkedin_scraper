"""Mark businesses verified when a LinkedIn company search finds their page.

For each business, search LinkedIn companies for its name (HQ in Zimbabwe)
and check whether the business's own page is among the results. Results are
saved one row at a time, so a run stopped by a rate limit or an expired
session resumes where it left off.
"""

import asyncio
import logging
import random
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, List, Optional, Sequence

from ..core.exceptions import AuthenticationError, RateLimitError, ScrapingError
from ..models.business import Business, company_slug
from ..models.company import CompanySearchResult
from ..scrapers.company_search import GEO_ALIASES
from .repository import ANY, BusinessRepository

logger = logging.getLogger(__name__)


def is_match(business: Business, results: Sequence[CompanySearchResult]) -> bool:
    """Whether the search ``results`` include ``business``'s LinkedIn page.

    Compares URL-decoded company slugs ignoring case, since LinkedIn treats
    ``/company/WashUp-Zimbabwe`` and ``/company/washup-zimbabwe`` as the same
    page. Name matches alone don't count: a result with the business's name
    but a different slug is a different page from the one stored.
    """
    target = business.slug.casefold()
    return any(
        (company_slug(result.linkedin_url) or "").casefold() == target for result in results
    )


@dataclass
class VerifyReport:
    """What a verification run did."""
    checked: int = 0
    found: int = 0
    not_found: int = 0
    failed: List[str] = field(default_factory=list)
    stopped_reason: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "checked": self.checked,
            "found": self.found,
            "not_found": self.not_found,
            "failed": self.failed,
            "stopped_reason": self.stopped_reason,
        }


SearchFn = Callable[[str], Awaitable[List[CompanySearchResult]]]


def search_with(scraper: Any, location: str = GEO_ALIASES["zimbabwe"]) -> SearchFn:
    """Adapt a CompanySearchScraper to a ``name -> first results page`` function."""

    async def search(name: str) -> List[CompanySearchResult]:
        return await scraper.search(
            keywords=name, locations=[location], limit=10, max_pages=1, page_delay=0
        )

    return search


async def verify_businesses(
    repo: BusinessRepository,
    search: SearchFn,
    *,
    limit: int = 100,
    delay: float = 8.0,
    recheck: bool = False,
    match: Callable[[Business, Sequence[CompanySearchResult]], bool] = is_match,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    on_result: Optional[Callable[[Business, Optional[bool]], None]] = None,
) -> VerifyReport:
    """Verify up to ``limit`` businesses and save each result as it comes in.

    Args:
        repo: where businesses are read from and results written to
        search: returns LinkedIn company search results for a name
        limit: most businesses to check in this run
        delay: base pause between searches; up to 50% random jitter is added
        recheck: also re-check rows already checked (oldest checks first)
        match: decides whether the results contain the business's page
        sleep: injectable for tests
        on_result: called per business with True / False, or None on failure

    Stops early, keeping saved results, on RateLimitError or
    AuthenticationError. A ScrapingError on one business leaves it unchecked
    and moves on.
    """
    report = VerifyReport()
    businesses = repo.find(
        verified=ANY if recheck else None,
        limit=limit,
        least_recently_checked=True,
    )
    for index, business in enumerate(businesses):
        if index and delay:
            await sleep(delay * (1 + random.uniform(0, 0.5)))
        try:
            results = await search(business.name or business.id)
        except (RateLimitError, AuthenticationError) as exc:
            report.stopped_reason = f"{type(exc).__name__}: {exc}"
            logger.warning(f"Verification stopped after {report.checked} businesses: {exc}")
            break
        except ScrapingError as exc:
            logger.warning(f"Search failed for {business.id}: {exc}")
            report.failed.append(business.id)
            if on_result:
                on_result(business, None)
            continue

        found = bool(match(business, results))
        repo.set_verified(business.id, found)
        report.checked += 1
        if found:
            report.found += 1
        else:
            report.not_found += 1
        if on_result:
            on_result(business, found)
    return report


__all__ = ["VerifyReport", "company_slug", "is_match", "search_with", "verify_businesses"]
