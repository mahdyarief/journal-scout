"""Exercise ingestion against a temporary catalog. Fixtures contain no user data."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import subprocess

import pytest

from josc.library import ingest
from josc.library.schema import initialize

TITLE = "Fraud detection in hospitals"
META = {"title": TITLE, "authors": ["Dewi Sari"], "year": 2026}
BODY = f"{TITLE} Dewi Sari 2026.\fThis study used records from hospitals.\f"


def pdf_bytes(text):
    """Generate a one-page Type1 PDF with a conventional cross-reference table."""
    stream = f"BT /F1 11 Tf 20 700 Td ({text}) Tj ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data = "%PDF-1.4\n"
    xref = "xref\n0 6\n0000000000 65535 f \n"
    for i, obj in enumerate(objects, 1):
        xref += f"{len(data):010d} 00000 n \n"
        data += f"{i} 0 obj\n{obj}\nendobj\n"
    return (data + xref + f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{len(data)}\n%%EOF\n").encode()


@pytest.fixture
def catalog(tmp_path):
    with closing(sqlite3.connect(tmp_path / "pustaka.db")) as db:
        initialize(db)
        yield db


@pytest.fixture
def source(tmp_path):
    file = tmp_path / "R0007.pdf"
    file.write_bytes(pdf_bytes(BODY.split("\f")[0]))
    return file


@pytest.fixture
def extract(monkeypatch):
    monkeypatch.setattr(ingest, "_extract", lambda path: (BODY, ""))


@pytest.mark.skipif(not all(Path("/usr/bin", bin_name).exists()
                            for bin_name in ("bwrap", "prlimit", "pdftotext", "pdfinfo")),
                    reason="Linux PDF worker unavailable")
def test_live_sandbox_without_doi(tmp_path, source, catalog):
    raw = source.read_bytes()
    result = ingest.ingest(tmp_path, source, alias=source.name, metadata=META)
    assert result["paper_key"] == "sari2026fraud"
    assert result["status"] == "ready" and result["chunks"] == 1
    assert not result["metadata_pending"] and not result["duplicate"]
    assert source.read_bytes() == raw == (tmp_path / "paper/sari2026fraud.pdf").read_bytes()
    assert catalog.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'fraud'").fetchone() == (1,)
    text, start, end, first, last = catalog.execute(
        "SELECT t.teks,c.mulai,c.selesai,c.page_start,c.page_end FROM paper_teks t "
        "JOIN paper_chunks c USING(paper_key)").fetchone()
    assert (first, last) == (1, 1)
    assert text[start:end] == BODY.split("\f")[0]
    assert catalog.execute("PRAGMA foreign_key_check").fetchall() == []
    assert "sari2026fraud" in catalog.execute("SELECT raw_bib FROM papers").fetchone()[0]
    source.write_bytes(pdf_bytes(""))
    empty = ingest.ingest(tmp_path, source, alias="scan.pdf")
    assert empty["status"] == "needs_ocr" and empty["chunks"] == 0
    assert catalog.execute("SELECT count(*) FROM paper_teks").fetchone() == (1,)
    source.write_bytes(b"%PDF-1.4\ninvalid")
    with pytest.raises(ValueError):
        ingest.ingest(tmp_path, source, alias="bad.pdf")


def test_metadata_pending_aliases_and_replay(tmp_path, source, catalog, extract, monkeypatch):
    r = ingest.ingest(tmp_path, source, alias=source.name)
    assert r["paper_key"] == "doc" + hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    assert r["status"] == "ready" and r["metadata_pending"]
    assert catalog.execute("SELECT raw_bib FROM papers").fetchone() == ("",)
    assert catalog.execute("SELECT page_end FROM paper_chunks").fetchone() == (2,)
    monkeypatch.setattr(ingest, "_extract", lambda p: pytest.fail("duplicate extracted"))
    for alias in ("R2222.pdf", source.name):
        dup = ingest.ingest(tmp_path, source, alias=alias)
        assert dup == dict(r, duplicate=True)
    assert catalog.execute("SELECT count(*) FROM library_aliases").fetchone() == (2,)
    assert catalog.execute("SELECT key FROM papers_fts WHERE papers_fts MATCH 'R2222'").fetchone() == (r["paper_key"],)
    assert catalog.execute("SELECT count(*) FROM paper_chunks").fetchone() == (1,)
    assert len(list((tmp_path / "paper").glob("*.pdf"))) == 1


def test_version_conflicts_do_not_replace_or_reindex(tmp_path, source, catalog, monkeypatch):
    doi = "10.1234/test"
    monkeypatch.setattr(ingest, "_extract", lambda p: (doi + " " + BODY, ""))
    meta = dict(META, doi="https://doi.org/" + doi)
    original = source.read_bytes()
    first = ingest.ingest(tmp_path, source, alias=source.name, metadata=meta)
    source.write_bytes(original + b"\n")
    second = ingest.ingest(tmp_path, source, alias=source.name, metadata=meta)
    assert first["status"] == "ready"
    assert second["status"] == "review" and second["chunks"] == 0
    assert second["paper_key"] != first["paper_key"]
    assert (tmp_path / "paper" / (first["paper_key"] + ".pdf")).read_bytes() == original
    assert catalog.execute("SELECT count(*) FROM chunks_fts").fetchone() == (1,)
    # Review text is preserved, hash-bound, flagged for review, not indexed.
    row = catalog.execute(
        "SELECT teks, pdf_sha256, text_sha256, perlu_tinjau FROM paper_teks WHERE paper_key=?",
        (second["paper_key"],)).fetchone()
    assert row is not None and row[0] == doi + " " + BODY
    assert row[1] == second["pdf_sha256"]
    assert row[2] == hashlib.sha256(row[0].encode()).hexdigest() and row[3] == 1
    assert catalog.execute("SELECT count(*) FROM chunks_state WHERE paper_key=?",
                           (second["paper_key"],)).fetchone() == (0,)
    assert catalog.execute("SELECT count(*) FROM paper_chunks WHERE paper_key=?",
                           (second["paper_key"],)).fetchone() == (0,)


def test_failed_build_and_restart_before_commit(tmp_path, source, catalog, extract, monkeypatch):
    original = ingest.build_one

    def fail(db, key):
        original(db, key)
        raise RuntimeError("interrupted")

    monkeypatch.setattr(ingest, "build_one", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        ingest.ingest(tmp_path, source, alias=source.name, metadata=META)
    for name in ("papers", "library_aliases", "paper_teks", "paper_chunks", "chunks_fts"):
        assert catalog.execute(f"SELECT count(*) FROM {name}").fetchone() == (0,)
    monkeypatch.setattr(ingest, "build_one", original)
    managed = tmp_path / "paper/sari2026fraud.pdf"
    managed.write_bytes(b"other")
    with pytest.raises(ValueError, match="different contents"):
        ingest.ingest(tmp_path, source, alias=source.name, metadata=META)
    assert managed.read_bytes() == b"other"
    assert catalog.execute("SELECT count(*) FROM papers").fetchone() == (0,)
    managed.write_bytes(source.read_bytes())
    assert ingest.ingest(tmp_path, source, alias=source.name, metadata=META)["status"] == "ready"


def test_simultaneous_requests_converge(tmp_path, catalog, source, extract):
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(ingest.ingest, tmp_path, source, alias=str(i)) for i in range(2)]
        rows = [f.result() for f in futures]
    assert len({r["paper_key"] for r in rows}) == 1
    assert sum(r["duplicate"] for r in rows) == 1
    assert catalog.execute("SELECT count(*) FROM library_aliases").fetchone() == (2,)
    assert catalog.execute("SELECT count(*) FROM paper_chunks").fetchone() == (1,)


def test_input_limits_and_timeout(tmp_path, catalog, source, monkeypatch):
    def timeout(cmd, **kwargs):
        assert "--unshare-all" in cmd and "--cap-drop" in cmd and "--cpu=30" in cmd
        assert not kwargs["env"].get("HOME")
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(ValueError, match="timed out"):
        ingest.ingest(tmp_path, source, alias=source.name)
    source.write_bytes(b"not a PDF")
    with pytest.raises(ValueError, match="signature"):
        ingest.ingest(tmp_path, source, alias=source.name)
    monkeypatch.setattr(ingest, "MAX_BYTES", 2)
    with pytest.raises(ValueError, match="regular PDF"):
        ingest.ingest(tmp_path, source, alias=source.name)
    assert catalog.execute("SELECT count(*) FROM papers").fetchone() == (0,)
    assert not list((tmp_path / "paper").iterdir())


def test_rejects_changed_source_before_duplicate_handling(tmp_path, source, catalog, extract):
    for _ in range(2):
        with pytest.raises(ValueError, match="SHA-256"):
            ingest.ingest(tmp_path, source, alias="wrong.pdf", metadata={"_expected_sha256": "0" * 64})
        ingest.ingest(tmp_path, source, alias="actual.pdf",
                      metadata={"_expected_sha256": hashlib.sha256(source.read_bytes()).hexdigest()})
    assert catalog.execute("SELECT alias FROM library_aliases").fetchall() == [("actual.pdf",)]


def test_pdf_editor_metadata_is_not_a_title():
    body = "Open Access\n" + TITLE + "\nAbstract\n..."
    assert ingest._title_hint(body, "Microsoft Word - Untitled.doc") == TITLE
    assert not ingest._title_hint("", "Untitled Document")


@pytest.mark.parametrize("text,expected", [
    ("DOI: 10.1234/Xa-5.\nhttps://doi.org/10.1234/xa-5\f10.1111/other", "10.1234/xa-5"),
    ("10.1234/one and 10.1234/two", None),
    ("Daftar pustaka\n10.1234/hidden", None),
    ("page one\f10.1234/other", None),
])
def test_first_page_hint(text, expected):
    assert ingest._doi_hint(text) == expected


def test_local_doi_is_a_hint_only(tmp_path, source, catalog, monkeypatch):
    monkeypatch.setattr(ingest, "_extract", lambda path: ("DOI 10.1234/abc " + BODY, ""))
    result = ingest.ingest(tmp_path, source, alias="R1")
    assert result["metadata_pending"]
    assert catalog.execute("SELECT doi FROM papers").fetchone() == (None,)
    assert catalog.execute("SELECT value FROM fields WHERE name='doi_hint'").fetchone() == ("10.1234/abc",)
    source.write_bytes(source.read_bytes() + b"\n")
    catalog.execute("UPDATE papers SET doi='10.1234/abc'")
    catalog.commit()
    assert ingest.ingest(tmp_path, source, alias="R2")["status"] == "review"


def test_arxiv_version_collision(tmp_path, source, catalog, extract):
    for i, status in enumerate(("ready", "review"), 1):
        source.write_bytes(source.read_bytes() + b"\n")
        result = ingest.ingest(tmp_path, source, alias=f"R{i}", metadata={"eprint": f"2401.12345v{i}"})
        assert result["status"] == status
    assert catalog.execute("SELECT count(*) FROM identifiers WHERE kind='arxiv'").fetchone() == (2,)


def test_word_limit_before_chunking(tmp_path, catalog, source, monkeypatch):
    monkeypatch.setattr(ingest, "MAX_WORDS", 3)
    monkeypatch.setattr(ingest, "_poppler", lambda path, tool, args, cap:
                        "Pages: 1" if tool == "pdfinfo" else "one two three four\f")
    with pytest.raises(ValueError, match="word limit"):
        ingest.ingest(tmp_path, source, alias="huge")
    assert catalog.execute("SELECT count(*) FROM papers").fetchone() == (0,)
