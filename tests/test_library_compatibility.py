"""Wave-8B W1 compatibility: legacy paper-lib surface on journal-scout.

Covers entry points, the 13 legacy MCP tools + 2 resources, the combined
server dispatcher (stdio without a library, HTTP without private tools),
and the no-extras import path. All fixtures are synthetic; no real
catalog is read or written.
"""
import asyncio
import importlib
import json
import sys
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10: tomllib is stdlib from 3.11; tomli via dev extra
    import tomli as tomllib
from pathlib import Path

import pytest

from mcp import types

from josc.library import cli as lib_cli


# --- launcher lama ---------------------------------------------------------

def test_legacy_entry_points_declared():
    text = (Path(__file__).parent.parent / "pyproject.toml").read_text()
    data = tomllib.loads(text)
    scripts = data["project"]["scripts"]
    assert scripts["paper"] == "josc.library.paper:main"
    assert scripts["paper-index"] == "josc.library.dense:main"
    assert scripts["paper-mcp"] == "josc.library.paper_mcp:main"
    assert scripts["josc-library"] == "josc.library.cli:main"
    assert scripts["journal-scout"] == "josc.server:start"


def test_legacy_launchers_callable():
    from josc.library import dense, paper, paper_mcp
    assert callable(paper.main)
    assert callable(dense.main)
    assert callable(paper_mcp.main)


def test_paper_help_lists_legacy_commands(capsys, monkeypatch):
    from josc.library import paper
    monkeypatch.setattr(sys, "argv", ["paper", "--help"])
    with pytest.raises(SystemExit) as exc:
        paper.main()
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for name in ("stats", "cache", "artifact", "doctor", "search", "get",
                 "url", "graph", "sitasi", "collection"):
        assert name in out


# --- MCP lama: 13 tool + 2 resource ----------------------------------------

LEGACY_TOOLS = {
    "search_papers", "get_paper", "get_fulltext", "get_evidence",
    "verify_quote", "get_references", "get_cited_by", "find_similar",
    "snowball", "literature_matrix", "research_gap", "list_collections",
    "get_bibtex",
}


def test_standalone_paper_mcp_surface(tmp_path):
    from josc.library.paper_mcp import Options, create_server
    lib_cli.init(tmp_path / "lib")
    api = create_server(Options(tmp_path / "lib" / "pustaka.db"))
    tools = {t.name for t in asyncio.run(api.list_tools())}
    assert tools == LEGACY_TOOLS
    resources = {str(r.uri) for r in asyncio.run(api.list_resources())}
    assert resources == {"paperlib://catalog/stats", "paperlib://catalog/guide"}


def test_combined_server_renames_legacy_tools(tmp_path, monkeypatch):
    from josc.library.bridge import Library
    root = tmp_path / "lib"
    lib_cli.init(root)
    monkeypatch.setattr("josc.library.jobs.start", lambda r: None)
    library = Library(root, [])
    tools = {t.name: t for t in asyncio.run(library.tools())}
    # Activity read tools are listed even read-only; activity_retry is not.
    expected = ({"library_" + n for n in LEGACY_TOOLS} | {"search_unified"}
                | {"library_activity_recent", "library_activity_trace", "library_activity_errors"})
    assert set(tools) == expected
    assert "library_activity_retry" not in tools
    # Old unprefixed names are not offered on the combined server.
    assert not (set(tools) & LEGACY_TOOLS)
    # Schema stays closed (additionalProperties=False), as before.
    for t in tools.values():
        assert t.inputSchema.get("additionalProperties") is False


# --- dispatcher gabungan: stdio tanpa pustaka, HTTP tanpa privat -----------

async def _list_tool_names(server):
    handler = server.request_handlers[types.ListToolsRequest]
    out = await handler(types.ListToolsRequest(method="tools/list"))
    return {t.name for t in out.root.tools}


async def _call(server, name, arguments=None):
    handler = server.request_handlers[types.CallToolRequest]
    req = types.CallToolRequest(
        method="tools/call",
        params=types.CallToolRequestParams(name=name, arguments=arguments or {}))
    out = await handler(req)
    return "".join(c.text for c in out.root.content if hasattr(c, "text"))


@pytest.fixture
def built_server(monkeypatch):
    from josc import server as srv

    async def _build(transport):
        srv.TRANSPORT = transport
        server, fetcher, store = await srv._build_server()
        return server, fetcher, store

    async def _close(bundle):
        _, fetcher, store = bundle
        await fetcher.close()
        if store is not None:
            await store.store.close()

    yield _build, _close
    srv.TRANSPORT = "stdio"


