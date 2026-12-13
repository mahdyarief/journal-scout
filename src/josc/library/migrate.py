"""Offline snapshots for a quiescent single-user library.

Stop writers before copying. SQLite backup captures each DB independently.
A completed snapshot is published into a new directory only after validation.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
from contextlib import closing, contextmanager
from tempfile import TemporaryDirectory

from . import dense
from .build_chunks import page_map, page_range
from .research_store import ResearchStore


def _regular(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or unsafe file: {path}")
    return path


def _sha(path):
    digest = hashlib.sha256()
    with _regular(path).open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def _open(path):
    uri = _regular(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        yield db


def _integrity(db):
    if [row[0] for row in db.execute("PRAGMA integrity_check")] != ["ok"]:
        raise ValueError("SQLite integrity check failed")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Broken foreign key")


def _check_dense(db, path):
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Unsafe dense index path")
    if not path.exists():
        return "absent"
    with _open(path) as index:
        _integrity(index)
        if index.execute("PRAGMA application_id").fetchone()[0] != dense.APP:
            raise ValueError("Unexpected dense database")
        rows, fingerprint = dense._catalog(db)
        meta = index.execute("SELECT format,revision,mode,fingerprint FROM metadata").fetchone()
        if (not meta or meta[:2] != (dense.FORMAT, dense.REVISION)
                or meta[2] not in ("full", "sample") or meta[3] != fingerprint):
            return "stale"
        entries = index.execute(
            "SELECT paper_key,idx,signature,vector FROM vectors ORDER BY paper_key,idx"
        )
        for key, idx, sig, _ in rows:
            row = entries.fetchone()
            if not row or row[:3] != (key, idx, sig) or len(row[3]) != dense.DIM * 4:
                raise ValueError("Dense index coverage mismatch")
            norm2 = sum(x * x for x in struct.unpack(f"<{dense.DIM}f", row[3]))
            if not abs(norm2 - 1) < 0.0003:
                raise ValueError("Invalid dense vector")
        if entries.fetchone():
            raise ValueError("Extra dense vector")
        return "current"


def _verify_chunks(db, key, body, expected, signature):
    if not body or not expected:
        raise ValueError(f"Missing text or chunks for {key}")
    pages = page_map(body)
    count = 0
    for idx, text, start, end, first, last, version in db.execute(
        "SELECT idx,teks,mulai,selesai,page_start,page_end,hash "
        "FROM paper_chunks WHERE paper_key=? ORDER BY idx", (key,)
    ):
        if (idx != count or version != signature or not 0 <= start < end <= len(body)
                or text != body[start:end] or page_range(pages, start, end) != (first, last)):
            raise ValueError(f"Invalid chunk {key}/{idx}")
        count += 1
    if count != expected:
        raise ValueError(f"Chunk count mismatch for {key}")
    return count


def verify(root: Path) -> dict:
    """Validate the active library without changing its catalog or loading any model."""
    root = Path(root).expanduser().resolve()
    folder = root / "paper"
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Missing or unsafe paper directory")
    report = dict(papers=0, pdfs=0, texts=0, indexed_texts=0, chunks=0, without_doi=0, pending=0)
    expected = set()
    with _open(root / "pustaka.db") as db:
        _integrity(db)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if db.execute("""
            SELECT p.key FROM papers p LEFT JOIN files f ON f.paper_key=p.key AND f.path=p.file_path
            WHERE p.pdf_present <> 1 OR f.present IS NOT 1 OR f.sha256 IS NOT p.sha256 LIMIT 1
        """).fetchone():
            raise ValueError("PDF registration mismatch")
        if "library_aliases" in tables and db.execute("""
            SELECT a.alias FROM library_aliases a LEFT JOIN papers p ON p.key=a.paper_key
            WHERE p.sha256 IS NOT a.pdf_sha256 LIMIT 1
        """).fetchone():
            raise ValueError("Alias hash mismatch")
        pending = set()
        if "library_ingests" in tables:
            pending = {r[0] for r in db.execute(
                "SELECT paper_key FROM library_ingests WHERE status IN ('needs_ocr','review')"
            )}
        for key, rel, digest, doi, body, sha, pdf_sha, n, signature in db.execute("""
            SELECT p.key,p.file_path,p.sha256,p.doi,t.teks,t.text_sha256,t.pdf_sha256,
                   s.n_chunk,s.hash
            FROM papers p LEFT JOIN paper_teks t ON t.paper_key=p.key
            LEFT JOIN chunks_state s ON s.paper_key=p.key
        """):
            if not key or Path(key).name != key or rel != f"paper/{key}.pdf":
                raise ValueError(f"Unexpected PDF path for {key}")
            expected.add(f"{key}.pdf")
            if _sha(root / rel) != digest:
                raise ValueError(f"Wrong PDF hash for {key}")
            report["papers"] += 1
            report["pdfs"] += 1
            report["without_doi"] += int(not (doi or "").strip())
            if body is None and key in pending and n is None:
                report["pending"] += 1
                continue
            if not body or pdf_sha != digest or hashlib.sha256(body.encode()).hexdigest() != sha:
                raise ValueError(f"Wrong text or PDF version for {key}")
            report["texts"] += 1
            if key in pending and n is None:
                # Deferred text has no chunk state until review. The global
                # counts below reject orphaned chunks and FTS rows.
                report["pending"] += 1
                continue
            report["indexed_texts"] += 1
            report["chunks"] += _verify_chunks(db, key, body, n, signature)
        actual = {p.name for p in folder.iterdir() if p.suffix.lower() == ".pdf"}
        if actual != expected:
            raise ValueError("Unregistered or missing PDF")
        for table, field in (("paper_teks", "texts"), ("chunks_state", "indexed_texts"),
                             ("paper_chunks", "chunks"), ("chunks_fts", "chunks")):
            if db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] != report[field]:
                raise ValueError(f"Coverage mismatch in {table}")
        # Equal counts and unique chunk keys make this test bidirectional.
        if db.execute("""
            SELECT paper_key,idx,teks FROM paper_chunks
            EXCEPT SELECT paper_key,idx,teks FROM chunks_fts LIMIT 1
        """).fetchone():
            raise ValueError("FTS content differs from chunks")
        report["fts"] = report["chunks"]
        report["dense"] = _check_dense(db, root / "indexes/dense.db")

    research = root / "research.db"
    report["research"] = None
    if research.exists() or research.is_symlink():
        with ResearchStore(_regular(research), read_only=True) as store:
            report["research"] = {
                name: store.db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                for name in ("projects", "members", "notes")
            }
            _integrity(store.db)
    return report


def _copy_db(source, target):
    with _open(source) as db, closing(sqlite3.connect(target)) as out:
        db.backup(out)
        out.execute("PRAGMA journal_mode=DELETE")
    target.chmod(0o600)


def _copy_file(source, target):
    shutil.copyfile(_regular(source), target)
    target.chmod(0o600)


def _rebase(stage):
    """Make legacy file links relative to the new library root."""
    bib = stage / "pustaka.bib"
    raw = bib.read_bytes().replace(b"paper-lib/paper/", b"paper/")
    bib.write_bytes(raw)
    keys = re.findall(rb"(?mi)^\s*@\w+\s*\{\s*([^,\s]+)\s*,", raw)
    with closing(sqlite3.connect(stage / "pustaka.db")) as db, db:
        stored = {r[0] for r in db.execute("SELECT key FROM papers")}
        if len(keys) != len(stored) or {k.decode() for k in keys} != stored:
            raise ValueError("BibTeX keys do not match catalog")
        db.execute("UPDATE papers SET raw_bib=replace(raw_bib,'paper-lib/paper/','paper/')")
        db.execute("UPDATE fields SET value=replace(value,'paper-lib/paper/','paper/') WHERE name='file'")
        db.execute("UPDATE files SET path=replace(path,'paper-lib/paper/','paper/')")
        db.execute("""UPDATE papers SET file_path='paper/' || key || '.pdf'
                      WHERE file_path='paper-lib/paper/' || key || '.pdf'
                         OR file_path='paper/' || key || '.pdf'""")


def _manifest(folder):
    return {
        str(p.relative_to(folder)): _sha(p)
        for p in sorted(folder.rglob("*")) if p.is_file() and p.name != "manifest.json"
    }


def _snapshot(source, dest, *, legacy=False, research=None, index=None, restoring=False):
    source = Path(source).expanduser().resolve(strict=True)
    dest = Path(dest).expanduser().absolute()
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)
    if dest.resolve().is_relative_to(source):
        raise ValueError("Destination must be outside the source library")
    data = source / "data" if legacy else source
    papers = source / "paper"
    if data.is_symlink() or papers.is_symlink() or not papers.is_dir():
        raise ValueError("Missing or unsafe source directory")
    if restoring:
        manifest = json.loads(_regular(source / "manifest.json").read_text())
        if _manifest(source) != manifest:
            raise ValueError("Backup manifest mismatch")
    if not legacy:
        if (source / "indexes").is_symlink():
            raise ValueError("Unsafe indexes directory")
        if (source / "research.db").exists():
            research = source / "research.db"
        if (source / "indexes/dense.db").exists():
            index = source / "indexes/dense.db"
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(dir=dest.parent) as work:
        stage = Path(work) / "library"
        stage.mkdir(mode=0o700)
        (stage / "paper").mkdir(mode=0o700)
        _copy_db(data / "pustaka.db", stage / "pustaka.db")
        if legacy or (data / "pustaka.bib").exists():
            _copy_file(data / "pustaka.bib", stage / "pustaka.bib")
        with closing(sqlite3.connect(stage / "pustaka.db")) as catalog, catalog:
            if catalog.execute("SELECT 1 FROM sqlite_master WHERE name='library_items'").fetchone():
                if catalog.execute(
                    "SELECT 1 FROM library_items WHERE state IN ('running','queued') LIMIT 1"
                ).fetchone():
                    raise ValueError("Finish or cancel pending jobs before backup")
            catalog.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('integrity-check')")
        if legacy:
            _rebase(stage)
        if research is not None:
            _copy_db(Path(research), stage / "research.db")
        if index is not None:
            (stage / "indexes").mkdir(mode=0o700)
            _copy_db(Path(index), stage / "indexes/dense.db")
        for path in papers.iterdir():
            if path.suffix.lower() == ".pdf":
                _copy_file(path, stage / "paper" / path.name)
        report = verify(stage)
        if report["dense"] == "stale":
            if legacy:
                raise ValueError("Stale dense index. Rebuild or omit --index.")
            (stage / "indexes/dense.db").unlink()
            report["dense"] = "omitted_stale"
        if not legacy and not restoring:
            (stage / "manifest.json").write_text(json.dumps(_manifest(stage), indent=2))
        # mkdir reserves a new name without overwriting an existing destination.
        dest.mkdir(mode=0o700)
        try:
            os.replace(stage, dest)
        except OSError:
            dest.rmdir()
            raise
        return report


def migrate(source: Path, root: Path, *, research_db=None, index=None) -> dict:
    """Import a paper-lib checkout into a new private library."""
    return _snapshot(source, root, legacy=True, research=research_db, index=index)


def backup(root: Path, dest: Path) -> dict:
    """Create an independently verifiable snapshot in a new directory."""
    return _snapshot(root, dest)


def restore(source: Path, root: Path) -> dict:
    """Verify a backup manifest and restore into a new directory."""
    return _snapshot(source, root, restoring=True)
