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

from .. import activity

MAX_BYTES = 100 * 1024 * 1024
MAX_ATTEMPTS = 3
OFFLINE_MESSAGE = ("This library has no network access. Transfer the PDF from a "
                   "trusted client or upload it.")
_UPLOADS_DIRNAME = "web-uploads"  # same relative location as personal_library_routes._uploads_dir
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


class _OfflineError(ValueError):
    code = "offline"

    def __init__(self):
        super().__init__(OFFLINE_MESSAGE)


def _db(root: Path):
    catalog = root / "pustaka.db"
    if catalog.is_symlink():
        raise ValueError("Unexpected catalog symlink")
    uri = catalog.resolve().as_uri()
    db = sqlite3.connect(uri + "?mode=rw", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _ro_db(root: Path):
    catalog = root / "pustaka.db"
    if catalog.is_symlink():
        raise ValueError("Unexpected catalog symlink")
    db = sqlite3.connect(catalog.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    db.row_factory = sqlite3.Row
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
    """Never return local paths, signed URLs or provider exception details.

    Opens the catalog read-only so status works on a read-only mount.
    The error code for a failed item lives in the result column as
    ``{"error_code": ...}``; it is exposed as ``error_code`` and the
    item result stays None unless the item is done.
    """
    with closing(_ro_db(root)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='library_items'").fetchone():
            raise ValueError("Unknown job")
        rows = db.execute("SELECT ordinal,state,attempts,result,error,payload FROM library_items "
                          "WHERE job_id=? ORDER BY ordinal", (job_id,)).fetchall()
    if not rows:
        raise ValueError("Unknown job")
    counts = Counter(row["state"] for row in rows)
    if counts["running"] or counts["queued"]:
        state = "running" if counts["running"] else "queued"
    else:
        state = next(iter(counts)) if len(counts) == 1 else "partial"

    def _item(r):
        parsed = None
        if r["result"]:
            try:
                parsed = json.loads(r["result"])
            except ValueError:
                parsed = None
        if not isinstance(parsed, dict):
            parsed = None
        code = parsed.get("error_code") if parsed else None
        result = parsed if (r["state"] == "done" and not (parsed and set(parsed) == {"error_code"})) else None
        return dict(ordinal=r["ordinal"], status=r["state"], attempts=r["attempts"],
                    result=result, error=r["error"], error_code=code,
                    retryable=_retryable(root, job_id, r["ordinal"], r["state"], r["payload"]))

    return dict(trace_id=job_id, job_id=job_id, status=state, counts=dict(counts),
                items=[_item(r) for r in rows])


def cancel(root: Path, job_id: str) -> dict:
    """Cancel queued items only. An active transaction is allowed to finish."""
    status(root, job_id)
    with closing(_db(root)) as db, db:
        db.execute("UPDATE library_items SET state='cancelled', payload='' "
                   "WHERE job_id=? AND state='queued'", (job_id,))
    return status(root, job_id)


def retry(root: Path, job_id: str) -> dict:
    """Requeue failed items that still hold a payload (and staged file, if any)."""
    with closing(_db(root)) as db:
        rows = db.execute(
            "SELECT ordinal,state,payload FROM library_items WHERE job_id=? ORDER BY ordinal",
            (job_id,)).fetchall()
        if not rows:
            raise ValueError("Unknown job")
        with db:
            for row in rows:
                if _retryable(root, job_id, row["ordinal"], row["state"], row["payload"]):
                    db.execute("UPDATE library_items SET state='queued', attempts=0, "
                               "next_try=0, error=NULL, result=NULL "
                               "WHERE job_id=? AND ordinal=? AND state='failed'",
                               (job_id, row["ordinal"]))
    return status(root, job_id)


class _NetworkUnavailable(OSError):
    code = "network_unavailable"


def _is_offline() -> bool:
    return os.environ.get("JOSC_OFFLINE", "").strip() == "1"


def _in_uploads(root: Path, value) -> bool:
    try:
        path = Path(str(value))
        if not path.is_absolute():
            return False
        uploads = (Path(root) / _UPLOADS_DIRNAME).resolve()
        return path.resolve().is_relative_to(uploads)
    except OSError:
        return False


def _retryable(root: Path, job_id: str, ordinal, state, payload) -> bool:
    if state != "failed" or not payload:
        return False
    try:
        item = json.loads(payload)
    except (TypeError, ValueError):
        return False
    if not isinstance(item, dict):
        return False
    if "download_sha256" in item:
        return False  # staged bytes are deleted on final failure (R2)
    if "identifier" in item:
        return True
    if "path" in item:
        source = Path(item["path"])
        return _in_uploads(root, item["path"]) and source.is_file() and not source.is_symlink()
    return False


def _public_ip(host: str) -> str:
    try:
        records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise _NetworkUnavailable(OFFLINE_MESSAGE) from exc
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


def _host_of(value: str) -> str:
    try:
        return _url(value).host or ""
    except ValueError:
        return ""


def _process(db, root: Path, row, staged: Path) -> dict:
    from .ingest import ingest

    item = json.loads(row["payload"])
    if _is_offline() and ("identifier" in item or "url" in item):
        # Fail fast, before any resolve or download attempt; _execute treats
        # this ValueError subclass as non-retryable via its code/message.
        raise _OfflineError()
    if "path" in item:
        pdf = Path(item["path"])
    elif "download_sha256" in item:
        # The transfer completed before a previous worker stopped. Never silently
        # substitute a changed provider response after the catalog may have committed.
        pdf = staged
    else:
        if "identifier" in item:
            from .acquisition import resolve
            with activity.span("resolve_doi"):
                item = resolve(item)
        with tempfile.TemporaryDirectory(dir=root, prefix=".incoming-") as folder:
            temp = Path(folder) / "source.pdf"
            with activity.span("download_pdf", host=_host_of(item["url"])) as _dl:
                _download(item["url"], temp)
                _dl.detail["bytes"] = temp.stat().st_size
            digest = hashlib.sha256()
            with activity.span("validate_pdf"):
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
    with activity.span("ingest"):
        return ingest(root, pdf, alias=item["alias"], metadata=metadata)


def _error_code_for(exc: Exception, message: str) -> str:
    # R10: a code recorded by an inner activity span wins (most specific).
    recorded = getattr(exc, "_activity_code", None)
    if isinstance(recorded, str) and recorded:
        return recorded
    if isinstance(exc, _OfflineError):
        return "offline"
    if isinstance(exc, _NetworkUnavailable):
        return "network_unavailable"
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    low = message.lower()
    if "no open pdf" in low:
        return "no_open_pdf"
    if "paper not found" in low:
        return "paper_not_found"
    if "provider gave an html page" in low or "missing pdf signature" in low:
        return "not_pdf"
    if "download refused" in low:
        return "download_refused"
    if "too large" in low or "exceeds 100 mib" in low:
        return "too_large"
    if "sha-256 differs" in low:
        return "sha_mismatch"
    if "timed out" in low or "timeout" in low:
        return "timeout"
    if "transient upstream" in low:
        return "http_5xx"
    if isinstance(exc, OSError) and "no addresses" in low:
        return "network_unavailable"
    return "processing_error"


def _keep_payload(root: Path, db, row, state: str) -> str:
    """Payload to keep after a non-queued outcome (final failure keeps some).

    Reads the live payload row: a downloaded item has already been rewritten
    to its staged form (download_sha256) inside _process.

    Identifier and existing web-uploads payloads survive so retry() can
    re-run them. Staged (download_sha256) payloads never survive a final
    failure: the staged file is deleted, so the item is not retryable.
    """
    if state == "queued":
        return row["payload"]
    if state != "failed":
        return ""
    payload = row["payload"]
    try:
        live = db.execute("SELECT payload FROM library_items WHERE job_id=? AND ordinal=?",
                          (row["job_id"], row["ordinal"])).fetchone()
        if live and live["payload"]:
            payload = live["payload"]
    except sqlite3.Error:
        pass
    try:
        item = json.loads(payload)
    except (TypeError, ValueError):
        return ""
    if not isinstance(item, dict):
        return ""
    if "download_sha256" in item:
        return ""
    if "identifier" in item:
        return payload
    if "path" in item and _in_uploads(root, item["path"]):
        source = Path(item["path"])
        if source.is_file() and not source.is_symlink():
            return payload
    return ""


def _execute(db, root, row):
    key = row["job_id"], row["ordinal"]
    staged = root / f".acquire-{row['job_id']}-{row['ordinal']}.pdf"
    result = error = error_code = None
    retry_at = 0
    state = "failed"
    try:
        with activity.bind(activity.store_for(root), row["job_id"]), activity.span(
                "library_item", ordinal=row["ordinal"]) as item_span:
            try:
                output = _process(db, root, row, staged)
            except BaseException as exc:
                item_span.error_code = _error_code_for(exc, str(exc))
                raise
            public = ("paper_key", "status", "chunks", "duplicate", "metadata_pending", "pdf_sha256")
            result = json.dumps({k: output[k] for k in public if k in output})
            state = "done"
    except (socket.gaierror, _NetworkUnavailable):
        state, error, error_code = "failed", OFFLINE_MESSAGE, "network_unavailable"
    except (httpx.TransportError, OSError, RuntimeError, sqlite3.OperationalError) as exc:
        state = "failed"
        error = "Download or processing unavailable"
        error_code = _error_code_for(exc, str(exc))
        if row["attempts"] + 1 < MAX_ATTEMPTS:
            state = "queued"
            retry_at = time.time() + 2 ** row["attempts"]
    except (ValueError, httpx.InvalidURL) as exc:
        # Fixed public strings only: raw messages can embed URLs/signatures
        # and must never reach job status (see test_download_failure_*).
        msg = str(exc)
        if isinstance(exc, _OfflineError) or getattr(exc, "code", None) == "offline":
            error, error_code = OFFLINE_MESSAGE, "offline"
        elif "Missing PDF signature" in msg or "HTML page, not a PDF" in msg:
            error, error_code = "Provider gave an HTML page, not a PDF", "not_pdf"
        elif "No open PDF available" in msg:
            error, error_code = "No open PDF available", "no_open_pdf"
        elif "Paper not found" in msg:
            error, error_code = "Paper not found", "paper_not_found"
        elif "Download refused" in msg:
            error, error_code = "Download refused", "download_refused"
        elif "too large" in msg.lower() or "exceeds 100 MiB" in msg:
            error, error_code = "Invalid source or document", "too_large"
        elif "SHA-256 differs" in msg:
            error, error_code = "Invalid source or document", "sha_mismatch"
        else:
            error, error_code = "Invalid source or document", _error_code_for(exc, msg)
        state = "failed"
    except Exception as exc:
        state, error, error_code = "failed", "Processing error", _error_code_for(exc, str(exc))
    final_payload = _keep_payload(root, db, row, state)
    stored_result = result
    if error_code:
        stored_result = json.dumps({"error_code": error_code})
    with db:
        db.execute("UPDATE library_items SET state=?,result=?,error=?,next_try=?,payload=? "
                   "WHERE job_id=? AND ordinal=?", (state, stored_result, error,
                                                     retry_at, final_payload, *key))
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
                        with activity.bind(activity.store_for(root), activity.new_trace()), activity.span(
                                "e5_embedding") as _emb:
                            try:
                                indexing.refresh(root)
                            except Exception:
                                _emb.error_code = "index_failed"
                                raise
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
