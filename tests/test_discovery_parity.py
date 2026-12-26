"""The index answers exactly as OpenOutFind's own matcher would, search for search.

Every search is written by the fork's ``Terms.written(...).to_filters()``, so the request
is byte for byte what the walk sends. The index's answer (SQL over analyzed columns) is
compared with the fork's ``Terms.matches`` run over the very rows the index holds, as
the fork would see them (``row_for``, then ``source_fields_for``, live rows only).

Skipped unless both are set:

    OPENOUTFIND_SRC=<an OpenOutFind fork checkout>
    TEST_DATABASE_URL=<a Postgres these tests may wipe>   (see test_discovery_integration.py)
"""

import itertools
import os
import re
import sys
from datetime import datetime, timezone

import pytest

pytest.importorskip("icu4py")
pytest.importorskip("psycopg")

SRC = os.environ.get("OPENOUTFIND_SRC")
DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (SRC and DSN), reason="OPENOUTFIND_SRC and TEST_DATABASE_URL not both set"
)

if SRC and DSN:
    sys.path.insert(0, SRC)
    from openoutfind.core.pipeline.terms import Terms  # noqa: E402

    try:  # needs numpy and termcolor, which this venv may not have
        from openoutfind.discovery import is_live_profile, source_fields_for  # noqa: E402
    except ImportError:
        # The fork's two small functions (openoutfind/discovery.py), as they read.
        _LETTER = re.compile(r"[^\W\d_]")
        _WANTED = ("contact_job_title", "company_keywords", "contact_location_state",
                   "contact_location_country", "contact_seniority")

        def is_live_profile(row):
            return bool(_LETTER.search(str(row.get("contact_headline") or "")))

        def source_fields_for(row):
            def as_text(value):
                return ", ".join(str(i) for i in value if i) if isinstance(value, list) else str(value)
            return {key: as_text(row[key]) for key in _WANTED if row.get(key)}

from linkedin_scraper.db import apply_migrations, connect  # noqa: E402
from linkedin_scraper.discovery.index import (  # noqa: E402
    _COLUMNS,
    _FROM,
    CompanyRecord,
    DiscoveryIndex,
    PersonRecord,
)
from linkedin_scraper.discovery.query import parse_filters  # noqa: E402
from linkedin_scraper.discovery.rows import row_for  # noqa: E402

COMPANIES = {
    "acme": ["Gold Mining", "Exploration", "Mining Services"],
    "beans": ["Coffee Roasters", "E-Commerce", "Specialty Coffee"],
    "roast": ["Coffee", "Roasting"],  # two tags: "coffee roasting" must not match
    "shop": ["e-commerce logistics", "Last-Mile Delivery"],
    "bare": [],
}
INDUSTRIES = {"beans": "Food & Beverages", "roast": "Leisure, Travel & Tourism", "bare": "Mining"}

PEOPLE = [
    # (handle, company, job title, headline, state, country)
    ("a1", "acme", "Co-Founder & CEO", None, None, "Zimbabwe"),
    ("a2", "acme", "Head of Procurement", None, "Harare Province", "Zimbabwe"),
    ("a3", "acme", "Procurement Head", None, "harare province", "Zimbabwe"),
    ("a4", "acme", "Senior Mining Engineer", None, "Bulawayo Province", "Zimbabwe"),
    ("a5", "acme", "C.E.O", None, None, "South Africa"),
    ("a6", "acme", "Engineer", "--", None, "Zimbabwe"),
    ("b1", "beans", "Head Roaster", None, "California", "United States"),
    ("b2", "beans", "E-Commerce Manager", None, None, "United States"),
    ("b3", "beans", "Managing Director", None, "New York", "United States"),
    ("b4", "beans", "Vice President of Sales", None, None, "Côte d'Ivoire"),
    ("r1", "roast", "Roasting Manager", None, None, "Zimbabwe"),
    ("r2", "roast", "Coffee Buyer", None, "Harare Province", "Zimbabwe"),
    ("s1", "shop", "Ecommerce Lead", None, None, "South Africa"),
    ("s2", "shop", "Operations Intern", None, "Gauteng", "South Africa"),
    ("n1", "bare", "Owner", None, None, "Zimbabwe"),
    ("n2", "bare", None, "Building things", None, None),
    ("n3", "bare", "Chief Financial Officer", None, None, None),
]

