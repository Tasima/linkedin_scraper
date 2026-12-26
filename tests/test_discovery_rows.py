"""Lead Finder rows and the helpers that fill them (no icu4py needed: any Python)."""

import pytest

from linkedin_scraper.discovery.rows import (
    COLUMN_LIMIT,
    LeadFinderRow,
    clip,
    company_url_and_slug,
    domain_of,
    is_member_id,
    normalize_profile_url,
    parse_location,
    size_band,
    search_tags,
    tags_from_specialties,
    title_from_headline,
    row_for,
)
from linkedin_scraper.discovery.vocab import (
    COUNTRIES,
    SENIORITIES,
    as_place,
    country_name,
    linkedin_country,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.linkedin.com/in/jane-doe/", "https://www.linkedin.com/in/jane-doe"),
        ("https://linkedin.com/in/jane-doe?trk=people", "https://www.linkedin.com/in/jane-doe"),
        ("HTTPS://WWW.LINKEDIN.COM/in/jane-doe#about", "https://www.linkedin.com/in/jane-doe"),
        ("https://zw.linkedin.com/in/jane-doe/details/experience/", "https://www.linkedin.com/in/jane-doe"),
        ("www.linkedin.com/in/jane-doe", "https://www.linkedin.com/in/jane-doe"),
        ("/in/jane-doe/", "https://www.linkedin.com/in/jane-doe"),
        # One encoding whatever LinkedIn served: decoded, then encoded once.
        ("https://www.linkedin.com/in/tatenda-mupf%C3%BAmira/", "https://www.linkedin.com/in/tatenda-mupf%C3%BAmira"),
        ("https://www.linkedin.com/in/tatenda-mupfúmira", "https://www.linkedin.com/in/tatenda-mupf%C3%BAmira"),
        ("https://www.linkedin.com/company/acme/", None),
        ("https://evil.example/in/jane-doe", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_profile_url(url, expected):
    assert normalize_profile_url(url) == expected


def test_member_id_urls_are_recognised():
    assert is_member_id("https://www.linkedin.com/in/ACoAABcdEfG123")
    assert not is_member_id("https://www.linkedin.com/in/acoa-smith")
    assert not is_member_id(None)


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.linkedin.com/company/WashUp-Zimbabwe/", ("https://www.linkedin.com/company/washup-zimbabwe", "washup-zimbabwe")),
        ("linkedin.com/company/acme/about/", ("https://www.linkedin.com/company/acme", "acme")),
        ("https://www.linkedin.com/in/jane-doe", None),
        (None, None),
    ],
)
def test_company_url_and_slug(url, expected):
    assert company_url_and_slug(url) == expected


def test_clip_trims_and_cuts():
    assert clip("  Head   of Ops  ") == "Head of Ops"
    assert clip("   ") is None
    assert clip(None) is None
    assert len(clip("x" * 500)) == COLUMN_LIMIT


@pytest.mark.parametrize(
    "headline,title",
    [
        ("Head of Operations at Acme | Mentor", "Head of Operations"),
        ("Procurement Manager @ Zimplats", "Procurement Manager"),
        ("Software Engineer · Python · Go", "Software Engineer"),
        ("Director • Board member", "Director"),
        ("Chief Executive Officer", "Chief Executive Officer"),
        ("Data at Acme", "Data"),
        ("", None),
        (None, None),
    ],
)
def test_title_from_headline(headline, title):
    assert title_from_headline(headline) == title


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Harare, Harare Province, Zimbabwe", ("Harare Province", "Zimbabwe")),
        ("Harare, Zimbabwe", (None, "Zimbabwe")),  # two parts: the first may be a city
        ("Zimbabwe", (None, "Zimbabwe")),
        ("Istanbul, Türkiye", (None, "Turkey")),  # LinkedIn's spelling, mapped to the list
        ("San Francisco, California, United States", ("California", "United States")),
        ("Greater Harare Area", (None, None)),  # not a listed country
        ("", (None, None)),
        (None, (None, None)),
    ],
)
def test_parse_location(text, expected):
    assert parse_location(text) == expected


@pytest.mark.parametrize(
    "website,domain",
    [
        ("https://www.acme.co.zw/about", "acme.co.zw"),
        ("www.acme.co.zw", "acme.co.zw"),
        ("http://ACME.com.", "acme.com"),
        ("https://www.facebook.com/acmezw", None),
        ("https://m.facebook.com/acmezw", None),
        ("https://linktr.ee/acme", None),
        ("https://wa.me/263771234567", None),
        ("localhost", None),
        ("", None),
        (None, None),
    ],
)
def test_domain_of(website, domain):
    assert domain_of(website) == domain


