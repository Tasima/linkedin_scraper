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
from linkedin_scraper.models import VerifiedStatus  # noqa: E402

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
        c.execute(
            "DROP TABLE IF EXISTS discovery_people, discovery_companies, site_creation_shortlist, "
            "audit_shortlist, businesses, schema_migrations"
        )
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
    assert {"verified", "verified_at", "resolved_linkedin_url"} <= columns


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
    repo.set_verified("washup-zimbabwe", VerifiedStatus.VERIFIED)
    repo.set_verified(
        "authenticash", VerifiedStatus.MOVED, "https://www.linkedin.com/company/authenticash-zw/"
    )

    import_csv(conn, csv_path)

    washup = repo.get("washup-zimbabwe")
    assert washup.verified is VerifiedStatus.VERIFIED
    assert washup.verified_at is not None
    moved = repo.get("authenticash")
    assert moved.verified is VerifiedStatus.MOVED
    assert moved.resolved_linkedin_url == "https://www.linkedin.com/company/authenticash-zw/"
    assert [b.id for b in repo.find(verified="VERIFIED")] == ["washup-zimbabwe"]
    assert [b.id for b in repo.find(verified=None)] == ["coneva-technologies"]
    assert [b.id for b in repo.find(ids=["authenticash", "nope"])] == ["authenticash"]


def test_resolved_url_cleared_for_other_statuses(conn, csv_path):
    import_csv(conn, csv_path)
    repo = BusinessRepository(conn)
    repo.set_verified("authenticash", "MOVED", "https://www.linkedin.com/company/x/")
    repo.set_verified("authenticash", "DELETED", "https://www.linkedin.com/company/x/")
    business = repo.get("authenticash")
    assert business.verified is VerifiedStatus.DELETED
    assert business.resolved_linkedin_url is None


def test_verified_check_constraint_rejects_other_values(conn, csv_path):
    import_csv(conn, csv_path)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE businesses SET verified = 'MAYBE' WHERE id = 'authenticash'")


def test_migration_002_converts_booleans(tmp_path):
    from linkedin_scraper.db.migrate import MIGRATIONS_DIR

    only_001 = tmp_path / "migrations"
    only_001.mkdir()
    (only_001 / "001_businesses.sql").write_text(
        (MIGRATIONS_DIR / "001_businesses.sql").read_text(encoding="utf-8"), encoding="utf-8"
    )
    with connect(DSN) as c:
        c.execute(
            "DROP TABLE IF EXISTS discovery_people, discovery_companies, site_creation_shortlist, "
            "audit_shortlist, businesses, schema_migrations"
        )
        apply_migrations(c, only_001)
        c.execute(
            "INSERT INTO businesses (id, linkedin_url, verified) VALUES"
            " ('t', 'https://www.linkedin.com/company/t/', true),"
            " ('f', 'https://www.linkedin.com/company/f/', false),"
            " ('n', 'https://www.linkedin.com/company/n/', NULL)"
        )
        assert apply_migrations(c)[0] == "002_verified_status.sql"
        rows = dict(
            (r["id"], r["verified"]) for r in c.execute("SELECT id, verified FROM businesses")
        )
    assert rows == {"t": "VERIFIED", "f": "NOT_FOUND", "n": None}


# --- shortlists -------------------------------------------------------------

from linkedin_scraper.db.shortlist import (  # noqa: E402
    AddResult,
    ShortlistRepository,
    build_from_db,
)
from linkedin_scraper.models import Shortlist, ShortlistEntry, ShortlistSource  # noqa: E402


def _sl_entry(slug, website=None, source=ShortlistSource.DB, **kw):
    return ShortlistEntry(
        linkedin_url=f"linkedin.com/company/{slug}", website=website, source=source, **kw
    )


def test_migration_003_creates_both_shortlists(conn):
    for table in ("site_creation_shortlist", "audit_shortlist"):
        columns = {
            r["column_name"]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = %s",
                (table,),
            )
        }
        assert {"id", "business_id", "website", "source", "first_source", "added_at"} <= columns


