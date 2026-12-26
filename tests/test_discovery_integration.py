"""The discovery index against a real Postgres.

Skipped unless $TEST_DATABASE_URL points at a database these tests may wipe, e.g.:

    docker run -d --rm --name lsd-test -e POSTGRES_USER=test -e POSTGRES_PASSWORD=test \
        -e POSTGRES_DB=test -p 127.0.0.1:55432:5432 postgres:17
    TEST_DATABASE_URL=postgresql://test:test@127.0.0.1:55432/test pytest tests/test_discovery_integration.py
"""

import os
from datetime import datetime, timezone

import pytest

pytest.importorskip("icu4py")
pytest.importorskip("psycopg")

from linkedin_scraper.db import apply_migrations, connect  # noqa: E402
from linkedin_scraper.discovery.index import (  # noqa: E402
    ANALYZER_VERSION,
    CompanyRecord,
    DiscoveryIndex,
    PersonRecord,
)
from linkedin_scraper.discovery.query import RequestRefused, parse_filters  # noqa: E402

DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")

TABLES = (
    "discovery_people, discovery_companies, site_creation_shortlist, audit_shortlist, "
    "businesses, schema_migrations"
)

ACME = "https://www.linkedin.com/company/acme"
BEANS = "https://www.linkedin.com/company/beans"


@pytest.fixture
def index():
    with connect(DSN) as conn:
        conn.execute(f"DROP TABLE IF EXISTS {TABLES}")
        apply_migrations(conn)
        yield DiscoveryIndex(conn, clock=lambda: datetime(2026, 12, 21, tzinfo=timezone.utc))


def _company(url, slug, tags, low, high, country="Zimbabwe"):
    return CompanyRecord(linkedin_url=url, slug=slug, source="url", name=slug.title(),
                         domain=f"{slug}.co.zw", industry="Mining", employees_min=low,
                         employees_max=high, hq_country=country, tags=tags)


def _person(handle, company, title, headline=None, state=None, country="Zimbabwe", profile=False):
    return PersonRecord(
        profile_url=f"https://www.linkedin.com/in/{handle}", company_url=company,
        full_name=handle.title(), headline=headline or title, job_title=title,
        title_source="profile" if profile else "headline", state=state, country=country,
        location_source="profile" if profile else "company", from_profile=profile,
    )


def _seed(index):
    index.upsert_company(_company(ACME, "acme", ["Gold Mining", "Exploration"], 51, 200))
    index.upsert_company(_company(BEANS, "beans", ["Coffee Roasters", "E-Commerce"], 1, 10))
    people = [
        _person("ceo", ACME, "Co-Founder & CEO"),
        _person("proc-head", ACME, "Head of Procurement", state="Harare Province", profile=True),
        _person("proc-mgr", ACME, "Procurement Manager", state="Bulawayo Province", profile=True),
        _person("placeholder", ACME, "Engineer", headline="--"),
        _person("roaster", BEANS, "Head Roaster"),
        _person("shop", BEANS, "E-Commerce Manager"),
    ]
    for person in people:
        index.upsert_person(person)


def _urls(rows):
    return sorted(row["contact_linkedin_profile_url"].rsplit("/", 1)[-1] for row in rows)


def _search(index, limit=200, offset=0, **filters):
    rows, count = index.search(parse_filters(filters, limit=limit, offset=offset))
    return _urls(rows), count


def test_migration_004_applies_once(index):
    assert apply_migrations(index.conn) == []


def test_searches_match_like_the_forks_matcher(index):
    _seed(index)
    assert _search(index, lead_location={"include": ["Zimbabwe"]}) == (
        ["ceo", "proc-head", "proc-mgr", "roaster", "shop"], 5)  # "--" headline left out
    assert _search(index, lead_job_title={"include": ["cofounder"]})[0] == ["ceo"]
    assert _search(index, lead_job_title={"include": ["co founder"]})[0] == ["ceo"]
    assert _search(index, lead_job_title={"include": ["head procurement"]})[0] == ["proc-head"]
    assert _search(index, lead_job_title={"include": ["of the"]}) == ([], 0)
    assert _search(index, company_keywords={"include": ["gold mining"]})[0] == ["ceo", "proc-head", "proc-mgr"]
    assert _search(index, company_keywords={"include": ["mining gold"]})[1] == 0  # in order
    assert _search(index, company_keywords={"include": ["e commerce"]})[0] == ["roaster", "shop"]
    assert _search(index, company_keywords={"include": ["ecommerce"]})[1] == 0
    assert _search(index, lead_seniority={"include": ["manager"]})[0] == ["proc-mgr", "shop"]
    assert _search(index, lead_seniority={"include": ["founder"]})[0] == ["ceo"]
    # A stateless row matches any state of its country; a stated one only its own.
    assert _search(index, lead_location={"include": ["Harare Province, Zimbabwe"]})[0] == [
        "ceo", "proc-head", "roaster", "shop"]
    assert _search(index, lead_location={"include": ["harare province, zimbabwe"]})[1] == 4
    assert _search(index, lead_location={"include": ["United States"]}) == ([], 0)


