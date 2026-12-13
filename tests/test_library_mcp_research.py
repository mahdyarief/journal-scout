"""Exercise the MCP research tools through the SDK with a read-only catalog."""
import asyncio
from contextlib import closing, nullcontext
import hashlib
import sqlite3

import pytest

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from josc.library.build_chunks import build_one
from josc.library.schema import GRAPH_SCHEMA
from josc.library import mcp_research


@pytest.fixture
def call():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript(GRAPH_SCHEMA)
        db.executescript("""
            CREATE TABLE papers(key PRIMARY KEY,title,author,year,sha256,file_path,raw_bib);
            CREATE TABLE paper_meta(paper_key PRIMARY KEY,openalex_id);
            CREATE TABLE paper_teks(paper_key PRIMARY KEY,teks,pdf_sha256,text_sha256,perlu_tinjau);
            INSERT INTO graph_nodes VALUES ('p1','paper','A','a'), ('p2','paper','B','b');
            INSERT INTO graph_edges VALUES ('p1','p2','related',1,'openalex');
            INSERT INTO citations VALUES ('a','b',0), ('b','W99',1);
        """)
        for key in ("a", "b"):
            body = ("Metode: Penelitian ini menggunakan survei rekam medis.\f"
                    f"Keterbatasan penelitian ini adalah ukuran sampel {key}.")
            db.execute("INSERT INTO papers VALUES (?,?,?,2026,?,?,?)",
                       (key, key.upper(), "Test", key * 64, f"{key}.pdf", (f"@article{{{key}}}" if key == "a" else
                      '@article{b,title={Public},FiLe={/private/one.pdf},pdf="two.pdf",filepath={hidden\nthree.pdf}}')))
            db.execute("INSERT INTO paper_teks VALUES (?,?,?,?,0)",
                       (key, body, key * 64, hashlib.sha256(body.encode()).hexdigest()))
            build_one(db, key)
        db.commit()
        db.execute("PRAGMA query_only=ON")

        def keys(name):
            return {None: None, "empty": [], "selected": ["b"]}[name]

        server = FastMCP("test")
        mcp_research.register(server.tool, lambda: nullcontext(db), keys, None)

        def invoke(name, **arguments):
            _, structured = asyncio.run(server.call_tool(name, arguments))
            return structured

        yield invoke


def test_citation_directions_and_similarity(call):
    assert call("get_references", key="a")["results"][0]["key"] == "b"
    assert call("get_cited_by", key="b")["results"][0]["key"] == "a"
    assert call("find_similar", key="b")["results"][0]["reasons"] == ["related"]
    assert len(call("snowball", key="a", depth=1)["results"]) == 1
    external = call("snowball", key="a")["results"][1]
    assert external["key"] == "W99" and not external["local"] and not external["text_verified"]
    assert [step["cited"] for step in external["path"]] == ["b", "W99"]


def test_mcp_bibtex_strips_private_fields(call):
    assert call("get_bibtex", key="b") == {"paper_key": "b", "bibtex": "@article{b, title={Public}}"}


def test_bibtex_catalog_lookup_only(call):
    assert call("get_bibtex", key="a") == {"paper_key": "a", "bibtex": "@article{a}"}
    with pytest.raises(ToolError):
        call("get_bibtex", key="' OR 1=1 --")


def test_matrix_and_gap_preserve_original_page_and_scope(call):
    matrix = call("literature_matrix", collection="selected")
    assert matrix["provisional"] and len(matrix["rows"]) == 1
    row = matrix["rows"][0]
    assert row["paper_key"] == "b" and row["findings"] is None
    assert row["limitations"]["page_start"] == 2
    gap = call("research_gap", query="rekam medis", collection="selected", limit=1)
    assert gap["papers"] == ["b"] and gap["limitations"] == [row["limitations"]]
    assert gap["notice"]
    assert len(call("literature_matrix", query="rekam medis", limit=1)["rows"]) == 1
    assert call("literature_matrix", collection="empty")["rows"] == []
    assert call("research_gap", collection="empty", query="rekam medis")["papers"] == []


@pytest.mark.parametrize("name, arguments", [
    ("literature_matrix", {}),
    ("literature_matrix", dict(collection="   ")),
    ("literature_matrix", dict(query="x"*501)),
    ("get_bibtex", dict(key="a\0")),
    ("literature_matrix", dict(query="rekam", limit=11)),
    ("research_gap", dict(query="", limit=1)),
    ("get_references", dict(key="b", limit=0)),
    ("get_cited_by", dict(key="a", limit=21)),
    ("find_similar", dict(key="a", limit=True)),
    ("snowball", dict(key="a", depth=4)),
    ("get_bibtex", dict(key="k" * 257)),
])
def test_invalid_arguments(call, name, arguments):
    with pytest.raises(ToolError):
        call(name, **arguments)
