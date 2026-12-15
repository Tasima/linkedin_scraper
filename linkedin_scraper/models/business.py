"""Pydantic model for a business stored in the local business database."""

import re
from datetime import datetime
from typing import Any, Dict, Optional
from urllib.parse import unquote

from pydantic import BaseModel, field_validator

CANONICAL_COMPANY_URL = "https://www.linkedin.com/company/{slug}/"
_COMPANY_SLUG_RE = re.compile(r"linkedin\.com/company/([^/?#]+)", re.IGNORECASE)


def company_slug(url: str) -> Optional[str]:
    """The ``/company/<slug>`` part of a LinkedIn URL, URL-decoded, or None."""
    match = _COMPANY_SLUG_RE.search(url or "")
    return unquote(match.group(1)).strip() or None if match else None


class Business(BaseModel):
    """
    One business from the local database.

    ``linkedin_url`` is always canonical
    (``https://www.linkedin.com/company/<slug>/``), so it can be passed
    straight to :class:`~linkedin_scraper.scrapers.CompanyScraper`::

        company = await CompanyScraper(page).scrape(business.linkedin_url)
    """
    id: str
    linkedin_url: str
    name: Optional[str] = None
    industry: Optional[str] = None
    size: Optional[str] = None
    founded: Optional[int] = None
    city: Optional[str] = None
    region: Optional[str] = None
    country: str = "zimbabwe"
    website: Optional[str] = None
    verified: Optional[bool] = None
    verified_at: Optional[datetime] = None

    @field_validator("linkedin_url")
    @classmethod
    def validate_linkedin_url(cls, v: str) -> str:
        """Require a LinkedIn company URL and return its canonical form."""
        if "linkedin.com/company/" not in (v or "").lower():
            raise ValueError("Must be a valid LinkedIn company URL (contains /company/)")
        slug = company_slug(v)
        if not slug:
            raise ValueError("LinkedIn company URL has no company slug")
        return CANONICAL_COMPANY_URL.format(slug=slug)

    @property
    def slug(self) -> str:
        """The company slug from ``linkedin_url``."""
        return company_slug(self.linkedin_url) or self.id

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary (datetimes kept as datetime objects)."""
        return self.model_dump()

    def to_json(self, **kwargs) -> str:
        """Convert to JSON string."""
        return self.model_dump_json(**kwargs)
