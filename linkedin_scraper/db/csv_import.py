"""Load a business-list CSV export into the ``businesses`` table."""

import csv
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, Mapping, Optional, Union

from ..models.business import Business

# Columns refreshed when a business is imported again. verified/verified_at
# are left out on purpose: re-importing must never discard a verification.
_IMPORT_COLUMNS = (
    "id", "linkedin_url", "name", "industry", "size", "founded",
    "city", "region", "country", "website",
)

_UPSERT_SQL = (
    f"INSERT INTO businesses ({', '.join(_IMPORT_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(_IMPORT_COLUMNS))}) "
    "ON CONFLICT (id) DO UPDATE SET "
    + ", ".join(f"{c} = EXCLUDED.{c}" for c in _IMPORT_COLUMNS if c != "id")
    + ", updated_at = now()"
)


def _blank_to_none(value: Optional[str]) -> Optional[str]:
    cleaned = (value or "").strip()
    return cleaned or None


def row_to_business(row: Mapping[str, Optional[str]]) -> Business:
    """Map one export row to a Business.

    - ``locality`` becomes ``city`` (``city`` is accepted too, for later lists)
    - blank strings become None; ``founded`` of 0 means unknown, so None
    - ``linkedin_url`` falls back to the ``id`` slug; a missing name to the slug
    """
    get = lambda key: _blank_to_none(row.get(key))  # noqa: E731
    slug = get("id")
    url = get("linkedin_url") or (f"linkedin.com/company/{slug}" if slug else None)
    if not url:
        raise ValueError(f"Row has neither id nor linkedin_url: {dict(row)!r}")

    founded_raw = get("founded")
    founded = int(founded_raw) if founded_raw and founded_raw.isdigit() else None

    business = Business(
        id=slug or "",
        linkedin_url=url,
        name=get("name"),
        industry=get("industry"),
        size=get("size"),
        founded=founded or None,
        city=get("city") or get("locality"),
        region=get("region"),
        country=get("country") or "zimbabwe",
        website=get("website"),
    )
    if not business.id:
        business.id = business.slug
    if not business.name:
        business.name = business.id.replace("-", " ")
    return business


def read_csv(path: Union[str, Path]) -> Iterator[Business]:
    """Yield a Business per row of a CSV export (UTF-8, header row required)."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            yield row_to_business(row)


def _params(business: Business) -> tuple:
    data: Dict[str, Any] = business.model_dump()
    return tuple(data[c] for c in _IMPORT_COLUMNS)


def upsert_businesses(conn: Any, businesses: Iterable[Business]) -> int:
    """Insert or refresh businesses by id; returns how many rows were sent."""
    rows = [_params(b) for b in businesses]
    if rows:
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany(_UPSERT_SQL, rows)
    return len(rows)


def import_csv(conn: Any, path: Union[str, Path]) -> int:
    """Import a CSV export; safe to re-run and to use for new lists later."""
    return upsert_businesses(conn, read_csv(path))
