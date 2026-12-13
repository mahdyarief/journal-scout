"""Single-host durable acquisition queue. Only the operator CLI may submit paths."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import hashlib
import ipaddress
import json
import os
import re
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

import httpx

MAX_BYTES = 100 * 1024 * 1024
MAX_ATTEMPTS = 3
_SCHEMA = """
CREATE TABLE IF NOT EXISTS library_jobs(
    job_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, digest TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS library_items(
    job_id TEXT NOT NULL REFERENCES library_jobs(job_id), ordinal INTEGER NOT NULL,
    payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL DEFAULT 0,
    result TEXT, error TEXT, PRIMARY KEY(job_id, ordinal)
);
CREATE INDEX IF NOT EXISTS library_items_pending ON library_items(state, next_try);
"""


def _db(root: Path):
    catalog = root / "pustaka.db"
    if catalog.is_symlink():
        raise ValueError("Unexpected catalog symlink")
    uri = catalog.resolve().as_uri()
    db = sqlite3.connect(uri + "?mode=rw", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _url(value: str) -> httpx.URL:
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, UnicodeError) as exc:
        raise ValueError("Invalid HTTPS URL") from exc
    if (url.scheme != "https" or not url.host or url.port not in (None, 443)
            or url.userinfo or "%" in url.host or len(value) > 8192):
        raise ValueError("Use a public HTTPS URL on port 443 without credentials")
    return url


def _validate(item: dict):
    keys = {"url", "path", "identifier"}
    if not isinstance(item, dict) or len(keys.intersection(item)) != 1:
        raise ValueError("Supply exactly one source per document")
    if item.keys() - keys - {"alias", "metadata", "sources", "expected_sha256"}:
        raise ValueError("Unexpected item field")
    if not isinstance(item.get("metadata", {}), dict):
        raise ValueError("Expected metadata object")
    sources = item.get("sources", [])
    if not isinstance(sources, list) or not all(isinstance(s, str) for s in sources):
        raise ValueError("Expected a list of source names")
    for field in ["alias", *keys.intersection(item)]:
        value = item.get(field)
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise ValueError(f"Missing or invalid {field}")
    if len(item["alias"]) > 2048:
        raise ValueError("Alias too long")
    if "expected_sha256" in item and ("path" not in item
            or not isinstance(item["expected_sha256"], str)
            or not re.fullmatch("[a-f0-9]{64}", item["expected_sha256"])):
        raise ValueError("Invalid SHA-256 for local PDF")
    if "url" in item:
        _url(item["url"])
    if "path" in item and not Path(item["path"]).is_absolute():
        raise ValueError("Local paths must be absolute")


def submit(root: Path, request_id: str, items: list[dict]) -> dict:
    """Commit one complete batch. Replaying the same request returns its original job."""
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 256:
        raise ValueError("Invalid request_id")
    if not isinstance(items, list) or not 1 <= len(items) <= 1000:
        raise ValueError("Supply 1–1000 items")
    payloads = []
    for item in items:
        _validate(item)
        payload = json.dumps(item, sort_keys=True, allow_nan=False)
        if len(payload) > 65536:
            raise ValueError("Item exceeds 64 KiB")
        payloads.append(payload)
    digest = hashlib.sha256("\n".join(payloads).encode()).hexdigest()
    with closing(_db(root)) as db:
        db.executescript(_SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT job_id,digest FROM library_jobs WHERE request_id=?",
                             (request_id,)).fetchone()
            if row:
                job_id = row["job_id"]
                if row["digest"] != digest:
                    raise ValueError("request_id already used for a different batch")
            else:
                job_id = uuid.uuid4().hex
                db.execute("INSERT INTO library_jobs VALUES(?,?,?,?)",
                           (job_id, request_id, digest, time.time()))
                db.executemany("INSERT INTO library_items(job_id,ordinal,payload) VALUES(?,?,?)",
                               ((job_id, i, p) for i, p in enumerate(payloads)))
    return status(root, job_id)


def status(root: Path, job_id: str) -> dict:
    """Never return local paths, signed URLs or provider exception details."""
    with closing(_db(root)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='library_items'").fetchone():
            raise ValueError("Unknown job")
        rows = db.execute("SELECT ordinal,state,attempts,result,error FROM library_items "
                          "WHERE job_id=? ORDER BY ordinal", (job_id,)).fetchall()
    if not rows:
        raise ValueError("Unknown job")
    counts = Counter(row["state"] for row in rows)
    if counts["running"] or counts["queued"]:
        state = "running" if counts["running"] else "queued"
    else:
        state = next(iter(counts)) if len(counts) == 1 else "partial"
    return dict(job_id=job_id, status=state, counts=dict(counts),
                items=[dict(ordinal=r["ordinal"], status=r["state"], attempts=r["attempts"],
                            result=json.loads(r["result"]) if r["result"] else None,
                            error=r["error"]) for r in rows])


def cancel(root: Path, job_id: str) -> dict:
    """Cancel queued items only. An active transaction is allowed to finish."""
    status(root, job_id)
    with closing(_db(root)) as db, db:
        db.execute("UPDATE library_items SET state='cancelled', payload='' "
                   "WHERE job_id=? AND state='queued'", (job_id,))
    return status(root, job_id)


def _public_ip(host: str) -> str:
    records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not records:
        raise OSError("No addresses")
    for _, _, _, _, address in records:
        ip = ipaddress.ip_address(address[0])
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
                or ip.is_link_local or ip.is_unspecified
                or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo))):
            raise ValueError("Destination not permitted")
    return records[0][4][0]


def _download(value: str, path: Path):
    """Pin the validated IP for each TLS connection. Keep SNI and Host tied to the URL."""
    url = _url(value)
    deadline = time.monotonic() + 90
    for _ in range(6):
        host = url.raw_host.decode("ascii")
        pinned = url.copy_with(host=_public_ip(host))
        headers = {"Host": url.netloc.decode("ascii"), "Accept-Encoding": "identity"}
        with httpx.Client(trust_env=False, timeout=15, follow_redirects=False) as client:
            with client.stream("GET", pinned, headers=headers,
                               extensions={"sni_hostname": host}) as response:
                if response.has_redirect_location:
                    url = _url(str(url.join(response.headers["location"])))
                    continue
                if response.status_code in (408, 429) or response.status_code >= 500:
                    raise RuntimeError("Transient upstream failure")
                if response.status_code != 200:
                    raise ValueError("Download refused")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError("Compressed downloads are not supported")
                if int(response.headers.get("content-length", "0")) > MAX_BYTES:
                    raise ValueError("File too large")
                size = 0
                with path.open("xb") as out:
                    for part in response.iter_raw():
                        if time.monotonic() > deadline:
                            raise TimeoutError("Transfer deadline exceeded")
                        size += len(part)
                        if size > MAX_BYTES:
                            raise ValueError("File too large")
                        out.write(part)
                return
    raise ValueError("Too many redirects")


def _process(db, root: Path, row, staged: Path) -> dict:
    from .ingest import ingest

    item = json.loads(row["payload"])
    if "path" in item:
        pdf = Path(item["path"])
    elif "download_sha256" in item:
        # The transfer completed before a previous worker stopped. Never silently
        # substitute a changed provider response after the catalog may have committed.
        pdf = staged
    else:
        if "identifier" in item:
            from .acquisition import resolve
            item = resolve(item)
        with tempfile.TemporaryDirectory(dir=root, prefix=".incoming-") as folder:
            temp = Path(folder) / "source.pdf"
            _download(item["url"], temp)
            digest = hashlib.sha256()
            with temp.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
                os.fsync(stream.fileno())
            # Only an unpublished transfer for the very same job can be replaced.
            os.replace(temp, staged)
            folder_fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(folder_fd)
            finally:
                os.close(folder_fd)
        item = dict(download_sha256=digest.hexdigest(), alias=item["alias"],
                    metadata=item.get("metadata", {}))
        with db:
            db.execute("UPDATE library_items SET payload=? WHERE rowid=?",
                       (json.dumps(item), row["rowid"]))
        pdf = staged
    metadata = dict(item.get("metadata", {}))
    expected = item.get("expected_sha256") or item.get("download_sha256")
    if expected:
        metadata["_expected_sha256"] = expected
    return ingest(root, pdf, alias=item["alias"], metadata=metadata)


def _execute(db, root, row):
    key = row["job_id"], row["ordinal"]
    staged = root / f".acquire-{row['job_id']}-{row['ordinal']}.pdf"
    result = error = None
    retry_at = 0
    try:
        output = _process(db, root, row, staged)
        public = ("paper_key", "status", "chunks", "duplicate", "metadata_pending", "pdf_sha256")
        result = json.dumps({k: output[k] for k in public if k in output})
        state = "done"
    except (httpx.TransportError, OSError, RuntimeError, sqlite3.OperationalError):
        state = "failed"
        error = "Download or processing unavailable"
        if row["attempts"] + 1 < MAX_ATTEMPTS:
            state = "queued"
            retry_at = time.time() + 2 ** row["attempts"]
    except (ValueError, httpx.InvalidURL) as exc:
        # Fixed public strings only: raw messages can embed URLs/signatures
        # and must never reach job status (see test_download_failure_*).
        msg = str(exc)
        if "Missing PDF signature" in msg or "HTML page, not a PDF" in msg:
            error = "Provider gave an HTML page, not a PDF"
        elif "No open PDF available" in msg:
            error = "No open PDF available"
        elif "Paper not found" in msg:
            error = "Paper not found"
        elif "Download refused" in msg:
            error = "Download refused"
        else:
            error = "Invalid source or document"
        state = "failed"
    except Exception:
        state, error = "failed", "Processing error"
    with db:
        db.execute("UPDATE library_items SET state=?,result=?,error=?,next_try=?,"
                   "payload=CASE WHEN ?='queued' THEN payload ELSE '' END "
                   "WHERE job_id=? AND ordinal=?", (state, result, error, retry_at, state, *key))
    if state != "queued":
        staged.unlink(missing_ok=True)


def run(root: Path):
    """Drain a local queue. POSIX releases the exclusive lock even on SIGKILL."""
    import fcntl

    flags = os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(root / ".worker.lock", flags, 0o600), "w") as lock, closing(_db(root)) as db:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        db.executescript(_SCHEMA)
        with db:
            db.execute("UPDATE library_items SET state='queued' WHERE state='running'")
        embed = os.environ.get("JOSC_LIBRARY_AUTO_EMBED") == "1"
        check_index = embed and db.execute(
            "SELECT 1 FROM library_items WHERE state='done' LIMIT 1"
        ).fetchone() is not None
        while True:
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT rowid,* FROM library_items WHERE state='queued' "
                                 "ORDER BY next_try,rowid LIMIT 1").fetchone()
                if row is None and not check_index:
                    # Release before COMMIT so a concurrent submitter cannot miss the handoff.
                    fcntl.flock(lock, fcntl.LOCK_UN)
                    break
                delay = row["next_try"] - time.time() if row else 0
                if row and delay <= 0:
                    db.execute("UPDATE library_items SET state='running',attempts=attempts+1,"
                               "error=NULL WHERE rowid=?", (row["rowid"],))
            if row is None:
                # Still hold the worker lock but no SQLite write lock. Re-check the queue
                # afterwards in case another submitter arrived while indexing.
                from . import indexing
                check_index = False
                try:
                    if indexing.state(root) in ("missing", "stale"):
                        indexing.refresh(root)
                except (OSError, ValueError, RuntimeError, ImportError, sqlite3.Error):
                    # The status tool exposes dense readiness separately from BM25.
                    pass
            elif delay > 0:
                time.sleep(min(delay, 1))
            else:
                _execute(db, root, row)
                check_index = embed


def start(root: Path):
    """Start independently of the invoking MCP session, with all protocol pipes closed."""
    if os.name != "posix":
        raise RuntimeError("The local worker requires POSIX file locks")
    return subprocess.Popen(
        [sys.executable, "-I", "-m", "josc.library.jobs", str(root.resolve())],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, close_fds=True,
    )


if __name__ == "__main__":
    run(Path(sys.argv[1]))