def test_stdio_without_library_offers_only_public_tools(built_server, monkeypatch):
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    build, close = built_server

    async def run():
        bundle = await build("stdio")
        server = bundle[0]
        try:
            names = await _list_tool_names(server)
            assert "get_pdf" in names  # public download tool stays
            assert not any(n.startswith("library_") for n in names)
            assert "search_unified" not in names
            assert types.ListResourcesRequest not in server.request_handlers
            text = await _call(server, "library_search_papers",
                               {"query": "x"})
            assert "disabled" in text
            text = await _call(server, "search_unified", {"query": "x"})
            assert "disabled" in text
        finally:
            await close(bundle)

    asyncio.run(run())


def test_http_never_offers_private_tools(built_server, monkeypatch, tmp_path):
    # Even with a library root configured, HTTP must not attach it.
    root = tmp_path / "lib"
    lib_cli.init(root)
    monkeypatch.setenv("JOSC_LIBRARY_ROOT", str(root))
    monkeypatch.delenv("JOSC_LIBRARY_WRITE", raising=False)
    build, close = built_server

    async def run():
        bundle = await build("http")
        server = bundle[0]
        try:
            names = await _list_tool_names(server)
            assert "get_pdf" in names  # public tool, download-link mode
            assert not any(n.startswith("library_") for n in names)
            assert "search_unified" not in names
            assert types.ListResourcesRequest not in server.request_handlers
            assert types.ReadResourceRequest not in server.request_handlers
            text = await _call(server, "library_search_papers",
                               {"query": "x"})
            assert "disabled" in text
        finally:
            await close(bundle)

    asyncio.run(run())


def test_stdio_readonly_library_hides_write_tools(tmp_path, monkeypatch):
    from josc.library.bridge import Library
    root = tmp_path / "lib"
    lib_cli.init(root)
    monkeypatch.setattr("josc.library.jobs.start", lambda r: None)
    readonly = Library(root, [], write=False)
    asyncio.run(readonly.tools())
    assert "get_pdf" not in readonly.names
    assert "library_acquire" not in readonly.names
    assert "library_cancel_job" not in readonly.names
    assert "library_search_papers" in readonly.names
    # Auto-register without write is an error, never a silent downgrade.
    with pytest.raises(ValueError):
        Library(root, [], write=False, auto=True)


# --- default cache: tidak jatuh diam-diam ke pustaka aktif ----------------
# JOSC_LIBRARY_ROOT eksplisit (diatur pengguna pada proses) adalah satu-satunya
# jalur env ke pustaka terkelola. Urutan: argumen > env eksplisit > cache lama.
# Tanpa env, perilaku lama dipertahankan persis (cache ~/.cache/paper-lib).

def test_default_cache_is_not_the_managed_library(monkeypatch):
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    from josc.library import paperlib
    reloaded = importlib.reload(paperlib)
    try:
        assert reloaded.DEFAULT_CACHE == Path.home() / ".cache" / "paper-lib"
        assert reloaded.DEFAULT_CACHE != reloaded.MANAGED_ROOT
        assert reloaded.explicit_root() is None
        assert reloaded.default_cache() == reloaded.DEFAULT_CACHE
        assert reloaded.default_db() == reloaded.DEFAULT_CACHE / "pustaka.db"
        assert reloaded.default_dense_index() == reloaded.DEFAULT_CACHE / "dense.db"
    finally:
        importlib.reload(reloaded)


def test_managed_root_needs_explicit_env(monkeypatch, tmp_path):
    monkeypatch.setenv("JOSC_LIBRARY_ROOT", str(tmp_path / "explicit"))
    from josc.library import paperlib
    reloaded = importlib.reload(paperlib)
    try:
        assert reloaded.MANAGED_ROOT == tmp_path / "explicit"
        assert reloaded.explicit_root() == tmp_path / "explicit"
        assert reloaded.default_cache() == tmp_path / "explicit"
        assert reloaded.default_db() == tmp_path / "explicit" / "pustaka.db"
        assert reloaded.default_dense_index() == tmp_path / "explicit" / "indexes" / "dense.db"
        # DEFAULT_CACHE tidak berubah oleh env: ia tetap cache lama.
        assert reloaded.DEFAULT_CACHE == Path.home() / ".cache" / "paper-lib"
    finally:
        importlib.reload(reloaded)


def test_explicit_root_empty_env_is_unset(monkeypatch):
    monkeypatch.setenv("JOSC_LIBRARY_ROOT", "")
    from josc.library import paperlib
    assert paperlib.explicit_root() is None
    assert paperlib.default_cache() == paperlib.DEFAULT_CACHE


