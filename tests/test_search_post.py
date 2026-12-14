"""Phase 6: POST search bodies keep search text out of access logs.

GET stays compatible. POST takes a JSON object (<64 KiB) with the same
parameter names; GET and POST must produce identical payloads, cache keys,
history rows, traces and search-log spans.

R14: ``query_digest`` is HMAC-SHA256 under a per-process random key.
R15: an offline stale payload is recorded as detail ``stale=true``.
"""
import hashlib
import json
import logging
import re

import pytest
from starlette.testclient import TestClient

from josc import activity, aggregator
from josc.api import state as api_state
from josc.api.app import LibraryAccessLogFilter, app
from josc.models import Paper

TRACE_RE = re.compile(r"^[0-9a-f]{32}$")
MARKER = "zebraquokka marker words"


class OkProvider:
    name = "okprov"
    supports_search = True
    supports_filters = frozenset()
    supports_author_search = True
    supports_citations = False
    supports_references = False
    supports_related = False
    opt_out = False

    async def search(self, query=None, limit=5, **kwargs):
        return [Paper(doi="10.1234/ok-1", title="Ok paper", sources=["okprov"])]

    async def search_author(self, author, limit=5, **kwargs):
        return [Paper(doi="10.1234/ok-1", title="By Author", sources=["okprov"])]


class _Inner:
    async def close(self):
        pass


class FakeCacheStore:
    """In-memory stand-in for the Turso cache/store used by _cached."""

    def __init__(self):
        self.store = _Inner()
        self.cache = {}
        self.history = []

    @staticmethod
    def _key(key):
        return json.dumps(key, default=str, sort_keys=True)

    async def get(self, key):
        return self.cache.get(self._key(key))

    async def set(self, key, value):
        self.cache[self._key(key)] = value

    async def record_search(self, query, **kwargs):
        self.history.append((query, kwargs))
        return "row-id"


