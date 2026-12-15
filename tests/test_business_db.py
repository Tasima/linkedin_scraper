"""Unit tests for the local business database layer (no Postgres needed)."""

import json

import pytest

from linkedin_scraper.cli.parser import build_parser
from linkedin_scraper.cli.runner import run_command
from linkedin_scraper.core.exceptions import RateLimitError, ScrapingError
from linkedin_scraper.db.csv_import import row_to_business
from linkedin_scraper.db.repository import ANY, build_find_query
from linkedin_scraper.db.verify import is_match, verify_businesses
from linkedin_scraper.models import Business, CompanySearchResult, VerifiedStatus
from linkedin_scraper.core.exceptions import AuthenticationError

EXPORT_ROW = {
    "country": "zimbabwe",
    "founded": "2023",
    "id": "washup-zimbabwe",
    "industry": "",
    "linkedin_url": "linkedin.com/company/washup-zimbabwe",
    "locality": "harare",
    "name": "washup zimbabwe",
    "region": "harare",
    "size": "1-10",
    "website": "",
}


def _business(slug: str, name: str = None, **kw) -> Business:
    return Business(id=slug, linkedin_url=f"linkedin.com/company/{slug}", name=name or slug, **kw)


def _result(slug: str, name: str = None) -> CompanySearchResult:
    return CompanySearchResult(
        linkedin_url=f"https://www.linkedin.com/company/{slug}/", name=name or slug
    )


# --- Business model ---------------------------------------------------------

def test_business_canonicalises_linkedin_url():
    b = _business("washup-zimbabwe")
    assert b.linkedin_url == "https://www.linkedin.com/company/washup-zimbabwe/"
    assert b.slug == "washup-zimbabwe"


@pytest.mark.parametrize(
    "raw",
    [
        "https://zw.linkedin.com/company/washup-zimbabwe/about/?trk=x",
        "http://linkedin.com/company/washup-zimbabwe",
        "www.LinkedIn.com/company/washup-zimbabwe/",
    ],
)
def test_business_url_variants_normalise(raw):
    b = Business(id="washup-zimbabwe", linkedin_url=raw)
    assert b.linkedin_url == "https://www.linkedin.com/company/washup-zimbabwe/"


def test_business_rejects_non_company_url():
    with pytest.raises(ValueError):
        Business(id="x", linkedin_url="https://www.linkedin.com/in/someone/")


# --- CSV mapping ------------------------------------------------------------

def test_row_to_business_maps_export_columns():
    b = row_to_business(EXPORT_ROW)
    assert b.id == "washup-zimbabwe"
    assert b.city == "harare"            # locality -> city
    assert b.industry is None            # blank -> None
    assert b.website is None
    assert b.founded == 2023
    assert b.verified is None
    assert b.linkedin_url == "https://www.linkedin.com/company/washup-zimbabwe/"


def test_row_to_business_founded_zero_is_unknown():
    assert row_to_business({**EXPORT_ROW, "founded": "0"}).founded is None


def test_row_to_business_empty_name_falls_back_to_slug():
    assert row_to_business({**EXPORT_ROW, "name": ""}).name == "washup zimbabwe"


def test_row_to_business_accepts_city_column():
    row = {k: v for k, v in EXPORT_ROW.items() if k != "locality"}
    row["city"] = "gweru"
    assert row_to_business(row).city == "gweru"


def test_row_to_business_url_from_id_when_missing():
    b = row_to_business({**EXPORT_ROW, "linkedin_url": ""})
    assert b.linkedin_url == "https://www.linkedin.com/company/washup-zimbabwe/"


# --- Query builder ----------------------------------------------------------

def test_find_query_without_filters():
    query, params = build_find_query()
    assert "WHERE" not in query
    assert query.endswith("ORDER BY id LIMIT %s")
    assert params == [50]


def test_find_query_combines_filters_as_parameters():
    query, params = build_find_query(
        city="Harare", size="11-50", name="mining", verified="VERIFIED", founded_from=2000, limit=5
    )
    assert "lower(city) = lower(%s)" in query
    assert "lower(size) = lower(%s)" in query
    assert "name ILIKE %s" in query
    assert "verified = %s" in query
    assert "founded >= %s" in query
    assert params == ["Harare", "11-50", "%mining%", "VERIFIED", 2000, 5]
    assert "Harare" not in query and "mining" not in query


def test_find_query_verified_none_means_unchecked():
    query, params = build_find_query(verified=None)
    assert "verified IS NULL" in query
    assert params == [50]


def test_find_query_verified_any_does_not_filter():
    query, _ = build_find_query(verified=ANY)
    assert "verified" not in query.split("FROM businesses", 1)[1]


def test_find_query_accepts_status_enum():
    _, params = build_find_query(verified=VerifiedStatus.DELETED)
    assert params == ["DELETED", 50]


