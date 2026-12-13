"""Migration, recovery and corruption checks against small isolated libraries."""
from contextlib import closing
import hashlib
import json
import shutil
import sqlite3

import pytest

from josc.library import dense, schema
from josc.library.build_chunks import build_one
from josc.library.migrate import backup, migrate, restore, verify
from josc.library.research_store import ResearchStore


@pytest.fixture
def source(tmp_path):
    source = tmp_path / "source"
    (source / "paper").mkdir(parents=True)
    (source / "data").mkdir()
    pdf = b"%PDF-1.7\ntest"
    sha = hashlib.sha256(pdf).hexdigest()
    (source / "paper/a.pdf").write_bytes(pdf)
    bib = "@article{a, title={Study}, file={paper-lib/paper/a.pdf}}"
    (source / "data/pustaka.bib").write_text(bib)
    text = "One page.\fTwo pages.\f"
    with closing(sqlite3.connect(source / "data/pustaka.db")) as db:
        db.row_factory = sqlite3.Row
        schema.initialize(db)
        db.execute("INSERT INTO papers(key,title,type,file_path,pdf_present,sha256,raw_bib) "
                   "VALUES ('a','Study','article','paper/a.pdf',1,?,?)", (sha, bib))
        db.execute("INSERT INTO files VALUES ('paper-lib/paper/a.pdf','a',?,?,1)", (sha, len(pdf)))
        db.execute("INSERT INTO fields VALUES ('a','file','paper-lib/paper/a.pdf')")
        db.execute("INSERT INTO paper_teks(paper_key,teks,panjang,sumber,diekstrak,pdf_sha256,"
                   "text_sha256) VALUES ('a',?,?,'test','now',?,?)",
                   (text, len(text), sha, hashlib.sha256(text.encode()).hexdigest()))
        build_one(db, "a")
        db.commit()
        with ResearchStore(source / "research.db") as projects:
            projects.create("test")
            projects.add("test", "a", db)
            projects.note("test", "a", "remember", db, page=2)
            projects.remove("test", "a")
    return source


def snapshot(root):
    return {file.relative_to(root): file.read_bytes() for file in root.rglob("*") if file.is_file()}


