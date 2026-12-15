"""The site-creation and audit shortlists.

Companies with no website go on ``site_creation_shortlist`` and companies
with one on ``audit_shortlist``. Two ways in:

- :func:`build_from_db` reads the ``businesses`` table and sorts each
  business by its stored website (no LinkedIn traffic).
- :func:`shortlist_companies` takes LinkedIn company search results, opens
  each company's About page for its website and writes it straight to a
  shortlist (``businesses`` is not touched).

A company (LinkedIn slug) is on at most one list. Writing it again updates
its row, and moves it to the other list when its website appeared or went
away; ``first_source`` and ``added_at`` survive the move.
"""

import asyncio
import csv
import logging
import random
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from ..core.exceptions import AuthenticationError, LinkedInScraperException, RateLimitError
from ..models.business import VerifiedStatus, company_slug
from ..models.company import Company, CompanySearchResult
from ..models.shortlist import (
    Shortlist,
    ShortlistEntry,
    ShortlistSource,
    entry_from_business,
    entry_from_company,
    shortlist_for,
)
from .repository import BusinessRepository

logger = logging.getLogger(__name__)

# Businesses whose LinkedIn page is gone or lives elsewhere are not shortlisted.
EXCLUDED_STATUSES = (VerifiedStatus.DELETED, VerifiedStatus.MOVED)

_COLUMNS = (
    "id", "linkedin_url", "business_id", "name", "industry", "size", "location",
    "website", "first_source", "source", "source_detail", "added_at", "updated_at",
)
# Columns a later write refreshes. id, first_source and added_at stay as first written.
_REFRESHED = ("linkedin_url", "business_id", "name", "industry", "size", "location",
              "website", "source", "source_detail")


class AddResult(str, Enum):
    """What :meth:`ShortlistRepository.add` did."""
    ADDED = "added"       # new to both lists
    UPDATED = "updated"   # already on the same list; row refreshed
    MOVED = "moved"       # was on the other list; moved here
    SKIPPED = "skipped"   # left alone (a DB build never overrides a scraped row)


def _upsert_sql(table: str) -> str:
    inserted = [c for c in _COLUMNS if c != "updated_at"]
    values = ["%s"] * (len(inserted) - 1) + ["COALESCE(%s, now())"]  # added_at last
    return (
        f"INSERT INTO {table} ({', '.join(inserted)}, updated_at) "
        f"VALUES ({', '.join(values)}, now()) "
        "ON CONFLICT (id) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in _REFRESHED)
        + ", updated_at = now()"
    )


# Text filters: column names only ever come from these tuples.
_TEXT_EQUALS = ("industry", "size")
_TEXT_CONTAINS = ("name", "location")


def build_shortlist_query(
    shortlist: Union[Shortlist, str],
    *,
    source: Optional[Union[ShortlistSource, str]] = None,
    name: Optional[str] = None,
    location: Optional[str] = None,
    industry: Optional[str] = None,
    size: Optional[str] = None,
    limit: Optional[int] = 50,
    offset: int = 0,
    count: bool = False,
) -> Tuple[str, List[Any]]:
    """Build the SELECT for :meth:`ShortlistRepository.find` (or its count).

    ``industry`` and ``size`` match exactly, ignoring case; ``name`` and
    ``location`` match any part. ``limit=None`` means no limit.
    """
    table = Shortlist(shortlist).table
    values = {"name": name, "location": location, "industry": industry, "size": size}
    where: List[str] = []
    params: List[Any] = []
    if source is not None:
        where.append("source = %s")
        params.append(ShortlistSource(source).value)
    for column in _TEXT_EQUALS:
        if values[column] is not None:
            where.append(f"lower({column}) = lower(%s)")
            params.append(values[column])
    for column in _TEXT_CONTAINS:
        if values[column] is not None:
            where.append(f"{column} ILIKE %s")
            params.append(f"%{values[column]}%")

    select = "count(*) AS n" if count else ", ".join(_COLUMNS)
    query = f"SELECT {select} FROM {table}"
    if where:
        query += " WHERE " + " AND ".join(where)
    if count:
        return query, params
    query += " ORDER BY id"
    if limit is not None:
        query += " LIMIT %s"
        params.append(int(limit))
    if offset:
        query += " OFFSET %s"
        params.append(int(offset))
    return query, params


class ShortlistRepository:
    """Write to and read from both shortlist tables."""

    def __init__(self, conn: Any):
        self.conn = conn

    def locate(self, company_id: str) -> Optional[Tuple[Shortlist, Dict[str, Any]]]:
        """Which list holds this company, and its row; None if neither does."""
        for shortlist in Shortlist:
            row = self.conn.execute(
                f"SELECT {', '.join(_COLUMNS)} FROM {shortlist.table} WHERE id = %s",
                (company_id,),
            ).fetchone()
            if row:
                return shortlist, row
        return None

    def add(self, entry: ShortlistEntry, *, overwrite_scrape: bool = True) -> Tuple[AddResult, Shortlist]:
        """Put ``entry`` on the list its website calls for, in one transaction.

        With ``overwrite_scrape=False`` (DB builds) a company whose row was
        last written by a LinkedIn scrape is left alone: the scrape read the
        live page, the stored website may be stale.

        Returns what happened and the list the company is now on.
        """
        target = shortlist_for(entry)
        with self.conn.transaction():
            found = self.locate(entry.id)
            if found and not overwrite_scrape:
                current_list, row = found
                if row["source"] == ShortlistSource.LINKEDIN_SCRAPE.value:
                    return AddResult.SKIPPED, current_list

            first_source = entry.source
            added_at = None
            business_id = entry.business_id
            result = AddResult.ADDED
            if found:
                current_list, row = found
                first_source = ShortlistSource(row["first_source"])
                added_at = row["added_at"]
                business_id = business_id or row["business_id"]
                result = AddResult.UPDATED if current_list is target else AddResult.MOVED
            # Delete from the other list unconditionally, so a company can
            # never end up on both even if one was written outside this class.
            self.conn.execute(f"DELETE FROM {target.other.table} WHERE id = %s", (entry.id,))

            data = entry.model_copy(update={
                "first_source": first_source, "business_id": business_id,
            }).model_dump()
            params = [
                data[c].value if isinstance(data[c], Enum) else data[c]
                for c in _COLUMNS if c not in ("added_at", "updated_at")
            ]
            params.append(added_at)
            self.conn.execute(_upsert_sql(target.table), params)
        return result, target

    def find(self, shortlist: Union[Shortlist, str], **filters: Any) -> List[ShortlistEntry]:
        """Entries on ``shortlist`` matching the filters (see :func:`build_shortlist_query`)."""
        query, params = build_shortlist_query(shortlist, **filters)
        return [ShortlistEntry(**row) for row in self.conn.execute(query, params).fetchall()]

    def count(self, shortlist: Union[Shortlist, str], **filters: Any) -> int:
        """How many entries on ``shortlist`` match the filters (limit/offset ignored)."""
        filters.pop("limit", None)
        filters.pop("offset", None)
        query, params = build_shortlist_query(shortlist, count=True, **filters)
        return self.conn.execute(query, params).fetchone()["n"]