def test_find_query_rejects_unknown_status():
    with pytest.raises(ValueError):
        build_find_query(verified="MAYBE")


def test_find_query_ids_filter():
    query, params = build_find_query(ids=["a", "b"], limit=None)
    assert "id = ANY(%s)" in query
    assert params == [["a", "b"]]


def test_find_query_least_recently_checked_order():
    query, _ = build_find_query(least_recently_checked=True, limit=None)
    assert query.endswith("ORDER BY verified_at ASC NULLS FIRST, id")


# --- is_match ---------------------------------------------------------------

def test_is_match_exact_slug():
    assert is_match(_business("washup-zimbabwe"), [_result("other"), _result("washup-zimbabwe")])


def test_is_match_ignores_slug_case():
    assert is_match(_business("washup-zimbabwe"), [_result("WashUp-Zimbabwe")])
    assert is_match(_business("WashUp-Zimbabwe"), [_result("washup-zimbabwe")])


def test_is_match_compares_url_decoded_slugs():
    assert is_match(_business("caf%C3%A9-zw"), [_result("Café-ZW")])


def test_is_match_same_name_different_slug_is_not_a_match():
    assert not is_match(
        _business("washup-zimbabwe", "washup zimbabwe"),
        [_result("washup-zimbabwe-pvt", "washup zimbabwe")],
    )


def test_is_match_no_results():
    assert not is_match(_business("washup-zimbabwe"), [])


def test_is_match_unrelated_results():
    assert not is_match(
        _business("washup-zimbabwe", "washup zimbabwe"),
        [_result("washup-sa", "washup south africa"), _result("zim-wash", "zim wash")],
    )


# --- verify_businesses ------------------------------------------------------

V = VerifiedStatus


class FakeRepo:
    def __init__(self, businesses):
        self.businesses = businesses
        self.saved = {}
        self.find_kwargs = None

    def find(self, **kwargs):
        self.find_kwargs = kwargs
        if kwargs.get("ids"):
            return [b for b in self.businesses if b.id in kwargs["ids"]]
        return self.businesses[: kwargs["limit"]]

    def set_verified(self, business_id, status, resolved_url=None):
        self.saved[business_id] = (status, resolved_url)


def _slug_match(business, results):
    return any(r.linkedin_url == business.linkedin_url for r in results)


async def _no_sleep(_seconds):
    return None


def _resolver(outcomes, calls=None):
    """A resolve() fake: slug -> (status, url), or an exception to raise."""

    async def resolve(url):
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        if calls is not None:
            calls.append(slug)
        outcome = outcomes[slug]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return resolve


async def test_verify_search_hit_is_verified_without_opening_the_page():
    repo = FakeRepo([_business("a")])
    opened = []

    async def search(name):
        return [_result("a")]

    report = await verify_businesses(
        repo, search, resolve=_resolver({}, opened), delay=0, match=_slug_match, sleep=_no_sleep
    )
    assert repo.saved == {"a": (V.VERIFIED, None)}
    assert opened == []
    assert report.to_dict()["VERIFIED"] == 1
    assert repo.find_kwargs["verified"] is None  # only unchecked rows by default


async def test_verify_search_miss_classifies_the_page():
    repo = FakeRepo([_business("live"), _business("gone"), _business("old")])

    async def search(name):
        return []

    resolve = _resolver({
        "live": ("ok", "https://www.linkedin.com/company/live/"),
        "gone": ("deleted", None),
        "old": ("moved", "https://www.linkedin.com/company/new-name/"),
    })
    report = await verify_businesses(
        repo, search, resolve=resolve, delay=0, match=_slug_match, sleep=_no_sleep
    )
    assert repo.saved == {
        "live": (V.NOT_FOUND, "https://www.linkedin.com/company/live/"),
        "gone": (V.DELETED, None),
        "old": (V.MOVED, "https://www.linkedin.com/company/new-name/"),
    }
    out = report.to_dict()
    assert (out["checked"], out["NOT_FOUND"], out["DELETED"], out["MOVED"]) == (3, 1, 1, 1)


async def test_verify_without_resolve_records_not_found():
    repo = FakeRepo([_business("a")])

    async def search(name):
        return []

    await verify_businesses(repo, search, delay=0, match=_slug_match, sleep=_no_sleep)
    assert repo.saved == {"a": (V.NOT_FOUND, None)}


async def test_verify_ids_checks_exactly_those_businesses():
    repo = FakeRepo([_business("a"), _business("b"), _business("c")])
    searched = []

    async def search(name):
        searched.append(name)
        return [_result(name)]

    await verify_businesses(
        repo, search, ids=["c", "a"], limit=1, delay=0, match=_slug_match, sleep=_no_sleep
    )
    assert repo.find_kwargs["ids"] == ["c", "a"]
    assert repo.find_kwargs["limit"] is None
    assert sorted(searched) == ["a", "c"]


