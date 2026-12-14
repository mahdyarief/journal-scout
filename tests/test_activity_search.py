"""Phase 2: provider/search activity spans + /api/search trace binding."""
import asyncio
import re

import pytest
from starlette.testclient import TestClient

from josc import activity, aggregator
from josc.api.app import app
from josc.api import state as api_state
from josc.library import cli
from josc.models import Paper, ProviderError

TRACE_RE = re.compile(r"^[0-9a-f]{32}$")


class OkProvider:
    name = "okprov"
    supports_search = True
    supports_filters = frozenset()

    async def search(self, query=None, limit=5, **kwargs):
        return [Paper(doi="10.1234/ok-1", title="Ok paper", sources=["okprov"])]


class FailProvider:
    name = "failprov"
    supports_search = True
    supports_filters = frozenset()

    async def search(self, query=None, limit=5, **kwargs):
        raise ProviderError("failprov", "HTTP 429: too many requests")


# Duck-typed providers need the attributes _select/_route_filters read.
for _cls in (OkProvider, FailProvider):
    _cls.supports_author_search = False
    _cls.supports_citations = False
    _cls.supports_references = False
    _cls.supports_related = False
    _cls.opt_out = False


def _spans(store, trace_id):
    return activity.trace(store, trace_id)["spans"]


def test_provider_spans_success_and_429(tmp_path, monkeypatch):
    monkeypatch.delenv("JOSC_DEBUG", raising=False)
    store = tmp_path / "activity.db"
    trace_id = activity.new_trace()

    async def run():
        with activity.bind(store, trace_id):
            return await aggregator.search_all(
                [OkProvider(), FailProvider()], "quokka secret search text")

    payload = asyncio.run(run())
    assert payload["counts"].get("okprov") == 1
    assert "429" in payload["errors"].get("failprov", "")
    spans = _spans(store, trace_id)
    by_name = {}
    for span in spans:
        by_name.setdefault(span["name"], span)
    assert "provider:okprov" in by_name
    ok = by_name["provider:okprov"]
    assert ok["status"] == "success"
    assert ok["detail"]["count"] == 1
    assert "provider:failprov" in by_name
    bad = by_name["provider:failprov"]
    assert bad["status"] == "error"
    assert bad["detail"]["error_code"] == "http_429" or bad["error_code"] == "http_429"
    assert bad["detail"].get("http_status") == 429 or bad["detail"].get("status_code") == 429
    assert "deduplicate" in by_name
    # Query text is not stored by the aggregator spans themselves.
    raw = store.read_bytes()
    assert b"quokka secret search text" not in raw


def test_no_logging_without_bind(tmp_path):
    store = tmp_path / "activity.db"
    payload = asyncio.run(
        aggregator.search_all([OkProvider()], "hello query"))
    assert payload["counts"].get("okprov") == 1
    assert not store.exists()


def test_query_digest_hides_text_unless_debug(monkeypatch):
    monkeypatch.delenv("JOSC_DEBUG", raising=False)
    digest = activity.query_digest("my private query words")
    assert "my private query words" not in str(digest)
    assert digest["length"] == len("my private query words")
    assert digest["sha"]
    monkeypatch.setenv("JOSC_DEBUG", "1")
    digest = activity.query_digest("my private query words")
    assert digest.get("text") == "my private query words"


@pytest.fixture
def web_root(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    cli.init(root)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(root))
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "1")
    monkeypatch.delenv("JOSC_DEBUG", raising=False)
    return root


def test_search_route_binds_trace_and_hides_query(web_root, monkeypatch):
    query = "zebraquokka hidden route query"
    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as client:
        # Patch providers after lifespan setup, inside the running app.
        api_state._state["providers"] = [OkProvider()]
        r = client.get("/api/search", params={"query": query})
    assert r.status_code == 200, r.text
    trace_id = r.headers.get("x-trace-id", "")
    assert TRACE_RE.match(trace_id)
    store = activity.store_for(web_root)
    spans = _spans(store, trace_id)
    names = {s["name"] for s in spans}
    assert "search" in names
    assert "provider:okprov" in names
    search_span = [s for s in spans if s["name"] == "search"][0]
    digest = search_span["detail"].get("query_digest") or {}
    assert digest.get("length") == len(query)
    assert "text" not in digest
    raw = store.read_bytes()
    assert query.encode() not in raw


def test_search_route_no_trace_without_root(tmp_path, monkeypatch):
    monkeypatch.delenv("JOSC_WEB_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("JOSC_ACTIVITY_DB", raising=False)
    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as client:
        api_state._state["providers"] = [OkProvider()]
        r = client.get("/api/search", params={"query": "plain public search"})
    assert r.status_code == 200, r.text
    assert not r.headers.get("x-trace-id")
    stray = list(tmp_path.rglob("activity.db"))
    assert stray == []