def test_roundtrip_preserves_source_and_projects(source, tmp_path):
    before = snapshot(source)
    root, dest, recovered = (tmp_path / name for name in ("library", "snapshot", "recovered"))
    result = migrate(source, root, research_db=source / "research.db")
    assert snapshot(source) == before
    assert result["without_doi"] == result["texts"] == result["fts"] == result["chunks"] == 1
    assert result["research"] == {"members": 1, "projects": 1, "notes": 1}
    assert "file={paper/a.pdf}" in (root / "pustaka.bib").read_text()
    assert result == backup(root, dest) == restore(dest, recovered)
    with closing(sqlite3.connect(recovered / "pustaka.db")) as db:
        assert "file={paper/a.pdf}" in db.execute("SELECT raw_bib FROM papers").fetchone()[0]
        assert db.execute("SELECT path FROM files").fetchone()[0] == "paper/a.pdf"
        assert db.execute("SELECT value FROM fields").fetchone()[0] == "paper/a.pdf"
    with ResearchStore(recovered / "research.db", read_only=True) as projects:
        assert not projects.keys("test")
        assert tuple(projects.db.execute("SELECT text,page FROM notes").fetchone()) == ("remember", 2)
    (dest / "pustaka.bib").write_text("changed")
    with pytest.raises(ValueError, match="manifest"):
        restore(dest, tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()


@pytest.mark.parametrize("sql", [
    "UPDATE chunks_fts SET teks='wrong'",
    "UPDATE paper_chunks SET page_end=1",
    "UPDATE paper_teks SET text_sha256='wrong'",
    "UPDATE papers SET file_path='../other.pdf'",
    "DELETE FROM chunks_state",
    "UPDATE files SET sha256='wrong'",
])
def test_refuses_damaged_database(source, tmp_path, sql):
    with closing(sqlite3.connect(source / "data/pustaka.db")) as db, db:
        db.execute(sql)
    with pytest.raises(ValueError):
        migrate(source, tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()


def test_missing_pdf_unsafe_destination_and_missing_optional_source(source, tmp_path):
    root = tmp_path / "out"
    with pytest.raises(FileExistsError):
        migrate(source, tmp_path)
    with pytest.raises(ValueError):
        migrate(source, source / "out")
    missing = tmp_path / "missing.db"
    with pytest.raises(ValueError):
        migrate(source, root, research_db=missing)
    assert not missing.exists()
    path = source / "paper/a.pdf"
    path.write_bytes(b"wrong")
    with pytest.raises(ValueError, match="hash"):
        migrate(source, root)
    path.unlink()
    path.symlink_to(source / "data/pustaka.bib")
    with pytest.raises(ValueError, match="unsafe"):
        migrate(source, root)
    assert not root.exists()


def test_rebase_normalizes_papers_file_path_both_forms(source, tmp_path):
    with closing(sqlite3.connect(source / "data/pustaka.db")) as db, db:
        db.execute("UPDATE papers SET file_path='paper-lib/paper/a.pdf'")
    result = migrate(source, tmp_path / "legacy")
    assert result["texts"] == 1
    with closing(sqlite3.connect(tmp_path / "legacy/pustaka.db")) as db:
        assert db.execute("SELECT file_path FROM papers").fetchone()[0] == "paper/a.pdf"


def test_verify_deferred_review_text_not_indexed(source, tmp_path):
    root = tmp_path / "out"
    migrate(source, root)
    body = b"reviewpdf"
    sha = hashlib.sha256(body).hexdigest()
    text = "Deferred review body quokka.\f"
    (root / "paper/b.pdf").write_bytes(body)
    with closing(sqlite3.connect(root / "pustaka.db")) as db, db:
        db.execute("INSERT INTO papers(key,title,type,file_path,pdf_present,sha256,raw_bib) "
                   "VALUES ('b','Review','misc','paper/b.pdf',1,?,'')", (sha,))
        db.execute("INSERT INTO files VALUES ('paper/b.pdf','b',?,?,1)", (sha, len(body)))
        db.execute("CREATE TABLE library_ingests(paper_key,status,metadata_pending)")
        db.execute("INSERT INTO library_ingests VALUES ('b','review',1)")
        db.execute("INSERT INTO paper_teks(paper_key,teks,panjang,sumber,diekstrak,pdf_sha256,"
                   "text_sha256,perlu_tinjau) VALUES ('b',?,?,'pdftotext','now',?,?,1)",
                   (text, len(text), sha, hashlib.sha256(text.encode()).hexdigest()))
    report = verify(root)
    assert report["pending"] == 1 and report["texts"] == 2 and report["indexed_texts"] == 1 and report["chunks"] == 1
    dest = tmp_path / "snapshot-before"
    assert backup(root, dest)["pending"] == 1
    # approve: build chunks from preserved text
    with closing(sqlite3.connect(root / "pustaka.db")) as db, db:
        db.row_factory = sqlite3.Row
        build_one(db, "b")
        db.execute("UPDATE paper_teks SET perlu_tinjau=0 WHERE paper_key='b'")
        db.execute("UPDATE library_ingests SET status='ready', metadata_pending=0 WHERE paper_key='b'")
    report = verify(root)
    assert report["pending"] == 0 and report["texts"] == 2 and report["indexed_texts"] == 2 and report["chunks"] == 2
    assert backup(root, tmp_path / "snapshot-after")["chunks"] == 2
    # wrong stored text hash must fail, even while pending
    with closing(sqlite3.connect(root / "pustaka.db")) as db, db:
        db.execute("UPDATE library_ingests SET status='review', metadata_pending=1 WHERE paper_key='b'")
        db.execute("DELETE FROM chunks_state WHERE paper_key='b'")
        db.execute("DELETE FROM paper_chunks WHERE paper_key='b'")
        db.execute("DELETE FROM chunks_fts WHERE paper_key='b'")
        db.execute("UPDATE paper_teks SET text_sha256='wrong' WHERE paper_key='b'")
    with pytest.raises(ValueError, match="Wrong text"):
        verify(root)


def test_pending_alias_backup(source, tmp_path):
    root = tmp_path / "out"
    migrate(source, root)
    body = b"pending"
    sha = hashlib.sha256(body).hexdigest()
    (root / "paper/b.pdf").write_bytes(body)
    with closing(sqlite3.connect(root / "pustaka.db")) as db, db:
        db.execute("INSERT INTO papers(key,title,type,file_path,pdf_present,sha256,raw_bib) "
                   "VALUES ('b','Pending','misc','paper/b.pdf',1,?,'')", (sha,))
        db.execute("INSERT INTO files VALUES ('paper/b.pdf','b',?,?,1)", (sha, len(body)))
        db.execute("CREATE TABLE library_ingests(paper_key,status,metadata_pending)")
        db.execute("INSERT INTO library_ingests VALUES ('b','needs_ocr',1)")
        db.execute("CREATE TABLE library_aliases(alias,paper_key,pdf_sha256)")
        db.execute("INSERT INTO library_aliases VALUES ('R001','b',?)", (sha,))
    dest = tmp_path / "snapshot"
    assert backup(root, dest)["pending"] == 1
    with closing(sqlite3.connect(dest / "pustaka.db")) as db:
        assert db.execute("SELECT alias FROM library_aliases").fetchone()[0] == "R001"
    with closing(sqlite3.connect(root / "pustaka.db")) as db, db:
        db.execute("UPDATE library_aliases SET pdf_sha256='wrong'")
    with pytest.raises(ValueError, match="Alias"):
        verify(root)


def test_stale_index_is_not_published(source, tmp_path):
    index = tmp_path / "dense.db"
    with closing(sqlite3.connect(index)) as db, db:
        db.executescript(dense._SCHEMA)
        db.execute("INSERT INTO metadata VALUES (?,?, 'sample','stale')", (dense.FORMAT, dense.REVISION))
    root = tmp_path / "out"
    with pytest.raises(ValueError, match="Stale"):
        migrate(source, root, index=index)
    migrate(source, root)
    (root / "indexes").mkdir()
    (root / "indexes/dense.db").write_bytes(index.read_bytes())
    assert verify(root)["dense"] == "stale"
    backup_path = tmp_path / "backup"
    assert backup(root, backup_path)["dense"] == "omitted_stale"
    assert verify(backup_path)["dense"] == "absent"


@pytest.mark.parametrize("damage", ["invalid_json", "tampered_hash", "extra_file"])
def test_restore_rejects_damaged_manifest(source, tmp_path, damage):
    # Each case copies the valid snapshot first, so the only defect is the
    # manifest damage named by the parameter. Restore must reject it and
    # must not publish a destination directory.
    root = tmp_path / "library"
    migrate(source, root)
    snapshot_dir = tmp_path / "snapshot"
    backup(root, snapshot_dir)
    damaged = tmp_path / f"damaged-{damage}"
    shutil.copytree(snapshot_dir, damaged)
    if damage == "invalid_json":
        (damaged / "manifest.json").write_text("{not json")
    elif damage == "tampered_hash":
        manifest = json.loads((damaged / "manifest.json").read_text())
        manifest[sorted(manifest)[0]] = "0" * 64
        (damaged / "manifest.json").write_text(json.dumps(manifest, indent=2))
    else:
        (damaged / "extra.txt").write_text("x")
    rejected = tmp_path / "rejected"
    with pytest.raises((ValueError, json.JSONDecodeError)):
        restore(damaged, rejected)
    assert not rejected.exists()
