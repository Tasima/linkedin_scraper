"""Filling the index: company pages and People tabs, then profile visits (fakes only)."""

from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

pytest.importorskip("icu4py")

from linkedin_scraper.core.exceptions import (  # noqa: E402
    AuthenticationError,
    ProfileNotFoundError,
    RateLimitError,
    ScrapingError,
)
from linkedin_scraper.discovery.index import analyze_person, merge_person  # noqa: E402
from linkedin_scraper.discovery.ingest import (  # noqa: E402
    CompanyTarget,
    card_person,
    company_country,
    company_record,
    index_companies,
    same_company,
    scrape_profiles,
    targets_from_search,
    title_at_company,
)
from linkedin_scraper.models import Business, Company, CompanySearchResult, Employee  # noqa: E402
from linkedin_scraper.models.person import Experience, Person  # noqa: E402

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


class MemoryIndex:
    """DiscoveryIndex's interface over dicts, with the real merge and analysis."""

    def __init__(self):
        self.companies = {}
        self.people = {}
        self.retired = []
        self.conn = self

    @contextmanager
    def transaction(self):
        yield

    def company_scraped(self, slug):
        return any(c.slug == slug for c in self.companies.values())

    def upsert_company(self, record):
        self.companies[record.linkedin_url] = record

    def retire_company(self, old_url, new_url):
        if old_url != new_url:
            self.retired.append((old_url, new_url))

    def upsert_person(self, record):
        existing = self.people.get(record.profile_url)
        values = merge_person(existing, record, NOW)
        values.update(analyze_person(values))
        self.people[record.profile_url] = values
        return existing is None

    def unprofiled(self, limit, country=None):
        waiting = [
            {"profile_url": url, "company_url": p["company_url"],
             "company_name": getattr(self.companies.get(p["company_url"]), "name", None)}
            for url, p in sorted(self.people.items())
            if p["profile_scraped_at"] is None and (not country or p["country"] == country)
        ]
        return waiting[:limit]

    def delete_person(self, url):
        self.people.pop(url, None)

    def rekey_person(self, old, new):
        self.people[new] = {**self.people.pop(old), "profile_url": new}


async def no_sleep(seconds):
    return None


def _company(slug, **values):
    base = dict(
        linkedin_url=f"https://www.linkedin.com/company/{slug}/",
        name=slug.title(),
        industry="Mining",
        company_size="51-200 employees",
        headquarters="Harare, Harare",
        website=f"https://www.{slug}.co.zw",
        specialties="Gold Mining, Exploration, and Processing",
        employees=[
            Employee(name="Jane Doe", designation="Head of Procurement at X | Mentor",
                     linkedin_url="https://www.linkedin.com/in/jane-doe/"),
            Employee(name="LinkedIn Member", designation="Engineer",
                     linkedin_url="https://www.linkedin.com/in/ACoAABcdEf/"),
            Employee(name="Sam Moyo", designation="--",
                     linkedin_url="https://www.linkedin.com/in/sam-moyo"),
        ],
    )
    base.update(values)
    return Company(**base)


# -- pure pieces ---------------------------------------------------------------------


def test_company_country_precedence():
    hq_named = _company("acme", headquarters="Johannesburg, Gauteng, South Africa")
    from_business = CompanyTarget(linkedin_url="x", source="businesses", country="zimbabwe")
    assert company_country(hq_named, from_business, "Zambia") == "Zimbabwe"
    bare = CompanyTarget(linkedin_url="x", source="search")
    assert company_country(hq_named, bare, "Zimbabwe") == "South Africa"  # HQ beats --country
    assert company_country(_company("acme", headquarters="Harare, Harare"), bare, "Zimbabwe") == "Zimbabwe"
    assert company_country(_company("acme", headquarters=None), bare, None) is None


def test_company_record_maps_the_page():
    record = company_record(_company("acme"), CompanyTarget(linkedin_url="x", source="businesses",
                                                             business_id="acme", country="zimbabwe", city="harare"))
    assert record.linkedin_url == "https://www.linkedin.com/company/acme"
    assert record.slug == "acme"
    assert (record.employees_min, record.employees_max) == (51, 200)
    assert record.domain == "acme.co.zw"
    assert record.tags == ["Gold Mining", "Exploration", "Processing"]
    assert (record.hq_city, record.hq_country) == ("harare", "Zimbabwe")


