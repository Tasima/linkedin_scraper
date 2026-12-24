"""A Lead Finder search request, checked and read into the terms the index matches.

OpenOutFind writes every request in one place, ``Terms.to_filters`` (fork:
``core/pipeline/terms.py``), and reads every answer as a fact about the search: an
empty page with a count of 0 kills the search *and every search holding all its
terms*, for good. Lead Finder answers an unknown key with unfiltered rows and an
unknown value with an empty page, so a mistake there reads as success or as a dead
search. This adapter refuses both instead (``RequestRefused``, sent as HTTP 422),
which the fork reads as ``provider_rejected`` and logs with the reason.

Each field is read through the fork's own analyzers, so a request means here exactly
what it means to the fork's local matcher (``Terms.matches``):

    lead_job_title    every word required, any order, stopwords dropped
    company_keywords  one phrase, adjacent and in order, inside one company tag
    lead_location     "State, Country" or "Country"; the country from the list
    lead_seniority    one of the 12
    company_linkedin_url  one company's staff (not sent by the fork today)
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Optional, Tuple
from urllib.parse import unquote

from . import analyzers
from .vocab import COUNTRIES, SENIORITIES

PAGE_LIMIT = 200  # Lead Finder refuses 250 with a 422; the fork sends 200.

TEXT_FILTERS = ("lead_job_title", "company_keywords")
VALUE_FILTERS = ("lead_location", "lead_seniority", "company_linkedin_url")
HEADCOUNT_FILTERS = ("company_headcount_min", "company_headcount_max")
FILTER_KEYS = TEXT_FILTERS + VALUE_FILTERS + HEADCOUNT_FILTERS
BODY_KEYS = ("filters", "limit", "offset")

# The fork compares a row's country to the filter's lowercased, without folding
# accents (``Terms.matches``), so the list is matched the same way here.
_COUNTRY_BY_LOWER = {name.lower(): name for name in COUNTRIES}
_COMPANY_SLUG_RE = re.compile(r"linkedin\.com/company/([^/?#]+)", re.IGNORECASE)


class RequestRefused(ValueError):
    """The request names something the index cannot search on; sent as HTTP 422."""


@dataclass(frozen=True)
class Query:
    """One search, as the index matches it. An absent field does not filter.

    ``title`` and ``tag`` are ``None`` when the request has no such filter. An empty
    set or tuple means the filter was sent but analyzes to no words (a title of
    stopwords alone), which matches nobody, as in Lead Finder. ``country`` is the
    list's spelling; ``state`` is lowercased, as the fork's matcher compares it.
    """

    limit: int = PAGE_LIMIT
    offset: int = 0
    title: Optional[FrozenSet[str]] = None
    tag: Optional[Tuple[str, ...]] = None
    state: str = ""
    country: str = ""
    seniority: str = ""
    headcount: Optional[Tuple[int, Optional[int]]] = None
    company_slug: str = ""
    filters: Dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def matches_nobody(self) -> bool:
        return self.title == frozenset() or self.tag == ()


def parse_request(body: Any) -> Query:
    """Check a submit body (``{"filters", "limit", "offset"}``) and read it into a Query."""
    if not isinstance(body, dict):
        raise RequestRefused("the body must be a JSON object")
    unknown = sorted(set(body) - set(BODY_KEYS))
    if unknown:
        raise RequestRefused(f"unknown body key(s): {', '.join(unknown)}")
    missing = [key for key in BODY_KEYS if key not in body]
    if missing:
        raise RequestRefused(f"missing body key(s): {', '.join(missing)}")

    limit = _int(body["limit"], "limit")
    if not 1 <= limit <= PAGE_LIMIT:
        raise RequestRefused(f"limit must be 1 to {PAGE_LIMIT}, got {limit}")
    offset = _int(body["offset"], "offset")
    if offset < 0:
        raise RequestRefused(f"offset must be 0 or more, got {offset}")
    return parse_filters(body["filters"], limit=limit, offset=offset)


def parse_filters(filters: Any, limit: int = PAGE_LIMIT, offset: int = 0) -> Query:
    """Read a filter dict in exactly the shape ``Terms.to_filters`` writes."""
    if not isinstance(filters, dict):
        raise RequestRefused("filters must be a JSON object")
    unknown = sorted(set(filters) - set(FILTER_KEYS))
    if unknown:
        raise RequestRefused(
            f"unknown filter key(s): {', '.join(unknown)} (known: {', '.join(FILTER_KEYS)})"
        )

    title = tag = None
    if "lead_job_title" in filters:
        title = analyzers.query_title_words(_one_value(filters, "lead_job_title"))
    if "company_keywords" in filters:
        tag = analyzers.phrase_words(_one_value(filters, "company_keywords"))

    state = country = ""
    if "lead_location" in filters:
        state, country = _place(_one_value(filters, "lead_location"))

    seniority = ""
    if "lead_seniority" in filters:
        seniority = _one_value(filters, "lead_seniority").strip().lower()
        if seniority not in SENIORITIES:
            raise RequestRefused(
                f"unknown lead_seniority {seniority!r} (known: {', '.join(SENIORITIES)})"
            )

    company_slug = ""
    if "company_linkedin_url" in filters:
        company_slug = slug_of_company_url(_one_value(filters, "company_linkedin_url"))
        if not company_slug:
            raise RequestRefused(
                "company_linkedin_url must be a LinkedIn company URL "
                "(https://www.linkedin.com/company/<slug>)"
            )

    return Query(
        limit=limit,
        offset=offset,
        title=title,
        tag=tag,
        state=state,
        country=country,
        seniority=seniority,
        headcount=_headcount(filters),
        company_slug=company_slug,
        filters=filters,
    )


def slug_of_company_url(url: str) -> str:
    """The lowercased, URL-decoded ``/company/<slug>`` of a LinkedIn URL, or ``""``."""
    match = _COMPANY_SLUG_RE.search(url or "")
    return unquote(match.group(1)).strip().lower() if match else ""


def split_place(place: str) -> Tuple[str, str]:
    """``"California, United States"`` -> ``("california", "united states")``.

    The fork's ``terms.split_place``, copied: the first and the last comma part, a
    single part being the country.
    """
    parts = [part.strip().lower() for part in (place or "").split(",") if part.strip()]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return "", parts[0]
    return parts[0], parts[-1]


# -- helpers ------------------------------------------------------------------


def _int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RequestRefused(f"{name} must be an integer, got {value!r}")
    return value


def _one_value(filters: Dict[str, Any], key: str) -> str:
    """The single ``include`` value of an ``{"include": [...], "exact_match": false}`` filter."""
    spec = filters[key]
    if not isinstance(spec, dict):
        raise RequestRefused(f"{key} must be an object with an include list")
    allowed = {"include", "exact_match"} if key in TEXT_FILTERS else {"include"}
    unknown = sorted(set(spec) - allowed)
    if unknown:
        raise RequestRefused(f"{key}: unknown field(s) {', '.join(unknown)}")
    if spec.get("exact_match", False) is not False:
        raise RequestRefused(f"{key}: exact_match must be false (a word matches inside a value)")
    values = spec.get("include")
    if not isinstance(values, list) or len(values) != 1:
        raise RequestRefused(
            f"{key}: include must hold exactly one value (two values OR in Lead Finder, "
            "and OpenOutFind never sends two)"
        )
    value = values[0]
    if not isinstance(value, str) or not value.strip():
        raise RequestRefused(f"{key}: the include value must be a non-blank string")
    return value


def _place(value: str) -> Tuple[str, str]:
    state, country = split_place(value)
    if country not in _COUNTRY_BY_LOWER:
        near = difflib.get_close_matches(country, _COUNTRY_BY_LOWER, n=3, cutoff=0.75)
        hint = f"; closest: {', '.join(_COUNTRY_BY_LOWER[n] for n in near)}" if near else ""
        raise RequestRefused(
            f"lead_location {value!r}: {country!r} is not a listed country (a place is "
            f"'State, Country' or 'Country'){hint}"
        )
    return state, _COUNTRY_BY_LOWER[country]


def _headcount(filters: Dict[str, Any]) -> Optional[Tuple[int, Optional[int]]]:
    if not any(key in filters for key in HEADCOUNT_FILTERS):
        return None
    low = _int(filters.get("company_headcount_min", 1), "company_headcount_min")
    high = filters.get("company_headcount_max")
    if high is not None:
        high = _int(high, "company_headcount_max")
    if low < 1 or (high is not None and high < low):
        raise RequestRefused(
            f"company headcount band {low}-{high} is not a band of 1 or more employees"
        )
    return low, high


__all__ = [
    "FILTER_KEYS",
    "PAGE_LIMIT",
    "Query",
    "RequestRefused",
    "parse_filters",
    "parse_request",
    "slug_of_company_url",
    "split_place",
]
