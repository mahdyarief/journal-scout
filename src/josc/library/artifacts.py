"""Distribusi snapshot SQLite dari sumber tepercaya.

SHA-256 mengikat isi berkas ke manifest, bukan identitas penerbit. Gunakan
sumber yang dipercaya untuk keduanya karena model TF-IDF disimpan sebagai pickle.
"""
import hashlib
import http.client
import json
import os
import re
import shutil
import sqlite3
import tempfile
import urllib.parse
import urllib.request
from contextlib import closing, contextmanager
from pathlib import Path

_SCHEMA = 1
_MANIFEST_LIMIT = 16384
_BLOCK = 1 << 20
_COLUMNS = {
    "papers": "key title year author file_path sha256 pdf_present doi doi_norm",
    "fields": "name value paper_key",
    "authors": "name paper_key",
    "paper_meta": "paper_key abstract keywords topics citation_count",
    "paper_teks": "paper_key teks",
    "papers_fts": "key",
    "paper_chunks": "paper_key idx teks mulai selesai",
    "chunks_fts": "paper_key idx teks",
    "graph_nodes": "id kind label",
    "graph_edges": "src dst rel weight",
    "embeddings": "paper_key vector model",
    "tfidf_state": "model payload",
}


class ArtifactError(ValueError):
    """Manifest, snapshot, atau tujuan pemasangan tidak valid."""


def _filename(version):
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", version):
        raise ArtifactError("Versi artefak tidak valid.")
    return f"pustaka-{version}.db"


def _readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _validate(db):
    try:
        with closing(_readonly(db)) as con:
            if con.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA:
                raise ArtifactError("Versi skema SQLite tidak didukung.")
            for table, fields in _COLUMNS.items():
                columns = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
                if not set(fields.split()) <= columns:
                    raise ArtifactError(f"Skema {table} tidak lengkap.")
            if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ArtifactError("Integritas SQLite gagal.")
            if con.execute("PRAGMA foreign_key_check").fetchone():
                raise ArtifactError("Relasi SQLite tidak valid.")
    except sqlite3.Error as exc:
        raise ArtifactError(f"SQLite tidak dapat dibaca: {exc}") from exc


def _digest(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(_BLOCK), b""):
        digest.update(block)
    return digest.hexdigest()


def create_artifact(db, outdir, version):
    """Buat direktori rilis privat baru dan kembalikan path manifest."""
    name = _filename(version)
    db, outdir = Path(db), Path(outdir)
    release = outdir / version
    if release.exists() or release.is_symlink():
        raise ArtifactError("Versi sudah ada. Pilih versi baru.")
    outdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=outdir) as folder:
        snapshot = Path(folder) / name
        try:
            with closing(_readonly(db)) as source, closing(sqlite3.connect(snapshot)) as dest:
                source.backup(dest)
                # Snapshot harus mandiri walaupun sumber menggunakan WAL.
                dest.execute("PRAGMA journal_mode=DELETE")
        except sqlite3.Error as exc:
            raise ArtifactError(f"Backup SQLite gagal: {exc}") from exc
        _validate(snapshot)
        with snapshot.open("rb") as stream:
            fields = dict(format=1, version=version, schema=_SCHEMA, file=name,
                          size_bytes=snapshot.stat().st_size, sha256=_digest(stream))
        manifest = Path(folder) / "manifest.json"
        manifest.write_text(json.dumps(fields, indent=2) + "\n", encoding="utf-8")
        snapshot.chmod(0o600)
        manifest.chmod(0o600)
        Path(folder).rename(release)
    return release / "manifest.json"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ArtifactError("Redirect artefak ditolak. Gunakan alamat HTTPS langsung.")


def _open(source, token):
    if isinstance(source, Path):
        return source.open("rb")
    request = urllib.request.Request(source)
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=60)


def _source(manifest):
    if isinstance(manifest, Path) or "://" not in manifest:
        return Path(manifest).expanduser()
    url = urllib.parse.urlsplit(manifest)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.fragment:
        raise ArtifactError("Manifest harus berupa path lokal atau HTTPS tanpa kredensial di URL.")
    return manifest