@dataclass
class ShortlistReport:
    """What a build or scrape run did."""
    lists: Dict[str, int] = field(default_factory=lambda: {s.value: 0 for s in Shortlist})
    results: Dict[str, int] = field(default_factory=lambda: {r.value: 0 for r in AddResult})
    failed: List[str] = field(default_factory=list)
    stopped_reason: Optional[str] = None

    def record(self, result: AddResult, shortlist: Shortlist) -> None:
        self.results[result.value] += 1
        if result is not AddResult.SKIPPED:
            self.lists[shortlist.value] += 1

    def to_dict(self) -> dict:
        return {
            **self.lists,
            **self.results,
            "failed": self.failed,
            "stopped_reason": self.stopped_reason,
        }


def build_from_db(
    business_repo: BusinessRepository,
    shortlist_repo: ShortlistRepository,
    on_result: Optional[Callable[[ShortlistEntry, AddResult, Shortlist], None]] = None,
    **filters: Any,
) -> ShortlistReport:
    """Shortlist every business matching ``filters`` by its stored website.

    ``filters`` are those of :meth:`BusinessRepository.find`; businesses
    whose page was found DELETED or MOVED are always left out. Rows last
    written by a LinkedIn scrape are not overridden.
    """
    filters.update(limit=None, offset=0, exclude_verified=list(EXCLUDED_STATUSES))
    report = ShortlistReport()
    for business in business_repo.find(**filters):
        entry = entry_from_business(business)
        result, shortlist = shortlist_repo.add(entry, overwrite_scrape=False)
        report.record(result, shortlist)
        if on_result:
            on_result(entry, result, shortlist)
    return report


ScrapeFn = Callable[[str], Awaitable[Company]]


async def shortlist_companies(
    results: Sequence[CompanySearchResult],
    scrape: ScrapeFn,
    shortlist_repo: ShortlistRepository,
    business_repo: Optional[BusinessRepository] = None,
    *,
    source_detail: Optional[str] = None,
    delay: float = 8.0,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    on_result: Optional[Callable[[str, Optional[AddResult], Optional[Shortlist]], None]] = None,
) -> ShortlistReport:
    """Scrape each search result's page and shortlist it by its website.

    Each company is saved as soon as it is scraped. When ``business_repo``
    is given and the company's slug is in ``businesses``, the row is linked
    through ``business_id``.

    A company whose page fails to scrape (deleted page, parse failure,
    timeout) is listed in ``failed`` and the run moves on. A rate limit or
    an expired session stops the run, keeping what was saved.
    """
    report = ShortlistReport()
    for index, result in enumerate(results):
        if index and delay:
            await sleep(delay * (1 + random.uniform(0, 0.5)))
        try:
            company = await scrape(result.linkedin_url)
        except (RateLimitError, AuthenticationError) as exc:
            report.stopped_reason = f"{type(exc).__name__}: {exc}"
            logger.warning(f"Shortlisting stopped after {index} companies: {exc}")
            break
        except (LinkedInScraperException, PlaywrightTimeoutError) as exc:
            logger.warning(f"Scrape failed for {result.linkedin_url}: {exc}")
            report.failed.append(company_slug(result.linkedin_url) or result.linkedin_url)
            if on_result:
                on_result(result.linkedin_url, None, None)
            continue

        entry = entry_from_company(company, source_detail=source_detail)
        if business_repo is not None and business_repo.get(entry.id) is not None:
            entry.business_id = entry.id
        added, shortlist = shortlist_repo.add(entry)
        report.record(added, shortlist)
        if on_result:
            on_result(entry.linkedin_url, added, shortlist)
    return report


CSV_COLUMNS = _COLUMNS


def write_csv(entries: Iterable[ShortlistEntry], path: Union[str, Path]) -> int:
    """Write entries to a UTF-8 CSV (header row first); returns the row count."""
    written = 0
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(CSV_COLUMNS))
        writer.writeheader()
        for entry in entries:
            row = entry.model_dump(mode="json")
            writer.writerow({c: row.get(c) for c in CSV_COLUMNS})
            written += 1
    return written


__all__ = [
    "AddResult",
    "EXCLUDED_STATUSES",
    "ShortlistReport",
    "ShortlistRepository",
    "build_from_db",
    "build_shortlist_query",
    "shortlist_companies",
    "write_csv",
]
