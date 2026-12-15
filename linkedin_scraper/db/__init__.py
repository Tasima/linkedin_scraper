"""Local Postgres store for the business list.

Needs the optional extra: ``pip install linkedin_scraper[db]``.

Example:
    from linkedin_scraper.db import connect, BusinessRepository

    with connect() as conn:
        repo = BusinessRepository(conn)
        business = repo.find_one(city="harare", verified=True)
        company = await CompanyScraper(page).scrape(business.linkedin_url)
"""

from .connection import connect, get_database_url
from .csv_import import import_csv, row_to_business
from .migrate import apply_migrations
from .repository import ANY, BusinessRepository, build_find_query
from .shortlist import (
    AddResult,
    ShortlistReport,
    ShortlistRepository,
    build_from_db,
    build_shortlist_query,
    shortlist_companies,
)

__all__ = [
    "ANY",
    "AddResult",
    "BusinessRepository",
    "ShortlistReport",
    "ShortlistRepository",
    "build_from_db",
    "build_shortlist_query",
    "shortlist_companies",
    "apply_migrations",
    "build_find_query",
    "connect",
    "get_database_url",
    "import_csv",
    "row_to_business",
]
