"""Filling the discovery index from LinkedIn.

Two passes, both saving each result as it comes and stopping (keeping what was saved)
on a rate limit or an expired session, so the next run carries on:

``index_companies``
    Opens each company page with its People tab (one navigation plus paging) and
    stores the company and one row per employee card. A card gives a name, a headline
    and a profile link only, so the title is guessed from the headline, the seniority
    from that title, and the country taken from the company.

``scrape_profiles``
    Visits people not visited yet (top card and experience, about two page loads each)
    and replaces those guesses with the profile's headline, place and the title of the
    experience at the indexed company.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence

from ..core.exceptions import AuthenticationError, ProfileNotFoundError, RateLimitError, ScrapingError
from ..models.company import Company, CompanySearchResult, Employee
from ..models.person import Experience, Person
from .index import CompanyRecord, DiscoveryIndex, PersonRecord
from .rows import (
    clip,
    company_url_and_slug,
    domain_of,
    is_member_id,
    normalize_profile_url,
    parse_location,
    size_band,
    tags_from_specialties,
    title_from_headline,
)
from .vocab import linkedin_country

logger = logging.getLogger(__name__)

ScrapeCompany = Callable[..., Awaitable[Company]]  # (url, employee_limit=N) -> Company
ScrapeSummary = Callable[[str], Awaitable[Person]]

_FATAL = (RateLimitError, AuthenticationError)


@dataclass
class CompanyTarget:
    """A company page to index, and what is already known about it."""

    linkedin_url: str
    source: str  # 'businesses' | 'url' | 'search'
    source_detail: Optional[str] = None
    business_id: Optional[str] = None
    country: Optional[str] = None  # as the businesses table holds it ("zimbabwe")
    city: Optional[str] = None


def targets_from_businesses(businesses: Iterable[Any]) -> List[CompanyTarget]:
    """Targets from ``Business`` rows (callers leave out DELETED and MOVED pages)."""
    return [
        CompanyTarget(
            linkedin_url=b.linkedin_url, source="businesses", business_id=b.id,
            country=b.country, city=b.city,
        )
        for b in businesses
    ]


def targets_from_urls(urls: Iterable[str]) -> List[CompanyTarget]:
    return [CompanyTarget(linkedin_url=url, source="url") for url in urls]


def targets_from_search(
    results: Iterable[CompanySearchResult],
    business_for_slug: Callable[[str], Optional[Any]],
    source_detail: Optional[str] = None,
) -> List[CompanyTarget]:
    """Targets from company search cards, linked to ``businesses`` when the slug is there."""
    targets = []
    for result in results:
        found = company_url_and_slug(result.linkedin_url)
        business = business_for_slug(found[1]) if found else None
        targets.append(CompanyTarget(
            linkedin_url=result.linkedin_url, source="search", source_detail=source_detail,
            business_id=business.id if business else None,
            country=business.country if business else None,
            city=business.city if business else None,
        ))
    return targets


def _headquarters_parts(headquarters: Optional[str]) -> List[str]:
    return [part.strip() for part in (headquarters or "").split(",") if part.strip()]


def company_country(
    company: Company, target: CompanyTarget, fallback: Optional[str] = None
) -> Optional[str]:
    """The company's country, in the list's spelling.

    The businesses table first; then the headquarters text, if its last part is a
    listed country; then ``fallback`` (``--country``). LinkedIn's location filter is
    looser than "headquartered in", so an HQ that names a country beats ``--country``.
    """
    from_business = linkedin_country(target.country) if target.country else None
    if from_business:
        return from_business
    parts = _headquarters_parts(company.headquarters)
    from_hq = linkedin_country(parts[-1]) if parts else None
    if from_hq:
        return from_hq
    return linkedin_country(fallback) if fallback else None


def company_record(
    company: Company, target: CompanyTarget, fallback_country: Optional[str] = None
) -> Optional[CompanyRecord]:
    """The company as the index stores it; ``None`` if its URL holds no slug."""
    found = company_url_and_slug(company.linkedin_url)
    if found is None:
        return None
    url, slug = found
    low, high = size_band(company.company_size)
    parts = _headquarters_parts(company.headquarters)
    return CompanyRecord(
        linkedin_url=url,
        slug=slug,
        source=target.source,
        business_id=target.business_id,
        source_detail=target.source_detail,
        name=clip(company.name),
        domain=domain_of(company.website),
        industry=clip(company.industry),
        description=clip(company.about_us, 5000),
        employees_min=low,
        employees_max=high,
        hq_city=clip(target.city or (parts[0] if parts else None)),
        hq_country=company_country(company, target, fallback_country),
        tags=tags_from_specialties(company.specialties),
    )


def card_person(employee: Employee, company: CompanyRecord) -> Optional[PersonRecord]:
    """One People-tab card as a sighting; ``None`` for a member-id or unusable link."""
    if not employee.linkedin_url or is_member_id(employee.linkedin_url):
        return None
    url = normalize_profile_url(employee.linkedin_url)
    if url is None or len(url) > 200:
        return None
    headline = clip(employee.designation)
    job_title = title_from_headline(headline)
    return PersonRecord(
        profile_url=url,
        company_url=company.linkedin_url,
        full_name=clip(employee.name),
        headline=headline,
        job_title=job_title,
        title_source="headline" if job_title else None,
        country=company.hq_country,
        location_source="company" if company.hq_country else None,
    )


@dataclass
class IndexReport:
    """What an index run did."""

    companies: int = 0
    people_added: int = 0
    people_updated: int = 0
    skipped_indexed: int = 0
    skipped_member_ids: int = 0
    failed: List[str] = field(default_factory=list)
    stopped_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "companies": self.companies,
            "people_added": self.people_added,
            "people_updated": self.people_updated,
            "skipped_indexed": self.skipped_indexed,
            "skipped_member_ids": self.skipped_member_ids,
            "failed": self.failed,
            "stopped_reason": self.stopped_reason,
        }


async def _pause(delay: float, sleep: Callable[[float], Awaitable[Any]]) -> None:
    if delay:
        await sleep(delay * (1 + random.uniform(0, 0.5)))


async def index_companies(
    index: DiscoveryIndex,
    targets: Sequence[CompanyTarget],
    scrape: ScrapeCompany,
    *,
    employee_limit: int = 100,
    fallback_country: Optional[str] = None,
    delay: float = 8.0,
    recheck: bool = False,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    on_result: Optional[Callable[[str, Optional[str]], None]] = None,
) -> IndexReport:
    """Scrape each target's page and People tab into the index, one company at a time.

    A company already scraped is skipped unless ``recheck``. A page that fails
    (deleted, or the markup changed) is listed in ``failed``; a rate limit or an
    expired session stops the run, keeping what was saved.
    """
    report = IndexReport()
    scraped_any = False
    for target in targets:
        found = company_url_and_slug(target.linkedin_url)
        if found is None:
            report.failed.append(target.linkedin_url)
            continue
        if not recheck and index.company_scraped(found[1]):
            report.skipped_indexed += 1
            continue
        if scraped_any:
            await _pause(delay, sleep)
        scraped_any = True
        try:
            company = await scrape(target.linkedin_url, employee_limit=employee_limit)
        except _FATAL as exc:
            report.stopped_reason = f"{type(exc).__name__}: {exc}"
            logger.warning(f"Indexing stopped after {report.companies} companies: {exc}")
            break
        except (ProfileNotFoundError, ScrapingError) as exc:
            logger.warning(f"Could not index {target.linkedin_url}: {exc}")
            report.failed.append(target.linkedin_url)
            if on_result:
                on_result(target.linkedin_url, None)
            continue

        record = company_record(company, target, fallback_country)
        if record is None:
            report.failed.append(target.linkedin_url)
            continue
        with index.conn.transaction():
            index.upsert_company(record)
            index.retire_company(found[0], record.linkedin_url)
            for employee in company.employees:
                person = card_person(employee, record)
                if person is None:
                    report.skipped_member_ids += 1
                    continue
                if index.upsert_person(person):
                    report.people_added += 1
                else:
                    report.people_updated += 1
        report.companies += 1
        if on_result:
            on_result(record.linkedin_url, f"{len(company.employees)} employee card(s)")
    return report


# -- profile visits -----------------------------------------------------------

_GENERIC_COMPANY_WORDS = frozenset({
    "the", "and", "of", "ltd", "limited", "pvt", "private", "inc", "llc", "plc", "co",
    "company", "group", "holdings", "corporation", "corp", "zimbabwe",
})


def _company_words(name: Optional[str]) -> frozenset:
    words = re.findall(r"\w+", (name or "").casefold())
    return frozenset(words) - _GENERIC_COMPANY_WORDS


def same_company(a: Optional[str], b: Optional[str]) -> bool:
    """Whether two company names name one employer: equal once case, punctuation and
    words like Ltd, Pvt or Holdings are dropped, or one's words all inside the other's."""
    left, right = _company_words(a), _company_words(b)
    if not left or not right:
        return False
    return left <= right or right <= left


def title_at_company(
    experiences: Sequence[Experience],
    company_name: Optional[str],
    company_url: Optional[str] = None,
) -> Optional[str]:
    """The title of the person's first experience at the indexed company, or ``None``.

    An experience whose company link is the indexed company's page wins. Otherwise the
    first whose company name matches (``same_company``), skipping experiences linked to
    another company by slug (a numeric company id says nothing, so it falls back to the
    name). A side role listed first ("Founder at a side project") never becomes the title
    of the person the index files under their employer.
    """
    wanted = company_url_and_slug(company_url)
    wanted_slug = wanted[1] if wanted else None

    def linked_slug(experience: Experience) -> Optional[str]:
        found = company_url_and_slug(experience.linkedin_url)
        return found[1] if found else None

    if wanted_slug:
        for experience in experiences:
            if experience.position_title and linked_slug(experience) == wanted_slug:
                return clip(experience.position_title)
    for experience in experiences:
        slug = linked_slug(experience)
        if wanted_slug and slug and not slug.isdigit() and slug != wanted_slug:
            continue  # linked to another company's page
        if experience.position_title and same_company(experience.institution_name, company_name):
            return clip(experience.position_title)
    return None


@dataclass
class ProfileReport:
    """What a profiles run did."""

    visited: int = 0
    titles_from_profile: int = 0
    places_from_profile: int = 0
    rekeyed: int = 0
    removed: List[str] = field(default_factory=list)
    failed: List[str] = field(default_factory=list)
    stopped_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "visited": self.visited,
            "titles_from_profile": self.titles_from_profile,
            "places_from_profile": self.places_from_profile,
            "rekeyed": self.rekeyed,
            "removed": self.removed,
            "failed": self.failed,
            "stopped_reason": self.stopped_reason,
        }


async def scrape_profiles(
    index: DiscoveryIndex,
    scrape_summary: ScrapeSummary,
    *,
    limit: int = 50,
    country: Optional[str] = None,
    delay: float = 8.0,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    on_result: Optional[Callable[[str, Optional[str]], None]] = None,
) -> ProfileReport:
    """Visit up to ``limit`` people not visited yet, longest-waiting first."""
    report = ProfileReport()
    for position, waiting in enumerate(index.unprofiled(limit, country)):
        url = waiting["profile_url"]
        if position:
            await _pause(delay, sleep)
        try:
            person = await scrape_summary(url)
        except _FATAL as exc:
            report.stopped_reason = f"{type(exc).__name__}: {exc}"
            logger.warning(f"Profile visits stopped after {report.visited}: {exc}")
            break
        except ProfileNotFoundError:
            index.delete_person(url)
            report.removed.append(url)
            if on_result:
                on_result(url, "removed: profile not found")
            continue
        except ScrapingError as exc:
            logger.warning(f"Could not visit {url}: {exc}")
            report.failed.append(url)
            if on_result:
                on_result(url, None)
            continue

        landed = normalize_profile_url(person.linkedin_url) or url
        if landed != url:
            index.rekey_person(url, landed)
            report.rekeyed += 1
        title = title_at_company(
            person.experiences, waiting.get("company_name"), waiting.get("company_url")
        )
        state, place_country = parse_location(person.location)
        name = person.name if person.name and person.name != "Unknown" else None
        index.upsert_person(PersonRecord(
            profile_url=landed,
            full_name=clip(name),
            headline=clip(person.headline),
            job_title=title,
            title_source="profile" if title else None,
            location_raw=clip(person.location),
            state=clip(state),
            country=place_country,
            location_source="profile" if place_country else None,
            from_profile=True,
        ))
        report.visited += 1
        report.titles_from_profile += bool(title)
        report.places_from_profile += bool(place_country)
        if on_result:
            on_result(landed, f"title {'from profile' if title else 'kept'}, "
                              f"place {'from profile' if place_country else 'kept'}")
    return report


__all__ = [
    "CompanyTarget",
    "IndexReport",
    "ProfileReport",
    "card_person",
    "company_country",
    "company_record",
    "index_companies",
    "same_company",
    "scrape_profiles",
    "targets_from_businesses",
    "targets_from_search",
    "targets_from_urls",
    "title_at_company",
]