@pytest.fixture
def search_log(tmp_path, monkeypatch):
    monkeypatch.delenv("JOSC_DEBUG", raising=False)
    monkeypatch.delenv("JOSC_WEB_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("JOSC_WEB_LIBRARY_WRITE", raising=False)
    monkeypatch.delenv("JOSC_OFFLINE", raising=False)
    monkeypatch.delenv("JOSC_ACTIVITY_DB", raising=False)
    log_dir = tmp_path / "searchlog"
    log_dir.mkdir()
    monkeypatch.setenv("JOSC_SEARCH_LOG_DIR", str(log_dir))
    return log_dir


def _spans(store, trace_id):
    return activity.trace(store, trace_id)["spans"]


def _root_span(store, trace_id):
    roots = [s for s in _spans(store, trace_id) if not s["parent_id"]]
    assert len(roots) == 1, [s["name"] for s in roots]
    return roots[0]


def _client_with(monkeypatch, store_marker="none"):
    """Enter a TestClient with fake providers; aggregator fakes stay manual."""
    client = TestClient(app, base_url="http://127.0.0.1:8793",
                        raise_server_exceptions=False)
    client.__enter__()
    api_state._state["providers"] = [OkProvider()]
    store = FakeCacheStore() if store_marker == "fake" else None
    api_state._state["store"] = store
    return client, store


def _payload():
    return {"results": [{"doi": "10.1234/ok-1", "title": "Ok paper"}],
            "errors": {}, "counts": {"okprov": 1}}


# ------------------------------------------------------------------- R14


def test_query_digest_is_keyed_not_plain_sha(monkeypatch):
    monkeypatch.delenv("JOSC_DEBUG", raising=False)
    digest = activity.query_digest(MARKER)
    plain = hashlib.sha256(MARKER.encode()).hexdigest()[:12]
    assert digest["sha"] != plain, "digest must not be a plain sha256 prefix"
    assert len(digest["sha"]) == 12
    assert digest["length"] == len(MARKER)
    # Repeat queries still correlate within one process lifetime.
    again = activity.query_digest(MARKER)
    assert again["sha"] == digest["sha"]
    assert activity.query_digest(MARKER + "x")["sha"] != digest["sha"]


# ------------------------------------------------------- GET/POST equivalence


def test_search_get_post_equivalent_kwargs(monkeypatch):
    calls = []

    async def fake_search(providers, query, **kwargs):
        calls.append((query, dict(kwargs)))
        return _payload()

    monkeypatch.setattr(aggregator, "search_all", fake_search)
    conditions = [{"field": "title", "value": "data quality", "operator": "AND"}]
    get_params = {
        "query": "machine learning",
        "limit_per_source": "3",
        "year_from": "2020",
        "tech_only": "true",
        "source": "okprov",
        "offset": "2",
        "author": "A B",
        "sort": "relevance",
        "order": "asc",
        "topic": "ML",
        "conditions": json.dumps(conditions),
    }
    post_body = {
        "query": "machine learning",
        "limit_per_source": 3,
        "year_from": 2020,
        "tech_only": True,
        "source": ["okprov"],
        "offset": 2,
        "author": "A B",
        "sort": "relevance",
        "order": "asc",
        "topic": "ML",
        "conditions": conditions,
    }
    client, _ = _client_with(monkeypatch)
    try:
        r_get = client.get("/api/search", params=get_params)
        r_post = client.post("/api/search", json=post_body)
    finally:
        client.__exit__(None, None, None)
    assert r_get.status_code == 200, r_get.text
    assert r_post.status_code == 200, r_post.text
    assert r_get.json() == r_post.json() == _payload()
    assert len(calls) == 2
    assert calls[0] == calls[1], (calls[0], calls[1])


def test_search_post_reuses_cache_and_history(search_log, monkeypatch):
    calls = []

    async def fake_search(providers, query, **kwargs):
        calls.append((query, dict(kwargs)))
        return _payload()

    monkeypatch.setattr(aggregator, "search_all", fake_search)
    client, store = _client_with(monkeypatch, "fake")
    try:
        r_get = client.get("/api/search", params={"query": MARKER,
                                                  "limit_per_source": "5"})
        r_post = client.post("/api/search", json={"query": MARKER,
                                                  "limit_per_source": 5})
    finally:
        client.__exit__(None, None, None)
    assert r_get.status_code == 200, r_get.text
    assert r_post.status_code == 200, r_post.text
    assert r_get.json() == r_post.json()
    # One aggregator call: POST reused the GET cache key.
    assert len(calls) == 1, calls
    # Same history fingerprint row for both methods.
    assert len(store.history) == 2, store.history
    fps = [kwargs.get("fingerprint") for _, kwargs in store.history]
    assert fps[0] and fps[0] == fps[1]
    assert [q for q, _ in store.history] == [MARKER, MARKER]
    # Trace ids present for both; spans equivalent, digest only.
    tids = [r.headers.get("x-trace-id", "") for r in (r_get, r_post)]
    assert all(TRACE_RE.match(t) for t in tids), tids
    web_db = search_log / "search-web.db"
    roots = [_root_span(web_db, t) for t in tids]
    assert [r["name"] for r in roots] == ["search", "search"]
    details = [r["detail"] or {} for r in roots]
    for detail in details:
        assert detail.get("result_count") == 1
        assert "cache_hit" not in detail
        assert "text" not in (detail.get("query_digest") or {})
    assert details[0]["query_digest"] == details[1]["query_digest"]
    assert MARKER.encode() not in web_db.read_bytes()


def test_author_get_post_equivalent(search_log, monkeypatch):
    calls = []

    async def fake_author(providers, author, **kwargs):
        calls.append((author, dict(kwargs)))
        return _payload()

    monkeypatch.setattr(aggregator, "search_author", fake_author)
    client, store = _client_with(monkeypatch, "fake")
    try:
        r_get = client.get("/api/search-author", params={
            "author": "Jane Doe", "limit_per_source": "5", "source": "okprov"})
        r_post = client.post("/api/search-author", json={
            "author": "Jane Doe", "limit_per_source": 5, "source": ["okprov"]})
    finally:
        client.__exit__(None, None, None)
    assert r_get.status_code == 200, r_get.text
    assert r_post.status_code == 200, r_post.text
    assert r_get.json() == r_post.json()
    assert len(calls) == 1, calls  # cache key reuse across methods
    for r in (r_get, r_post):
        assert TRACE_RE.match(r.headers.get("x-trace-id", "")), r.headers
    web_db = search_log / "search-web.db"
    assert b"Jane Doe" not in web_db.read_bytes()


def test_landscape_get_post_equivalent(monkeypatch):
    calls = []

    async def fake_landscape(query, providers=None, **kwargs):
        calls.append((query, dict(kwargs)))
        return {"clusters": [], "query": query}

    monkeypatch.setattr(aggregator, "build_landscape", fake_landscape)
    client, _ = _client_with(monkeypatch)
    try:
        r_get = client.get("/api/landscape", params={
            "query": MARKER, "n_clusters": "4", "tech_only": "true",
            "source": "a,b", "topic": "ML"})
        r_post = client.post("/api/landscape", json={
            "query": MARKER, "n_clusters": 4, "tech_only": True,
            "source": ["a", "b"], "topic": "ML"})
    finally:
        client.__exit__(None, None, None)
    assert r_get.status_code == 200, r_get.text
    assert r_post.status_code == 200, r_post.text
    assert r_get.json() == r_post.json()
    assert len(calls) == 2
    assert calls[0] == calls[1], (calls[0], calls[1])


def test_offline_stale_recorded_not_cache_hit(search_log, monkeypatch):
    async def fake_search(providers, query, **kwargs):
        return _payload()

    monkeypatch.setattr(aggregator, "search_all", fake_search)
    client, _store = _client_with(monkeypatch, "fake")
    try:
        r_online = client.get("/api/search", params={"query": MARKER})
        r_stale = client.get("/api/search", params={"query": MARKER,
                                                    "offline": "1"})
        r_stale_post = client.post("/api/search", json={"query": MARKER,
                                                        "offline": True})
    finally:
        client.__exit__(None, None, None)
    assert r_online.status_code == 200, r_online.text
    for r in (r_stale, r_stale_post):
        assert r.status_code == 200, r.text
        assert r.json().get("stale") is True
    web_db = search_log / "search-web.db"
    for r in (r_stale, r_stale_post):
        root = _root_span(web_db, r.headers["x-trace-id"])
        detail = root["detail"] or {}
        assert detail.get("stale") is True, detail
        assert "cache_hit" not in detail, detail


# ------------------------------------------------------------------ limits


@pytest.mark.parametrize("path", ["/api/search", "/api/search-author",
                                  "/api/landscape"])
def test_post_bad_content_type(path, monkeypatch):
    client, _ = _client_with(monkeypatch)
    try:
        r = client.post(path, content=b"query=x",
                        headers={"Content-Type": "text/plain"})
    finally:
        client.__exit__(None, None, None)
    assert r.status_code == 415, r.text


def test_post_oversize_body_rejected(monkeypatch):
    client, _ = _client_with(monkeypatch)
    body = json.dumps({"query": "x" * 70000}).encode()
    try:
        r = client.post("/api/search", content=body,
                        headers={"Content-Type": "application/json"})
    finally:
        client.__exit__(None, None, None)
    assert r.status_code == 413, r.text[:200]



def test_post_chunked_oversize_body_rejected(monkeypatch):
    # No Content-Length: the streamed cap must still stop at 64 KiB.
    client, _ = _client_with(monkeypatch)

    def chunks():
        yield b'{"query": "'
        for _ in range(80):
            yield b"x" * 1024
        yield b'"}'
    try:
        r = client.post("/api/search", content=chunks(),
                        headers={"Content-Type": "application/json"})
    finally:
        client.__exit__(None, None, None)
    assert r.status_code == 413, r.text[:200]

def test_post_non_object_body_rejected(monkeypatch):
    client, _ = _client_with(monkeypatch)
    try:
        r_list = client.post("/api/search", json=[{"query": "x"}])
        r_bad = client.post("/api/search", content=b"{not json",
                            headers={"Content-Type": "application/json"})
        r_empty = client.post("/api/search", json={})
    finally:
        client.__exit__(None, None, None)
    assert r_list.status_code == 400, r_list.text
    assert r_bad.status_code == 400, r_bad.text
    assert r_empty.status_code == 400, r_empty.text


def test_post_missing_content_type_rejected(monkeypatch):
    client, _ = _client_with(monkeypatch)
    try:
        r = client.post("/api/search", content=b'{"query": "x"}')
    finally:
        client.__exit__(None, None, None)
    assert r.status_code == 415, r.text


# ------------------------------------------------------------- access logs


def test_post_search_writes_no_marker_to_logs(search_log, monkeypatch, caplog):
    async def fake_search(providers, query, **kwargs):
        return _payload()

    monkeypatch.setattr(aggregator, "search_all", fake_search)
    client, _ = _client_with(monkeypatch, "fake")
    try:
        with caplog.at_level(logging.INFO, logger="uvicorn.access"):
            r = client.post("/api/search", json={"query": MARKER})
    finally:
        client.__exit__(None, None, None)
    assert r.status_code == 200, r.text
    # The request URL carries no query string, so no proxy/access log can
    # see the search text from the URL.
    assert MARKER not in str(r.request.url)
    assert "?" not in str(r.request.url).split("/api/search", 1)[1]
    assert MARKER not in caplog.text
    # Search log db: digest only, keyed (not the plain sha prefix).
    web_db = search_log / "search-web.db"
    raw = web_db.read_bytes()
    assert MARKER.encode() not in raw
    assert b"zebraquokka" not in raw
    root = _root_span(web_db, r.headers["x-trace-id"])
    digest = (root["detail"] or {}).get("query_digest") or {}
    assert digest.get("length") == len(MARKER)
    assert digest.get("sha")
    assert digest["sha"] != hashlib.sha256(MARKER.encode()).hexdigest()[:12]
    assert "text" not in digest


def _access_record(full_path, method="POST", status=200, client="198.51.100.9:54321"):
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1,
        '%s - "%s %s HTTP/%s" %d',
        (client, method, full_path, "1.1", status), None)


def test_mcp_post_access_line_has_no_query_or_client():
    # /mcp carries arguments in the JSON-RPC body, never the URL. Even a
    # worst-case query string on the path is stripped by the filter, and
    # the client address is replaced.
    for path in ("/mcp", f"/mcp?query={MARKER.replace(' ', '+')}"):
        record = _access_record(path, method="POST", status=200)
        assert LibraryAccessLogFilter().filter(record) is True
        message = record.getMessage()
        assert MARKER not in message
        assert "198.51.100.9" not in message
        assert '"POST /mcp HTTP/1.1"' in message
        assert message.rstrip().endswith("200")
        assert record.args[0] == "-"
