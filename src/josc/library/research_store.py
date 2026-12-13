"""Koleksi dan anotasi privat. Katalog dibaca melalui koneksi terpisah."""

import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

STATUSES = ("unread", "skimmed", "read", "reviewed", "cited")
DECISIONS = ("pending", "included", "excluded")
_APP_ID = int.from_bytes(b"PLRS", "big")
_SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS projects (
    name TEXT PRIMARY KEY NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
    project TEXT NOT NULL REFERENCES projects(name),
    key TEXT NOT NULL,
    pdf_sha256 TEXT,
    status TEXT NOT NULL DEFAULT 'unread' CHECK(status IN {STATUSES}),
    decision TEXT NOT NULL DEFAULT 'pending' CHECK(decision IN {DECISIONS}),
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
    PRIMARY KEY(project, key)
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY,
    project TEXT NOT NULL,
    key TEXT NOT NULL,
    text TEXT NOT NULL,
    page INTEGER CHECK(page > 0),
    pdf_sha256 TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    FOREIGN KEY(project, key) REFERENCES members(project, key)
);
CREATE INDEX IF NOT EXISTS notes_project_key ON notes(project, key);
PRAGMA application_id = {_APP_ID};
PRAGMA user_version = 1;
COMMIT;
"""


def _source(catalog, key):
    row = catalog.execute("SELECT title, sha256 FROM papers WHERE key=?", (key,)).fetchone()
    if row is None:
        raise ValueError(f"Kunci tidak ditemukan di katalog: {key}")
    return row[1]


def _with_state(catalog, rows, *, title=False):
    """Compare the recorded PDF version without rebinding old annotations."""
    papers = {}
    result = []
    for row in rows:
        key = row["key"]
        if key not in papers:
            papers[key] = catalog.execute(
                "SELECT title, sha256 FROM papers WHERE key=?", (key,)
            ).fetchone()
        source = papers[key]
        recorded = row["pdf_sha256"]
        if source is None:
            state = "missing"
        elif not recorded or not source[1]:
            state = "unknown"
        else:
            state = "current" if recorded.lower() == source[1].lower() else "changed"
        item = dict(row, pdf_state=state, current_pdf_sha256=(source[1] if source else None))
        if title:
            item["title"] = source[0] if source else None
        result.append(item)
    return result


class ResearchStore:
    """Store research data outside the replaceable catalog and download cache."""

    def __init__(self, path, *, read_only=False):
        self.path = Path(path).expanduser().absolute()
        if not read_only:
            self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            except FileExistsError:
                pass
        mode = "ro" if read_only else "rw"
        db = self.db = sqlite3.connect(self.path.as_uri() + f"?mode={mode}", uri=True)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            app = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not read_only and not app and not version and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
                db.executescript(_SCHEMA)
            elif app != _APP_ID or version != 1:
                raise ValueError("Pilih DB penelitian terpisah dengan skema yang didukung.")
        except Exception:
            db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    def create(self, name):
        if not name.strip() or name != name.strip():
            raise ValueError("Nama koleksi harus terisi tanpa spasi di awal atau akhir.")
        with self.db:
            self.db.execute("INSERT INTO projects VALUES (?) ON CONFLICT DO NOTHING", (name,))

    def _require(self, name):
        if not self.db.execute("SELECT 1 FROM projects WHERE name=?", (name,)).fetchone():
            raise ValueError(f"Koleksi tidak ditemukan: {name}")

    def collections(self):
        return [dict(r) for r in self.db.execute(
            "SELECT p.name, count(m.key) AS count FROM projects p LEFT JOIN members m "
            "ON p.name=m.project AND m.active=1 GROUP BY p.name ORDER BY p.name")]

    def add(self, name, key, catalog):
        self._require(name)
        sha = _source(catalog, key)
        with self.db:
            self.db.execute(
                "INSERT INTO members(project,key,pdf_sha256) VALUES(?,?,?) "
                "ON CONFLICT(project,key) DO UPDATE SET active=1", (name, key, sha))

    def remove(self, name, key):
        """Deactivate membership without deleting notes or selection history."""
        with self.db:
            cur = self.db.execute(
                "UPDATE members SET active=0 WHERE project=? AND key=? AND active=1", (name, key))
            if not cur.rowcount:
                raise ValueError(f"{key} bukan anggota aktif {name}")

    def keys(self, name):
        self._require(name)
        return [r[0] for r in self.db.execute(
            "SELECT key FROM members WHERE project=? AND active=1 ORDER BY key", (name,))]

    def confirm_version(self, name, key, catalog, expected_sha256):
        """Rebind the member to the catalog's current PDF version — only when
        the caller supplies the exact hash currently in the catalog.

        The recorded member hash becomes ``expected_sha256``; notes keep
        their own ``pdf_sha256`` (the version they were written against)
        and all history rows are preserved. A stale hash (catalog moved
        on again) is refused with no write. Never call this implicitly:
        ``add`` on an existing member only reactivates it and must not
        rebind a changed version behind the caller's back.
        """
        expected = (expected_sha256 or "").strip().lower() if isinstance(expected_sha256, str) else ""
        if not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("Expected PDF SHA-256 must be 64 hex characters.")
        self._require(name)
        current = _source(catalog, key)
        if not current or current.lower() != expected:
            raise ValueError("PDF version changed again; read the current hash and confirm again.")
        with self.db:
            cur = self.db.execute(
                "UPDATE members SET pdf_sha256=? WHERE project=? AND key=? AND active=1",
                (expected, name, key))
            if not cur.rowcount:
                raise ValueError(f"{key} bukan anggota aktif {name}")
        return expected

    def items(self, name, catalog):
        self._require(name)
        return _with_state(catalog, self.db.execute(
            "SELECT key, status, decision, pdf_sha256 FROM members "
            "WHERE project=? AND active=1 ORDER BY key", (name,)), title=True)

    def mark(self, name, key, status=None, decision=None):
        if status is None and decision is None:
            raise ValueError("Tentukan status baca atau keputusan seleksi.")
        if status is not None and status not in STATUSES:
            raise ValueError(f"Status baca tidak dikenal: {status}")
        if decision is not None and decision not in DECISIONS:
            raise ValueError(f"Keputusan seleksi tidak dikenal: {decision}")
        with self.db:
            cur = self.db.execute(
                "UPDATE members SET status=coalesce(?,status), decision=coalesce(?,decision) "
                "WHERE project=? AND key=? AND active=1", (status, decision, name, key))
            if not cur.rowcount:
                raise ValueError(f"{key} bukan anggota aktif {name}")

    def note(self, name, key, text, catalog, page=None):
        if not text.strip():
            raise ValueError("Catatan kosong.")
        if page is not None and (type(page) is not int or page < 1):
            raise ValueError("Halaman fisik PDF dimulai dari 1.")
        sha = _source(catalog, key)
        with self.db:
            cur = self.db.execute(
                "INSERT INTO notes(project,key,text,page,pdf_sha256) "
                "SELECT project,key,?,?,? FROM members WHERE project=? AND key=? AND active=1",
                (text, page, sha, name, key))
            if not cur.rowcount:
                raise ValueError(f"{key} bukan anggota aktif {name}")
            return cur.lastrowid

    def notes(self, name, catalog, key=None):
        self._require(name)
        rows = self.db.execute(
            "SELECT id,key,text,page,pdf_sha256,created_at FROM notes "
            "WHERE project=? AND (? IS NULL OR key=?) ORDER BY id", (name, key, key))
        return _with_state(catalog, rows)

    def backup(self, destination):
        """Publish a complete SQLite snapshot, never replacing an existing file."""
        path = Path(destination).expanduser().absolute()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as folder:
            tmp = Path(folder) / "snapshot.db"
            tmp.touch(mode=0o600)
            with closing(sqlite3.connect(tmp)) as target:
                self.db.backup(target)
                if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise sqlite3.DatabaseError("Integritas cadangan gagal.")
            os.link(tmp, path)
        return path
