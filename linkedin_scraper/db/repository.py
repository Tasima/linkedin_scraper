"""Reading and updating businesses in the local database."""

from typing import Any, List, Optional, Sequence, Tuple

from ..models.business import Business, VerifiedStatus


class _Any:
    """Sentinel: don't filter on this field."""

    def __repr__(self) -> str:
        return "ANY"


ANY: Any = _Any()

_SELECT = (
    "SELECT id, linkedin_url, name, industry, size, founded, city, region,"
    " country, website, verified, verified_at, resolved_linkedin_url FROM businesses"
)

# Case-insensitive equality filters. Column names come only from this tuple,
# never from caller input; values always go in as query parameters.
_TEXT_EQUALS = ("id", "city", "region", "industry", "size", "country")


def build_find_query(
    *,
    id: Optional[str] = None,
    ids: Optional[Sequence[str]] = None,
    name: Optional[str] = None,
    city: Optional[str] = None,
    region: Optional[str] = None,
    industry: Optional[str] = None,
    size: Optional[str] = None,
    country: Optional[str] = None,
    verified: Any = ANY,
    exclude_verified: Optional[Sequence[Any]] = None,
    founded_from: Optional[int] = None,
    founded_to: Optional[int] = None,
    limit: Optional[int] = 50,
    offset: int = 0,
    least_recently_checked: bool = False,
) -> Tuple[str, List[Any]]:
    """Build the SELECT for :meth:`BusinessRepository.find`.

    ``verified``: a :class:`VerifiedStatus` (or its string value) for checked
    rows, ``None`` for rows not checked yet, ``ANY`` (default) for no filter.
    ``exclude_verified``: leave out rows with these statuses; unchecked
    (NULL) rows are kept.
    ``ids``: only these business ids (exact match). ``limit=None`` means no limit.
    ``least_recently_checked`` orders unchecked rows first, then the oldest
    checks, so repeated re-verification runs move through the whole table.
    """
    values = {"id": id, "city": city, "region": region, "industry": industry,
              "size": size, "country": country}
    where: List[str] = []
    params: List[Any] = []
    for column in _TEXT_EQUALS:
        value = values[column]
        if value is not None:
            where.append(f"lower({column}) = lower(%s)")
            params.append(value)
    if ids is not None:
        where.append("id = ANY(%s)")
        params.append(list(ids))
    if name is not None:
        where.append("name ILIKE %s")
        params.append(f"%{name}%")
    if verified is None:
        where.append("verified IS NULL")
    elif verified is not ANY:
        where.append("verified = %s")
        params.append(VerifiedStatus(verified).value)
    if exclude_verified:
        where.append("(verified IS NULL OR verified <> ALL(%s))")
        params.append([VerifiedStatus(v).value for v in exclude_verified])
    if founded_from is not None:
        where.append("founded >= %s")
        params.append(founded_from)
    if founded_to is not None:
        where.append("founded <= %s")
        params.append(founded_to)

    query = _SELECT
    if where:
        query += " WHERE " + " AND ".join(where)
    query += (
        " ORDER BY verified_at ASC NULLS FIRST, id" if least_recently_checked else " ORDER BY id"
    )
    if limit is not None:
        query += " LIMIT %s"
        params.append(int(limit))
    if offset:
        query += " OFFSET %s"
        params.append(int(offset))
    return query, params


class BusinessRepository:
    """Query and update the ``businesses`` table; returns :class:`Business` objects."""

    def __init__(self, conn: Any):
        self.conn = conn

    def get(self, business_id: str) -> Optional[Business]:
        """The business with this id (LinkedIn slug), or None."""
        row = self.conn.execute(_SELECT + " WHERE id = %s", (business_id,)).fetchone()
        return Business(**row) if row else None

    def find(self, **filters: Any) -> List[Business]:
        """Businesses matching all given filters (see :func:`build_find_query`)."""
        query, params = build_find_query(**filters)
        return [Business(**row) for row in self.conn.execute(query, params).fetchall()]

    def find_one(self, **filters: Any) -> Optional[Business]:
        """The first business (by id) matching the filters, or None."""
        filters["limit"] = 1
        found = self.find(**filters)
        return found[0] if found else None

    def count(self, **filters: Any) -> int:
        """How many businesses match the filters (limit/offset ignored)."""
        filters.update(limit=None, offset=0, least_recently_checked=False)
        query, params = build_find_query(**filters)
        query = query.replace(_SELECT, "SELECT count(*) AS n FROM businesses", 1)
        query = query.replace(" ORDER BY id", "")
        return self.conn.execute(query, params).fetchone()["n"]

    def set_verified(
        self,
        business_id: str,
        status: VerifiedStatus,
        resolved_url: Optional[str] = None,
    ) -> None:
        """Record a verification result and commit it straight away.

        ``resolved_url`` is the page a MOVED business now redirects to; it is
        cleared for every other status.
        """
        status = VerifiedStatus(status)
        if status is not VerifiedStatus.MOVED:
            resolved_url = None
        with self.conn.transaction():
            self.conn.execute(
                "UPDATE businesses SET verified = %s, resolved_linkedin_url = %s,"
                " verified_at = now(), updated_at = now() WHERE id = %s",
                (status.value, resolved_url, business_id),
            )
