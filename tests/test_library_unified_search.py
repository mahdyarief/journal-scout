"""search_unified contract tests with synthetic providers (offline, no network).

Covers Wave 8B W3 instructions point 3: external=false must not contact any
provider; external=true sends only the query string; provider failure keeps
local results; ambiguous normalized DOIs never map to an arbitrary local key;
limits apply; no PDF is stored and the collection is not modified.
"""
import asyncio
import hashlib
import sqlite3
from contextlib import closing

import pytest

from josc.library import cli
from josc.library.bridge import Library
from josc.library.build_chunks import build_one
from josc.models import Paper


class SyntheticProvider:
    """ProviderBase-shaped stub: records calls, returns fixed public hits."""
    supports_search = True
    supports_author_search = False
    supports_citations = False
    supports_references = False
    enricher = False
    opt_out = False
    supports_filters = frozenset()
    supports_tech_only = False
    last_query_note = None

    def __init__(self, name, hits=None, fail=False):
        self.name = name
        self.hits = hits or []
        self.fail = fail
        self.calls = []

    async def search(self, query=None, limit=5, **kwargs):
        self.calls.append({"query": query, "limit": limit, "kwargs": kwargs})
        if self.fail:
            raise RuntimeError(f"{self.name} unavailable (synthetic)")
        return list(self.hits)

    async def search_author(self, **kwargs):
        return []

    async def get(self, identifier):
        return None


HITS = [
    Paper(title="Local Forest Study", doi="10.1111/ABC", year=2024, sources=["synth"]),
    Paper(title="Ambiguous Work", doi="10.2222/dup", year=2023, sources=["synth"]),
    Paper(title="Elsewhere Paper", doi="10.9999/other", year=2022, sources=["synth"]),
    Paper(title="No DOI Work", doi=None, year=2021, sources=["synth"]),
]


def _seed(root):
    """Library with one searchable paper + a duplicate-DOI pair."""
    cli.init(root)
    with closing(sqlite3.connect(root / "pustaka.db")) as db:
        db.row_factory = sqlite3.Row
        rows = [
            ("local1", "Forest Study of Quokkas", "10.1111/abc", "Quokkas roam the forest floor."),
            ("dup1", "Ambiguous One", "10.2222/dup", "Ambiguous duplicate stub one."),
            ("dup2", "Ambiguous Two", "https://doi.org/10.2222/DUP", "Ambiguous duplicate stub two."),
        ]
        for key, title, doi, text in rows:
            sha = hashlib.sha256(key.encode()).hexdigest()
            db.execute("INSERT INTO papers(key,type,title,doi,sha256,raw_bib) VALUES(?,?,?,?,?,?)",
                       (key, "article", title, doi, sha, "@article{" + key + "}"))
            db.execute("INSERT INTO papers_fts(key,title) VALUES(?,?)", (key, title))
            db.execute("INSERT INTO paper_teks(paper_key,teks,panjang,sumber,diekstrak,pdf_sha256,text_sha256,perlu_tinjau)"
                       " VALUES(?,?,?,?,?,?,?,0)",
                       (key, text, len(text), "test", "now", sha, hashlib.sha256(text.encode()).hexdigest()))
            build_one(db, key)
        db.commit()


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "lib"
    _seed(root)
    return Library(root, []), root


def _call(lib, **args):
    asyncio.run(lib.tools())
    return asyncio.run(lib.call("search_unified", args)).structuredContent


def test_external_false_never_contacts_provider(library):
    lib, _root = library
    spy = SyntheticProvider("synth", HITS)
    lib.providers = [spy]
    result = _call(lib, query="quokkas forest", external=False)
    assert spy.calls == []
    assert result["external"] == [] and result["failed_sources"] == []
    assert result["local"]  # local search still works


def test_external_true_maps_unique_doi_only(library):
    lib, _root = library
    lib.providers = [SyntheticProvider("synth", HITS)]
    result = _call(lib, query="public forest study example", external=True)
    by_title = {h["title"]: h for h in result["external"]}
    assert by_title["Local Forest Study"]["local_key"] == "local1"
    assert by_title["Local Forest Study"]["ambiguous_doi"] is False
    # Duplicate normalized DOI must NOT be attached to an arbitrary key.
    assert by_title["Ambiguous Work"]["local_key"] is None
    assert by_title["Ambiguous Work"]["ambiguous_doi"] is True
    assert by_title["Elsewhere Paper"]["local_key"] is None
    assert by_title["No DOI Work"]["local_key"] is None
    # Only the query string left the host: no local titles/snippets sent.
    sent = lib.providers[0].calls[0]["query"]
    assert "quokka" not in sent.lower() and "forest study of quokkas" not in sent.lower()


def test_provider_failure_keeps_local_results(library):
    lib, _root = library
    lib.providers = [SyntheticProvider("bad", fail=True),
                     SyntheticProvider("good", HITS[:1])]
    result = _call(lib, query="quokkas", external=True)
    assert result["local"]
    assert "bad" in result["failed_sources"]
    assert result["external"] and result["external"][0]["title"] == "Local Forest Study"


def test_all_providers_fail_keeps_local_results(library):
    lib, _root = library
    lib.providers = [SyntheticProvider("bad", fail=True)]
    result = _call(lib, query="quokkas", external=True)
    assert result["local"] and result["external"] == []
    assert result["failed_sources"]


def test_external_search_does_not_store_or_modify_collection(library, tmp_path):
    lib, root = library
    lib.providers = [SyntheticProvider("synth", HITS)]
    before = sorted(p.name for p in (root / "paper").iterdir())
    _call(lib, query="public example query", external=True)
    after = sorted(p.name for p in (root / "paper").iterdir())
    assert before == after == []
    with closing(sqlite3.connect(root / "pustaka.db")) as db:
        assert db.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 3


def test_limit_applies_to_external(library):
    lib, _root = library
    lib.providers = [SyntheticProvider("synth", HITS)]
    result = _call(lib, query="public example", external=True, limit=2)
    assert len(result["external"]) <= 2
    assert len(result["local"]) <= 2