def test_card_person_skips_member_ids_and_guesses_from_the_headline():
    record = company_record(_company("acme"), CompanyTarget(linkedin_url="x", source="url"), "Zimbabwe")
    jane, member, _ = _company("acme").employees
    person = card_person(jane, record)
    assert person.profile_url == "https://www.linkedin.com/in/jane-doe"
    assert person.job_title == "Head of Procurement" and person.title_source == "headline"
    assert person.country == "Zimbabwe" and person.location_source == "company"
    assert card_person(member, record) is None


def test_targets_from_search_link_known_businesses():
    known = Business(id="acme", linkedin_url="https://www.linkedin.com/company/acme/", country="zimbabwe", city="harare")
    results = [CompanySearchResult(linkedin_url="https://www.linkedin.com/company/Acme/"),
               CompanySearchResult(linkedin_url="https://www.linkedin.com/company/newco/")]
    targets = targets_from_search(results, {"acme": known}.get, source_detail="discovery index keywords=gold")
    assert [(t.business_id, t.country) for t in targets] == [("acme", "zimbabwe"), (None, None)]
    assert all(t.source == "search" for t in targets)


@pytest.mark.parametrize(
    "a,b,same",
    [
        ("Zimplats Holdings Ltd", "Zimplats", True),
        ("ACME (Pvt) Ltd", "Acme Private Limited", True),
        ("Econet Wireless Zimbabwe", "Econet Wireless", True),
        ("Delta Corporation", "Delta Beverages", True),  # a one-word name inside a longer one
        ("Delta Beverages", "Delta Airlines", False),
        ("Ltd", "Acme", False),
        (None, "Acme", False),
    ],
)
def test_same_company(a, b, same):
    assert same_company(a, b) is same


def test_title_at_company_ignores_side_roles():
    experiences = [
        Experience(position_title="Founder", institution_name="Side Project"),
        Experience(position_title="Procurement Manager", institution_name="Acme (Pvt) Ltd"),
    ]
    assert title_at_company(experiences, "Acme") == "Procurement Manager"
    assert title_at_company(experiences, "Other") is None


def test_title_at_company_prefers_the_company_link():
    acme = "https://www.linkedin.com/company/acme"
    experiences = [
        # Same name, another company's page: never taken for Acme.
        Experience(position_title="Driver", institution_name="Acme",
                   linkedin_url="https://www.linkedin.com/company/acme-logistics/"),
        Experience(position_title="Buyer", institution_name="ACME Holdings",
                   linkedin_url="https://www.linkedin.com/company/acme/"),
    ]
    assert title_at_company(experiences, "Acme", acme) == "Buyer"
    by_id = [Experience(position_title="Clerk", institution_name="Acme",
                        linkedin_url="https://www.linkedin.com/company/1234567/")]
    assert title_at_company(by_id, "Acme", acme) == "Clerk"  # a numeric id falls back to the name
    elsewhere = [Experience(position_title="Driver", institution_name="Acme",
                            linkedin_url="https://www.linkedin.com/company/acme-logistics/")]
    assert title_at_company(elsewhere, "Acme", acme) is None


# -- index_companies -----------------------------------------------------------------


async def test_index_companies_stores_companies_and_cards():
    index = MemoryIndex()
    scraped = []

    async def scrape(url, employee_limit=0):
        scraped.append((url, employee_limit))
        return _company(url.rstrip("/").rsplit("/", 1)[-1])

    targets = [CompanyTarget(linkedin_url="https://www.linkedin.com/company/acme/", source="url"),
               CompanyTarget(linkedin_url="https://www.linkedin.com/company/beta", source="url")]
    report = await index_companies(index, targets, scrape, employee_limit=25,
                                   fallback_country="Zimbabwe", sleep=no_sleep)
    assert report.companies == 2
    assert report.people_added == 2 and report.people_updated == 2  # Jane and Sam, seen twice
    assert report.skipped_member_ids == 2
    assert scraped[0] == ("https://www.linkedin.com/company/acme/", 25)
    jane = index.people["https://www.linkedin.com/in/jane-doe"]
    assert jane["seniority"] == "head" and jane["country"] == "Zimbabwe" and jane["live"]
    assert index.people["https://www.linkedin.com/in/sam-moyo"]["live"] is False  # "--" headline


async def test_index_companies_skips_indexed_unless_recheck():
    index = MemoryIndex()

    async def scrape(url, employee_limit=0):
        return _company("acme")

    target = [CompanyTarget(linkedin_url="https://www.linkedin.com/company/acme", source="url")]
    await index_companies(index, target, scrape, sleep=no_sleep)
    again = await index_companies(index, target, scrape, sleep=no_sleep)
    assert again.skipped_indexed == 1 and again.companies == 0
    forced = await index_companies(index, target, scrape, recheck=True, sleep=no_sleep)
    assert forced.companies == 1