def test_industry_is_searched_as_a_tag_and_kept_apart_from_the_specialties(index):
    bank = _company("https://www.linkedin.com/company/bank", "bank", [], 51, 200)
    bank.industry = "Banking"
    index.upsert_company(bank)
    index.upsert_person(_person("teller", bank.linkedin_url, "Teller"))
    rows, count = index.search(parse_filters({"company_keywords": {"include": ["banking"]}}))
    assert count == 1 and rows[0]["company_keywords"] == ["Banking"]
    assert index.conn.execute("SELECT tags FROM discovery_companies").fetchone()["tags"] == []
    companies = index.stats()["companies"]
    assert (companies["with_specialties"], companies["with_tags"]) == (0, 1)

    # Rows written before the industry counted are brought up to date without a scrape.
    index.conn.execute("UPDATE discovery_companies SET tag_phrases = '{}', analyzer_version = 1")
    assert index.stale_rows() == 1
    index.reindex()
    assert index.stale_rows() == 0
    assert _search(index, company_keywords={"include": ["banking"]}) == (["teller"], 1)


def test_headcount_band_overlaps(index):
    _seed(index)
    assert _search(index, company_headcount_min=1, company_headcount_max=50)[0] == ["roaster", "shop"]
    assert _search(index, company_headcount_min=100)[0] == ["ceo", "proc-head", "proc-mgr"]
    assert _search(index, company_headcount_min=11, company_headcount_max=20)[1] == 0


def test_company_filter(index):
    _seed(index)
    assert _search(index, company_linkedin_url={"include": ["https://www.linkedin.com/company/Beans/"]})[0] == [
        "roaster", "shop"]
    with pytest.raises(RequestRefused, match="company not in the index"):
        _search(index, company_linkedin_url={"include": ["linkedin.com/company/ghost"]})


def test_pages_are_stable_and_the_count_is_true_at_every_offset(index):
    _seed(index)
    pages = [_search(index, limit=2, offset=offset, lead_location={"include": ["Zimbabwe"]}) for offset in (0, 2, 4)]
    assert [count for _, count in pages] == [5, 5, 5]
    assert sum((urls for urls, _ in pages), []) == ["ceo", "proc-head", "proc-mgr", "roaster", "shop"]


def test_rows_come_back_in_lead_finder_shape(index):
    _seed(index)
    rows, _ = index.search(parse_filters({"lead_job_title": {"include": ["head procurement"]}}))
    assert rows == [{
        "contact_linkedin_profile_url": "https://www.linkedin.com/in/proc-head",
        "contact_full_name": "Proc-Head",
        "contact_headline": "Head of Procurement",
        "contact_job_title": "Head of Procurement",
        "contact_seniority": "head",
        "contact_location_state": "Harare Province",
        "contact_location_country": "Zimbabwe",
        "company_name": "Acme",
        "company_domain": "acme.co.zw",
        "company_industry": "Mining",
        "company_keywords": ["Gold Mining", "Exploration", "Mining"],
        "company_employees_range_start": 51,
        "company_employees_range_end": 200,
        "company_linkedin_url": ACME,
        "company_head_quarters_country": "Zimbabwe",
    }]


def test_move_rekey_retire_and_upkeep(index):
    _seed(index)
    # A card at another company: the stale profile visit is dropped.
    index.upsert_person(_person("proc-head", BEANS, "Buyer"))
    moved = index.conn.execute(
        "SELECT company_url, job_title, profile_scraped_at, state FROM discovery_people WHERE profile_url = %s",
        ("https://www.linkedin.com/in/proc-head",),
    ).fetchone()
    assert moved == {"company_url": BEANS, "job_title": "Buyer", "profile_scraped_at": None, "state": None}

    index.rekey_person("https://www.linkedin.com/in/shop", "https://www.linkedin.com/in/shop-zw")
    assert _search(index, lead_job_title={"include": ["manager"]})[0] == ["proc-mgr", "shop-zw"]

    index.upsert_company(_company("https://www.linkedin.com/company/acme-new", "acme-new", ["Gold Mining"], 51, 200))
    index.retire_company(ACME, "https://www.linkedin.com/company/acme-new")
    assert not index.company_exists("acme")
    assert _search(index, company_linkedin_url={"include": ["linkedin.com/company/acme-new"]})[1] == 2

    waiting = index.unprofiled(10)
    assert "https://www.linkedin.com/in/proc-mgr" not in [w["profile_url"] for w in waiting]

    index.conn.execute("UPDATE discovery_people SET analyzer_version = 0, title_words = '{}'")
    assert index.stale_rows() == 6  # every person, the placeholder included
    index.reindex()
    assert index.stale_rows() == 0
    assert _search(index, lead_job_title={"include": ["cofounder"]})[0] == ["ceo"]

    stats = index.stats()
    assert stats["people"]["people"] == 6 and stats["people"]["live"] == 5
    assert stats["analyzer_version"] == ANALYZER_VERSION
    assert stats["live_people_by_country"] == {"Zimbabwe": 5}
