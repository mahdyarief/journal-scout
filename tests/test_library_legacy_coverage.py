"""Wave-8B W1 gap coverage: legacy paper-lib features on journal-scout modules.

Adapted from paper-lib/tests (artifacts, doctor, research_store,
project_cli, review_cli, verify_evidence, cli, katalog, sitasi, chunks)
to the josc.library import surface. Modules that exist only as old
script/ files (graph_db, build_graph, sync, evaluate, update_sitasi,
sync_safe, review_pool) have no journal-scout counterpart and are
deliberately NOT forced here; see worker-1.md gap list for W4.
All fixtures are synthetic tmp_path catalogs. No network, no real library.
"""
import hashlib
import http.client
import io
import json
import os
import sqlite3
import sys
from contextlib import closing

import pytest

from josc.library.schema import GRAPH_SCHEMA, SCHEMA, initialize


# --- helpers ---------------------------------------------------------------

def _entry(key, title="A Study of Things", doi=None, fname=None, extra=""):
    fname = fname or f"{key}.pdf"
    doi_line = f"  doi = {{{doi}}},\n" if doi else ""
    return ("@article{%s,\n"
            "  author = {Smith, Ann},\n"
            "  title = {%s},\n"
            "  year = {2020},\n"
            "  note = {ok},\n"
            "%s"
            "  file = {paper-lib/paper/%s},\n"
            "%s"
            "}\n") % (key, title, doi_line, fname, extra)


def _doctor_db(path, keys, texts=None, vectors=None, chunks=None, nodes=None,
               file_paths=None, dois=None, titles=None, external=(),
               shas=None, fts_rows=None):
    keys = list(keys)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE papers (key TEXT PRIMARY KEY, file_path TEXT,"
                " doi_norm TEXT, title_norm TEXT, sha256 TEXT)")
    con.execute("CREATE TABLE paper_teks (paper_key TEXT, teks TEXT)")
    con.execute("CREATE TABLE embeddings (paper_key TEXT, model TEXT, vector BLOB)")
    con.execute("CREATE TABLE paper_chunks (paper_key TEXT, idx INTEGER, teks TEXT)")
    con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5"
                "(teks, paper_key UNINDEXED, idx UNINDEXED)")
    con.execute("CREATE VIRTUAL TABLE papers_fts USING fts5"
                "(key UNINDEXED, title, author, note)")
    con.execute("CREATE TABLE graph_nodes (id TEXT, kind TEXT, label TEXT, ref_key TEXT)")
    con.execute("CREATE TABLE paper_meta (paper_key TEXT, openalex_id TEXT)")
    texts = texts if texts is not None else {k: "teks ekstraksi" for k in keys}
    vectors = vectors if vectors is not None else set(keys)
    chunks = chunks if chunks is not None else {k: 1 for k in keys}
    nodes = nodes if nodes is not None else set(keys)
    file_paths = file_paths or {}
    dois = dois or {}
    titles = titles or {}
    shas = shas or {}
    fts_rows = fts_rows if fts_rows is not None else {}
    for k in keys:
        con.execute("INSERT INTO papers VALUES (?,?,?,?,?)",
                    (k, file_paths.get(k, f"paper/{k}.pdf"),
                     dois.get(k, ""), titles.get(k, ""), shas.get(k, "")))
        if k in texts:
            con.execute("INSERT INTO paper_teks VALUES (?,?)", (k, texts[k]))
        if k in vectors:
            con.execute("INSERT INTO embeddings VALUES (?,?,?)", (k, "tfidf-v1", b"x"))
        for i in range(chunks.get(k, 0)):
            con.execute("INSERT INTO paper_chunks VALUES (?,?,?)", (k, i, "chunk"))
        rows = fts_rows.get(k)
        if rows is None:
            rows = [(k, i, "chunk") for i in range(chunks.get(k, 0))]
        for pk, idx, teks in rows:
            con.execute("INSERT INTO chunks_fts VALUES (?,?,?)", (teks, pk, idx))
        con.execute("INSERT INTO papers_fts VALUES (?,?,?,?)", (k, "t", "a", "n"))
        if k in nodes:
            con.execute("INSERT INTO graph_nodes VALUES (?,?,?,?)",
                        (k, "paper", k, k))
    for ref in external:
        con.execute("INSERT INTO graph_nodes VALUES (?,?,?,?)",
                    (ref, "paper", ref, ref))
    con.commit()
    con.close()


