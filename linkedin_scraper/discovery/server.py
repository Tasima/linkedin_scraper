"""Lead Finder's submit/poll API, answered from the discovery index.

OpenOutFind's transport (``bettercontact.search_and_poll``) does::

    POST {url}            {"filters", "limit", "offset"}   -> {"request_id": ...}
    GET  {url}/{id}       (until "status" is "terminated") -> the finished body

with the key in ``X-API-Key``, redirects refused, and each refusal typed:

    401  provider_auth            (the run ends)
    422  provider_rejected        (that search is dead; the body text is the reason)
    404 on a poll                 an outage, once the fork treats a custom URL's 404 so
    5xx, network failure          provider_unavailable, an outage (nothing recorded)

A search runs when it is submitted, so the first poll finds it finished. The answer
waits in memory for the poll; the store is small and short-lived because the fork polls
within seconds.

Standard library only (``http.server``), bound to 127.0.0.1 by default: the index holds
scraped personal data, so every request must carry the token.
"""

from __future__ import annotations

import hmac
import json
import logging
import sys
import threading
import time
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

from .query import Query, RequestRefused, parse_request

logger = logging.getLogger(__name__)

SUBMIT_PATH = "/api/v2/lead_finder/async"
MAX_BODY_BYTES = 64 * 1024
SOURCE_NAME = "linkedin_scraper"

SearchFn = Callable[[Query], Tuple[List[Dict[str, Any]], int]]


class ResultStore:
    """Finished answers by request id, for a few minutes, a bounded number at once."""

    def __init__(self, ttl_seconds: float = 600.0, max_entries: int = 1000,
                 clock: Callable[[], float] = time.monotonic):
        self._ttl = ttl_seconds
        self._max = max_entries
        self._clock = clock
        self._items: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()
        self._lock = threading.Lock()

    def put(self, body: Dict[str, Any]) -> str:
        request_id = uuid.uuid4().hex
        with self._lock:
            self._expire()
            self._items[request_id] = (self._clock(), body)
            while len(self._items) > self._max:
                self._items.popitem(last=False)
        return request_id

    def get(self, request_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            self._expire()
            item = self._items.get(request_id)
        return item[1] if item else None

    def _expire(self) -> None:
        cutoff = self._clock() - self._ttl
        while self._items:
            first = next(iter(self._items))
            if self._items[first][0] >= cutoff:
                break
            del self._items[first]


def finished_body(rows: List[Dict[str, Any]], count: int) -> Dict[str, Any]:
    """The poll answer: Lead Finder's finished shape, free, and marked as this source."""
    return {
        "status": "terminated",
        "leads": rows,
        "summary": {"leads_found": count},
        "credits_consumed": 0,
        "source": SOURCE_NAME,
    }


def make_handler(search: SearchFn, token: str, store: ResultStore,
                 verbose: bool = False) -> type:
    """A request handler class bound to one search function, token and store."""
    expected = token.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        server_version = "linkedin-scraper-discovery"
        sys_version = ""

        # -- plumbing

        def _send(self, status: int, payload: Dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _refuse(self, status: int, message: str) -> None:
            self._send(status, {"error": message})

        def _authorized(self) -> bool:
            provided = (self.headers.get("X-API-Key") or "").encode("utf-8")
            if hmac.compare_digest(provided, expected):
                return True
            self._refuse(401, "missing or wrong X-API-Key")
            return False

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # http.server's own access log goes nowhere: it would name paths, not keys,
            # but one line per search below says more.
            return

        def _note(self, message: str) -> None:
            if verbose:
                print(f"[discovery serve] {message}", file=sys.stderr, flush=True)

        # -- routes

        def do_POST(self) -> None:  # noqa: N802
            if self.path.rstrip("/") != SUBMIT_PATH:
                self._refuse(404, "not found")
                return
            if not self._authorized():
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY_BYTES:
                self._refuse(400, f"the body must be at most {MAX_BODY_BYTES} bytes")
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8") or "null")
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._refuse(400, "the body is not JSON")
                return

            started = time.monotonic()
            try:
                query = parse_request(body)
                rows, count = search(query)
            except RequestRefused as exc:
                self._note(f"refused: {exc}")
                self._refuse(422, str(exc))
                return
            except Exception as exc:  # the index is down or broken: an outage, never a refusal
                logger.exception("discovery search failed")
                self._note(f"index unavailable: {type(exc).__name__}")
                self._refuse(503, "the discovery index is unavailable")
                return
            request_id = store.put(finished_body(rows, count))
            self._note(
                f"{json.dumps(query.filters, ensure_ascii=False)} offset {query.offset}"
                f" -> {count} found, {len(rows)} row(s), {(time.monotonic() - started) * 1000:.0f} ms"
            )
            self._send(200, {"request_id": request_id})

        def do_GET(self) -> None:  # noqa: N802
            prefix = SUBMIT_PATH + "/"
            if not self.path.startswith(prefix):
                self._refuse(404, "not found")
                return
            if not self._authorized():
                return
            request_id = self.path[len(prefix):].strip("/")
            body = store.get(request_id) if request_id else None
            if body is None:
                self._refuse(404, "no such search, or it expired")
                return
            self._send(200, body)

    return Handler


class DiscoveryServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def build_server(host: str, port: int, token: str, search: SearchFn,
                 verbose: bool = False, store: Optional[ResultStore] = None) -> DiscoveryServer:
    """A server ready for ``serve_forever``; ``port`` 0 picks a free one."""
    if not token:
        raise ValueError("a token is required")
    handler = make_handler(search, token, store or ResultStore(), verbose)
    return DiscoveryServer((host, port), handler)


def index_search(connect: Callable[[], Any]) -> SearchFn:
    """A search function that opens one connection per search (thread-safe)."""
    from .index import DiscoveryIndex

    def search(query: Query) -> Tuple[List[Dict[str, Any]], int]:
        with connect() as conn:
            return DiscoveryIndex(conn).search(query)

    return search


def is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost") or host.startswith("127.")


__all__ = [
    "DiscoveryServer",
    "MAX_BODY_BYTES",
    "ResultStore",
    "SUBMIT_PATH",
    "build_server",
    "finished_body",
    "index_search",
    "is_loopback",
    "make_handler",
]