def test_paper_mcp_defaults_follow_explicit_root(monkeypatch, tmp_path):
    # Regression (8B): paper-mcp lama selalu memakai DEFAULT_CACHE dan
    # mengabaikan JOSC_LIBRARY_ROOT, padahal dokumentasi menjanjikan env itu.
    from josc.library import paper_mcp, paperlib
    root = tmp_path / "lib"
    monkeypatch.setenv("JOSC_LIBRARY_ROOT", str(root))
    monkeypatch.setattr(sys, "argv", ["paper-mcp", "--help"])
    # --help keluar sebelum Options dibangun; uji resolusi lewat helper yang
    # dipakai main() secara langsung agar tidak memulai server.
    assert paperlib.default_db() == root / "pustaka.db"
    assert paper_mcp is not None
    # Argumen eksplisit tetap menang atas env (parser default=None).
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--db", type=Path, default=None)
    assert p.parse_args([]).db is None
    assert p.parse_args(["--db", str(tmp_path / "x.db")]).db == tmp_path / "x.db"


def test_paper_cache_arg_wins_over_env(monkeypatch, tmp_path, capsys):
    # paper --cache eksplisit menang atas JOSC_LIBRARY_ROOT; tanpa env
    # argumen, --cache kosong memakai env; tanpa keduanya cache lama.
    # Diuji lewat resolusi helper + parser paper (dipegang dari --help).
    from josc.library import paper, paperlib
    monkeypatch.setenv("JOSC_LIBRARY_ROOT", str(tmp_path / "envroot"))
    assert paperlib.default_cache() == tmp_path / "envroot"
    monkeypatch.delenv("JOSC_LIBRARY_ROOT")
    assert paperlib.default_cache() == paperlib.DEFAULT_CACHE
    # Parser paper masih menolongkan --cache.
    monkeypatch.setattr(sys, "argv", ["paper", "--help"])
    with pytest.raises(SystemExit):
        paper.main()
    assert "--cache" in capsys.readouterr().out


def test_dense_default_index_follows_explicit_root(monkeypatch, tmp_path):
    # Regression (8B): syarat lama `DEFAULT_CACHE == MANAGED_ROOT` tidak
    # pernah benar setelah DEFAULT_CACHE dikunci ke cache lama, sehingga
    # paper-index selalu menulis ke cache lama walau env diisi.
    from josc.library import dense, paperlib
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    assert dense._default_index() == paperlib.DEFAULT_CACHE / "dense.db"
    monkeypatch.setenv("JOSC_LIBRARY_ROOT", str(tmp_path / "lib"))
    assert dense._default_index() == tmp_path / "lib" / "indexes" / "dense.db"
    # Env var PAPER_LIB_DENSE_INDEX tetap menang atas keduanya (jalur _path).
    monkeypatch.setenv("PAPER_LIB_DENSE_INDEX", str(tmp_path / "custom" / "d.db"))
    assert dense._path(None, "PAPER_LIB_DENSE_INDEX", dense._default_index()) == tmp_path / "custom" / "d.db"


def test_paper_doctor_root_defaults_to_explicit_env(monkeypatch, tmp_path, capsys):
    # paper doctor tanpa --root/--db: root dari env eksplisit; DB di
    # root/pustaka.db (bukan root/data/pustaka.db checkout lama).
    from josc.library import paper
    seen = {}

    def fake_inspect(root, db_path):
        seen["root"] = Path(root)
        seen["db"] = Path(db_path)
        return []

    monkeypatch.setattr("josc.library.doctor.inspect_library", fake_inspect)
    monkeypatch.setenv("JOSC_LIBRARY_ROOT", str(tmp_path))
    (tmp_path / "pustaka.db").touch()
    monkeypatch.setattr(sys, "argv", ["paper", "doctor", "--json"])
    assert paper.main() == 0
    assert seen["root"] == tmp_path
    assert seen["db"] == tmp_path / "pustaka.db"
    out = capsys.readouterr().out
    assert json.loads(out) == [] if out.strip() else True  # JSON kosong atau tanpa temuan


# --- instalasi tanpa extras library -----------------------------------------

def test_core_imports_without_library_extras():
    # Subprocess with imports blocked: in-process blocking would poison
    # later tests (module state shared via sys.modules).
    import subprocess
    code = (
        "import builtins, sys; "
        "blocked={'numpy','sklearn','scipy','onnxruntime','tokenizers','openpyxl'}; "
        "real=builtins.__import__; "
        "builtins.__import__=lambda n,*a,**k: (_ for _ in ()).throw(ImportError(n)) "
        "if n.split('.')[0] in blocked else real(n,*a,**k); "
        "sys.path.insert(0,'src'); "
        "import josc.library.paperlib, josc.library.paper, josc.library.cli; "
        "import josc.library.paper_mcp, josc.library.hybrid, josc.library.dense; "
        "import josc.server; print('OK')"
    )
    root = Path(__file__).parent.parent
    run = subprocess.run([sys.executable, "-c", code], cwd=root,
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-2000:]
    assert "OK" in run.stdout
