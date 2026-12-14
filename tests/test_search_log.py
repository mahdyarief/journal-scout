"""Phase 5: production search logs without a writable library.

``JOSC_SEARCH_LOG_DIR`` opts a web or MCP instance into logging searches to
``<dir>/search-<channel>.db`` even when there is no writable library root
(public deployment, private read-only/offline deployment). Web and MCP are
separate files. Unset env -> nothing logged, behaviour unchanged (incl.
write of nothing anywhere, no new MCP tool, no new HTTP route).

Also covers S4: the uvicorn access filter strips client address and query
strings for every route, S5: the read-only ``python -m josc.activity``
reader CLI never creates a missing DB, and R17: an unreadable DB gives one
``cannot_read`` JSON line on stderr and exit 2, not a traceback.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import time

import pytest
from starlette.testclient import TestClient

from josc import activity
from josc.api import state as api_state
from josc.api.app import LibraryAccessLogFilter, app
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


@pytest.fixture
def search_log(tmp_path, monkeypatch):
    """Opt-in search log dir; no library root at all (public instance)."""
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
    assert len(roots) == 1, f"expected exactly one root span, got {[s['name'] for s in roots]}"
    return roots[0]


def _tree(tmp_path):
    """Relative paths (and nothing else) under a dir -- byte-identical check."""
    return sorted(
        str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file())


def _hash_tree(root):
    """{relative path: sha256} for every file under root."""
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


# ---------------------------------------------------------------- S1 unit


def test_search_log_path_channels(monkeypatch, tmp_path):
    log_dir = tmp_path / "logs"
    monkeypatch.setenv("JOSC_SEARCH_LOG_DIR", str(log_dir))
    assert activity.search_log_path("web") == log_dir / "search-web.db"
    assert activity.search_log_path("mcp") == log_dir / "search-mcp.db"
    with pytest.raises(ValueError):
        activity.search_log_path("ftp")
    with pytest.raises(ValueError):
        activity.search_log_path("")
    # safe variant never raises into callers.
    assert activity.safe_search_log_path("ftp") is None


def test_search_log_path_unset_env(monkeypatch):
    monkeypatch.delenv("JOSC_SEARCH_LOG_DIR", raising=False)
    assert activity.search_log_path("web") is None
    assert activity.search_log_path("mcp") is None
    monkeypatch.setenv("JOSC_SEARCH_LOG_DIR", "")
    assert activity.search_log_path("web") is None
    monkeypatch.setenv("JOSC_SEARCH_LOG_DIR", "   ")
    assert activity.search_log_path("web") is None


# ---------------------------------------------------------------- S2 web


def test_web_search_logs_without_library_root(search_log, monkeypatch):
    query = "zebraquokka hidden phase5 query"
    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as client:
        api_state._state["providers"] = [OkProvider(), FailProvider()]
        r = client.get("/api/search", params={"query": query})
    assert r.status_code == 200, r.text
    trace_id = r.headers.get("x-trace-id", "")
    assert TRACE_RE.match(trace_id)

    web_db = search_log / "search-web.db"
    assert web_db.exists()
    assert not (search_log / "search-mcp.db").exists()

    root = _root_span(web_db, trace_id)
    assert root["name"] == "search"
    assert root["status"] == "success"
    assert root["duration_ms"] is not None and root["duration_ms"] >= 0
    detail = root["detail"] or {}
    assert detail.get("channel") == "web"
    assert detail.get("result_count") == 1
    assert detail.get("count") == 1
    digest = detail.get("query_digest") or {}
    assert digest.get("length") == len(query)
    assert "text" not in digest

    spans = _spans(web_db, trace_id)
    names = {s["name"] for s in spans}
    assert "provider:okprov" in names
    assert "provider:failprov" in names
    prov = {s["name"]: s for s in spans}
    assert prov["provider:okprov"]["status"] == "success"
    assert prov["provider:okprov"]["duration_ms"] is not None
    assert prov["provider:failprov"]["status"] == "error"
    assert (prov["provider:failprov"]["error_code"] == "http_429"
            or (prov["provider:failprov"]["detail"] or {}).get("error_code") == "http_429")

    raw = web_db.read_bytes()
    assert query.encode() not in raw
    assert str(search_log).encode() not in raw


def test_web_search_author_logs(search_log, monkeypatch):
    class AuthorOk(OkProvider):
        supports_author_search = True

        async def search_author(self, author, limit=5, **kwargs):
            return [Paper(doi="10.1234/ok-1", title="By Author", sources=["okprov"])]

    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as client:
        api_state._state["providers"] = [AuthorOk()]
        r = client.get("/api/search-author", params={"author": "Jane Doe"})
    assert r.status_code == 200, r.text
    trace_id = r.headers.get("x-trace-id", "")
    assert TRACE_RE.match(trace_id)
    web_db = search_log / "search-web.db"
    root = _root_span(web_db, trace_id)
    assert root["name"] == "search_author"
    assert root["status"] == "success"
    assert (root["detail"] or {}).get("channel") == "web"
    assert b"Jane Doe" not in web_db.read_bytes()


def test_web_unset_env_logs_nowhere(tmp_path, monkeypatch):
    monkeypatch.delenv("JOSC_SEARCH_LOG_DIR", raising=False)
    monkeypatch.delenv("JOSC_WEB_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("JOSC_WEB_LIBRARY_WRITE", raising=False)
    monkeypatch.delenv("JOSC_OFFLINE", raising=False)
    monkeypatch.delenv("JOSC_ACTIVITY_DB", raising=False)
    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as client:
        api_state._state["providers"] = [OkProvider()]
        r = client.get("/api/search", params={"query": "nothing logged here"})
    assert r.status_code == 200, r.text
    assert not r.headers.get("x-trace-id")
    assert _tree(tmp_path) == []  # no stray activity/search db anywhere


def test_readonly_library_search_logs_only_to_search_dir(search_log, tmp_path, monkeypatch):
    root = tmp_path / "lib"
    cli.init(root)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(root))
    monkeypatch.delenv("JOSC_WEB_LIBRARY_WRITE", raising=False)
    monkeypatch.setenv("JOSC_OFFLINE", "1")
    before = _hash_tree(root)
    assert not (root / ".activity").exists()

    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as client:
        r = client.post("/api/library/search",
                        json={"query": "offline local words", "mode": "hybrid", "limit": 5})
    assert r.status_code == 200, r.text
    trace_id = r.headers.get("x-trace-id", "")
    assert TRACE_RE.match(trace_id)

    web_db = search_log / "search-web.db"
    assert web_db.exists()
    root_span = _root_span(web_db, trace_id)
    assert root_span["name"] == "library_search"
    assert root_span["status"] == "success"
    detail = root_span["detail"] or {}
    assert detail.get("channel") == "web"
    assert detail.get("mode") == "hybrid"
    assert detail.get("limit") == 5
    assert detail.get("result_count") == 0
    assert b"offline local words" not in web_db.read_bytes()

    # Library root byte-identical; no .activity created there.
    assert not (root / ".activity").exists()
    assert _hash_tree(root) == before


def test_provider_500_maps_to_http_5xx(search_log):
    class FiveHundred(FailProvider):
        async def search(self, query=None, limit=5, **kwargs):
            raise ProviderError("failprov", "HTTP 503: provider boom")

    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as client:
        api_state._state["providers"] = [FiveHundred()]
        r = client.get("/api/search", params={"query": "five hundred case"})
    assert r.status_code == 200, r.text
    trace_id = r.headers.get("x-trace-id", "")
    spans = _spans(search_log / "search-web.db", trace_id)
    bad = [s for s in spans if s["name"] == "provider:failprov"]
    assert bad, "provider span missing"
    assert bad[0]["status"] == "error"
    code = bad[0]["error_code"] or (bad[0]["detail"] or {}).get("error_code")
    assert code == "http_5xx"


def test_stored_rows_have_no_secrets_search_log(search_log):
    secret_query = "hidden zebraquokka token=supersecrettoken123 user@example.com 203.0.113.7"
    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as client:
        api_state._state["providers"] = [OkProvider()]
        r = client.get("/api/search", params={"query": secret_query, "author": "someone@example.com"})
    assert r.status_code == 200, r.text
    raw = (search_log / "search-web.db").read_bytes()
    for needle in (b"zebraquokka", b"supersecrettoken123", b"user@example.com",
                   b"someone@example.com", b"203.0.113.7"):
        assert needle not in raw, needle


# ---------------------------------------------------------------- S3 MCP


class ScopusStub:
    """``_build_server`` requires a provider named "scopus"."""

    name = "scopus"
    supports_search = True
    supports_filters = frozenset()
    supports_author_search = False
    supports_citations = False
    supports_references = False
    supports_related = False
    opt_out = False

    async def search(self, query=None, limit=5, **kwargs):
        return []


def _mcp_call(tool_name, args):
    """Call one tool on the real MCP server; return the text payload."""
    import json as _json

    from josc import server as srv
    from mcp import types

    async def run():
        server, fetcher, store = await srv._build_server()
        try:
            handler = server.request_handlers[types.CallToolRequest]
            request = types.CallToolRequest(
                method="tools/call",
                params=types.CallToolRequestParams(name=tool_name, arguments=args))
            out = await handler(request)
            return "".join(c.text for c in out.root.content if hasattr(c, "text"))
        finally:
            await fetcher.close()
            if store is not None:
                await store.store.close()

    text = asyncio.run(run())
    try:
        return _json.loads(text)
    except Exception:
        return {"raw": text}


@pytest.fixture
def mcp_providers(monkeypatch):
    """Patch provider building so MCP calls hit fake providers only."""
    from josc import server as srv

    state = {"providers": [ScopusStub()]}

    def fake_build(fetcher, opts):
        return list(state["providers"])

    monkeypatch.setattr(srv, "build_providers", fake_build)
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("JOSC_OFFLINE", raising=False)
    return state


def test_mcp_search_tools_log_to_mcp_db_only(search_log, mcp_providers, monkeypatch):
    mcp_providers["providers"] = [ScopusStub(), OkProvider()]
    monkeypatch.setenv("JOSC_SEARCH_LOG_DIR", str(search_log))
    payload = _mcp_call("search_all",
                        {"query": "mcp zebraquokka query", "limit_per_source": 5})
    assert payload.get("results"), payload
    mcp_db = search_log / "search-mcp.db"
    assert mcp_db.exists()
    assert not (search_log / "search-web.db").exists()
    traces = activity.recent(mcp_db, limit=10)
    assert traces, "no mcp traces recorded"
    assert "mcp:search_all" in {t["name"] for t in traces}
    raw = mcp_db.read_bytes()
    assert b"mcp zebraquokka query" not in raw
    assert b"zebraquokka" not in raw
    # Root span carries channel + digest + result_count.
    root = _root_span(mcp_db, traces[0]["trace_id"])
    assert root["name"] == "mcp:search_all"
    assert root["status"] == "success"
    detail = root["detail"] or {}
    assert detail.get("channel") == "mcp"
    assert detail.get("result_count") == 1
    assert "text" not in (detail.get("query_digest") or {})


def test_mcp_per_source_tool_logs(search_log, mcp_providers, monkeypatch):
    from josc import server as srv

    monkeypatch.setenv("JOSC_SEARCH_LOG_DIR", str(search_log))
    # A per-source tool for a real provider name; the fake providers list
    # decides what aggregator sees. Use the contract name list directly.
    tools = [t for t in srv.PER_SOURCE_TOOLS if t.startswith("search_")]
    if not tools:
        pytest.skip("no per-source tools in this environment")
    tool = tools[0]
    # Make the fake provider answer under that source name.
    source = tool.removeprefix("search_")

    class SourceOk(OkProvider):
        name = source

    mcp_providers["providers"] = [ScopusStub(), SourceOk()]
    payload = _mcp_call(tool, {"query": "per source words", "count": 5})
    assert isinstance(payload, dict)
    mcp_db = search_log / "search-mcp.db"
    assert mcp_db.exists()
    traces = activity.recent(mcp_db, limit=10)
    assert f"mcp:{tool}" in {t["name"] for t in traces}
    assert not (search_log / "search-web.db").exists()


def test_mcp_provider_error_span(search_log, mcp_providers, monkeypatch):
    """A failing provider ends its child span error/http_429, no raw text."""

    class Boom:
        name = "boomprov"
        supports_search = True
        supports_filters = frozenset()
        supports_author_search = False
        supports_citations = False
        supports_references = False
        supports_related = False
        opt_out = False

        async def search(self, query=None, limit=5, **kw):
            raise ProviderError("boomprov", "HTTP 429: too many requests")

    mcp_providers["providers"] = [ScopusStub(), Boom()]
    monkeypatch.setenv("JOSC_SEARCH_LOG_DIR", str(search_log))
    payload = _mcp_call("search_all",
                        {"query": "zebraquokka boom", "limit_per_source": 5})
    assert isinstance(payload, dict)
    mcp_db = search_log / "search-mcp.db"
    assert mcp_db.exists()
    assert not (search_log / "search-web.db").exists()
    found = False
    for t in activity.recent(mcp_db, limit=10):
        for s in _spans(mcp_db, t["trace_id"]):
            if s["name"] == "provider:boomprov":
                assert s["status"] == "error"
                code = s["error_code"] or (s["detail"] or {}).get("error_code")
                assert code == "http_429"
                found = True
    assert found, "provider:boomprov error span missing"
    raw = mcp_db.read_bytes()
    assert b"zebraquokka" not in raw


def test_mcp_unset_env_no_files(search_log, mcp_providers, monkeypatch):
    from josc import server as srv

    mcp_providers["providers"] = [ScopusStub(), OkProvider()]
    monkeypatch.delenv("JOSC_SEARCH_LOG_DIR", raising=False)
    payload = _mcp_call("search_all",
                        {"query": "no log words", "limit_per_source": 5})
    assert payload.get("results"), payload
    assert not (search_log / "search-mcp.db").exists()
    assert not (search_log / "search-web.db").exists()
    # Tool list unchanged (no new public tool).
    assert set(srv.TOOL_NAMES) == set(srv.UNIFIED_TOOLS) | set(srv.PER_SOURCE_TOOLS) | set(srv.SCIVAL_TOOLS) | set(srv.KEY_TOOLS) | set(srv.SCOPUS_DETAIL_TOOLS) | set(srv.SLR_TOOL_NAMES)


# ---------------------------------------------------------------- S4 access


def _access_record(full_path, method="GET", status=200, client="203.0.113.9"):
    return logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1,
        '%s - "%s %s HTTP/%s" %d',
        (client, method, full_path, "1.1", status), None)


@pytest.mark.parametrize("full_path", [
    "/mcp?token=supersecrettoken123",
    "/api/search?query=zebraquokka+secret&email=user@example.com",
    "/api/search-author?author=someone@example.com&token=abc123",
    "/api/library/papers?token=abc123",
    "/api/library/activity?limit=3&token=xyz",
])
@pytest.mark.parametrize("method,status", [("GET", 200), ("POST", 201), ("DELETE", 404)])
def test_access_filter_strips_query_and_client(full_path, method, status):
    record = _access_record(full_path, method=method, status=status)
    assert LibraryAccessLogFilter().filter(record) is True
    message = record.getMessage()
    for needle in ("supersecrettoken123", "zebraquokka", "secret",
                   "user@example.com", "someone@example.com", "abc123",
                   "xyz", "203.0.113.9", "token=", "email=", "query="):
        assert needle not in message, (needle, message)
    # Method, route (path only) and status are kept.
    assert f'"{method} {full_path.split("?", 1)[0]} HTTP/1.1"' in message
    assert message.rstrip().endswith(str(status))
    # Client address replaced.
    assert record.args[0] == "-"


def test_access_filter_ip_and_ipv6_client():
    for client in ("198.51.100.23", "2001:db8::1", "127.0.0.1:8793"):
        record = _access_record("/api/search?query=hiddenwords", client=client)
        LibraryAccessLogFilter().filter(record)
        message = record.getMessage()
        assert client not in message
        assert "hiddenwords" not in message
        assert '"GET /api/search HTTP/1.1"' in message


# ---------------------------------------------------------------- S5 CLI


def test_reader_cli_recent_trace_errors(search_log, capsys):
    db = search_log / "search-web.db"
    tid = "a" * 32
    with activity.bind(db, tid):
        with activity.span("search", channel="web"):
            pass
    assert db.exists()

    assert activity.main(["recent", "--db", str(db), "--limit", "5"]) == 0
    import json as _json
    payload = _json.loads(capsys.readouterr().out)
    assert payload["db"] == "search-web.db"
    assert payload["traces"][0]["trace_id"] == tid

    assert activity.main(["trace", "--db", str(db), "--trace-id", tid]) == 0
    payload = _json.loads(capsys.readouterr().out)
    assert payload["spans"][0]["name"] == "search"

    assert activity.main(["errors", "--db", str(db), "--hours", "1"]) == 0
    payload = _json.loads(capsys.readouterr().out)
    assert payload["errors"] == []


def test_reader_cli_never_creates_db(tmp_path, capsys):
    missing = tmp_path / "nope.db"
    assert activity.main(["recent", "--db", str(missing)]) == 0
    import json as _json
    payload = _json.loads(capsys.readouterr().out)
    assert payload["traces"] == []
    assert not missing.exists()
    assert activity.main(["errors", "--db", str(missing)]) == 0
    _json.loads(capsys.readouterr().out)
    assert not missing.exists()


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                    reason="chmod 000 does not block root")
def test_reader_cli_unreadable_db(search_log, capsys, monkeypatch):
    db = search_log / "search-web.db"
    tid = "b" * 32
    with activity.bind(db, tid):
        with activity.span("search", channel="web"):
            pass
    assert db.exists()
    # Readers' return values are unchanged for an unreadable DB.
    db.chmod(0o000)
    try:
        assert activity.recent(db) == []
        assert activity.trace(db, tid) == {"trace_id": tid, "spans": [],
                                            "tree": [], "diagnosis": []}
        assert activity.errors(db) == []
        cases = (["recent", "--db", str(db)],
                 ["trace", "--db", str(db), "--trace-id", tid],
                 ["errors", "--db", str(db)])
        for argv in cases:
            captured = capsys.readouterr()
            assert activity.main(argv) == 2
            captured = capsys.readouterr()
            assert captured.out == ""
            payload = json.loads(captured.err)
            assert payload == {"error": "cannot_read", "db": "search-web.db",
                               "hint": "run as the owner of the log volume"}
            assert captured.err.count("cannot_read") == 1
            # No traceback, no absolute path in the diagnostic.
            assert "PermissionError" not in captured.err
            assert "Traceback" not in captured.err
            assert str(search_log) not in captured.err
            assert str(db) not in captured.err
        # Restoring access returns the CLI to normal (exit 0, JSON on stdout).
        db.chmod(0o600)
        assert activity.main(["recent", "--db", str(db)]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["db"] == "search-web.db"
        assert payload["traces"][0]["trace_id"] == tid
    finally:
        db.chmod(0o600)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a non-root POSIX user")
def test_reader_cli_unreadable_dir(tmp_path, capsys):
    db = tmp_path / "locked" / "search-web.db"
    db.parent.mkdir()
    db.write_bytes(sqlite3.connect(str(db)).execute("SELECT 1").fetchone() and b"")
    db.parent.chmod(0o000)
    try:
        assert activity.main(["recent", "--db", str(db)]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert json.loads(captured.err) == {
            "error": "cannot_read", "db": "search-web.db",
            "hint": "run as the owner of the log volume"}
    finally:
        db.parent.chmod(0o700)


def test_reader_cli_missing_in_unreadable_dir(tmp_path, capsys):
    # A missing db under a parent that cannot be stat'ed is unreadable
    # too: nothing can be said about a file we cannot see. (As root the
    # stat succeeds and the old empty result is kept.)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("chmod 000 does not block root")
    db = tmp_path / "locked" / "missing.db"
    db.parent.mkdir()
    db.parent.chmod(0o000)
    try:
        assert activity.main(["recent", "--db", str(db)]) == 2
        captured = capsys.readouterr()
        payload = json.loads(captured.err)
        assert payload["error"] == "cannot_read"
        assert payload["db"] == "missing.db"
    finally:
        db.parent.chmod(0o700)


# ---------------------------------------------------------------- retention


def test_retention_prune_removes_old_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("JOSC_ACTIVITY_RETENTION_DAYS", "7")
    db_path = tmp_path / "search-web.db"
    activity.ensure_store(db_path)
    con = sqlite3.connect(str(db_path))
    try:
        now = time.time()
        con.execute(
            "INSERT INTO spans VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("old-old-old-old-old", "a" * 32, None, "search", "success",
             now - 30 * 86400, now - 30 * 86400 + 1, 1.0, None, None, "{}"))
        con.execute(
            "INSERT INTO spans VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("fresh-fresh-fresh-fr", "b" * 32, None, "search", "success",
             now, now, 1.0, None, None, "{}"))
        con.commit()
    finally:
        con.close()
    activity._reset_prune_for_tests()
    db = activity._open_db(db_path)
    try:
        activity._prune(db, db_path, force=True)
        ids = {r[0] for r in db.execute("SELECT span_id FROM spans")}
    finally:
        db.close()
    assert "old-old-old-old-old" not in ids
    assert "fresh-fresh-fresh-fr" in ids