@pytest.mark.parametrize(
    "text,band",
    [
        ("51-200 employees", (51, 200)),
        ("11-50", (11, 50)),
        ("1,001-5,000 employees", (1001, 5000)),
        ("10,001+ employees", (10001, None)),
        ("1 employee", (1, 1)),
        ("Self-employed", (None, None)),
        ("", (None, None)),
        (None, (None, None)),
    ],
)
def test_size_band(text, band):
    assert size_band(text) == band


def test_tags_from_specialties_never_hold_a_comma():
    tags = tags_from_specialties("Mining, Exploration, and Gold Processing, mining, & Logistics")
    assert tags == ["Mining", "Exploration", "Gold Processing", "Logistics"]
    assert all("," not in tag for tag in tags)
    assert tags_from_specialties(None) == []


@pytest.mark.parametrize("specialties, industry, tags", [
    (["Asset Finance"], "Banking", ["Asset Finance", "Banking"]),
    ([], "Leisure, Travel & Tourism", ["Leisure", "Travel & Tourism"]),  # no tag holds a comma
    (["banking", "Loans"], "Banking", ["banking", "Loans"]),  # the firm's own spelling stays
    (["Loans"], None, ["Loans"]),
    (None, "", []),
])
def test_search_tags_are_the_specialties_then_the_industry(specialties, industry, tags):
    assert search_tags(specialties, industry) == tags


def test_vocab_matches_the_fork():
    assert len(COUNTRIES) == 207
    assert len(SENIORITIES) == 12
    assert country_name("cote d'ivoire") == "Côte d'Ivoire"
    assert linkedin_country("Hong Kong SAR") == "Hong Kong"
    assert linkedin_country("Narnia") is None
    assert as_place("bosnia and herzegovina") == "Bosnia and Herzegovina"
    assert as_place("isle of man") == "Isle of Man"


# Appendix C of the fork's discovery-data-shape.md, with this source's spellings:
# the list's country, a lowercase seniority, and no contact_industry (LinkedIn
# profiles no longer show one).
APPENDIX_C_RECORD = {
    "profile_url": "https://www.linkedin.com/in/jane-doe",
    "full_name": "Jane Doe",
    "headline": "Head of Ops at Acme",
    "job_title": "Head of Operations",
    "seniority": "head",
    "state": "California",
    "country": "United States",
    "company_name": "Acme",
    "company_domain": "acme.com",
    "company_industry": "Software",
    "company_tags": ["social", "metaverse"],
    "employees_min": 11,
    "employees_max": 50,
    "company_linkedin_url": "https://www.linkedin.com/company/acme",
    "company_description": None,
    "hq_city": None,
    "hq_country": None,
}


def test_row_for_reproduces_appendix_c():
    assert row_for(APPENDIX_C_RECORD) == {
        "contact_linkedin_profile_url": "https://www.linkedin.com/in/jane-doe",
        "contact_full_name": "Jane Doe",
        "contact_headline": "Head of Ops at Acme",
        "contact_job_title": "Head of Operations",
        "contact_seniority": "head",
        "contact_location_state": "California",
        "contact_location_country": "United States",
        "company_name": "Acme",
        "company_domain": "acme.com",
        "company_industry": "Software",
        "company_keywords": ["social", "metaverse", "Software"],
        "company_employees_range_start": 11,
        "company_employees_range_end": 50,
        "company_linkedin_url": "https://www.linkedin.com/company/acme",
    }


def test_row_for_leaves_missing_values_out():
    row = row_for({"profile_url": "https://www.linkedin.com/in/x", "headline": "Engineer", "company_tags": []})
    assert row == {"contact_linkedin_profile_url": "https://www.linkedin.com/in/x", "contact_headline": "Engineer"}
    assert "N/A" not in str(row)


def test_row_schema_names_every_lead_finder_field():
    properties = LeadFinderRow.model_json_schema()["properties"]
    for name in (
        "contact_linkedin_profile_url", "contact_headline", "contact_job_title",
        "contact_seniority", "contact_location_state", "contact_location_country",
        "company_name", "company_domain", "company_industry", "company_keywords",
        "company_employees_range_start", "company_employees_range_end",
    ):
        assert name in properties