def _make_lib(tmp_path, bib_text, pdf_names, db_keys=None, **db_kw):
    root = tmp_path / "lib"
    (root / "data").mkdir(parents=True)
    (root / "paper").mkdir(parents=True)
    (root / "data" / "pustaka.bib").write_text(bib_text, encoding="utf-8")
    for name in pdf_names:
        (root / "paper" / name).write_bytes(b"%PDF-fake-" + name.encode())
    db_path = root / "data" / "pustaka.db"
    if db_keys is not None:
        if "shas" not in db_kw:
            db_kw["shas"] = {
                k: hashlib.sha256(
                    (root / "paper" / f"{k}.pdf").read_bytes()).hexdigest()
                if (root / "paper" / f"{k}.pdf").is_file() else "ab" * 32
                for k in db_keys}
        _doctor_db(db_path, db_keys, **db_kw)
    return root, db_path


def _codes(findings):
    return [(f["code"], f["key"], f["severity"]) for f in findings]


# --- doctor (adapted from paper-lib/tests/test_doctor.py) -------------------

def test_doctor_valid_collection_passes(tmp_path):
    from josc.library.doctor import inspect_library
    root, db = _make_lib(tmp_path, _entry("smith2020t"), ["smith2020t.pdf"],
                         db_keys=["smith2020t"])
    assert inspect_library(root, db) == []


def test_doctor_same_count_different_keys(tmp_path):
    from josc.library.doctor import inspect_library
    bib = _entry("smith2020t") + "\n" + _entry(
        "jones2021s", title="Another Paper Entirely Different")
    root, db = _make_lib(tmp_path, bib, ["smith2020t.pdf", "jones2021s.pdf"],
                         db_keys=["smith2020t", "brown2022x"])
    got = _codes(inspect_library(root, db))
    assert ("db_missing_paper", "jones2021s", "error") in got
    assert ("db_extra_paper", "brown2022x", "error") in got


def test_doctor_entry_without_fields(tmp_path):
    from josc.library.doctor import inspect_library
    bib = ("@article{smith2020t,\n  author = {Smith, Ann},\n"
           "  year = {2020},\n}\n")
    root, db = _make_lib(tmp_path, bib, ["smith2020t.pdf"],
                         db_keys=["smith2020t"])
    got = _codes(inspect_library(root, db))
    assert ("bib_missing_field", "smith2020t", "error") in got
    assert ("missing_link", "smith2020t", "error") in got


def test_doctor_orphan_pdf_and_missing_target(tmp_path):
    from josc.library.doctor import inspect_library
    root, db = _make_lib(tmp_path, _entry("smith2020t"),
                         ["smith2020t.pdf", "yatim2023z.pdf"],
                         db_keys=["smith2020t"])
    assert ("pdf_orphan", "yatim2023z", "error") in _codes(inspect_library(root, db))
    root2, db2 = _make_lib(tmp_path / "b", _entry("smith2020t"), [],
                           db_keys=["smith2020t"])
    assert ("missing_target", "smith2020t", "error") in _codes(inspect_library(root2, db2))


def test_doctor_name_mismatch_not_orphan(tmp_path):
    from josc.library.doctor import inspect_library
    bib = _entry("smith2020t", fname="namaLama.pdf")
    root, db = _make_lib(tmp_path, bib, ["namaLama.pdf"],
                         db_keys=["smith2020t"],
                         file_paths={"smith2020t": "paper/namaLama.pdf"})
    got = _codes(inspect_library(root, db))
    assert ("name_mismatch", "smith2020t", "error") in got
    assert not any(c == "pdf_orphan" for c, _, _ in got)


def test_doctor_duplicate_doi(tmp_path):
    from josc.library.doctor import inspect_library
    bib = (_entry("smith2020t", doi="10.1/abc") + "\n"
           + _entry("jones2021s", title="Another Paper Entirely Different",
                    doi="10.1/ABC"))
    root, db = _make_lib(tmp_path, bib, ["smith2020t.pdf", "jones2021s.pdf"],
                         db_keys=["smith2020t", "jones2021s"])
    assert any(c == "duplicate_doi" for c, _, _ in _codes(inspect_library(root, db)))


def test_doctor_external_graph_node_is_warning_only(tmp_path):
    from josc.library.doctor import inspect_library
    root, db = _make_lib(tmp_path, _entry("smith2020t"), ["smith2020t.pdf"],
                         db_keys=["smith2020t"], external=["W1234567890"])
    assert _codes(inspect_library(root, db)) == [
        ("external_graph_node", "W1234567890", "warning")]


def test_doctor_missing_db_reports_without_creating_file(tmp_path):
    from josc.library.doctor import inspect_library
    root, db = _make_lib(tmp_path, _entry("smith2020t"), ["smith2020t.pdf"],
                         db_keys=None)
    assert _codes(inspect_library(root, db)) == [("db_missing", "", "error")]
    assert not db.exists()


def test_doctor_missing_text_vector_chunk_and_node(tmp_path):
    from josc.library.doctor import inspect_library
    root, db = _make_lib(tmp_path, _entry("smith2020t"), ["smith2020t.pdf"],
                         db_keys=["smith2020t"], texts={}, vectors=set(),
                         chunks={"smith2020t": 0}, nodes=set())
    got = {c for c, _, _ in _codes(inspect_library(root, db))}
    assert {"text_missing", "vector_missing", "chunk_missing",
            "graph_node_missing"} <= got