async def test_index_companies_follows_a_moved_page():
    index = MemoryIndex()

    async def scrape(url, employee_limit=0):
        return _company("acme-new")  # the scraper reports the page it landed on

    target = [CompanyTarget(linkedin_url="https://www.linkedin.com/company/acme-old", source="url")]
    await index_companies(index, target, scrape, sleep=no_sleep)
    assert list(index.companies) == ["https://www.linkedin.com/company/acme-new"]
    assert index.retired == [("https://www.linkedin.com/company/acme-old", "https://www.linkedin.com/company/acme-new")]


@pytest.mark.parametrize("error", [RateLimitError("slow down"), AuthenticationError("expired")])
async def test_index_companies_stops_and_keeps_what_was_saved(error):
    index = MemoryIndex()
    calls = []

    async def scrape(url, employee_limit=0):
        calls.append(url)
        if len(calls) == 2:
            raise error
        return _company("acme")

    targets = [CompanyTarget(linkedin_url=f"https://www.linkedin.com/company/c{i}", source="url") for i in range(3)]
    report = await index_companies(index, targets, scrape, sleep=no_sleep)
    assert report.companies == 1 and len(calls) == 2
    assert report.stopped_reason.startswith(type(error).__name__)


async def test_index_companies_lists_failures_and_carries_on():
    index = MemoryIndex()

    async def scrape(url, employee_limit=0):
        if "gone" in url:
            raise ScrapingError("Company page not found")
        return _company("acme")

    targets = [CompanyTarget(linkedin_url="https://www.linkedin.com/company/gone", source="url"),
               CompanyTarget(linkedin_url="https://www.linkedin.com/company/acme", source="url"),
               CompanyTarget(linkedin_url="https://www.linkedin.com/in/not-a-company", source="url")]
    report = await index_companies(index, targets, scrape, sleep=no_sleep)
    assert report.companies == 1
    assert report.failed == ["https://www.linkedin.com/company/gone", "https://www.linkedin.com/in/not-a-company"]


# -- scrape_profiles -----------------------------------------------------------------


async def _indexed():
    index = MemoryIndex()

    async def scrape(url, employee_limit=0):
        return _company("acme", name="Acme (Pvt) Ltd")

    await index_companies(index, [CompanyTarget(linkedin_url="https://www.linkedin.com/company/acme", source="url")],
                          scrape, fallback_country="Zimbabwe", sleep=no_sleep)
    return index


async def test_profiles_replace_guesses():
    index = await _indexed()

    async def summary(url):
        return Person(
            linkedin_url=url + "/", name="Jane Doe", headline="Procurement lead | Acme",
            location="Bulawayo, Bulawayo Province, Zimbabwe",
            experiences=[Experience(position_title="Founder", institution_name="Side Hustle"),
                         Experience(position_title="Procurement Manager", institution_name="Acme")],
        )

    report = await scrape_profiles(index, summary, limit=1, sleep=no_sleep)
    assert report.visited == 1 and report.titles_from_profile == 1 and report.places_from_profile == 1
    jane = index.people["https://www.linkedin.com/in/jane-doe"]
    assert jane["job_title"] == "Procurement Manager" and jane["title_source"] == "profile"
    assert jane["seniority"] == "manager"
    assert jane["state"] == "Bulawayo Province" and jane["location_source"] == "profile"
    assert jane["headline"] == "Procurement lead | Acme"
    assert jane["profile_scraped_at"] == NOW


async def test_profiles_rekey_remove_and_stop():
    index = await _indexed()
    seen = []

    async def summary(url):
        seen.append(url)
        if url.endswith("jane-doe"):
            return Person(linkedin_url="https://www.linkedin.com/in/jane-doe-zw/", name="Jane Doe",
                          headline="Head of Procurement")
        raise ProfileNotFoundError("gone")

    report = await scrape_profiles(index, summary, limit=5, sleep=no_sleep)
    assert report.rekeyed == 1 and report.removed == ["https://www.linkedin.com/in/sam-moyo"]
    assert "https://www.linkedin.com/in/jane-doe-zw" in index.people
    assert "https://www.linkedin.com/in/jane-doe" not in index.people
    # No title at the company on the profile: the headline guess stays.
    assert index.people["https://www.linkedin.com/in/jane-doe-zw"]["title_source"] == "headline"

    index = await _indexed()

    async def limited(url):
        raise RateLimitError("slow down")

    stopped = await scrape_profiles(index, limited, limit=5, sleep=no_sleep)
    assert stopped.visited == 0 and stopped.stopped_reason.startswith("RateLimitError")
