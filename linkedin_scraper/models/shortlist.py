"""Models for the site-creation and audit shortlists."""

from datetime import datetime
from enum import Enum
from typing import Any, Dict, Optional

from pydantic import BaseModel, field_validator, model_validator

from .business import CANONICAL_COMPANY_URL, Business, company_slug
from .company import Company


class Shortlist(str, Enum):
    """Which list a company is on, decided by whether it has a website."""
    SITE_CREATION = "site-creation"   # no website
    AUDIT = "audit"                   # has a website

    @property
    def table(self) -> str:
        """The Postgres table holding this list."""
        return "site_creation_shortlist" if self is Shortlist.SITE_CREATION else "audit_shortlist"

    @property
    def other(self) -> "Shortlist":
        return Shortlist.AUDIT if self is Shortlist.SITE_CREATION else Shortlist.SITE_CREATION


class ShortlistSource(str, Enum):
    """Where a shortlist row came from."""
    DB = "db"                            # the businesses table
    LINKEDIN_SCRAPE = "linkedin_scrape"  # a LinkedIn company search + About page scrape


def clean_website(value: Optional[str]) -> Optional[str]:
    """A website with surrounding whitespace removed; blank means no website (None)."""
    cleaned = (value or "").strip()
    return cleaned or None


class ShortlistEntry(BaseModel):
    """One company on a shortlist.

    ``id`` is the LinkedIn company slug and ``linkedin_url`` its canonical
    ``https://www.linkedin.com/company/<slug>/`` form. ``first_source`` and
    ``added_at`` are filled from the database when a row already exists.
    """
    id: str = ""
    linkedin_url: str
    business_id: Optional[str] = None
    name: Optional[str] = None
    industry: Optional[str] = None
    size: Optional[str] = None
    location: Optional[str] = None
    website: Optional[str] = None
    source: ShortlistSource
    first_source: Optional[ShortlistSource] = None
    source_detail: Optional[str] = None
    added_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @field_validator("linkedin_url")
    @classmethod
    def validate_linkedin_url(cls, v: str) -> str:
        slug = company_slug(v)
        if not slug:
            raise ValueError("Must be a LinkedIn company URL with a /company/<slug>")
        return CANONICAL_COMPANY_URL.format(slug=slug)

    @field_validator("website")
    @classmethod
    def validate_website(cls, v: Optional[str]) -> Optional[str]:
        return clean_website(v)

    @model_validator(mode="after")
    def fill_id(self) -> "ShortlistEntry":
        if not self.id:
            self.id = company_slug(self.linkedin_url) or ""
        return self

    @property
    def shortlist(self) -> Shortlist:
        return shortlist_for(self)

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump()


def shortlist_for(entry: ShortlistEntry) -> Shortlist:
    """Site-creation when the company has no website, audit otherwise."""
    return Shortlist.AUDIT if clean_website(entry.website) else Shortlist.SITE_CREATION


def _join_location(*parts: Optional[str]) -> Optional[str]:
    seen = []
    for part in parts:
        cleaned = (part or "").strip()
        if cleaned and cleaned.lower() not in (s.lower() for s in seen):
            seen.append(cleaned)
    return ", ".join(seen) or None


def entry_from_business(business: Business) -> ShortlistEntry:
    """A shortlist entry for a row of the businesses table (source ``db``)."""
    return ShortlistEntry(
        id=business.id,
        linkedin_url=business.linkedin_url,
        business_id=business.id,
        name=business.name,
        industry=business.industry,
        size=business.size,
        location=_join_location(business.city, business.region),
        website=business.website,
        source=ShortlistSource.DB,
    )


def entry_from_company(
    company: Company,
    source_detail: Optional[str] = None,
    business_id: Optional[str] = None,
) -> ShortlistEntry:
    """A shortlist entry for a scraped company page (source ``linkedin_scrape``).

    ``company.linkedin_url`` is the page the scrape ended on, so a moved
    company is shortlisted under its new slug.
    """
    return ShortlistEntry(
        linkedin_url=company.linkedin_url,
        business_id=business_id,
        name=company.name,
        industry=company.industry,
        size=company.company_size,
        location=_join_location(company.headquarters),
        website=company.website,
        source=ShortlistSource.LINKEDIN_SCRAPE,
        source_detail=source_detail,
    )