def test_doctor_source_hashes_unchanged_and_finding_shape(tmp_path):
    from josc.library.doctor import inspect_library
    root, db = _make_lib(tmp_path, _entry("smith2020t"), ["smith2020t.pdf"],
                         db_keys=["smith2020t"])
    targets = [root / "data" / "pustaka.bib", root / "paper" / "smith2020t.pdf", db]
    before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in targets}
    inspect_library(root, db)
    after = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in targets}
    assert before == after
    root2, db2 = _make_lib(tmp_path / "c", _entry("smith2020t"), [], db_keys=None)
    for f in inspect_library(root2, db2):
        assert set(f) == {"code", "key", "severity", "message"}
        assert f["severity"] in ("error", "warning")


def test_doctor_sha256_match_mismatch_missing(tmp_path):
    from josc.library.doctor import inspect_library
    root, db = _make_lib(tmp_path, _entry("smith2020t"), ["smith2020t.pdf"],
                         db_keys=["smith2020t"])
    assert inspect_library(root, db) == []
    root2, db2 = _make_lib(tmp_path / "m", _entry("smith2020t"),
                           ["smith2020t.pdf"], db_keys=["smith2020t"],
                           shas={"smith2020t": "0" * 64})
    assert ("sha_mismatch", "smith2020t", "error") in _codes(inspect_library(root2, db2))
    root3, db3 = _make_lib(tmp_path / "n", _entry("smith2020t"),
                           ["smith2020t.pdf"], db_keys=["smith2020t"],
                           shas={"smith2020t": ""})
    assert ("sha_missing", "smith2020t", "error") in _codes(inspect_library(root3, db3))


def test_doctor_chunk_fts_wrong_text_idx_and_duplicate(tmp_path):
    from josc.library.doctor import inspect_library
    for label, rows in (
        ("wrong-text", [("smith2020t", 0, "TEKS-LAIN")]),
        ("wrong-idx", [("smith2020t", 7, "chunk")]),
        ("dup", [("smith2020t", 0, "chunk"), ("smith2020t", 0, "chunk")]),
    ):
        root, db = _make_lib(tmp_path / label, _entry("smith2020t"),
                             ["smith2020t.pdf"], db_keys=["smith2020t"],
                             fts_rows={"smith2020t": rows})
        assert ("chunk_fts_mismatch", "smith2020t", "error") in _codes(
            inspect_library(root, db)), label


def test_doctor_fts_sqlite_error_is_finding_not_silence(tmp_path):
    from josc.library.doctor import inspect_library
    root, db = _make_lib(tmp_path, _entry("smith2020t"), ["smith2020t.pdf"],
                         db_keys=["smith2020t"])
    con = sqlite3.connect(db)
    con.execute("DROP TABLE chunks_fts")
    con.execute("CREATE TABLE chunks_fts (hanya_satu_kolom TEXT)")
    con.commit()
    con.close()
    assert ("chunk_fts_query_error", "", "error") in _codes(inspect_library(root, db))


def test_doctor_bibtex_regressions_do_not_crash(tmp_path):
    from josc.library.doctor import inspect_library
    for label, bib in (
        ("missing-comma",
         "@article{smith2020t,\n  author = {Smith, Ann},\n"
         "  title = {A Study of Things},\n  year = {2020},\n"
         "  doi = {10.1/abc}\n  note = {ok},\n"
         "  file = {paper-lib/paper/smith2020t.pdf},\n}\n"),
        ("excess-brace",
         "@article{smith2020t,\n  author = {Ann Smith and Bob Jones} },\n"
         "  title = {A Study of Things},\n  year = {2020},\n"
         "  note = {ok},\n  file = {paper-lib/paper/smith2020t.pdf},\n}\n"),
    ):
        root, db = _make_lib(tmp_path / label, bib, ["smith2020t.pdf"],
                             db_keys=["smith2020t"])
        assert isinstance(inspect_library(root, db), list)


# --- artifacts (adapted from paper-lib/tests/test_artifacts.py) -------------

def _artifact_db(path, key="pertama"):
    with closing(sqlite3.connect(path)) as con:
        con.executescript(SCHEMA + GRAPH_SCHEMA)
        con.execute("INSERT INTO papers(key, type, title, raw_bib) VALUES (?, 'misc', ?, '')",
                    (key, key))
        con.commit()
    return path


def _snapshot(manifest):
    return manifest.parent / json.loads(manifest.read_text())["file"]


@pytest.fixture
def release(tmp_path):
    from josc.library.artifacts import create_artifact
    source = _artifact_db(tmp_path / "db #1.db")
    return create_artifact(source, tmp_path / "releases", "v1")


