"""Request parsing, seniority rules, analyzers and the index's SQL (no database)."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("icu4py")

from linkedin_scraper.discovery import analyzers  # noqa: E402
from linkedin_scraper.discovery.index import (  # noqa: E402
    ANALYZER_VERSION,
    DiscoveryIndex,
    PersonRecord,
    analyze_person,
    build_where,
    merge_person,
    tag_phrases,
)
from linkedin_scraper.discovery.query import (  # noqa: E402
    Query,
    RequestRefused,
    parse_filters,
    parse_request,
)
from linkedin_scraper.discovery.seniority import seniority_for  # noqa: E402

pytestmark = pytest.mark.unit

# The fork's §3.1 body, exactly as walk._fire_all sends it.
FORK_BODY = {
    "filters": {
        "company_headcount_min": 1,
        "company_headcount_max": 50,
        "lead_job_title": {"include": ["head procurement"], "exact_match": False},
        "company_keywords": {"include": ["coffee roasting"], "exact_match": False},
        "lead_location": {"include": ["California, United States"]},
        "lead_seniority": {"include": ["director"]},
    },
    "limit": 200,
    "offset": 0,
}


# -- the request ----------------------------------------------------------------


def test_parses_the_forks_body():
    query = parse_request(FORK_BODY)
    assert query.title == frozenset({"head", "procurement"})
    assert query.tag == ("coffee", "roasting")
    assert (query.state, query.country) == ("california", "United States")
    assert query.seniority == "director"
    assert query.headcount == (1, 50)
    assert (query.limit, query.offset) == (200, 0)
    assert not query.matches_nobody


def _body(**filters):
    return {"filters": filters, "limit": 200, "offset": 0}


@pytest.mark.parametrize(
    "body,reason",
    [
        ([], "JSON object"),
        ({"filters": {}, "limit": 200}, "missing body key"),
        ({"filters": {}, "limit": 200, "offset": 0, "max_leads": 5}, "unknown body key"),
        ({"filters": {}, "limit": 250, "offset": 0}, "limit must be 1 to 200"),
        ({"filters": {}, "limit": True, "offset": 0}, "limit must be an integer"),
        ({"filters": {}, "limit": 200, "offset": -200}, "offset must be 0 or more"),
        (_body(lead_industry={"include": ["Mining"]}), "unknown filter key"),
        (_body(lead_job_title={"include": ["ceo", "cto"]}), "exactly one value"),
        (_body(lead_job_title={"include": []}), "exactly one value"),
        (_body(lead_job_title={"include": ["  "]}), "non-blank"),
        (_body(lead_job_title={"include": ["ceo"], "exact_match": True}), "exact_match must be false"),
        (_body(lead_location={"include": ["Zimbabwe"], "exact_match": False}), "unknown field"),
        (_body(lead_location={"include": ["California"]}), "not a listed country"),
        (_body(lead_location={"include": ["Harare, Zimbabwee"]}), "closest: Zimbabwe"),
        (_body(lead_seniority={"include": ["boss"]}), "unknown lead_seniority"),
        (_body(company_linkedin_url={"include": ["https://acme.com"]}), "LinkedIn company URL"),
        (_body(company_headcount_min=0), "band of 1 or more"),
        (_body(company_headcount_min=50, company_headcount_max=10), "band of 1 or more"),
        (_body(company_headcount_max="50"), "must be an integer"),
    ],
)
def test_refuses_what_it_cannot_search(body, reason):
    with pytest.raises(RequestRefused, match=reason):
        parse_request(body)


def test_place_and_seniority_are_case_insensitive():
    query = parse_filters({
        "lead_location": {"include": ["harare, ZIMBABWE"]},
        "lead_seniority": {"include": [" C_Suite "]},
    })
    assert (query.state, query.country, query.seniority) == ("harare", "Zimbabwe", "c_suite")


def test_company_url_forms_name_one_slug():
    for url in (
        "https://www.linkedin.com/company/WashUp-Zimbabwe/",
        "linkedin.com/company/washup-zimbabwe",
        "https://zw.linkedin.com/company/washup-zimbabwe/about/",
    ):
        query = parse_filters({"company_linkedin_url": {"include": [url]}})
        assert query.company_slug == "washup-zimbabwe"


def test_stopword_title_matches_nobody():
    assert parse_filters({"lead_job_title": {"include": ["the of and"]}}).matches_nobody


def test_headcount_min_defaults_to_one():
    assert parse_filters({"company_headcount_max": 10}).headcount == (1, 10)
    assert parse_filters({"company_headcount_min": 11}).headcount == (11, None)


# -- the analyzers (the fork's measured probe table) -------------------------------


def test_title_hyphen_joined_form_matches():
    row = analyzers.title_words("Co-Founder & CEO")
    for written in ("co-founder", "co founder", "cofounder"):
        assert analyzers.query_title_words(written) <= row


def test_title_words_any_order_stopwords_dropped():
    row = analyzers.title_words("Procurement Head")
    for written in ("head of procurement", "head the procurement", "procurement head"):
        assert analyzers.query_title_words(written) <= row


def test_tag_hyphen_only_splits():
    tag = analyzers.phrase_words("E-Commerce Solutions")
    assert analyzers.holds_phrase(tag, analyzers.phrase_words("e commerce"))
    assert not analyzers.holds_phrase(tag, analyzers.phrase_words("ecommerce"))


def test_tag_phrase_is_ordered_and_adjacent():
    tag = analyzers.phrase_words("Coffee Roasters")
    assert analyzers.holds_phrase(tag, analyzers.phrase_words("coffee roasters"))
    assert not analyzers.holds_phrase(tag, analyzers.phrase_words("roasters coffee"))
    assert not analyzers.holds_phrase(tag, analyzers.phrase_words("roaster"))  # no stemming


def test_dots_join_words():
    assert analyzers.query_title_words("c.e.o") == analyzers.query_title_words("ceo")


# -- seniority ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "title,seniority",
    [
        ("Owner", "owner"),
        ("Sole Proprietor", "owner"),
        ("Founder", "founder"),
        ("Co-Founder & CEO", "founder"),
        ("Chief Executive Officer", "c_suite"),
        ("CFO", "c_suite"),
        ("President", "c_suite"),
        ("Managing Director", "c_suite"),
        ("Partner", "partner"),
        ("Vice President Sales", "vp"),
        ("SVP Engineering", "vp"),
        ("Head of Procurement", "head"),
        ("Finance Director", "director"),
        ("Operations Manager", "manager"),
        ("Senior Accountant", "senior"),
        ("Lead Engineer", "senior"),
        ("Graduate Trainee", "entry"),
        ("Junior Developer", "entry"),
        ("Industrial Attachee", "intern"),
        ("Software Engineering Intern", "intern"),
        ("Assistant Accountant", None),
        ("", None),
        (None, None),
    ],
)
def test_seniority_rules(title, seniority):
    assert seniority_for(title) == seniority


# -- analyzed columns and merging ----------------------------------------------------


def test_analyze_person():
    analyzed = analyze_person({"job_title": "Head of Procurement", "headline": "Head of Procurement at X", "state": " Harare "})
    assert analyzed["title_words"] == ["head", "procurement"]
    assert analyzed["seniority"] == "head"
    assert analyzed["live"] is True
    assert analyzed["state_key"] == "harare"
    assert analyzed["analyzer_version"] == ANALYZER_VERSION
    assert analyze_person({"headline": "---"})["live"] is False


def test_tag_phrases():
    assert tag_phrases(["Gold Mining", "E-Commerce", "the"]) == ["gold mining", "e commerce", "the"]


NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
ACME = "https://www.linkedin.com/company/acme"
OTHER = "https://www.linkedin.com/company/other"
URL = "https://www.linkedin.com/in/jane-doe"


def _card(**values):
    base = dict(profile_url=URL, company_url=ACME, full_name="Jane Doe", headline="Ops Lead at Acme",
                job_title="Ops Lead", title_source="headline", country="Zimbabwe", location_source="company")
    base.update(values)
    return PersonRecord(**base)


def test_first_card_is_stored_as_guesses():
    merged = merge_person(None, _card(), NOW)
    assert merged["job_title"] == "Ops Lead" and merged["title_source"] == "headline"
    assert merged["country"] == "Zimbabwe" and merged["location_source"] == "company"
    assert merged["profile_scraped_at"] is None and merged["seen_at"] == NOW


def test_profile_beats_card_and_card_does_not_undo_profile():
    first = merge_person(None, _card(), NOW)
    profile = PersonRecord(profile_url=URL, headline="Head of Operations | Acme", job_title="Head of Operations",
                           title_source="profile", location_raw="Bulawayo, Bulawayo Province, Zimbabwe",
                           state="Bulawayo Province", country="Zimbabwe", location_source="profile",
                           from_profile=True)
    later = NOW + timedelta(days=1)
    visited = merge_person(first, profile, later)
    assert visited["job_title"] == "Head of Operations" and visited["title_source"] == "profile"
    assert visited["state"] == "Bulawayo Province" and visited["location_source"] == "profile"
    assert visited["headline"] == "Head of Operations | Acme"
    assert visited["company_url"] == ACME  # a profile visit keeps the employer
    assert visited["profile_scraped_at"] == later
    assert visited["seen_at"] == NOW  # a visit is not a sighting on a People tab

    again = merge_person(visited, _card(), later + timedelta(days=1))
    assert again["job_title"] == "Head of Operations"
    assert again["state"] == "Bulawayo Province"
    assert again["headline"] == "Head of Operations | Acme"
    assert again["profile_scraped_at"] == later


def test_card_at_another_company_drops_the_stale_visit():
    visited = merge_person(None, _card(), NOW)
    visited.update(job_title="Head of Operations", title_source="profile", profile_scraped_at=NOW,
                   state="Harare", location_source="profile")
    moved = merge_person(visited, _card(company_url=OTHER, headline="CFO at Other", job_title="CFO"), NOW)
    assert moved["company_url"] == OTHER
    assert moved["job_title"] == "CFO" and moved["title_source"] == "headline"
    assert moved["state"] is None and moved["location_source"] == "company"
    assert moved["profile_scraped_at"] is None  # queued for a new visit


def test_profile_without_country_keeps_the_companys():
    first = merge_person(None, _card(), NOW)
    profile = PersonRecord(profile_url=URL, headline="Ops", location_raw="Greater Harare Area", from_profile=True)
    visited = merge_person(first, profile, NOW)
    assert visited["country"] == "Zimbabwe" and visited["location_source"] == "company"
    assert visited["location_raw"] == "Greater Harare Area"


# -- SQL ----------------------------------------------------------------------------


def test_where_for_the_forks_body():
    where, params = build_where(parse_request(FORK_BODY))
    assert where.startswith("p.live")
    assert "p.title_words @> %s::text[]" in where
    assert "unnest(c.tag_phrases)" in where
    assert "p.state_key IS NULL OR p.state_key = '' OR p.state_key = %s" in where
    assert params == [
        ["head", "procurement"], " coffee roasting ", "United States", "california",
        "director", 2147483647, 1, 50,
    ]


def test_where_with_no_filters_is_live_rows():
    assert build_where(Query()) == ("p.live", [])


def test_where_company_and_open_band():
    query = parse_filters({"company_linkedin_url": {"include": ["https://www.linkedin.com/company/acme"]},
                           "company_headcount_min": 11})
    where, params = build_where(query)
    assert "c.slug = %s" in where and "c.employees_min <= %s" not in where
    assert params == ["acme", 2147483647, 11]


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)


class ScriptedConn:
    """Answers each execute with the first scripted result whose key is in the SQL."""

    def __init__(self, script):
        self.script = script
        self.calls = []

    def execute(self, sql, params=()):
        self.calls.append((sql, list(params)))
        for key, rows in self.script:
            if key in sql:
                return _Result(rows)
        return _Result([])

    @contextmanager
    def transaction(self):
        yield


def test_search_returns_rows_and_count():
    record = {"profile_url": URL, "headline": "Head of Ops at Acme", "job_title": "Head of Operations",
              "country": "Zimbabwe", "company_tags": ["mining"]}
    conn = ScriptedConn([("count(*)", [{"n": 412}]), ("ORDER BY p.profile_url", [record])])
    rows, count = DiscoveryIndex(conn).search(parse_filters({"lead_location": {"include": ["Zimbabwe"]}}, limit=1, offset=200))
    assert count == 412
    assert rows == [{"contact_linkedin_profile_url": URL, "contact_headline": "Head of Ops at Acme",
                     "contact_job_title": "Head of Operations", "contact_location_country": "Zimbabwe",
                     "company_keywords": ["mining"]}]
    page_sql, page_params = conn.calls[-1]
    assert page_params[-2:] == [1, 200]


def test_search_refuses_a_company_not_indexed():
    conn = ScriptedConn([("FROM discovery_companies WHERE slug", [])])
    with pytest.raises(RequestRefused, match="company not in the index: ghost"):
        DiscoveryIndex(conn).search(parse_filters({"company_linkedin_url": {"include": ["linkedin.com/company/ghost"]}}))


def test_search_for_nobody_skips_the_database():
    conn = ScriptedConn([])
    assert DiscoveryIndex(conn).search(parse_filters({"lead_job_title": {"include": ["of the"]}})) == ([], 0)
    assert conn.calls == []
