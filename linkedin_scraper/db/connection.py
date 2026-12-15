"""Opening a connection to the local business database."""

import os
from typing import Any, Optional

from dotenv import load_dotenv

DEFAULT_DATABASE_URL = "postgresql://linkedin:linkedin@localhost:5432/linkedin"


def get_database_url(dsn: Optional[str] = None) -> str:
    """``dsn`` if given, else ``$DATABASE_URL`` (from the env or .env), else the docker-compose default."""
    if dsn:
        return dsn
    load_dotenv()
    return os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL


def connect(dsn: Optional[str] = None) -> Any:
    """Open a psycopg connection that returns rows as dicts.

    The connection is in autocommit mode, so each ``conn.transaction()``
    block (imports, each verification result) commits as soon as it ends.
    A verification run that stops part-way keeps every result it saved.
    """
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise ImportError(
            "The database features need psycopg: pip install 'linkedin_scraper[db]'"
        ) from exc
    return psycopg.connect(get_database_url(dsn), row_factory=dict_row, autocommit=True)