def _manifest(source, token):
    with _open(source, token) as stream:
        raw = stream.read(_MANIFEST_LIMIT + 1)
    if len(raw) > _MANIFEST_LIMIT:
        raise ArtifactError("Manifest terlalu besar.")
    try:
        info = json.loads(raw)
    except (UnicodeError, ValueError) as exc:
        raise ArtifactError("Manifest JSON rusak.") from exc
    if not isinstance(info, dict) or info.get("format") != 1 or info.get("schema") != _SCHEMA:
        raise ArtifactError("Format manifest atau versi skema tidak didukung.")
    name = _filename(info.get("version"))
    size = info.get("size_bytes")
    digest = info.get("sha256")
    if info.get("file") != name or type(size) is not int or size <= 0:
        raise ArtifactError("Nama atau ukuran snapshot tidak valid.")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ArtifactError("SHA-256 manifest tidak valid.")
    sibling = source.with_name(name) if isinstance(source, Path) else urllib.parse.urljoin(source, name)
    return sibling, size, digest


@contextmanager
def _locked_cache(cache):
    # Kunci yang sama dengan script/sync_safe.py. Tutup descriptor untuk melepas kunci.
    cache = Path(cache).expanduser()
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = cache / "pustaka.db"
    previous = cache / "pustaka.db.previous"
    lock = cache / "pustaka.db.lock"
    if (cache / "pustaka.bib").exists() or any(p.is_symlink() for p in (db, previous, lock)):
        raise ArtifactError("Gunakan cache terpisah dari katalog sumber, tanpa symlink.")
    with lock.open("a+b") as fp:
        try:
            if os.name == "nt":
                import msvcrt
                fp.seek(0)
                msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ArtifactError("Cache sedang diperbarui.") from exc
        for path in (db, previous):
            if any(Path(str(path) + ext).exists() for ext in ("-wal", "-shm", "-journal")):
                raise ArtifactError("Tutup penulis SQLite dan selesaikan jurnal sebelum instalasi.")
            if path.is_file():
                # Jangan timpa basis data penelitian yang salah diberi nama.
                # Rollback tetap bisa memulihkan cache rusak yang tak terbaca.
                try:
                    with closing(_readonly(path)) as con:
                        if not con.execute("PRAGMA table_info(papers)").fetchone():
                            raise ArtifactError(f"{path.name} bukan katalog paper-lib.")
                except sqlite3.DatabaseError as exc:
                    if getattr(exc, "sqlite_errorname", "") not in ("SQLITE_CORRUPT", "SQLITE_NOTADB"):
                        if str(exc) not in ("file is not a database", "database disk image is malformed"):
                            raise ArtifactError(f"Gagal memeriksa {path.name}: {exc}") from exc
        yield db, previous


def _download(source, destination, size, digest, token):
    hashed = hashlib.sha256()
    with _open(source, token) as stream, destination.open("xb") as output:
        destination.chmod(0o600)
        while True:
            chunk = stream.read(min(_BLOCK, size - output.tell() + 1))
            if not chunk:
                break
            if output.tell() + len(chunk) > size:
                raise ArtifactError("Snapshot melebihi ukuran manifest.")
            hashed.update(chunk)
            output.write(chunk)
        if output.tell() != size or hashed.hexdigest() != digest:
            raise ArtifactError("Ukuran atau SHA-256 snapshot tidak cocok.")
        output.flush()
        os.fsync(output.fileno())
    _validate(destination)


def install_artifact(manifest, cache, *, token=None):
    """Pasang dari manifest lokal atau HTTPS tepercaya. Simpan satu versi sebelumnya."""
    with _locked_cache(cache) as (db, previous), tempfile.TemporaryDirectory(dir=db.parent) as folder:
        candidate = Path(folder) / "new.db"
        try:
            source, size, digest = _manifest(_source(manifest), token)
            _download(source, candidate, size, digest, token)
        except http.client.HTTPException as exc:
            raise ArtifactError("Transfer artefak terputus.") from exc
        if db.exists():
            with db.open("rb") as current:
                if _digest(current) == digest:
                    return db
            _validate(db)
            backup = Path(folder) / "old.db"
            shutil.copyfile(db, backup)
            backup.chmod(0o600)
            os.replace(backup, previous)
        os.replace(candidate, db)
    return db


def rollback_cache(cache):
    """Pulihkan salinan terakhir setelah memeriksa skema dan integritasnya."""
    with _locked_cache(cache) as (db, previous):
        if not previous.is_file():
            raise ArtifactError("Belum ada versi sebelumnya.")
        _validate(previous)
        os.replace(previous, db)
    return db