async def test_verify_recheck_selects_all_rows():
    repo = FakeRepo([])
    await verify_businesses(repo, None, recheck=True, match=_slug_match, sleep=_no_sleep)
    assert repo.find_kwargs["verified"] is ANY
    assert repo.find_kwargs["least_recently_checked"] is True


async def test_verify_stops_on_rate_limit_and_keeps_earlier_results():
    repo = FakeRepo([_business("a"), _business("b"), _business("c")])

    async def search(name):
        if name == "b":
            raise RateLimitError("slow down")
        return [_result(name)]

    report = await verify_businesses(repo, search, delay=0, match=_slug_match, sleep=_no_sleep)
    assert repo.saved == {"a": (V.VERIFIED, None)}
    assert report.checked == 1
    assert report.stopped_reason.startswith("RateLimitError")


async def test_verify_stops_when_resolve_hits_an_authwall():
    repo = FakeRepo([_business("a"), _business("b")])

    async def search(name):
        return []

    resolve = _resolver({"a": AuthenticationError("authwall"), "b": ("ok", None)})
    report = await verify_businesses(
        repo, search, resolve=resolve, delay=0, match=_slug_match, sleep=_no_sleep
    )
    assert repo.saved == {}
    assert report.stopped_reason.startswith("AuthenticationError")


async def test_verify_skips_scraping_errors_and_continues():
    repo = FakeRepo([_business("a"), _business("b")])

    async def search(name):
        if name == "a":
            raise ScrapingError("markup changed")
        return [_result(name)]

    report = await verify_businesses(repo, search, delay=0, match=_slug_match, sleep=_no_sleep)
    assert repo.saved == {"b": (V.VERIFIED, None)}  # "a" stays unchecked (NULL)
    assert report.failed == ["a"]
    assert report.stopped_reason is None


async def test_verify_pauses_between_every_linkedin_request():
    repo = FakeRepo([_business("a"), _business("b"), _business("c")])
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    async def search(name):
        return [_result("a")]  # a: hit; b, c: miss and open the page

    resolve = _resolver({"b": ("ok", None), "c": ("ok", None)})
    await verify_businesses(repo, search, resolve=resolve, delay=4, match=_slug_match, sleep=sleep)
    # 2 pauses between businesses + 1 before each of the 2 page opens
    assert len(pauses) == 4
    assert all(4 <= p <= 6 for p in pauses)


# --- CLI --------------------------------------------------------------------

class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


async def test_cli_db_find_prints_businesses(monkeypatch, capsys):
    calls = {}

    class StubRepo:
        def __init__(self, conn):
            pass

        def find(self, **kwargs):
            calls.update(kwargs)
            return [_business("washup-zimbabwe", city="harare")]

    monkeypatch.setattr("linkedin_scraper.db.BusinessRepository", StubRepo)
    args = build_parser().parse_args(
        ["db", "find", "--city", "harare", "--verified", "unchecked", "--limit", "3"]
    )
    code = await run_command(args, db_connect=lambda dsn: FakeConn())
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out[0]["linkedin_url"] == "https://www.linkedin.com/company/washup-zimbabwe/"
    assert calls["city"] == "harare"
    assert calls["verified"] is None
    assert calls["limit"] == 3


async def test_cli_db_verify_without_session_fails_before_connecting(tmp_path):
    from linkedin_scraper.core.exceptions import AuthenticationError

    def connect(dsn):
        raise AssertionError("should not connect without a session")

    args = build_parser().parse_args(["db", "verify"])
    with pytest.raises(AuthenticationError):
        await run_command(args, env={}, cwd=tmp_path, home=tmp_path, db_connect=connect)


def test_cli_schema_business_choice():
    args = build_parser().parse_args(["schema", "business"])
    assert args.model == "business"


@pytest.mark.parametrize(
    "choice, expected",
    [("verified", "VERIFIED"), ("deleted", "DELETED"), ("moved", "MOVED"), ("not_found", "NOT_FOUND")],
)
async def test_cli_db_find_verified_statuses(monkeypatch, capsys, choice, expected):
    calls = {}

    class StubRepo:
        def __init__(self, conn):
            pass

        def find(self, **kwargs):
            calls.update(kwargs)
            return []

    monkeypatch.setattr("linkedin_scraper.db.BusinessRepository", StubRepo)
    args = build_parser().parse_args(["db", "find", "--verified", choice])
    assert await run_command(args, db_connect=lambda dsn: FakeConn()) == 0
    assert calls["verified"] == expected


def test_cli_db_verify_parses_ids_and_direct_check_flag():
    args = build_parser().parse_args(
        ["db", "verify", "--id", "a", "--id", "16m-m-&-e-limited", "--no-direct-check"]
    )
    assert args.ids == ["a", "16m-m-&-e-limited"]
    assert args.no_direct_check is True
    assert build_parser().parse_args(["db", "verify"]).ids is None
