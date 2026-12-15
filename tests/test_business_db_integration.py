"""Integration tests against a real Postgres.

Skipped unless $TEST_DATABASE_URL points at a database these tests may wipe,
e.g. after `docker compose up -d`:

    docker compose exec db createdb -U linkedin linkedin_test
    TEST_DATABASE_URL=postgresql://linkedin:linkedin@localhost:5432/linkedin_test pytest tests/test_business_db_integration.py
"""

import os

import pytest

psycopg = pytest.importorskip("psycopg")

from linkedin_scraper.db import (  # noqa: E402
    BusinessRepository,
    apply_migrations,
    connect,
    import_csv,
)

DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")

CSV = (
    '"country","founded","id","industry","linkedin_url","locality","name","region","size","website"\n'
    '"zimbabwe","2023","coneva-technologies","","linkedin.com/company/coneva-technologies","gweru","conneva technologies","midlands","1-10",""\n'
    '"zimbabwe","2023","washup-zimbabwe","","linkedin.com/company/washup-zimbabwe","harare","washup zimbabwe","harare","1-10",""\n'
    '"zimbabwe","0","authenticash","financial services","linkedin.com/company/authenticash","harare","authenticash","harare","11-50",""\n'
)


@pytest.fixture
def conn(tmp_path):
    with connect(DSN) as c:
        c.execute("DROP TABLE IF EXISTS businesses, schema_migrations")
        apply_migrations(c)
        yield c


@pytest.fixture
def csv_path(tmp_path):
    path = tmp_path / "businesses.csv"
    path.write_text(CSV, encoding="utf-8")
    return path


def test_migrate_is_idempotent(conn):
    assert apply_migrations(conn) == []
    columns = {
        r["column_name"]
        for r in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'businesses'"
        )
    }
    assert "city" in columns and "locality" not in columns
    assert {"verified", "verified_at"} <= columns


def test_import_and_find(conn, csv_path):
    assert import_csv(conn, csv_path) == 3
    repo = BusinessRepository(conn)

    business = repo.get("washup-zimbabwe")
    assert business.city == "harare"
    assert business.linkedin_url == "https://www.linkedin.com/company/washup-zimbabwe/"
    assert business.verified is None

    assert [b.id for b in repo.find(city="HARARE")] == ["authenticash", "washup-zimbabwe"]
    assert [b.id for b in repo.find(size="11-50")] == ["authenticash"]
    assert [b.id for b in repo.find(name="tech")] == ["coneva-technologies"]
    assert repo.get("authenticash").founded is None
    assert repo.count(verified=None) == 3


def test_reimport_keeps_verification(conn, csv_path):
    import_csv(conn, csv_path)
    repo = BusinessRepository(conn)
    repo.set_verified("washup-zimbabwe", True)
    repo.set_verified("authenticash", False)

    import_csv(conn, csv_path)

    assert repo.get("washup-zimbabwe").verified is True
    assert repo.get("washup-zimbabwe").verified_at is not None
    assert repo.get("authenticash").verified is False
    assert [b.id for b in repo.find(verified=True)] == ["washup-zimbabwe"]
    assert [b.id for b in repo.find(verified=None)] == ["coneva-technologies"]