def test_shortlist_check_constraints(conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO site_creation_shortlist (id, linkedin_url, website, first_source, source)"
            " VALUES ('a', 'u', 'https://a.co.zw', 'db', 'db')"
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO audit_shortlist (id, linkedin_url, website, first_source, source)"
            " VALUES ('a', 'u', '  ', 'db', 'db')"
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "INSERT INTO site_creation_shortlist (id, linkedin_url, first_source, source)"
            " VALUES ('a', 'u', 'csv', 'csv')"
        )


def test_build_from_db_sorts_and_skips_gone_pages(conn, csv_path):
    import_csv(conn, csv_path)
    conn.execute("UPDATE businesses SET website = 'https://authenticash.co.zw' WHERE id = 'authenticash'")
    businesses = BusinessRepository(conn)
    businesses.set_verified("coneva-technologies", VerifiedStatus.DELETED)
    shortlists = ShortlistRepository(conn)

    report = build_from_db(businesses, shortlists)

    assert report.lists == {"site-creation": 1, "audit": 1}
    assert [e.id for e in shortlists.find("site-creation")] == ["washup-zimbabwe"]
    audit = shortlists.find(Shortlist.AUDIT)
    assert [e.id for e in audit] == ["authenticash"]
    assert audit[0].business_id == "authenticash"
    assert audit[0].location == "harare"
    assert audit[0].first_source is ShortlistSource.DB
    assert shortlists.count("audit", source="db") == 1

    again = build_from_db(businesses, shortlists)
    assert again.results["updated"] == 2


def test_scrape_moves_company_and_keeps_first_source(conn, csv_path):
    import_csv(conn, csv_path)
    shortlists = ShortlistRepository(conn)
    build_from_db(BusinessRepository(conn), shortlists, id="washup-zimbabwe")
    before = shortlists.locate("washup-zimbabwe")
    assert before[0] is Shortlist.SITE_CREATION

    scraped = _sl_entry(
        "washup-zimbabwe", "https://washup.co.zw", ShortlistSource.LINKEDIN_SCRAPE,
        source_detail="companies keywords=washup",
    )
    assert shortlists.add(scraped) == (AddResult.MOVED, Shortlist.AUDIT)

    assert shortlists.count("site-creation") == 0
    after = shortlists.find("audit")[0]
    assert after.source is ShortlistSource.LINKEDIN_SCRAPE
    assert after.first_source is ShortlistSource.DB
    assert after.added_at == before[1]["added_at"]
    assert after.business_id == "washup-zimbabwe"  # kept from the DB row
    assert after.source_detail == "companies keywords=washup"


def test_db_build_does_not_override_scraped_row(conn, csv_path):
    import_csv(conn, csv_path)
    shortlists = ShortlistRepository(conn)
    shortlists.add(_sl_entry("washup-zimbabwe", "https://washup.co.zw", ShortlistSource.LINKEDIN_SCRAPE))

    report = build_from_db(BusinessRepository(conn), shortlists, id="washup-zimbabwe")

    assert report.results["skipped"] == 1
    entry = shortlists.find("audit")[0]
    assert entry.website == "https://washup.co.zw"
    assert entry.source is ShortlistSource.LINKEDIN_SCRAPE


def test_scraped_company_not_in_businesses_and_business_delete(conn, csv_path):
    import_csv(conn, csv_path)
    shortlists = ShortlistRepository(conn)
    shortlists.add(_sl_entry("not-in-db", source=ShortlistSource.LINKEDIN_SCRAPE))
    shortlists.add(_sl_entry("authenticash", business_id="authenticash"))

    conn.execute("DELETE FROM businesses WHERE id = 'authenticash'")

    rows = {e.id: e for e in shortlists.find("site-creation")}
    assert rows["not-in-db"].business_id is None
    assert rows["authenticash"].business_id is None  # ON DELETE SET NULL
    assert shortlists.count("site-creation", location="zzz") == 0
