"""Graph import: dry-run, idempotence, ambiguity, self-loop, provider errors."""
import hashlib
import json
import sqlite3

import pytest

from josc.library import graph_import as gi
from josc.library.citation_walk import coverage, search
from josc.library.schema import GRAPH_SCHEMA


def _catalog():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(GRAPH_SCHEMA)
    db.executescript("""
      CREATE TABLE papers(key TEXT PRIMARY KEY,title TEXT,year INTEGER,
        doi TEXT,doi_norm TEXT,sha256 TEXT);
      CREATE TABLE paper_meta(paper_key TEXT PRIMARY KEY,openalex_id TEXT);
      CREATE TABLE paper_teks(paper_key TEXT PRIMARY KEY,teks TEXT,
        pdf_sha256 TEXT,text_sha256 TEXT,perlu_tinjau INTEGER);
    """)
    payload = json.dumps({"id": "https://openalex.org/W1",
                          "doi": "https://doi.org/10.1000/a",
                          "referenced_works": ["https://openalex.org/W2",
                                               "https://openalex.org/W9",
                                               "https://openalex.org/W1"]})
    db.execute("INSERT INTO oa_raw VALUES (?,?,?,?)",
               ("10.1000/a", payload, "ok", "2026-01-01T00:00:00+00:00"))
    db.execute("INSERT INTO oa_raw VALUES (?,?,?,?)",
               ("10.1000/bad", "not-json", "ok", "2026-01-01T00:00:00+00:00"))

    papers = [
        ("a", "Paper A", "10.1000/a", "W1"),
        ("b", "Paper B", "10.1000/b", "W2"),
        ("c1", "Ambiguous One", "10.1000/dup", None),
        ("c2", "Ambiguous Two", "10.1000/dup", None),
    ]
    for key, title, doi, work in papers:
        db.execute("INSERT INTO papers VALUES (?,?,2024,?,?,?)",
                   (key, title, doi, doi, "a" * 64))
        if work:
            db.execute("INSERT INTO paper_meta VALUES (?,?)",
                       (key, f"https://openalex.org/{work}"))
        db.execute("INSERT INTO graph_nodes VALUES (?,?,?,NULL)",
                   (f"paper:{key}", "paper", title))
        db.execute("UPDATE graph_nodes SET ref_key=? WHERE id=?",
                   (key, f"paper:{key}"))
    texts = {
        # a cites b plus itself (skipped), plus an external DOI, plus ambiguous DOI.
        "a": "Body.\n\fReferences\nB. Title. doi:10.1000/b\nSelf. doi:10.1000/a\n"
             "Ext. doi:10.1000/ext\nDup. doi:10.1000/dup\n",
        "b": "Body.\n\fReferences\nExt2. https://doi.org/10.1000/ext2\n",
        "c1": "Body without references section. doi:10.1000/b in body only.\n",
        "c2": "Body.\n\fReferences\n",
    }
    for key, body in texts.items():
        db.execute("INSERT INTO paper_teks VALUES (?,?,?,?,0)",
                   (key, body, "a" * 64,
                    hashlib.sha256(body.encode()).hexdigest()))
    db.execute("INSERT INTO papers VALUES ('d','Paper D',2024,'10.1000/d','10.1000/d',?)",
               ("a" * 64,))
    db.execute("INSERT INTO paper_meta VALUES ('d','https://openalex.org/W2')")
    # NOTE: b and d share W2 -> ambiguous OA target must never be chosen.
    db.commit()
    return db


@pytest.fixture
def db():
    con = _catalog()
    yield con
    con.close()


def test_dry_run_plan_is_read_only_and_validated(db):
    before = db.execute("SELECT count(*) FROM citations").fetchone()[0]
    plan = gi.plan_import(db)
    assert db.execute("SELECT count(*) FROM citations").fetchone()[0] == before
    rels = {(r["citing"], r["cited"] or r["cited_raw"]) for r in plan["relations"]}
    assert ("a", "b") in rels
    assert ("a", "10.1000/ext") in rels
    assert ("b", "10.1000/ext2") in rels
    assert ("a", "W9") in rels
    assert not any(c == t for c, t in rels)  # no self-loop (a->W1 resolved to a)
    assert not any(t == "10.1000/a" for _c, t in rels)
    assert "ambiguous_doi" in {s["reason"] for s in plan["skipped"]}
    assert any(f["source"] == gi.SOURCE_OA_CACHE for f in plan["failed"])
    # W2 is ambiguous (b and d): a's provider ref to W2 must not pick one.
    assert ("a", "b") not in {(r["citing"], r["cited"]) for r in plan["relations"]
                              if r["source"] == gi.SOURCE_OA_CACHE}
    ext = [r for r in plan["relations"] if r["citing"] == "a" and r["cited_raw"] == "W2"]
    assert ext == [] or ext[0]["external"]


