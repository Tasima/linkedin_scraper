"""Apply the SQL files in ``migrations/`` that the database hasn't run yet."""

from pathlib import Path
from typing import Any, List, Optional

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def apply_migrations(conn: Any, directory: Optional[Path] = None) -> List[str]:
    """Run pending ``*.sql`` files in name order; return the names applied.

    Each file runs in its own transaction and is recorded in
    ``schema_migrations``. A fresh docker volume has already run them all
    through ``/docker-entrypoint-initdb.d``, so this is then a no-op.
    """
    directory = directory or MIGRATIONS_DIR
    with conn.transaction():
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " name text PRIMARY KEY,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {row["name"] for row in conn.execute("SELECT name FROM schema_migrations")}

    applied = []
    for path in sorted(directory.glob("*.sql")):
        if path.name in done:
            continue
        with conn.transaction():
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute(
                "INSERT INTO schema_migrations (name) VALUES (%s) ON CONFLICT DO NOTHING",
                (path.name,),
            )
        applied.append(path.name)
    return applied