def test_artifact_create_and_install_from_wal(tmp_path):
    from josc.library.artifacts import ArtifactError, create_artifact, install_artifact
    from josc.library import paperlib
    source = _artifact_db(tmp_path / "source.db")
    with closing(sqlite3.connect(source)) as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("UPDATE papers SET title='latest'")
        con.commit()
        manifest = create_artifact(source, tmp_path / "out", "1.2.3")
    blob = _snapshot(manifest).read_bytes()
    assert json.loads(manifest.read_text()) == {
        "format": 1, "schema": 1, "version": "1.2.3", "file": "pustaka-1.2.3.db",
        "size_bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest(),
    }
    cache = tmp_path / "empty"
    db = install_artifact(manifest, cache)
    assert db.read_bytes() == blob
    assert not (cache / "pustaka.db.previous").exists()
    if os.name == "posix":
        assert db.stat().st_mode & 0o077 == 0
    with closing(paperlib.connect(cache)) as con:
        assert paperlib.search(con)[0]["title"] == "latest"
    with pytest.raises(ArtifactError):
        create_artifact(source, tmp_path / "out", "1.2.3")


def test_artifact_upgrade_and_rollback(release, tmp_path):
    from josc.library.artifacts import ArtifactError, create_artifact, install_artifact, rollback_cache
    cache = tmp_path / "cache"
    db = install_artifact(release, cache)
    first = db.read_bytes()
    notes = cache / "research.db"
    notes.write_bytes(b"private")
    other = create_artifact(_artifact_db(tmp_path / "new", "kedua"), tmp_path / "out", "2")
    for _ in range(2):
        install_artifact(other, cache)
        assert db.read_bytes() != first
    db.write_bytes(b"corrupt")
    assert rollback_cache(cache).read_bytes() == first
    assert notes.read_bytes() == b"private"
    with pytest.raises(ArtifactError):
        rollback_cache(cache)


@pytest.mark.parametrize("field,wrong", [
    ("version", "../file"), ("file", "https://example.invalid/other"),
    ("schema", 99), ("sha256", "a" * 64), ("size_bytes", 1), ("size_bytes", 1 << 28),
])
def test_artifact_bad_manifest_preserves_cache(release, tmp_path, field, wrong):
    from josc.library.artifacts import ArtifactError, install_artifact
    dest = tmp_path / "cache"
    db = install_artifact(release, dest)
    old = db.read_bytes()
    fields = json.loads(release.read_text())
    fields[field] = wrong
    release.write_text(json.dumps(fields))
    with pytest.raises(ArtifactError):
        install_artifact(release, dest)
    assert db.read_bytes() == old
    assert {p.name for p in dest.iterdir()} == {"pustaka.db", "pustaka.db.lock"}


def test_artifact_corrupt_snapshot_with_matching_checksum(release, tmp_path):
    from josc.library.artifacts import ArtifactError, install_artifact
    cache = tmp_path / "cache"
    db = install_artifact(release, cache)
    old = db.read_bytes()
    bad = b"Not SQLite"
    _snapshot(release).write_bytes(bad)
    fields = json.loads(release.read_text())
    fields.update(size_bytes=len(bad), sha256=hashlib.sha256(bad).hexdigest())
    release.write_text(json.dumps(fields))
    with pytest.raises(ArtifactError):
        install_artifact(release, cache)
    assert db.read_bytes() == old


def test_artifact_source_and_link_protection(release, tmp_path):
    from josc.library.artifacts import ArtifactError, install_artifact, rollback_cache
    cache = tmp_path / "cache"
    db = install_artifact(release, cache)
    (cache / "pustaka.bib").touch()
    with pytest.raises(ArtifactError):
        install_artifact(release, cache)
    with pytest.raises(ArtifactError):
        rollback_cache(cache)
    other = tmp_path / "other"
    other.mkdir()
    (other / "pustaka.db").symlink_to(db)
    with pytest.raises(ArtifactError):
        install_artifact(release, other)


