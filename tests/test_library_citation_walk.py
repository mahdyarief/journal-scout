"""Offline traversal with external aliases, duplicated work IDs and stale texts."""
import hashlib
import sqlite3
from contextlib import closing

import pytest

from josc.library.citation_walk import format_text, search
from josc.library.schema import GRAPH_SCHEMA


@pytest.fixture
def catalog():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript(GRAPH_SCHEMA)
        db.executescript("""
          CREATE TABLE papers(key TEXT PRIMARY KEY,title TEXT,year INTEGER,sha256 TEXT);
          CREATE TABLE paper_meta(paper_key TEXT PRIMARY KEY,openalex_id TEXT);
          CREATE TABLE paper_teks(paper_key TEXT PRIMARY KEY,teks TEXT,pdf_sha256 TEXT,
                                  text_sha256 TEXT,perlu_tinjau INTEGER);
          INSERT INTO paper_meta VALUES ('b','https://openalex.org/W2'),('c','W3'),('d','W3');
          INSERT INTO graph_nodes VALUES
            ('paper:w2','paper','W2','W2'),('paper:w3','paper','W3','W3'),
            ('paper:w4','paper','External','W4'),('topic:f','topic','Fraud',NULL),
            ('author:x','author','X',NULL);
        """)
        digest = hashlib.sha256(b"body").hexdigest()
        for key in "abcd":
            db.execute("INSERT INTO papers VALUES (?,?,2025,?)", (key, key.upper(), "a"*64))
            db.execute("INSERT INTO graph_nodes VALUES (?,'paper',?,?)",
                       ("paper:" + key, key.upper(), key))
            db.execute("INSERT INTO paper_teks VALUES (?,'body',?,?,?)",
                       (key, "a"*64, digest, int(key == "c")))
        db.executescript("""
          INSERT INTO graph_edges VALUES
            ('paper:a','paper:w2','cites',1,'openalex'),
            ('paper:a','paper:w3','cites',1,'openalex'),
            ('paper:w4','paper:a','related',1,'openalex-related'),
            ('paper:a','topic:f','has_topic',1,'openalex'),
            ('paper:b','topic:f','has_topic',1,'openalex'),
            ('author:x','paper:b','authored',1,'bib'),
            ('author:x','paper:a','authored',1,'bib');
          INSERT INTO citations VALUES ('a','W2',1), ('b','c',0), ('c','a',0), ('d','b',0),
                                       ('a','a',0);
        """)
        db.execute("PRAGMA query_only=on")
        yield db


def test_references_resolve_only_unique_ids_and_preserve_raw_edge(catalog):
    local, external = search(catalog, "references", "a")
    assert local["paper_key"] == "b" and local["text_verified"]
    assert local["path"] == [dict(citing="a", cited="b", raw_citing="a",
                                  raw_cited="W2", source="openalex")]
    assert not external["local"] and not external["text_verified"]
    assert external["paper_key"] is None and external["openalex_id"] == "W3"
    assert external["ambiguous_keys"] == ["c", "d"]
    assert "ID ambigu" in format_text([external])
    assert search(catalog, "references", "a", limit=1) == [local]


def test_reverse_alias_deduplicates_and_external_seed(catalog):
    inbound = search(catalog, "cited-by", "b")
    assert inbound == search(catalog, "cited-by", "https://openalex.org/W2")
    assert [hit["key"] for hit in inbound] == ["a", "d"]
    assert "b ← a" in format_text(inbound)
    assert search(catalog, "cited-by", "W3")[0]["key"] == "a"
    assert search(catalog, "references", "W4") == []
    assert "graf lokal" in format_text([])


def test_snowball_breadth_first_cycle_safe_and_preserves_direction(catalog):
    rows = search(catalog, "snowball", "a", depth=20)
    assert [(row["key"], row["depth"]) for row in rows] == [
        ("b", 1), ("c", 1), ("W3", 1), ("d", 2)]
    assert rows[1]["local"] and not rows[1]["text_verified"]
    assert "a → b ← d" in format_text(rows)
    assert search(catalog, "snowball", "a", depth=1) == rows[:3]
    assert search(catalog, "snowball", "a", limit=2) == rows[:2]


def test_similarity_distinguishes_shared_attributes_from_citations(catalog):
    similar, related = search(catalog, "similar", "a")
    assert similar["key"] == "b" and similar["score"] == 2
    assert similar["reasons"] == ["authored=X", "has_topic=Fraud"]
    assert related["key"] == "W4" and related["reasons"] == ["related"]
    assert related["title"] == "External" and "path" not in related
    assert "Fraud" in format_text([similar])


@pytest.mark.parametrize("args,kw", [
    (("references", "missing"), {}), (("cited-by", "a"), {"limit": 0}),
    (("cited-by", "https://unrelated.invalid/W2"), {}),
    (("snowball", "a"), {"depth": -1}), (("unknown", "b"), {}),
])
def test_bad_arguments(catalog, args, kw):
    with pytest.raises(ValueError):
        search(catalog, *args, **kw)
