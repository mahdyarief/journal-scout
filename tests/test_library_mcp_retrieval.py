"""SDK-level tests on an isolated catalog, without model downloads."""
import asyncio
from contextlib import closing, nullcontext
import hashlib
from josc.library.schema import initialize
import sqlite3
from types import SimpleNamespace

import pytest

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from josc.library.build_chunks import build_one
from josc.library import mcp_retrieval


@pytest.fixture
def call():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        initialize(db)
        for key, text in (
            ("a", "First page.\fHasil\nAkurasi   koding membaik.\n" + ("teks " * 1800) + "\f\f"),
            ("b", "Akurasi koding membaik."),
            ("c", "Akurasi koding belum diverifikasi.\f"),
        ):
            title = f"Paper {key}"
            db.execute("INSERT INTO papers(key,type,title,sha256,raw_bib) VALUES(?,?,?,?,?)",
                       (key, "article", title, key * 64, "@article{" + key + "}"))
            db.execute("INSERT INTO papers_fts(key,title) VALUES(?,?)", (key, title))
            db.execute("INSERT INTO paper_teks(paper_key,teks,panjang,sumber,diekstrak,pdf_sha256,"
                       "text_sha256,perlu_tinjau) VALUES(?,?,?,'test','now',?,?,?)",
                       (key, text, len(text), key * 64, hashlib.sha256(text.encode()).hexdigest(), key == "c"))
            build_one(db, key)
        db.commit()
        db.execute("PRAGMA query_only=ON")
        server = FastMCP("test")
        mcp_retrieval.register(server.tool, lambda: nullcontext(db),
                               lambda name: {None: None, "empty": [], "one": ["b"]}[name],
                               SimpleNamespace(index=None, model_dir=None))

        def invoke(name, **args):
            _, structured = asyncio.run(server.call_tool(name, args))
            return structured
        yield invoke


def test_metadata_and_scoped_search(call):
    rows = call("search_papers", query="Paper a", mode="metadata")["results"]
    assert [r["paper_key"] for r in rows] == ["a"]
    assert call("get_paper", key="a")["text_verified"] is True
    assert call("get_paper", key="c")["text_verified"] is False
    for tool in ("search_papers", "get_evidence"):
        assert call(tool, query="akurasi", collection="empty")["results"] == []
        rows = call(tool, query="akurasi koding", collection="one", limit=1)["results"]
        assert [r["paper_key"] for r in rows] == ["b"]
        assert "teks" not in rows[0]
        assert all(r["paper_key"] != "c" for r in call(tool, query="akurasi")["results"])


def test_page_boundaries_and_continuation(call):
    first = call("get_fulltext", key="a")
    assert first["text"] == "First page." and first["next_page"] == 2
    page = call("get_fulltext", key="a", page=2)
    assert len(page["text"]) == page["next_offset"] == 8000
    assert page["page_count"] == 3 and page["next_page"] is None
    continuation = call("get_fulltext", key="a", page=2, offset=page["next_offset"])
    assert continuation["next_offset"] is None and continuation["start"] == page["end"]
    assert continuation["next_page"] == 3
    blank = call("get_fulltext", key="a", page=3)
    assert blank["text"] == "" and blank["next_page"] is None
    assert call("get_fulltext", key="b")["page"] is None


def test_quote_is_case_sensitive_and_page_bounded(call):
    result = call("verify_quote", key="a", quote="Akurasi koding", page=2)
    assert result["verified"] and result["match"] == "whitespace"
    source = result["source"]
    assert source["quote"] == "Akurasi   koding" and source["pdf_sha256"] == "a" * 64
    assert source["start"] == len("First page.\fHasil\n")
    assert call("verify_quote", key="a", quote="Akurasi   koding")["match"] == "exact"
    assert not call("verify_quote", key="a", quote="Akurasi koding", page=1)["verified"]
    assert not call("verify_quote", key="a", quote="akurasi koding")["verified"]
    assert not call("verify_quote", key="a", quote=".*")["verified"]
    assert call("verify_quote", key="b", quote="koding")["source"]["page_start"] is None


@pytest.mark.parametrize(("tool", "args"), [
    ("get_paper", dict(key="' OR 1=1 --")),
    ("get_fulltext", dict(key="a", page=4)),
    ("get_fulltext", dict(key="a", offset=-1)),
    ("get_fulltext", dict(key="a", offset=99999)),
    ("get_fulltext", dict(key="c")),
    ("verify_quote", dict(key="b", quote="koding", page=1)),
    ("verify_quote", dict(key="a", quote="  ")),
    ("verify_quote", dict(key="a", quote="a" * 2001)),
    ("get_evidence", dict(query="a", limit=21)),
    ("search_papers", dict(query="a", mode="pickle")),
    ("search_papers", dict(query=" ", limit=1)),
])
def test_invalid_requests_fail(call, tool, args):
    with pytest.raises(ToolError):
        call(tool, **args)


def test_meaningless_queries_return_empty(call):
    for q in ("!!! ??? ...", "the and of to", "yang dan di dari", "--- ,,,"):
        for tool in ("search_papers", "get_evidence"):
            for mode in ("bm25", "metadata", "hybrid") if tool == "search_papers" else ("bm25", "hybrid"):
                assert call(tool, query=q, mode=mode)["results"] == [], (tool, q, mode)


def test_bm25_or_fallback_finds_paraphrase_terms(call):
    # AND over all tokens would miss "akurasi membaik" partial overlap queries;
    # fallback OR terbatas must still respect collection scope. Partial hits
    # stay visible but are weak=True with coverage (Wave 8B W3 contract).
    rows = call("search_papers", query="akurasi xyzunknownterm", mode="bm25")["results"]
    assert rows and rows[0]["paper_key"] in {"a", "b"}
    assert rows[0]["weak"] is True and rows[0]["coverage"] == 0.5
    assert call("search_papers", query="akurasi xyzunknownterm", mode="bm25", collection="empty")["results"] == []


def test_default_mode_is_hybrid_without_model(call):
    # No dense index in fixture: hybrid default must degrade to lexical
    # with degraded flag, not crash, and still find lexical hits.
    rows = call("search_papers", query="akurasi koding")["results"]
    assert rows
    assert all(r.get("degraded") == "lexical_only" for r in rows)


def test_identifier_query_is_meaningful(call):
    # DOI-shaped query must not be treated as meaningless (may return []).
    result = call("search_papers", query="10.1234/example.doi", mode="bm25")
    assert result["results"] == []


def test_evidence_bm25_mode_weak_flag_no_row_get(call):
    # Regression: evidence.search(mode='bm25') iterated sqlite3.Row and
    # called hit.get('weak') -> AttributeError. BM25 path must return
    # dict-shaped hits with weak/degraded keys present.
    result = call("get_evidence", query="akurasi koding", mode="bm25", limit=2)
    assert result["mode"] == "bm25"
    assert result["results"]
    for row in result["results"]:
        assert "weak" in row and "degraded" in row and "coverage" in row
        assert row["weak"] is False  # full AND hit on both terms
