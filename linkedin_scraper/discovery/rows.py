"""Lead Finder rows: the field names and value shapes OpenOutFind reads, and the
helpers that turn what this scraper reads off LinkedIn into them.

The row contract is the fork's ``docs/discovery-data-shape.md`` §5 and Appendix B.
What matters most here:

- ``contact_linkedin_profile_url`` is the key of everything downstream (dedupe, the
  email finder, ``--exclude``, ``--labels``), so it is always one form:
  ``https://www.linkedin.com/in/<handle>``, no trailing slash, no query.
- ``contact_headline`` must hold a letter, or the fork drops the row.
- ``company_keywords`` is a list of tags, none holding a comma (the fork joins them
  with ", " and splits them again).
- A missing value is a missing key, never ``"N/A"`` (it would become text the
  qualifier reads).
- Row values come back as filter values: the country is the list's spelling, the
  seniority one of the 12, the state as LinkedIn writes it.

Nothing here needs ``icu4py``, so ``linkedin-scraper schema discovery-row`` works on
any Python the package supports.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import quote, unquote, urlsplit

from pydantic import BaseModel, Field

from .vocab import linkedin_country

# The fork's column limits (Lead.profile_url, full_name, job_title, Company.name and
# domain are 200 characters; SQLite ignores them, another database would not).
COLUMN_LIMIT = 200

PROFILE_URL = "https://www.linkedin.com/in/{handle}"
COMPANY_URL = "https://www.linkedin.com/company/{slug}"

_PROFILE_PATH_RE = re.compile(r"^/in/([^/?#]+)", re.IGNORECASE)
_COMPANY_PATH_RE = re.compile(r"linkedin\.com/company/([^/?#]+)", re.IGNORECASE)
_HANDLE_SAFE = "-_.~"

# Hosts that are not a company's own site: a domain of facebook.com would file every
# Facebook-only company under one Company.key in OpenOutFind.
SOCIAL_HOSTS = frozenset({
    "facebook.com", "m.facebook.com", "web.facebook.com", "business.facebook.com", "fb.com",
    "fb.me", "instagram.com", "linkedin.com", "twitter.com", "x.com", "linktr.ee", "wa.me",
    "api.whatsapp.com", "whatsapp.com", "youtube.com", "m.youtube.com", "youtu.be",
    "tiktok.com", "sites.google.com", "google.com", "goo.gl", "bit.ly", "t.me",
})

_TITLE_CUTS = re.compile(r"\s+\|\s+|\s+·\s+|\s+•\s+")
_TITLE_AT = re.compile(r"\s+at\s+|\s*@", re.IGNORECASE)
_RANGE_RE = re.compile(r"(\d[\d,.]*)\s*[-–]\s*(\d[\d,.]*)")
_PLUS_RE = re.compile(r"(\d[\d,.]*)\s*\+")
_SINGLE_RE = re.compile(r"^\s*(\d[\d,.]*)\s*(?:employees?)?\s*$", re.IGNORECASE)
_LEADING_AND = re.compile(r"^(?:and|&)\s+", re.IGNORECASE)


# -- identity -----------------------------------------------------------------


def profile_handle(url: Optional[str]) -> Optional[str]:
    """The ``/in/<handle>`` of a LinkedIn profile URL, URL-decoded, or ``None``."""
    if not url:
        return None
    raw = url.strip()
    if raw.startswith("/"):
        path = raw
    else:
        parts = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (parts.hostname or "").lower()
        if not (host == "linkedin.com" or host.endswith(".linkedin.com")):
            return None
        path = parts.path
    match = _PROFILE_PATH_RE.match(path)
    if not match:
        return None
    handle = unquote(match.group(1)).strip()
    return handle or None


def normalize_profile_url(url: Optional[str]) -> Optional[str]:
    """``https://www.linkedin.com/in/<handle>``: lowercase host, no query or fragment, no
    trailing slash, the handle percent-encoded one way. ``None`` if not a profile URL."""
    handle = profile_handle(url)
    if handle is None:
        return None
    return PROFILE_URL.format(handle=quote(handle, safe=_HANDLE_SAFE))


def is_member_id(url: Optional[str]) -> bool:
    """Whether a profile URL uses LinkedIn's opaque member id (``ACoA…``), not a vanity
    handle. The same person under both would become two leads, so these are not kept."""
    handle = profile_handle(url)
    return bool(handle) and handle.startswith("ACoA")


def company_url_and_slug(url: Optional[str]) -> Optional[Tuple[str, str]]:
    """``(https://www.linkedin.com/company/<slug>, <slug>)``, the slug lowercased (LinkedIn
    treats ``/company/WashUp`` and ``/company/washup`` as one page), or ``None``."""
    match = _COMPANY_PATH_RE.search(url or "")
    if not match:
        return None
    slug = unquote(match.group(1)).strip().lower()
    if not slug:
        return None
    return COMPANY_URL.format(slug=quote(slug, safe=_HANDLE_SAFE)), slug


# -- values -------------------------------------------------------------------


def clip(text: Optional[str], limit: int = COLUMN_LIMIT) -> Optional[str]:
    """``text`` trimmed, cut to ``limit`` characters; ``None`` when blank."""
    cleaned = " ".join(str(text).split()) if text is not None else ""
    return cleaned[:limit] or None


def title_from_headline(headline: Optional[str]) -> Optional[str]:
    """A job title guessed from a headline, for people whose profile was not visited.

    The text before the first ` | `, ` · ` or ` • `, then before ` at ` or `@`:
    ``Head of Operations at Acme | Mentor`` -> ``Head of Operations``. A headline with
    neither is taken whole: ``Software Engineer`` is a title, and so (wrongly) is
    ``Building things``; the profiles batch replaces it with the real one.
    """
    text = clip(headline)
    if not text:
        return None
    first = _TITLE_CUTS.split(text, maxsplit=1)[0]
    title = _TITLE_AT.split(first, maxsplit=1)[0].strip(" ,;-–")
    return clip(title)


def parse_location(text: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """``(state, country)`` from a LinkedIn location.

    The last comma part is the country, in the list's spelling, or ``None`` when it is
    not a listed country. The state is the second-to-last part, only when there are
    three or more (``Harare, Harare Province, Zimbabwe``): with two, the first part
    may be a city (``Harare, Zimbabwe``), and a city is not a state.
    """
    parts = [part.strip() for part in (text or "").split(",") if part.strip()]
    if not parts:
        return None, None
    country = linkedin_country(parts[-1])
    if country is None:
        return None, None
    state = parts[-2] if len(parts) >= 3 else None
    return state, country


def domain_of(website: Optional[str]) -> Optional[str]:
    """A company's own web domain: the host, lowercased, ``www.`` dropped.

    ``None`` for no website and for social or link-hub hosts (a Facebook page is not a
    domain). A value without a scheme (``www.acme.co.zw``) is read as a host.
    """
    raw = (website or "").strip()
    if not raw:
        return None
    try:
        host = (urlsplit(raw if "://" in raw else "http://" + raw).hostname or "").lower()
    except ValueError:
        return None
    host = host.rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host or host in SOCIAL_HOSTS:
        return None
    return clip(host)


def _number(text: str) -> int:
    return int(re.sub(r"[,.]", "", text))


def size_band(text: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    """An employee band as ``(min, max)``; ``max`` is ``None`` for an open band.

    ``"51-200 employees"`` -> (51, 200), ``"11-50"`` -> (11, 50), ``"10,001+
    employees"`` -> (10001, None), ``"1 employee"`` -> (1, 1). Anything else -> (None,
    None).
    """
    value = (text or "").strip()
    if not value:
        return None, None
    found = _RANGE_RE.search(value)
    if found:
        low, high = _number(found.group(1)), _number(found.group(2))
        return (low, high) if low <= high else (high, low)
    found = _PLUS_RE.search(value)
    if found:
        return _number(found.group(1)), None
    found = _SINGLE_RE.match(value)
    if found:
        count = _number(found.group(1))
        return count, count
    return None, None


def tags_from_specialties(text: Optional[str]) -> List[str]:
    """A company's specialties as tags, one per item, none holding a comma.

    ``"Mining, Exploration, and Gold Processing"`` -> ``["Mining", "Exploration",
    "Gold Processing"]``. Duplicates (ignoring case) keep their first spelling.
    """
    tags: List[str] = []
    seen = set()
    for item in (text or "").split(","):
        tag = " ".join(_LEADING_AND.sub("", item.strip()).split())
        if tag and tag.casefold() not in seen:
            seen.add(tag.casefold())
            tags.append(tag)
    return tags


def search_tags(specialties: Optional[Sequence[str]], industry: Optional[str]) -> List[str]:
    """Every tag a company is found by: its specialties, then LinkedIn's industry label.

    OpenOutFind has no industry filter and its composed searches always hold a tag, so a
    company that lists no specialties would never be found. A label with commas is
    several tags, as a specialty would be.
    """
    return tags_from_specialties(",".join([*(specialties or []), industry or ""]))


# -- the row ------------------------------------------------------------------


class LeadFinderRow(BaseModel):
    """One discovery row, by BetterContact Lead Finder's field names.

    Unset fields are left out of the JSON the adapter sends (``exclude_none``), which
    OpenOutFind reads as "not reported". ``contact_industry`` is never set: LinkedIn
    profiles no longer show one.
    """

    contact_linkedin_profile_url: str = Field(
        description="The key: https://www.linkedin.com/in/<handle>, no trailing slash."
    )
    contact_headline: str = Field(description="Holds at least one letter.")
    contact_full_name: Optional[str] = None
    contact_job_title: Optional[str] = Field(
        default=None, description="From the profile's experience, else guessed from the headline."
    )
    contact_industry: Optional[str] = None
    contact_seniority: Optional[str] = Field(
        default=None, description="One of the 12 lead_seniority values, derived from the title."
    )
    contact_location_state: Optional[str] = None
    contact_location_country: Optional[str] = Field(
        default=None, description="A listed country, in the list's spelling."
    )
    company_name: Optional[str] = None
    company_domain: Optional[str] = None
    company_industry: Optional[str] = Field(
        default=None, description="LinkedIn's industry label."
    )
    company_keywords: List[str] = Field(
        default_factory=list, description="The company's specialties, then its industry, one tag per item."
    )
    company_employees_range_start: Optional[int] = None
    company_employees_range_end: Optional[int] = None
    company_linkedin_url: Optional[str] = None
    company_description: Optional[str] = None
    company_head_quarters_city: Optional[str] = None
    company_head_quarters_country: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """The row as sent: unset fields and an empty tag list left out."""
        data = self.model_dump(exclude_none=True)
        if not data.get("company_keywords"):
            data.pop("company_keywords", None)
        return data


def row_for(record: Mapping[str, Any]) -> Dict[str, Any]:
    """A Lead Finder row from one record of ``DiscoveryIndex.search``'s query."""
    return LeadFinderRow(
        contact_linkedin_profile_url=record["profile_url"],
        contact_headline=record["headline"],
        contact_full_name=record.get("full_name"),
        contact_job_title=record.get("job_title"),
        contact_seniority=record.get("seniority"),
        contact_location_state=record.get("state"),
        contact_location_country=record.get("country"),
        company_name=record.get("company_name"),
        company_domain=record.get("company_domain"),
        company_industry=record.get("company_industry"),
        company_keywords=search_tags(record.get("company_tags"), record.get("company_industry")),
        company_employees_range_start=record.get("employees_min"),
        company_employees_range_end=record.get("employees_max"),
        company_linkedin_url=record.get("company_linkedin_url"),
        company_description=record.get("company_description"),
        company_head_quarters_city=record.get("hq_city"),
        company_head_quarters_country=record.get("hq_country"),
    ).to_dict()


__all__ = [
    "COLUMN_LIMIT",
    "LeadFinderRow",
    "SOCIAL_HOSTS",
    "clip",
    "company_url_and_slug",
    "domain_of",
    "is_member_id",
    "normalize_profile_url",
    "parse_location",
    "profile_handle",
    "row_for",
    "search_tags",
    "size_band",
    "tags_from_specialties",
    "title_from_headline",
]
