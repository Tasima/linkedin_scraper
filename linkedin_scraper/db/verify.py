"""Mark businesses verified when a LinkedIn company search finds their page.

For each business, search LinkedIn companies for its name (HQ in Zimbabwe)
and check whether the business's own page is among the results; when it
isn't, open the page directly to tell NOT_FOUND, DELETED and MOVED apart.
Results are saved one row at a time, so a run stopped by a rate limit or an
expired session resumes where it left off.
"""

import asyncio
import logging
import random
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from ..core.exceptions import AuthenticationError, RateLimitError, ScrapingError
from ..models.business import Business, VerifiedStatus, company_slug
from ..models.company import CompanySearchResult
from ..scrapers.company import COMPANY_DELETED, COMPANY_MOVED, COMPANY_OK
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
    statuses: Dict[str, int] = field(
        default_factory=lambda: {status.value: 0 for status in VerifiedStatus}
    )
    failed: List[str] = field(default_factory=list)
    stopped_reason: Optional[str] = None

    def record(self, status: VerifiedStatus) -> None:
        self.checked += 1
        self.statuses[status.value] += 1

    def to_dict(self) -> dict:
        return {
            "checked": self.checked,
            **self.statuses,
            "failed": self.failed,
            "stopped_reason": self.stopped_reason,
        }


SearchFn = Callable[[str], Awaitable[List[CompanySearchResult]]]
# linkedin_url -> (status, canonical final URL), as CompanyScraper.resolve returns
ResolveFn = Callable[[str], Awaitable[Tuple[str, Optional[str]]]]

_RESOLVED_STATUS = {
    COMPANY_OK: VerifiedStatus.NOT_FOUND,
    COMPANY_MOVED: VerifiedStatus.MOVED,
    COMPANY_DELETED: VerifiedStatus.DELETED,
}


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
    resolve: Optional[ResolveFn] = None,
    limit: int = 100,
    ids: Optional[Sequence[str]] = None,
    delay: float = 8.0,
    recheck: bool = False,
    match: Callable[[Business, Sequence[CompanySearchResult]], bool] = is_match,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    on_result: Optional[Callable[[Business, Optional[VerifiedStatus]], None]] = None,
) -> VerifyReport:
    """Verify businesses and save each result as it comes in.

    Each business is searched for by name. If the results include its page it
    is VERIFIED. Otherwise, when ``resolve`` is given, its page is opened
    directly: a page that loads is NOT_FOUND, one that redirects to
    /company/unavailable/ is DELETED, and one that redirects to another slug
    is MOVED (the new URL is stored). Without ``resolve`` a miss is NOT_FOUND.

    Args:
        repo: where businesses are read from and results written to
        search: returns LinkedIn company search results for a name
        resolve: opens a company page and classifies where it ended up
        limit: most businesses to check in this run (ignored with ``ids``)
        ids: check exactly these businesses, whatever their current state
        delay: base pause between LinkedIn requests; up to 50% jitter is added
        recheck: also re-check rows already checked (oldest checks first)
        match: decides whether the results contain the business's page
        sleep: injectable for tests
        on_result: called per business with its status, or None on failure

    Stops early, keeping saved results, on RateLimitError or
    AuthenticationError. A ScrapingError on one business leaves it unchecked
    and moves on.
    """
    report = VerifyReport()
    if ids:
        businesses = repo.find(ids=list(ids), limit=None)
    else:
        businesses = repo.find(
            verified=ANY if recheck else None,
            limit=limit,
            least_recently_checked=True,
        )

    async def pause() -> None:
        if delay:
            await sleep(delay * (1 + random.uniform(0, 0.5)))

    for index, business in enumerate(businesses):
        if index:
            await pause()
        resolved_url = None
        try:
            results = await search(business.name or business.id)
            if match(business, results):
                status = VerifiedStatus.VERIFIED
            elif resolve is None:
                status = VerifiedStatus.NOT_FOUND
            else:
                await pause()
                page_status, resolved_url = await resolve(business.linkedin_url)
                status = _RESOLVED_STATUS[page_status]
        except (RateLimitError, AuthenticationError) as exc:
            report.stopped_reason = f"{type(exc).__name__}: {exc}"
            logger.warning(f"Verification stopped after {report.checked} businesses: {exc}")
            break
        except ScrapingError as exc:
            logger.warning(f"Check failed for {business.id}: {exc}")
            report.failed.append(business.id)
            if on_result:
                on_result(business, None)
            continue

        repo.set_verified(business.id, status, resolved_url)
        report.record(status)
        if on_result:
            on_result(business, status)
    return report


__all__ = ["ResolveFn", "VerifyReport", "company_slug", "is_match", "search_with", "verify_businesses"]
