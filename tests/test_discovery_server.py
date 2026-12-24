"""The Lead Finder submit/poll API over a real socket, with a fake index."""

import json
import threading
import urllib.error
import urllib.request

import pytest

pytest.importorskip("icu4py")

from linkedin_scraper.discovery.query import RequestRefused  # noqa: E402
from linkedin_scraper.discovery.server import (  # noqa: E402
    MAX_BODY_BYTES,
    SUBMIT_PATH,
    ResultStore,
    build_server,
    is_loopback,
)

pytestmark = pytest.mark.unit

TOKEN = "test-token-not-a-secret"
ROW = {"contact_linkedin_profile_url": "https://www.linkedin.com/in/jane-doe", "contact_headline": "Head of Ops"}
BODY = {"filters": {"lead_location": {"include": ["Zimbabwe"]}}, "limit": 200, "offset": 0}


@pytest.fixture
def served():
    """A server on a free loopback port; yields (base_url, searches seen)."""
    seen = []

    def search(query):
        seen.append(query)
        if query.country == "Zambia":
            raise ConnectionError("database down")
        if query.company_slug == "ghost":
            raise RequestRefused("company not in the index: ghost")
        return [ROW], 1874

    server = build_server("127.0.0.1", 0, TOKEN, search)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}", seen
    server.shutdown()
    server.server_close()


def _call(url, method="GET", body=None, key=TOKEN, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    request = urllib.request.Request(url, data=data, method=method)
    if key is not None:
        request.add_header("X-API-Key", key)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_submit_then_poll_returns_the_finished_body(served):
    base, seen = served
    status, submitted = _call(base + SUBMIT_PATH, "POST", BODY)
    assert status == 200 and set(submitted) == {"request_id"}
    status, body = _call(f"{base}{SUBMIT_PATH}/{submitted['request_id']}")
    assert status == 200
    assert body == {
        "status": "terminated",
        "leads": [ROW],
        "summary": {"leads_found": 1874},
        "credits_consumed": 0,
        "source": "linkedin_scraper",
    }
    assert seen[0].country == "Zimbabwe"


def test_wrong_or_missing_key_is_401(served):
    base, seen = served
    assert _call(base + SUBMIT_PATH, "POST", BODY, key="wrong")[0] == 401
    assert _call(base + SUBMIT_PATH, "POST", BODY, key=None)[0] == 401
    assert _call(f"{base}{SUBMIT_PATH}/anything", key="wrong")[0] == 401
    assert seen == []


def test_bad_filters_are_422_with_the_reason(served):
    base, _ = served
    status, body = _call(base + SUBMIT_PATH, "POST", {**BODY, "limit": 250})
    assert status == 422 and "limit must be 1 to 200" in body["error"]
    status, body = _call(base + SUBMIT_PATH, "POST",
                         {**BODY, "filters": {"company_linkedin_url": {"include": ["linkedin.com/company/ghost"]}}})
    assert status == 422 and "company not in the index" in body["error"]


def test_bad_json_and_oversized_bodies_are_400(served):
    base, _ = served
    assert _call(base + SUBMIT_PATH, "POST", raw=b"{not json")[0] == 400
    assert _call(base + SUBMIT_PATH, "POST", raw=b" " * (MAX_BODY_BYTES + 1))[0] == 400


def test_unknown_ids_and_paths_are_404(served):
    base, _ = served
    assert _call(f"{base}{SUBMIT_PATH}/nope")[0] == 404
    assert _call(f"{base}/api/v2/other", "POST", BODY)[0] == 404
    assert _call(f"{base}/")[0] == 404


def test_a_database_failure_is_503_not_a_refusal(served):
    base, _ = served
    status, body = _call(base + SUBMIT_PATH, "POST", {**BODY, "filters": {"lead_location": {"include": ["Zambia"]}}})
    assert status == 503 and "unavailable" in body["error"]


def test_result_store_expires_and_bounds():
    now = [0.0]
    store = ResultStore(ttl_seconds=10, max_entries=2, clock=lambda: now[0])
    first = store.put({"n": 1})
    second = store.put({"n": 2})
    third = store.put({"n": 3})
    assert store.get(first) is None  # pushed out by the bound
    assert store.get(second) == {"n": 2}
    now[0] = 11
    assert store.get(third) is None  # expired


def test_build_server_needs_a_token():
    with pytest.raises(ValueError):
        build_server("127.0.0.1", 0, "", lambda q: ([], 0))


def test_is_loopback():
    assert is_loopback("127.0.0.1") and is_loopback("::1") and is_loopback("localhost")
    assert not is_loopback("0.0.0.0") and not is_loopback("192.168.1.10")
