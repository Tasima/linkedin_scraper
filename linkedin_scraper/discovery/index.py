"""The discovery index: people and their employers in Postgres, searched the way
OpenOutFind's local matcher (``Terms.matches``) matches them.

Every column a search compares is computed in Python at write time, through the
fork's own analyzers, so SQL only compares what Python already split:

    title      title_words @> query words           (the fork's title_words)
    tag        the phrase inside one of tag_phrases (phrase_words, adjacent, in order)
    place      country = list spelling, and the state equal or the row stateless
    seniority  equality
    live       the headline holds a letter (the fork drops a row without one)

Tables: ``discovery_companies`` and ``discovery_people`` (migration 004).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import analyzers
from .query import Query, RequestRefused
from .rows import row_for, search_tags
from .seniority import seniority_for

# Bump when analyzers.py (a copy of the fork's), the seniority rules or search_tags change; the
# server refuses to start until `discovery reindex` has recomputed every row.
ANALYZER_VERSION = 2

# The fork's ``discovery._LETTER``: a headline with no letter is a placeholder.
_LETTER = re.compile(r"[^\W\d_]")

_RANK = {"profile": 2, "headline": 1, "company": 1, None: 0}


@dataclass
class CompanyRecord:
    """A company as the index stores it (analyzed columns are added on write)."""

    linkedin_url: str
    slug: str
    source: str  # 'businesses' | 'url' | 'search'
    business_id: Optional[str] = None
    source_detail: Optional[str] = None
    name: Optional[str] = None
    domain: Optional[str] = None
    industry: Optional[str] = None
    description: Optional[str] = None
    employees_min: Optional[int] = None
    employees_max: Optional[int] = None
    hq_city: Optional[str] = None
    hq_country: Optional[str] = None
    tags: List[str] = field(default_factory=list)  # specialties only; see rows.search_tags


@dataclass
class PersonRecord:
    """What one sighting says about a person: a People-tab card, or a profile visit.

    ``from_profile`` marks a profile visit, whose title, headline and place beat a
    card's guesses; ``title_source`` and ``location_source`` say where each came from.
    """

    profile_url: str
    company_url: Optional[str] = None
    full_name: Optional[str] = None
    headline: Optional[str] = None
    job_title: Optional[str] = None
    title_source: Optional[str] = None  # 'profile' | 'headline'
    location_raw: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None
    location_source: Optional[str] = None  # 'profile' | 'company'
    from_profile: bool = False


# -- pure helpers (tested without a database) ---------------------------------


def tag_phrases(tags: Sequence[str]) -> List[str]:
    """Each tag as its analyzed words, space-joined (the fork's ``company_tags``)."""
    phrases = []
    for tag in tags:
        words = analyzers.phrase_words(tag)
        if words:
            phrases.append(" ".join(words))
    return phrases


def analyze_person(values: Mapping[str, Any]) -> Dict[str, Any]:
    """The columns a search compares, computed from a person's stored values."""
    job_title = values.get("job_title")
    state = values.get("state")
    return {
        "title_words": sorted(analyzers.title_words(job_title)) if job_title else [],
        "seniority": seniority_for(job_title),
        "live": bool(_LETTER.search(str(values.get("headline") or ""))),
        "state_key": state.strip().lower() if state and state.strip() else None,
        "analyzer_version": ANALYZER_VERSION,
    }


def _pick(new_value: Any, new_source: Optional[str], old_value: Any, old_source: Optional[str]):
    """The better of two values: a value beats none, then the better source, then the
    newer one."""
    if new_value and (not old_value or _RANK[new_source] >= _RANK[old_source]):
        return new_value, new_source
    if old_value:
        return old_value, old_source
    return new_value, new_source


def merge_person(
    existing: Optional[Mapping[str, Any]], new: PersonRecord, now: datetime
) -> Dict[str, Any]:
    """A person's stored values after one more sighting.

    A profile visit beats a card's guesses (title from the headline, country from the
    company). A card at a *different* company means the person moved: what the old
    profile visit said is stale, so it is dropped and the person is queued for a new
    visit.
    """
    old: Mapping[str, Any] = existing or {}
    moved = bool(
        old
        and not new.from_profile
        and new.company_url
        and old.get("company_url")
        and new.company_url != old.get("company_url")
    )
    if moved:
        old = {"full_name": old.get("full_name"), "seen_at": old.get("seen_at")}

    old_headline_source = "profile" if old.get("profile_scraped_at") else "headline"
    headline, _ = _pick(
        new.headline, "profile" if new.from_profile else "headline",
        old.get("headline"), old_headline_source if old.get("headline") else None,
    )
    job_title, title_source = _pick(
        new.job_title, new.title_source, old.get("job_title"), old.get("title_source")
    )

    if new.country and _RANK[new.location_source] >= _RANK[old.get("location_source")]:
        place = (new.location_raw, new.state, new.country, new.location_source)
    elif old.get("country"):
        place = (
            new.location_raw if new.from_profile and new.location_raw else old.get("location_raw"),
            old.get("state"), old.get("country"), old.get("location_source"),
        )
    else:
        place = (new.location_raw or old.get("location_raw"), None, None, None)

    return {
        "profile_url": new.profile_url,
        "company_url": new.company_url or old.get("company_url"),
        "full_name": new.full_name or old.get("full_name"),
        "headline": headline,
        "job_title": job_title,
        "title_source": title_source if job_title else None,
        "location_raw": place[0],
        "state": place[1],
        "country": place[2],
        "location_source": place[3] if place[2] else None,
        "profile_scraped_at": now if new.from_profile else old.get("profile_scraped_at"),
        "seen_at": old.get("seen_at") if new.from_profile and old.get("seen_at") else now,
    }


_FROM = (
    "discovery_people p LEFT JOIN discovery_companies c ON c.linkedin_url = p.company_url"
)

_COLUMNS = """
    p.profile_url, p.full_name, p.headline, p.job_title, p.seniority, p.state, p.country,
    c.linkedin_url AS company_linkedin_url, c.name AS company_name, c.domain AS company_domain,
    c.industry AS company_industry, c.description AS company_description,
    c.tags AS company_tags, c.employees_min, c.employees_max, c.hq_city, c.hq_country
"""

_INT_MAX = 2147483647


def build_where(query: Query) -> Tuple[str, List[Any]]:
    """The WHERE clause and its parameters for one search."""
    where = ["p.live"]
    params: List[Any] = []
    if query.title:
        where.append("p.title_words @> %s::text[]")
        params.append(sorted(query.title))
    if query.tag:
        where.append(
            "EXISTS (SELECT 1 FROM unnest(c.tag_phrases) AS t(phrase)"
            " WHERE strpos(' ' || t.phrase || ' ', %s) > 0)"
        )
        params.append(" " + " ".join(query.tag) + " ")
    if query.country:
        where.append("p.country = %s")
        params.append(query.country)
        if query.state:
            where.append("(p.state_key IS NULL OR p.state_key = '' OR p.state_key = %s)")
            params.append(query.state)
    if query.seniority:
        where.append("p.seniority = %s")
        params.append(query.seniority)
    if query.company_slug:
        where.append("c.slug = %s")
        params.append(query.company_slug)
    if query.headcount is not None:
        low, high = query.headcount
        where.append("c.employees_min IS NOT NULL")
        where.append("coalesce(c.employees_max, %s) >= %s")
        params.extend([_INT_MAX, low])
        if high is not None:
            where.append("c.employees_min <= %s")
            params.append(high)
    return " AND ".join(where), params


# -- the repository -----------------------------------------------------------

_COMPANY_COLUMNS = (
    "linkedin_url", "slug", "business_id", "source", "source_detail", "name", "domain",
    "industry", "description", "employees_min", "employees_max", "hq_city", "hq_country",
    "tags", "tag_phrases", "analyzer_version", "scraped_at",
)
# Kept from an earlier write when a later one doesn't know them (a --url rescrape
# has no businesses row and maybe no --country).
_COMPANY_COALESCED = ("business_id", "hq_city", "hq_country")

_PERSON_COLUMNS = (
    "profile_url", "company_url", "full_name", "headline", "job_title", "title_source",
    "seniority", "location_raw", "state", "state_key", "country", "location_source",
    "title_words", "live", "analyzer_version", "profile_scraped_at", "seen_at",
)


def _upsert_sql(table: str, columns: Sequence[str], key: str, coalesced=()) -> str:
    updates = ", ".join(
        f"{col} = coalesce(EXCLUDED.{col}, {table}.{col})" if col in coalesced
        else f"{col} = EXCLUDED.{col}"
        for col in columns if col != key
    )
    return (
        f"INSERT INTO {table} ({', '.join(columns)}) "
        f"VALUES ({', '.join(['%s'] * len(columns))}) "
        f"ON CONFLICT ({key}) DO UPDATE SET {updates}, updated_at = now()"
    )


class DiscoveryIndex:
    """Reads and writes the discovery tables over one psycopg connection (dict rows)."""

    def __init__(self, conn: Any, clock=lambda: datetime.now(timezone.utc)):
        self.conn = conn
        self.clock = clock

    # companies

    def company_exists(self, slug: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 AS found FROM discovery_companies WHERE slug = %s", (slug,)
        ).fetchone()
        return row is not None

    def company_scraped(self, slug: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 AS found FROM discovery_companies WHERE slug = %s AND scraped_at IS NOT NULL",
            (slug,),
        ).fetchone()
        return row is not None

    def scraped_at_by_slug(self) -> Dict[str, datetime]:
        """When each indexed company was last scraped, by slug."""
        rows = self.conn.execute(
            "SELECT slug, scraped_at FROM discovery_companies WHERE scraped_at IS NOT NULL"
        ).fetchall()
        return {row["slug"]: row["scraped_at"] for row in rows}

    def upsert_company(self, record: CompanyRecord) -> None:
        values = asdict(record)
        values["tag_phrases"] = tag_phrases(search_tags(record.tags, record.industry))
        values["analyzer_version"] = ANALYZER_VERSION
        values["scraped_at"] = self.clock()
        self.conn.execute(
            _upsert_sql("discovery_companies", _COMPANY_COLUMNS, "linkedin_url", _COMPANY_COALESCED),
            [values[col] for col in _COMPANY_COLUMNS],
        )

    def retire_company(self, old_url: str, new_url: str) -> None:
        """A company page that moved: its people go to the new URL, the old row goes."""
        if old_url == new_url:
            return
        with self.conn.transaction():
            self.conn.execute(
                "UPDATE discovery_people SET company_url = %s, updated_at = now() WHERE company_url = %s",
                (new_url, old_url),
            )
            self.conn.execute("DELETE FROM discovery_companies WHERE linkedin_url = %s", (old_url,))

    # people

    def upsert_person(self, record: PersonRecord) -> bool:
        """Merge one sighting into the person's row; ``True`` if the person was new."""
        with self.conn.transaction():
            existing = self.conn.execute(
                "SELECT * FROM discovery_people WHERE profile_url = %s FOR UPDATE",
                (record.profile_url,),
            ).fetchone()
            values = merge_person(existing, record, self.clock())
            values.update(analyze_person(values))
            self.conn.execute(
                _upsert_sql("discovery_people", _PERSON_COLUMNS, "profile_url"),
                [values[col] for col in _PERSON_COLUMNS],
            )
        return existing is None

    def rekey_person(self, old_url: str, new_url: str) -> None:
        """A profile now found under another URL: keep one row, under ``new_url``."""
        if old_url == new_url:
            return
        with self.conn.transaction():
            taken = self.conn.execute(
                "SELECT 1 AS found FROM discovery_people WHERE profile_url = %s", (new_url,)
            ).fetchone()
            if taken:
                self.conn.execute("DELETE FROM discovery_people WHERE profile_url = %s", (old_url,))
            else:
                self.conn.execute(
                    "UPDATE discovery_people SET profile_url = %s, updated_at = now() WHERE profile_url = %s",
                    (new_url, old_url),
                )

    def delete_person(self, profile_url: str) -> None:
        self.conn.execute("DELETE FROM discovery_people WHERE profile_url = %s", (profile_url,))

    def unprofiled(self, limit: int, country: Optional[str] = None) -> List[Dict[str, Any]]:
        """People not visited yet, longest-waiting first, with their company's name."""
        where = ["p.profile_scraped_at IS NULL"]
        params: List[Any] = []
        if country:
            where.append("p.country = %s")
            params.append(country)
        params.append(int(limit))
        return list(self.conn.execute(
            "SELECT p.profile_url, p.company_url, c.name AS company_name"
            f" FROM {_FROM} WHERE {' AND '.join(where)}"
            " ORDER BY p.seen_at, p.profile_url LIMIT %s",
            params,
        ).fetchall())

    # searching

    def search(self, query: Query) -> Tuple[List[Dict[str, Any]], int]:
        """One page of Lead Finder rows and the query's total count."""
        if query.company_slug and not self.company_exists(query.company_slug):
            raise RequestRefused(
                f"company not in the index: {query.company_slug} "
                "(run `linkedin-scraper discovery index --url <its LinkedIn URL>`)"
            )
        if query.matches_nobody:
            return [], 0
        where, params = build_where(query)
        with self.conn.transaction():
            count = self.conn.execute(
                f"SELECT count(*) AS n FROM {_FROM} WHERE {where}", params
            ).fetchone()["n"]
            records = self.conn.execute(
                f"SELECT {_COLUMNS} FROM {_FROM} WHERE {where}"
                " ORDER BY p.profile_url LIMIT %s OFFSET %s",
                params + [query.limit, query.offset],
            ).fetchall()
        return [row_for(record) for record in records], int(count)

    # upkeep

    def stale_rows(self) -> int:
        """Rows written by another analyzer version (the server refuses to start)."""
        row = self.conn.execute(
            "SELECT (SELECT count(*) FROM discovery_people WHERE analyzer_version <> %s)"
            " + (SELECT count(*) FROM discovery_companies WHERE analyzer_version <> %s) AS n",
            (ANALYZER_VERSION, ANALYZER_VERSION),
        ).fetchone()
        return int(row["n"])

    def reindex(self) -> Dict[str, int]:
        """Recompute every analyzed column with this copy of the analyzers."""
        companies = self.conn.execute(
            "SELECT linkedin_url, tags, industry FROM discovery_companies"
        ).fetchall()
        people = self.conn.execute(
            "SELECT profile_url, job_title, headline, state FROM discovery_people"
        ).fetchall()
        with self.conn.transaction():
            for company in companies:
                self.conn.execute(
                    "UPDATE discovery_companies SET tag_phrases = %s, analyzer_version = %s"
                    " WHERE linkedin_url = %s",
                    (
                        tag_phrases(search_tags(company["tags"], company["industry"])),
                        ANALYZER_VERSION, company["linkedin_url"],
                    ),
                )
            for person in people:
                analyzed = analyze_person(person)
                self.conn.execute(
                    "UPDATE discovery_people SET title_words = %s, seniority = %s, live = %s,"
                    " state_key = %s, analyzer_version = %s WHERE profile_url = %s",
                    (
                        analyzed["title_words"], analyzed["seniority"], analyzed["live"],
                        analyzed["state_key"], ANALYZER_VERSION, person["profile_url"],
                    ),
                )
        return {"companies": len(companies), "people": len(people)}

    def stats(self) -> Dict[str, Any]:
        """What the index holds, for judging how far a search can reach."""
        people = self.conn.execute(
            "SELECT count(*) AS people,"
            " count(*) FILTER (WHERE live) AS live,"
            " count(country) AS with_country,"
            " count(state_key) AS with_state,"
            " count(job_title) AS with_title,"
            " count(*) FILTER (WHERE title_source = 'profile') AS title_from_profile,"
            " count(seniority) AS with_seniority,"
            " count(profile_scraped_at) AS profiled"
            " FROM discovery_people"
        ).fetchone()
        companies = self.conn.execute(
            "SELECT count(*) AS companies,"
            " count(*) FILTER (WHERE cardinality(tags) > 0) AS with_specialties,"
            " count(*) FILTER (WHERE cardinality(tag_phrases) > 0) AS with_tags,"
            " count(domain) AS with_domain,"
            " count(employees_min) AS with_band,"
            " count(hq_country) AS with_country"
            " FROM discovery_companies"
        ).fetchone()
        by_country = self.conn.execute(
            "SELECT coalesce(country, '(none)') AS country, count(*) AS n FROM discovery_people"
            " WHERE live GROUP BY 1 ORDER BY 2 DESC, 1"
        ).fetchall()
        by_seniority = self.conn.execute(
            "SELECT coalesce(seniority, '(none)') AS seniority, count(*) AS n FROM discovery_people"
            " WHERE live GROUP BY 1 ORDER BY 2 DESC, 1"
        ).fetchall()
        by_source = self.conn.execute(
            "SELECT source, count(*) AS n FROM discovery_companies GROUP BY 1 ORDER BY 2 DESC, 1"
        ).fetchall()
        return {
            "people": dict(people),
            "companies": dict(companies),
            "live_people_by_country": {row["country"]: row["n"] for row in by_country},
            "live_people_by_seniority": {row["seniority"]: row["n"] for row in by_seniority},
            "companies_by_source": {row["source"]: row["n"] for row in by_source},
            "stale_rows": self.stale_rows(),
            "analyzer_version": ANALYZER_VERSION,
        }


__all__ = [
    "ANALYZER_VERSION",
    "CompanyRecord",
    "DiscoveryIndex",
    "PersonRecord",
    "analyze_person",
    "build_where",
    "merge_person",
    "tag_phrases",
]