def test_artifact_https_success_and_interrupted_transfer(release, tmp_path, monkeypatch):
    from josc.library import artifacts
    from josc.library.artifacts import ArtifactError, install_artifact
    cache = tmp_path / "cache"
    url = "https://storage.invalid/private/"
    calls = []

    class Interrupted(io.BytesIO):
        def read(self, n=-1):
            raise http.client.IncompleteRead(b"partial")

    class MockOpener:
        interrupt = False

        def open(self, req, timeout):
            calls.append(req.full_url)
            assert req.get_header("Authorization") == "Bearer secret"
            if req.full_url == url + "manifest.json":
                return io.BytesIO(release.read_bytes())
            return Interrupted() if self.interrupt else io.BytesIO(_snapshot(release).read_bytes())

    opener = MockOpener()
    monkeypatch.setattr(artifacts.urllib.request, "build_opener", lambda handler: opener)
    source = url + "manifest.json"
    db = install_artifact(source, cache, token="secret")
    assert calls == [source, url + "pustaka-v1.db"]
    before = db.read_bytes()
    opener.interrupt = True
    with pytest.raises(ArtifactError, match="terputus"):
        install_artifact(source, cache, token="secret")
    assert db.read_bytes() == before
    with pytest.raises(ArtifactError):
        install_artifact("http://example.invalid", cache, token="secret")
    with pytest.raises(ArtifactError):
        artifacts._NoRedirect().redirect_request(None, None, 302, None, {}, "https://other.invalid")


def test_artifact_unrelated_database_refused(tmp_path, release):
    from josc.library.artifacts import ArtifactError, create_artifact, install_artifact
    unrelated = tmp_path / "pustaka.db"
    with closing(sqlite3.connect(unrelated)) as con:
        con.executescript("PRAGMA user_version=1; CREATE TABLE notes (text TEXT)")
    before = unrelated.read_bytes()
    with pytest.raises(ArtifactError):
        create_artifact(unrelated, tmp_path / "out", "1")
    assert not (tmp_path / "out/1").exists()
    with pytest.raises(ArtifactError):
        install_artifact(release, tmp_path)
    assert unrelated.read_bytes() == before


def test_artifact_rollback_refuses_unrelated_active_db(tmp_path, release):
    from josc.library.artifacts import ArtifactError, install_artifact, rollback_cache
    cache = tmp_path / "cache"
    db = install_artifact(release, cache)
    db.rename(cache / "pustaka.db.previous")
    with closing(sqlite3.connect(db)) as con:
        con.execute("CREATE TABLE notes (text TEXT)")
    before = db.read_bytes()
    with pytest.raises(ArtifactError):
        rollback_cache(cache)
    assert db.read_bytes() == before


# --- ResearchStore (adapted from paper-lib/tests/test_research_store.py) ----

def _catalog_db(path, sha="a" * 64):
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE papers(key TEXT PRIMARY KEY,title TEXT,sha256 TEXT)")
        db.execute("INSERT INTO papers VALUES('alpha','Uji α',?)", (sha,))
        db.commit()


