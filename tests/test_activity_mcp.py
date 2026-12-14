"""Phase 4: activity MCP tools on the private stdio library server only.

Tools: library_activity_recent / library_activity_trace /
library_activity_errors (read-only, always listed with a library root) and
library_activity_retry (only with JOSC_LIBRARY_WRITE=1). They must never
appear on the public HTTP transport, never appear without a library root,
and the read tools must work on a read-only mounted root whose activity
DB may be missing (empty results, nothing written).
"""
import asyncio
import os
from pathlib import Path
import sqlite3
import sys

import pytest

from josc import activity
from josc.library import cli, jobs
from josc.library.bridge import Library

READ_TOOLS = {"library_activity_recent", "library_activity_trace", "library_activity_errors"}


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.delenv("JOSC_ACTIVITY_DB", raising=False)
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("JOSC_LIBRARY_WRITE", raising=False)
    lib = tmp_path / "lib"
    cli.init(lib)
    monkeypatch.setattr(jobs, "start", lambda root: None)
    return lib


def _seed(root, trace_id="a" * 32):
    store = activity.store_for(root)
    with activity.bind(store, trace_id):
        with activity.span("save_to_library", items=1):
            with activity.span("download_pdf", host="example.org"):
                pass
    with activity.bind(store, "b" * 32):
        with pytest.raises(RuntimeError):
            with activity.span("download_pdf") as handle:
                handle.error_code = "http_429"
                raise RuntimeError("slow down")
    return store


def _lib(root, write=False):
    lib = Library(root, [], write=write)
    asyncio.run(lib.tools())
    return lib


def _call(lib, name, args=None):
    return asyncio.run(lib.call(name, args or {})).structuredContent


def test_read_tools_listed_without_write_retry_absent(root):
    lib = _lib(root)
    assert READ_TOOLS <= set(lib.names)
    assert "library_activity_retry" not in lib.names


def test_retry_tool_present_only_with_write(root):
    lib = _lib(root, write=True)
    assert "library_activity_retry" in lib.names
    assert READ_TOOLS <= set(lib.names)


def test_recent_trace_errors_on_seeded_data(root):
    _seed(root)
    lib = _lib(root)

    recent = _call(lib, "library_activity_recent", {"limit": 10})
    ids = [t["trace_id"] for t in recent["traces"]]
    assert ids == ["b" * 32, "a" * 32]
    assert recent["traces"][0]["status"] == "error"
    assert recent["traces"][0]["error_code"] == "http_429"
    assert recent["traces"][1]["root"] == "save_to_library"

    errors_only = _call(lib, "library_activity_recent", {"status": "error"})
    assert [t["trace_id"] for t in errors_only["traces"]] == ["b" * 32]
    by_name = _call(lib, "library_activity_recent", {"name": "save_to_library"})
    assert [t["trace_id"] for t in by_name["traces"]] == ["a" * 32]

    trace = _call(lib, "library_activity_trace", {"trace_id": "a" * 32})
    assert [s["name"] for s in trace["spans"]] == ["save_to_library", "download_pdf"]
    assert trace["tree"][0]["children"][0]["name"] == "download_pdf"

    errors = _call(lib, "library_activity_errors", {"hours": 1})
    assert errors["errors"][0]["error_code"] == "http_429"
    assert errors["errors"][0]["count"] == 1

    # Unknown trace id: empty result, not an error.
    unknown = _call(lib, "library_activity_trace", {"trace_id": "f" * 32})
    assert unknown["spans"] == []


def test_trace_rejects_invalid_id(root):
    lib = _lib(root)
    with pytest.raises(Exception):
        _call(lib, "library_activity_trace", {"trace_id": "not-a-trace"})


def test_missing_store_returns_empty_and_writes_nothing(root):
    store = activity.store_for(root)
    assert not store.exists()
    lib = _lib(root)  # read-only: no JOSC_LIBRARY_WRITE
    assert _call(lib, "library_activity_recent")["traces"] == []
    assert _call(lib, "library_activity_trace", {"trace_id": "c" * 32})["spans"] == []
    assert _call(lib, "library_activity_errors")["errors"] == []
    assert not store.exists()
    assert not store.parent.exists()