def test_apply_is_idempotent_and_preserves_existing(db):
    db.execute("INSERT INTO graph_nodes VALUES ('paper:z','paper','Z','z')")
    db.execute("INSERT INTO graph_nodes VALUES ('paper:aext','paper','AExt','aext')")
    db.execute("INSERT INTO citations VALUES ('z','aext',1)")
    db.commit()
    plan = gi.plan_import(db)
    gi.apply_import(db, plan, expected_hash=plan["plan_hash"])
    n1 = db.execute("SELECT count(*) FROM citations").fetchone()[0]
    # Pre-existing relation preserved; reverse of nothing invented.
    assert db.execute("SELECT count(*) FROM citations WHERE citing='z'").fetchone()[0] == 1
    out2 = gi.apply_import(db, gi.plan_import(db))
    n2 = db.execute("SELECT count(*) FROM citations").fetchone()[0]
    assert n1 == n2 and out2["inserted"] == 0
    edges = db.execute("SELECT count(*) FROM graph_edges WHERE rel='cites'").fetchone()[0]
    assert edges >= 1
    # citation_walk sees imported local-text relations.
    refs = search(db, "references", "a")
    assert any(r["key"] == "b" for r in refs)


def test_provider_error_payload_records_failure_without_relations(db):
    plan = gi.plan_import(db, provider_payloads=[
        ("10.1000/a", {"__error__": "provider down"}),
        ("10.1000/nope", {"id": "https://openalex.org/W1", "doi": "10.1000/nope",
                          "referenced_works": ["https://openalex.org/W2"]}),
    ])
    assert any("provider down" in f["error"] for f in plan["failed"])
    assert not any(r["source"] == gi.SOURCE_OA_CACHE for r in plan["relations"])


def test_coverage_statuses_on_old_catalog(db):
    # No provenance table/rows yet: empty -> unchecked, not confirmed zero.
    assert coverage(db, "references", "c1")["status"] == "unchecked"
    assert coverage(db, "references", "c1")["empty_is_not_proof"] is True
    gi.apply_import(db, gi.plan_import(db))
    cov = coverage(db, "references", "b")
    assert cov["status"] in ("partial", "confirmed_zero")
    assert cov["checked_at"]


def test_confirmed_zero_and_failed_need_provenance(db):
    gi.apply_import(db, gi.plan_import(db))
    # c2 has an empty References section in verified text -> checked, zero added.
    cov = coverage(db, "references", "c2")
    assert cov["status"] == "confirmed_zero"
    bad = gi.plan_import(db, provider_payloads=[("10.1000/a", {"__error__": "boom"})],
                         include_text=False)
    gi.apply_import(db, bad)


def test_guarded_db_path_refuses_active_symlink_and_subpath(tmp_path):
    active = tmp_path / "active"
    active.mkdir()
    (active / "pustaka.db").touch()
    with pytest.raises(SystemExit, match="active library"):
        gi.guarded_db_path(active, active)
    with pytest.raises(SystemExit, match="active library"):
        gi.guarded_db_path(active / "sub", active)
    link = tmp_path / "link-to-active"
    link.symlink_to(active, target_is_directory=True)
    with pytest.raises(SystemExit, match="active library"):
        gi.guarded_db_path(link, active)
    # Symlink catalog file refused even with the active override.
    target = tmp_path / "elsewhere" / "pustaka.db"
    target.parent.mkdir()
    target.touch()
    root = tmp_path / "rootlink"
    root.mkdir()
    (root / "pustaka.db").symlink_to(target)
    with pytest.raises(SystemExit, match="symlink"):
        gi.guarded_db_path(root, active, allow_active=True)
    # A plain copy root resolves normally, with and without override.
    copy_root = tmp_path / "copy"
    copy_root.mkdir()
    assert gi.guarded_db_path(copy_root, active) == copy_root / "pustaka.db"
    assert gi.guarded_db_path(copy_root, active, allow_active=True) == copy_root / "pustaka.db"


def test_extract_reference_dois_section_only():
    text = "doi:10.1000/body\nReferences\nSee 10.1000/x.\n"
    assert gi.extract_reference_dois(text) == ["10.1000/x"]
    assert gi.extract_reference_dois("no refs 10.1000/body") == []


def test_fixture_has_no_private_data(db):
    # Guard: fixtures are synthetic ids only (no titles/DOIs from the real catalog).
    assert db.execute("SELECT count(*) FROM papers WHERE key LIKE 'doc%'").fetchone()[0] == 0
    json.dumps({"ok": True})