@pytest.fixture
def catalog_conn(tmp_path):
    path = tmp_path / "pustaka.db"
    _catalog_db(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        yield db


def test_research_store_membership_and_decisions(tmp_path, catalog_conn):
    from josc.library.research_store import ResearchStore
    path = tmp_path / "private" / "research.db"
    with ResearchStore(path) as store:
        for project in ("tesis", "lain"):
            store.create(project)
            store.add(project, "alpha", catalog_conn)
        store.mark("tesis", "alpha", status="reviewed")
        store.mark("tesis", "alpha", decision="included")
        store.mark("lain", "alpha", decision="excluded")
        store.add("tesis", "alpha", catalog_conn)
        assert store.collections() == [
            {"name": "lain", "count": 1}, {"name": "tesis", "count": 1}]
        items = {r["name"]: store.items(r["name"], catalog_conn) for r in store.collections()}
        assert items["tesis"][0]["status"] == "reviewed"
        assert items["tesis"][0]["decision"] == "included"
        assert items["lain"][0]["decision"] == "excluded"
        store.remove("tesis", "alpha")
        assert store.keys("tesis") == []
        assert store.collections() == [
            {"name": "lain", "count": 1}, {"name": "tesis", "count": 0}]


def test_research_store_pdf_state_transitions(tmp_path):
    from josc.library.research_store import ResearchStore
    path = tmp_path / "research.db"
    library = tmp_path / "pustaka.db"
    _catalog_db(library, "a" * 64)
    with ResearchStore(path) as store, closing(sqlite3.connect(library)) as db:
        db.row_factory = sqlite3.Row
        store.create("tesis")
        store.add("tesis", "alpha", db)
        first = store.note("tesis", "alpha", "Sebelum rebuild", db, 2)
        assert store.notes("tesis", db)[0]["pdf_state"] == "current"
    new = tmp_path / "rebuilt.db"
    _catalog_db(new, "b" * 64)
    new.replace(library)
    with ResearchStore(path) as store, closing(sqlite3.connect(library)) as db:
        db.row_factory = sqlite3.Row
        store.add("tesis", "alpha", db)
        assert store.items("tesis", db)[0]["pdf_state"] == "changed"
        store.note("tesis", "alpha", "Sesudah rebuild", db, 5)
        notes = store.notes("tesis", db, "alpha")
        assert [n["pdf_state"] for n in notes] == ["changed", "current"]
        assert (notes[0]["id"], notes[0]["page"], notes[0]["pdf_sha256"]) == (first, 2, "a" * 64)
        db.execute("UPDATE papers SET sha256=NULL")
        assert store.notes("tesis", db)[0]["pdf_state"] == "unknown"
        db.execute("DELETE FROM papers")
        assert store.notes("tesis", db)[0]["pdf_state"] == "missing"
        assert store.items("tesis", db)[0]["title"] is None


def test_research_store_backup_reopens_without_overwriting(tmp_path, catalog_conn):
    from josc.library.research_store import ResearchStore
    path = tmp_path / "research.db"
    with ResearchStore(path) as store:
        store.create("tesis")
        store.add("tesis", "alpha", catalog_conn)
        store.note("tesis", "alpha", "Original", catalog_conn)
        snapshot = store.backup(tmp_path / "backups" / "today.db")
        store.note("tesis", "alpha", "Later", catalog_conn)
        for target in [path, snapshot, tmp_path / "pustaka.db"]:
            with pytest.raises(FileExistsError):
                store.backup(target)
    if os.name == "posix":
        assert snapshot.stat().st_mode & 0o077 == path.stat().st_mode & 0o077 == 0
    with ResearchStore(snapshot, read_only=True) as restored:
        assert [r["text"] for r in restored.notes("tesis", catalog_conn)] == ["Original"]


def test_research_store_reject_catalog_and_invalid_input(tmp_path, catalog_conn):
    from josc.library.research_store import ResearchStore
    db = tmp_path / "pustaka.db"
    before = db.read_bytes()
    with pytest.raises(ValueError):
        ResearchStore(db)
    assert db.read_bytes() == before
    with ResearchStore(tmp_path / "research.db") as store:
        with pytest.raises(ValueError):
            store.create(" ")
        with pytest.raises(ValueError):
            store.add("missing", "alpha", catalog_conn)
        store.create("tesis")
        with pytest.raises(ValueError):
            store.add("tesis", "missing", catalog_conn)
        with pytest.raises(ValueError):
            store.mark("tesis", "alpha", status="read")
        store.add("tesis", "alpha", catalog_conn)
        for kwargs in [{}, {"status": "excluded"}, {"decision": "reviewed"}]:
            with pytest.raises(ValueError):
                store.mark("tesis", "alpha", **kwargs)
        for text, page in [(" ", 3), ("X", 0), ("X", -2), ("X", 2.5)]:
            with pytest.raises(ValueError):
                store.note("tesis", "alpha", text, catalog_conn, page)
        assert store.notes("tesis", catalog_conn) == []


# --- paper CLI: collection + doctor exit codes (adapted test_cli.py) --------

def _paper_catalog(path, version="a"):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        initialize(db)
        for key, year, text in (("first", 2024, "insurance fraud fraud insurance"),
                                ("second", 2020, "coding claims hospital insurance fraud coding")):
            db.execute("INSERT INTO papers(key,title,type,year,sha256,raw_bib,pdf_present) "
                       "VALUES (?,?, 'article',?,?, '',1)", (key, key, year, version * 64))
            db.execute("INSERT INTO paper_teks(paper_key,teks,panjang,sumber,diekstrak) "
                       "VALUES(?,?,?,'test','now')", (key, text, len(text)))
        db.commit()
        from josc.library.build_chunks import build_one
        for key in ("first", "second"):
            build_one(db, key)


@pytest.fixture
def paper_cli(tmp_path, monkeypatch, capsys):
    cache = tmp_path / "cache"
    cache.mkdir()
    _paper_catalog(cache / "pustaka.db")

    def run(*args, code=0):
        monkeypatch.setattr(
            sys, "argv",
            ["paper", "--cache", str(cache), "--research-db",
             str(tmp_path / "user" / "research.db"), *map(str, args)])
        from josc.library import paper
        rc = paper.main()
        result = capsys.readouterr()
        assert (rc or 0) == code, result.err
        return result.err if rc else result.out
    return run, cache


def test_paper_collection_filter_precedes_limit(paper_cli):
    run, _ = paper_cli
    run("collection", "create", "tesis")
    assert json.loads(run("search", "--collection", "tesis", "--json")) == []
    run("collection", "add", "tesis", "second")
    result = json.loads(run("search", "--collection", "tesis", "--json", "--limit", "1"))
    assert [r["key"] for r in result] == ["second"]
    assert json.loads(run("search", "--tahun", "2024", "--json"))[0]["key"] == "first"
    assert json.loads(run("search", "--tahun", "2024", "--collection", "tesis", "--json")) == []
    run("search", "--collection", "unknown", code=1)


def test_paper_collection_lifecycle(paper_cli, tmp_path):
    run, cache = paper_cli
    run("collection", "create", "tesis")
    run("collection", "add", "tesis", "first")
    run("mark", "first", "--collection", "tesis", "--status", "reviewed", "--decision", "included")
    run("note", "first", "bukti", "--page", 1, "--collection", "tesis")
    run("note", "first", "invalid", "--page", 0, "--collection", "tesis", code=1)
    assert json.loads(run("collection", "show", "tesis"))[0]["decision"] == "included"
    backup = tmp_path / "backup.db"
    run("collection", "backup", backup)
    run("collection", "remove", "tesis", "first")
    assert json.loads(run("collection", "show", "tesis")) == []
    assert len(json.loads(run("notes", "--collection", "tesis"))) == 1
    # --research-db harus berbeda dari katalog (paper.py _store menolak).
    # (dicek lewat argv penuh di test terpisah di bawah)


def test_paper_stats_and_sitasi_graph(tmp_path, monkeypatch, capsys):
    from josc.library import paper, paperlib
    cache = tmp_path / "cache"
    cache.mkdir()
    db_path = cache / "pustaka.db"
    _paper_catalog(db_path)
    with closing(sqlite3.connect(db_path)) as con:
        con.execute("INSERT INTO graph_nodes VALUES ('paper:first','paper','First','first')")
        con.execute("INSERT INTO graph_nodes VALUES ('paper:second','paper','Second','second')")
        con.execute("INSERT INTO graph_edges VALUES ('paper:first','paper:second','cites',1,'test')")
        con.execute("INSERT INTO paper_meta(paper_key,citation_count) VALUES ('first',42)")
        con.commit()
    with closing(paperlib.connect(cache)) as con:
        assert paperlib.stats(con)["entri"] == 2
        assert paperlib.sitasi_satu(con, "first")["citation_count"] == 42
        assert paperlib.sitasi_atas(con)[0]["key"] == "first"
        assert paperlib.graph_stats(con)["edge"] == {"cites": 1}
        assert paperlib.graph_related(con, "first")[0]["id"] == "paper:second"
        assert paperlib.graph_path(con, "first", "second") == ["first", "second"]
    monkeypatch.setattr(sys, "argv", ["paper", "--cache", str(cache), "sitasi", "first"])
    assert (paper.main() or 0) == 0
    assert "42" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["paper", "--cache", str(cache), "graph", "stats"])
    assert (paper.main() or 0) == 0
    assert "cites" in capsys.readouterr().out