def test_readonly_root_missing_db_works(root):
    # Read-only mounted library root: dir 0555, no .activity at all.
    root.chmod(0o555)
    try:
        lib = _lib(root)
        assert READ_TOOLS <= set(lib.names)
        assert _call(lib, "library_activity_recent")["traces"] == []
        assert _call(lib, "library_activity_errors")["errors"] == []
        assert not (root / ".activity").exists()
    finally:
        root.chmod(0o755)


def test_retry_requeues_failed_item_and_is_idempotent(root, monkeypatch):
    started = []
    monkeypatch.setattr(jobs, "start", lambda r: started.append(r))
    job_id = jobs.submit(root, "mcp-retry",
                         [dict(alias="10.1_x", identifier="10.1/mcp")])["job_id"]
    con = sqlite3.connect(str(root / "pustaka.db"))
    try:
        con.execute(
            "UPDATE library_items SET state='failed', error='x', "
            "result='{\"error_code\": \"no_open_pdf\"}' WHERE job_id=?", (job_id,))
        con.commit()
    finally:
        con.close()

    lib = _lib(root, write=True)
    result = _call(lib, "library_activity_retry", {"job_id": job_id})
    assert result["job_id"] == job_id
    assert result["items"][0]["status"] == "queued"
    assert result["items"][0]["error_code"] is None
    assert started == [root]  # worker kicked once

    # Idempotent: nothing failed now, terminal state returned unchanged.
    again = _call(lib, "library_activity_retry", {"job_id": job_id})
    assert again["items"][0]["status"] == "queued"


def test_no_library_tools_when_root_unset(monkeypatch):
    from josc import server as srv
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    srv.TRANSPORT = "stdio"

    async def run():
        server, fetcher, store = await srv._build_server()
        try:
            from mcp import types
            handler = server.request_handlers[types.ListToolsRequest]
            out = await handler(types.ListToolsRequest(method="tools/list"))
            return {t.name for t in out.root.tools}
        finally:
            await fetcher.close()
            if store is not None:
                await store.store.close()

    try:
        names = asyncio.run(run())
    finally:
        srv.TRANSPORT = "stdio"
    assert not (READ_TOOLS & names)
    assert "library_activity_retry" not in names


def test_http_transport_lists_no_activity_tools(root, monkeypatch):
    from josc import server as srv
    from mcp import types
    monkeypatch.setenv("JOSC_LIBRARY_ROOT", str(root))
    monkeypatch.setenv("JOSC_LIBRARY_WRITE", "1")
    srv.TRANSPORT = "http"

    async def run():
        server, fetcher, store = await srv._build_server()
        try:
            handler = server.request_handlers[types.ListToolsRequest]
            out = await handler(types.ListToolsRequest(method="tools/list"))
            return {t.name for t in out.root.tools}
        finally:
            await fetcher.close()
            if store is not None:
                await store.store.close()

    try:
        names = asyncio.run(run())
    finally:
        srv.TRANSPORT = "stdio"
    assert not (READ_TOOLS & names)
    assert "library_activity_retry" not in names
    assert not any(n.startswith("library_") for n in names)


@pytest.mark.skipif(os.name != "posix", reason="POSIX launcher only")
async def test_stdio_lists_activity_tools(root, tmp_path):
    """Real launcher over stdio with JOSC_LIBRARY_ROOT set lists the tools."""
    import anyio
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    _seed(root)
    repo = Path(__file__).resolve().parents[1]
    launcher = Path(sys.executable).with_name("journal-scout")
    if not launcher.exists():
        pytest.fail("journal-scout launcher missing from the test environment")
    env = {k: v for k, v in os.environ.items()
           if k not in ("JOSC_LIBRARY_ROOT", "JOSC_LIBRARY_RESEARCH_DB",
                        "JOSC_TRANSPORT", "JOSC_ACTIVITY_DB")}
    env.update({
        "JOSC_LIBRARY_ROOT": str(root),
        "JOSC_LIBRARY_WRITE": "0",
        "JOSC_LIBRARY_AUTO_EMBED": "0",
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    })
    params = StdioServerParameters(command=str(launcher), args=[], env=env, cwd=str(repo))
    with anyio.fail_after(60):
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                assert READ_TOOLS <= tools
                assert "library_activity_retry" not in tools
                recent = await session.call_tool("library_activity_recent", {"limit": 5})
                assert recent.isError is False
                ids = [t["trace_id"] for t in recent.structuredContent["traces"]]
                assert "a" * 32 in ids