TITLES = ["", "ceo", "cofounder", "co-founder", "head procurement", "procurement head",
          "engineer", "senior engineer", "manager", "e commerce", "ecommerce", "of the",
          "roaster", "managing director"]
TAGS = ["", "mining", "gold mining", "mining gold", "coffee roasters", "roasters coffee",
        "coffee roasting", "e commerce", "ecommerce", "coffee", "the",
        "food beverages", "travel & tourism", "leisure travel"]
PLACES = ["", "Zimbabwe", "Harare Province, Zimbabwe", "California, United States",
          "United States", "South Africa", "Gauteng, South Africa", "Côte d'Ivoire"]
SENIORITIES = ["", "c_suite", "founder", "head", "manager", "senior", "vp", "owner", "intern"]


@pytest.fixture(scope="module")
def seeded():
    with connect(DSN) as conn:
        conn.execute(
            "DROP TABLE IF EXISTS discovery_people, discovery_companies, site_creation_shortlist, "
            "audit_shortlist, businesses, schema_migrations"
        )
        apply_migrations(conn)
        index = DiscoveryIndex(conn, clock=lambda: datetime(2026, 12, 21, tzinfo=timezone.utc))
        for slug, tags in COMPANIES.items():
            index.upsert_company(CompanyRecord(
                linkedin_url=f"https://www.linkedin.com/company/{slug}", slug=slug, source="url",
                name=slug.title(), tags=tags, industry=INDUSTRIES.get(slug), employees_min=11, employees_max=50,
            ))
        for handle, company, title, headline, state, country in PEOPLE:
            index.upsert_person(PersonRecord(
                profile_url=f"https://www.linkedin.com/in/{handle}",
                company_url=f"https://www.linkedin.com/company/{company}",
                headline=headline or title, job_title=title, title_source="profile" if title else None,
                state=state, country=country, location_source="profile" if country else None,
                from_profile=True,
            ))
        everyone = [row_for(r) for r in conn.execute(f"SELECT {_COLUMNS} FROM {_FROM}").fetchall()]
        yield index, everyone


def _searches():
    for title, tag, place, seniority in itertools.product(TITLES, TAGS, PLACES, SENIORITIES):
        terms = Terms.written(title=title, tag=tag, place=place, seniority=seniority)
        if terms.is_legal:
            yield terms


def test_every_search_matches_the_forks_matcher(seeded):
    index, everyone = seeded
    checked = 0
    for terms in _searches():
        filters = terms.to_filters(headcount=(1, 10000))
        rows, count = index.search(parse_filters(filters))
        ours = sorted(row["contact_linkedin_profile_url"] for row in rows)
        theirs = sorted(
            row["contact_linkedin_profile_url"] for row in everyone
            if is_live_profile(row) and terms.matches(source_fields_for(row))
        )
        assert ours == theirs, f"{filters}: index {ours} vs fork {theirs}"
        assert count == len(theirs), filters
        checked += 1
    assert checked > 1000


def test_the_corpus_exercises_every_field(seeded):
    """Guard against a corpus where everything trivially matches nothing."""
    index, everyone = seeded
    for filters in (
        Terms.written(title="head procurement").to_filters(),
        Terms.written(title="manager", tag="e commerce").to_filters(),
        Terms.written(seniority="head", place="Harare Province, Zimbabwe").to_filters(),
    ):
        assert index.search(parse_filters(filters))[1] > 0, filters