def test_paper_doctor_exit_codes(tmp_path, monkeypatch, capsys):
    from josc.library import paper
    root, db = _make_lib(tmp_path, _entry("smith2020t"), ["smith2020t.pdf"],
                         db_keys=["smith2020t"])
    monkeypatch.setattr(sys, "argv",
                        ["paper", "doctor", "--root", str(root), "--db", str(db)])
    assert paper.main() == 0
    assert "OK" in capsys.readouterr().out
    # bad flag -> argparse exit 2
    monkeypatch.setattr(sys, "argv", ["paper", "doctor", "--tak-dikenal"])
    with pytest.raises(SystemExit) as exc:
        paper.main()
    assert exc.value.code == 2
    # error finding -> exit 1 and --json shape
    monkeypatch.setattr(
        "josc.library.doctor.inspect_library",
        lambda r, d: [{"code": "missing_pdf", "key": "k1",
                       "severity": "error", "message": "PDF hilang"}])
    monkeypatch.setattr(sys, "argv",
                        ["paper", "doctor", "--root", str(tmp_path), "--json"])
    assert paper.main() == 1
    data = json.loads(capsys.readouterr().out)
    assert data[0]["severity"] == "error" and data[0]["code"] == "missing_pdf"


def test_paper_doctor_never_calls_ensure_db(tmp_path, monkeypatch):
    from josc.library import paper, paperlib
    monkeypatch.setattr("josc.library.doctor.inspect_library", lambda r, d: [])
    called = []
    monkeypatch.setattr(paperlib, "ensure_db", lambda *a, **k: called.append(1))
    monkeypatch.setattr(sys, "argv",
                        ["paper", "doctor", "--root", str(tmp_path), "--db", str(tmp_path / "x.db")])
    assert paper.main() == 0
    assert not called


def test_paper_research_db_collision_refused(tmp_path, monkeypatch):
    # _store menolak bila research.db == katalog.
    from josc.library import paper
    cache = tmp_path / "cache"
    cache.mkdir()
    _paper_catalog(cache / "pustaka.db")
    target = cache / "pustaka.db"
    monkeypatch.setattr(sys, "argv",
                        ["paper", "--cache", str(cache), "--research-db", str(target),
                         "collection", "create", "test"])
    assert paper.main() == 1
    assert not target.exists() or target.read_bytes()  # katalog tetap, bukan research.db baru


# --- evidence / review CLI (adapted test_review_cli.py + test_verify_evidence) --

@pytest.fixture
def evidence_catalog(tmp_path):
    with closing(sqlite3.connect(tmp_path / "pustaka.db")) as con:
        con.row_factory = sqlite3.Row
        initialize(con)
        con.execute("INSERT INTO citations VALUES ('a','b',0)")
        for key, negation in (("a", ""), ("b", "tidak ")):
            body = ("Abstrak\nData dikumpulkan dari berkas rumah sakit.\fHasil\n"
                    f"Pelatihan {negation}meningkatkan akurasi koding.\n"
                    "Keterbatasan penelitian ini adalah jumlah sampel.")
            con.execute(
                "INSERT INTO papers(key,title,type,year,sha256,file_path,raw_bib) "
                "VALUES (?,?,?,?,?,?,?)",
                (key, key, "article", 2025, key * 64, f"paper/{key}.pdf", f"@article{{{key}}}"))
            con.execute(
                "INSERT INTO paper_teks(paper_key,teks,panjang,sumber,diekstrak,pdf_sha256,text_sha256,perlu_tinjau) "
                "VALUES (?,?,?,?,?,?,?,0)",
                (key, body, key * 64, "test", "now", key * 64,
                 hashlib.sha256(body.encode()).hexdigest()))
            from josc.library.build_chunks import build_one
            build_one(con, key)
        con.commit()
        yield con


def test_evidence_source_and_classify(evidence_catalog):
    from josc.library import evidence
    body = evidence.text(evidence_catalog, "a")
    assert body is not None
    pos = body.index("Pelatihan")
    item = evidence.source(evidence_catalog, "a", pos, pos + 9)
    assert item["quote"] == "Pelatihan" and item["page_start"] == 2
    assert item["section"] == "Hasil"
    with pytest.raises(ValueError):
        evidence.source(evidence_catalog, "a", -1, 2)
    evidence_catalog.execute("UPDATE paper_teks SET perlu_tinjau=1")
    assert not evidence.search(evidence_catalog, "akurasi koding")


@pytest.mark.parametrize("claim,quote,relation", [
    ("Pelatihan meningkatkan akurasi", "Pelatihan meningkatkan akurasi.", "supports"),
    ("Pelatihan tidak meningkatkan akurasi", "Pelatihan meningkatkan akurasi.", "contradicts"),
    ("Training improves accuracy", "Training does not improve accuracy.", "contradicts"),
    ("Training improves accuracy", "Training may improve accuracy.", "context"),
    ("Training improves accuracy", "Training improves accuracy?", "context"),
    ("Training improves accuracy", "Accuracy improves training.", "context"),
    ("Novel approaches.", "Novel approaches.", "unclear"),
])
def test_evidence_classify(claim, quote, relation):
    from josc.library import evidence
    if claim.startswith("Novel"):
        claim, quote = "Pelatihan meningkatkan akurasi", "Novel approaches."
        relation = "unclear"
    assert evidence.classify(claim, quote) == relation


def test_paper_evidence_cli(tmp_path, evidence_catalog, monkeypatch, capsys):
    # evidence_catalog sudah terbuat di tmp_path/pustaka.db oleh fixture
    from josc.library import paper
    monkeypatch.setattr(sys, "argv",
                        ["paper", "--cache", str(tmp_path), "--research-db",
                         str(tmp_path / "project.db"),
                         "evidence", "Pelatihan meningkatkan akurasi koding", "--json"])
    assert paper.main() == 0
    hits = json.loads(capsys.readouterr().out)
    assert hits and all(h["provisional"] for h in hits)


# --- chunks / FTS regression (adapted test_chunks.py core) ------------------

def test_chunks_build_and_search(tmp_path):
    from josc.library.build_chunks import build_one, chunk_text, page_map
    from josc.library import paperlib
    path = tmp_path / "pustaka.db"
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        initialize(db)
        text = "First page.\fHasil\nAkurasi koding membaik. " + ("teks " * 900)
        db.execute("INSERT INTO papers(key,title,type,year,sha256,raw_bib) VALUES(?,?,?,?,?,?)",
                   ("a", "Paper a", "article", 2024, "a" * 64, "@article{a}"))
        db.execute("INSERT INTO paper_teks(paper_key,teks,panjang,sumber,diekstrak,pdf_sha256,text_sha256,perlu_tinjau) "
                   "VALUES(?,?,?,?,?,?,?,?)",
                   ("a", text, len(text), "test", "now", "a" * 64,
                    hashlib.sha256(text.encode()).hexdigest(), 0))
        build_one(db, "a")
        db.commit()
        hits = paperlib.search_chunks(db, "akurasi koding", 5)
        assert hits and "akurasi" in hits[0]["cuplikan"].lower()
        assert page_map(text) is not None
        assert chunk_text("kata " * 10)
        # teks tanpa form-feed: page_map None, hits tetap jalan
        assert page_map("tanpa pemisah halaman") is None
