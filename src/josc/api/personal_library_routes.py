"""Private library API (wave 9A): /api/library/*.

Enabled only by an explicit ``JOSC_WEB_LIBRARY_ROOT`` pointing at a local
managed library. This is deliberately separate from the MCP environment
(``JOSC_LIBRARY_ROOT`` / ``JOSC_LIBRARY_WRITE``): the MCP being configured
must never silently open the web namespace, and vice versa. Mutations need
``JOSC_WEB_LIBRARY_WRITE=1``. Catalog reads use a fresh read-only SQLite
connection per operation (``query_only``); chunk texts are never loaded for
list/stats queries — only bounded snippets in search, through the same
services as wave 8B (``hybrid`` / ``mcp_retrieval._ranked`` paths).

Every response in this namespace is ``Cache-Control: no-store`` and never
inherits the public wildcard CORS. Errors are structured ``{code, error}``
with safe messages: no absolute paths, signed URLs, raw queue payloads or
full texts in lists.
"""

from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .. import activity
from ..library import jobs as library_jobs
from ..library.paper_mcp import open_catalog

MAX_PDF_BYTES = 100 * 1024 * 1024
MAX_IDENTIFIERS = 20
UPLOAD_TTL_SECONDS = 24 * 3600
MAX_UPLOADS_PER_JOB = 20
_MAX_REQUEST_BYTES = 1024 * 1024  # JSON bodies for search/jobs/cancel

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_DEV_ORIGINS = {"http://localhost:5173", "http://127.0.0.1:5173"}
_UPLOADS_DIRNAME = "web-uploads"
_UPLOAD_META = "web-uploads.json"
_UPLOAD_REQUESTS_META = "web-upload-requests.json"
_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_ARXIV_RE = re.compile(r"^(?:arxiv:)?\d{4}\.\d{4,5}(?:v\d+)?$", re.I)
_JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _root_raw() -> str | None:
    raw = os.environ.get("JOSC_WEB_LIBRARY_ROOT") or ""
    return raw.strip() or None


def _writable() -> bool:
    return os.environ.get("JOSC_WEB_LIBRARY_WRITE") == "1"


def _resolve_root():
    """Validated web root or None. Symlinked catalogs are refused."""
    raw = _root_raw()
    if not raw:
        return None
    from pathlib import Path

    root = Path(raw).expanduser()
    try:
        root = root.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not root.is_dir():
        return None
    catalog = root / "pustaka.db"
    if catalog.is_symlink() or not catalog.is_file():
        return None
    return root


def _root() -> object:
    return _resolve_root()


def _capabilities_payload(enabled: bool) -> dict:
    if not enabled:
        return {"enabled": False, "writable": False,
                "max_pdf_bytes": 0, "max_identifiers": 0,
                "network": False, "activity": False, "retry": False}
    writable = _writable()
    return {"enabled": True, "writable": writable,
            "max_pdf_bytes": MAX_PDF_BYTES, "max_identifiers": MAX_IDENTIFIERS,
            "network": os.environ.get("JOSC_OFFLINE") != "1",
            "activity": True, "retry": writable}


class _ApiError(Exception):
    def __init__(self, code: str, message: str, status: int):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _err(code: str, message: str, status: int) -> _ApiError:
    return _ApiError(code, message, status)


def _disabled() -> _ApiError:
    return _err("disabled", "Private library is not enabled.", 404)


def _fail_open(exc: Exception, trace_id: str | None = None) -> JSONResponse:
    if isinstance(exc, _ApiError):
        body = {"code": exc.code, "error": exc.message}
        return _json(body, status=exc.status, trace_id=trace_id)
    return _json({"code": "internal_error", "error": "Local library request failed."},
                 status=500, trace_id=trace_id)


def _json(payload, status: int = 200, trace_id: str | None = None) -> JSONResponse:
    resp = JSONResponse(payload, status_code=status)
    resp.headers["Cache-Control"] = "no-store"
    if trace_id is None:
        trace_id = activity.current_trace()
    if trace_id is None:
        trace_id = activity.new_trace()
    resp.headers["X-Trace-Id"] = trace_id
    return resp


# --------------------------------------------------------------------------
# Guards
# --------------------------------------------------------------------------

def _host_of(request: Request) -> str:
    host = (request.headers.get("host") or "").strip().lower()
    if host.startswith("["):  # [::1]:8793
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if ":" in host else host


def _guard(request: Request) -> None:
    """Host + origin rules. Raises _ApiError before any data is read."""
    host = _host_of(request)
    if host and host not in _LOOPBACK_HOSTS:
        raise _err("forbidden_host", "Private library is available only on this device.", 403)
    expected = None
    if host:
        scheme = request.url.scheme or "http"
        expected = f"{scheme}://{request.headers.get('host', host)}"
    origin = (request.headers.get("origin") or "").strip()
    if origin and origin != "null":
        if origin in _DEV_ORIGINS:
            pass
        elif expected is not None and origin == expected:
            pass
        elif not host and origin in _DEV_ORIGINS:
            pass
        else:
            raise _err("forbidden_origin", "This origin cannot access the private library.", 403)


def _guard_mutation(request: Request, *, writable: bool) -> None:
    if (request.headers.get("x-library-request") or "").strip() != "1":
        raise _err("forbidden_origin",
                   "Mutations require the private library request header.", 403)
    if not writable:
        raise _err("read_only", "Private library is read-only.", 403)


# --------------------------------------------------------------------------
# Catalog helpers (read-only, per-operation connection)
# --------------------------------------------------------------------------

def _has_table(con, name: str) -> bool:
    return con.execute(
        "SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone() is not None


def _dense_state(root) -> str:
    from ..library import indexing

    try:
        return indexing.state(root)
    except Exception:  # noqa: BLE001 - index status must never break browse
        return "invalid"


def _status_of(has_ingests: bool, ingest_status, verified: int, chunks: int) -> str:
    if ingest_status:
        return str(ingest_status)
    if verified:
        return "verified"
    if chunks == 0:
        return "needs_ocr"
    return "pending"


def _catalog_filters(con, has_ingests):
    """Share the legacy fallback between list totals and catalog statistics."""
    pending = "p.terverifikasi=0"
    ocr = "p.pdf_present=1"
    if _has_table(con, "paper_chunks"):
        ocr += " AND NOT EXISTS (SELECT 1 FROM paper_chunks c WHERE c.paper_key=p.key)"
    join = ""
    if has_ingests:
        join = "LEFT JOIN library_ingests i ON i.paper_key=p.key"
        pending = f"coalesce(i.metadata_pending, {pending})=1"
        ocr = f"i.status='needs_ocr' OR (i.paper_key IS NULL AND {ocr})"
    return join, {"pending": pending, "verified": "p.terverifikasi=1", "needs_ocr": ocr}


def _list_papers(root, page: int, page_size: int, status_filter: str, sort: str):
    with open_catalog(root / "pustaka.db") as con:
        has_ingests = _has_table(con, "library_ingests")
        order = {
            "title": "lower(p.title), p.key",
            "year_desc": "p.year IS NULL, p.year DESC, p.key",
            "key": "p.key",
        }[sort]
        join, predicates = _catalog_filters(con, has_ingests)
        where = f"WHERE {predicates[status_filter]}" if status_filter != "all" else ""
        ingest_cols = (", i.status AS ingest_status, i.metadata_pending AS ingest_pending"
                       if has_ingests else ", NULL AS ingest_status, NULL AS ingest_pending")
        total = con.execute(
            f"SELECT count(*) FROM papers p {join} {where}").fetchone()[0]
        rows = con.execute(f"""
            SELECT p.key, p.title, p.author, p.year, p.doi, p.pdf_present,
                   p.terverifikasi,
                   (SELECT count(*) FROM paper_chunks c WHERE c.paper_key=p.key) AS chunks
            {ingest_cols}
            FROM papers p {join} {where}
            ORDER BY {order} LIMIT ? OFFSET ?
        """, (page_size, (page - 1) * page_size)).fetchall()
        items = []
        for r in rows:
            pending = bool(r["ingest_pending"]) if has_ingests and r["ingest_pending"] is not None \
                else (not bool(r["terverifikasi"]))
            items.append({
                "key": r["key"],
                "title": r["title"] or "",
                "author": r["author"] or None,
                "year": r["year"],
                "doi": r["doi"] or None,
                "pdf_present": bool(r["pdf_present"]),
                "metadata_pending": pending,
                "status": _status_of(has_ingests, r["ingest_status"],
                                     int(r["terverifikasi"] or 0), int(r["chunks"] or 0)),
                "chunks": int(r["chunks"] or 0),
            })
        return items, int(total)


def _managed_filename(root, key: str, file_path, pdf_present, sha256) -> str | None:
    """Basename of the managed PDF for the drawer, or None.

    Only a valid managed file counts: pdf_present is set, the catalog
    ``file_path`` is exactly ``paper/{key}.pdf``, ``root/paper`` is a real
    directory (no symlink), the file under it is a regular file (no
    symlink) whose resolved parent stays inside ``root/paper``, and its
    SHA-256 matches the catalog hash. Any doubt returns None. The return
    value is the plain basename only, never a path.
    """
    if not pdf_present or not key or Path(key).name != key or "\x00" in key:
        return None
    if (file_path or "") != f"paper/{key}.pdf":
        return None
    expected = (sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        return None
    folder = root / "paper"
    if folder.is_symlink() or not folder.is_dir():
        return None
    path = folder / f"{key}.pdf"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        if path.resolve().parent != folder.resolve():
            return None
    except OSError:
        return None
    digest = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(block)
    except OSError:
        return None
    if digest.hexdigest() != expected:
        return None
    return path.name


def _paper_detail(root, key: str):
    with open_catalog(root / "pustaka.db") as con:
        row = con.execute("""
            SELECT p.key, p.title, p.author, p.year, p.doi, p.pdf_present,
                   p.terverifikasi, p.howpublished, p.journal, p.booktitle,
                   p.raw_bib, p.file_path, p.sha256,
                   (SELECT count(*) FROM paper_chunks c WHERE c.paper_key=p.key) AS chunks
            FROM papers p WHERE p.key=?
        """, (key,)).fetchone()
        if row is None:
            raise _err("not_found", "Paper not found.", 404)
        has_ingests = _has_table(con, "library_ingests")
        ingest = None
        if has_ingests:
            ingest = con.execute(
                "SELECT status, metadata_pending FROM library_ingests WHERE paper_key=?",
                (key,)).fetchone()
        authors = [r[0] for r in con.execute(
            "SELECT name FROM authors WHERE paper_key=? ORDER BY pos", (key,))]
        abstract = None
        if _has_table(con, "paper_meta"):
            meta = con.execute(
                "SELECT abstract FROM paper_meta WHERE paper_key=?", (key,)).fetchone()
            if meta:
                abstract = meta[0] or None
        aliases: list[str] = []
        if _has_table(con, "library_aliases"):
            aliases = [r[0] for r in con.execute(
                "SELECT alias FROM library_aliases WHERE paper_key=? ORDER BY alias LIMIT 20",
                (key,))]
        venue = row["journal"] or row["booktitle"] or row["howpublished"] or None
        pending = bool(ingest[1]) if ingest else (not bool(row["terverifikasi"]))
        return {
            "key": row["key"],
            "title": row["title"] or "",
            "author": row["author"] or None,
            "year": row["year"],
            "doi": row["doi"] or None,
            "pdf_present": bool(row["pdf_present"]),
            "managed_filename": _managed_filename(
                root, row["key"], row["file_path"], row["pdf_present"], row["sha256"]),
            "metadata_pending": pending,
            "status": _status_of(has_ingests, ingest[0] if ingest else None,
                                 int(row["terverifikasi"] or 0), int(row["chunks"] or 0)),
            "chunks": int(row["chunks"] or 0),
            "aliases": aliases,
            "authors": authors,
            "venue": venue,
            "abstract": abstract,
            "bibtex_available": bool((row["raw_bib"] or "").strip()),
        }


def _stats(root):
    with open_catalog(root / "pustaka.db") as con:
        papers = con.execute("SELECT count(*) FROM papers").fetchone()[0]
        pdfs = con.execute(
            "SELECT count(*) FROM papers WHERE pdf_present=1").fetchone()[0]
        chunks = 0
        if _has_table(con, "paper_chunks"):
            chunks = con.execute("SELECT count(*) FROM paper_chunks").fetchone()[0]
        join, predicates = _catalog_filters(con, _has_table(con, "library_ingests"))
        pending, needs_ocr = con.execute(
            f"SELECT count(*) FILTER (WHERE {predicates['pending']}), "
            f"count(*) FILTER (WHERE {predicates['needs_ocr']}) FROM papers p {join}"
        ).fetchone()
    return {
        "papers": int(papers), "pdfs": int(pdfs), "chunks": int(chunks),
        "metadata_pending": int(pending), "needs_ocr": int(needs_ocr),
        "dense_index": _dense_state(root),
    }


def _search(root, query: str, mode: str, limit: int):
    """Same retrieval services as 8B; offloads E5/SQLite from the event loop."""
    from ..library import paperlib
    from ..library import hybrid
    from ..library.query_guard import is_meaningful

    def run() -> dict:
        if not is_meaningful(query):
            return {"items": [], "mode": mode, "degraded": None}
        keys = None
        index_path = root / "indexes" / "dense.db"
        index = index_path if index_path.is_file() else None
        with open_catalog(root / "pustaka.db") as con:
            degraded = None
            if mode == "metadata":
                fts = paperlib._fts_query(query)
                if not fts:
                    return {"items": [], "mode": mode, "degraded": None}
                rows = paperlib.search(con, teks=fts, keys=keys, limit=limit)
                items = [{
                    "key": r["key"], "title": r["title"] or "",
                    "author": r["author"] or None, "year": r["year"],
                    "doi": r["doi"] or None, "pdf_present": False,
                    "metadata_pending": False, "status": "pending",
                    "chunks": _chunk_count(con, r["key"]),
                    "snippet": None, "weak": False,
                    "page_start": None, "page_end": None,
                } for r in rows]
                return {"items": items, "mode": mode, "degraded": None}
            if mode == "bm25":
                hits = hybrid._lexical_fallback(con, query, limit, keys)
            else:
                try:
                    hits = hybrid.search(con, query, limit, keys=keys,
                                         index=index, mode=mode)
                except ValueError:
                    if mode == "dense":
                        return {"items": [], "mode": mode, "degraded": "lexical_only"}
                    hits = hybrid._lexical_fallback(con, query, limit, keys)
                    degraded = "lexical_only"
            items = []
            any_degraded = degraded
            for hit in hits:
                key = hit["paper_key"]
                snippet = (hit.get("cuplikan")
                           or paperlib.make_snippets(hit.get("teks", ""), query)
                           or paperlib.chunk_ringkas(hit.get("teks", "")))[:650]
                summary = con.execute(
                    "SELECT title, author, year, doi, pdf_present, terverifikasi "
                    "FROM papers WHERE key=?", (key,)).fetchone()
                if summary is None:
                    continue
                if hit.get("degraded"):
                    any_degraded = str(hit["degraded"])
                items.append({
                    "key": key,
                    "title": summary[0] or "",
                    "author": summary[1] or None,
                    "year": summary[2],
                    "doi": summary[3] or None,
                    "pdf_present": bool(summary[4]),
                    "metadata_pending": not bool(summary[5]),
                    "status": _search_status(con, key, summary[5]),
                    "chunks": _chunk_count(con, key),
                    "snippet": snippet or None,
                    "weak": bool(hit.get("weak")),
                    "page_start": hit.get("page_start"),
                    "page_end": hit.get("page_end"),
                })
            return {"items": items, "mode": mode, "degraded": any_degraded}

    return run


def _chunk_count(con, key: str) -> int:
    if not _has_table(con, "paper_chunks"):
        return 0
    return int(con.execute(
        "SELECT count(*) FROM paper_chunks WHERE paper_key=?", (key,)).fetchone()[0])


def _search_status(con, key: str, verified) -> str:
    if _has_table(con, "library_ingests"):
        row = con.execute(
            "SELECT status FROM library_ingests WHERE paper_key=?", (key,)).fetchone()
        if row and row[0]:
            return str(row[0])
    if verified:
        return "verified"
    return "pending"


# --------------------------------------------------------------------------
# Upload staging + manifest
# --------------------------------------------------------------------------

def _uploads_dir(root):
    path = root / _UPLOADS_DIRNAME
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def _manifest_path(root):
    return _uploads_dir(root) / _UPLOAD_META


def _load_manifest(root) -> list[dict]:
    path = _manifest_path(root)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


@contextmanager
def _manifest_lock(root):
    """Exclusive cross-process lock for manifest/upload-request RMW.

    One lock file per web root, held only for the short load-modify-write
    section. Reads stay lock-free because writes are atomic renames of a
    per-writer temp file. Each acquirer opens its own fd, so threads in
    this process contend exactly like separate processes.
    """
    import fcntl  # POSIX-only; kept local like jobs.run so imports stay cross-platform.

    lock_path = _uploads_dir(root) / ".manifest.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _atomic_write_json(path: Path, data) -> None:
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        with tmp.open("r+b") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _save_manifest_locked(root, entries: list[dict]) -> None:
    """Write manifest; caller must hold ``_manifest_lock``."""
    _atomic_write_json(_manifest_path(root), entries)


def _save_manifest(root, entries: list[dict]) -> None:
    with _manifest_lock(root):
        _save_manifest_locked(root, entries)


def _upload_requests_path(root):
    return _uploads_dir(root) / _UPLOAD_REQUESTS_META


def _load_upload_requests(root) -> dict:
    path = _upload_requests_path(root)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_upload_request_locked(root, request_id: str, upload_ids: list[str]) -> None:
    """RMW update of upload-requests; caller must hold ``_manifest_lock``."""
    records = _load_upload_requests(root)
    records[str(request_id)] = [str(u) for u in upload_ids]
    _atomic_write_json(_upload_requests_path(root), records)


def _save_upload_request(root, request_id: str, upload_ids: list[str]) -> None:
    # Minimal W1-owned record (not a queue payload copy). It survives payload
    # clearing in jobs.run and staged-file cleanup, so replay/conflict stays
    # consistent after cleanup. It contains no paths or file contents.
    # The whole load-modify-write runs under the manifest lock so parallel
    # submits in this or another process cannot overwrite each other.
    with _manifest_lock(root):
        _save_upload_request_locked(root, request_id, upload_ids)


def _prune_uploads_locked(root, *, keep_ids: set[str] | None = None) -> list[dict]:
    """``_prune_uploads`` body; caller must hold ``_manifest_lock``."""
    from datetime import datetime as _dt

    now = _dt.now(timezone.utc)
    entries = _load_manifest(root)
    referenced = set(keep_ids or ())
    live_states = {"queued", "running"}
    try:
        with closing(sqlite3.connect(
                (root / "pustaka.db").resolve().as_uri() + "?mode=ro", uri=True)) as con:
            con.execute("BEGIN")
            if _has_table(con, "library_items"):
                for payload, state in con.execute(
                        "SELECT payload, state FROM library_items WHERE payload<>''"):
                    if str(state) not in live_states:
                        continue
                    try:
                        item = json.loads(payload)
                    except ValueError:
                        continue
                    if not isinstance(item, dict):
                        continue
                    upload_ref = item.get("upload_id")
                    if upload_ref:
                        referenced.add(str(upload_ref))
                        continue
                    expected = str(item.get("expected_sha256") or "")
                    if expected:
                        for entry in entries:
                            if str(entry.get("sha256") or "") == expected:
                                referenced.add(str(entry.get("upload_id", "")))
    except (sqlite3.Error, OSError):
        referenced |= {e.get("upload_id", "") for e in entries}
    survivors = []
    directory = _uploads_dir(root)
    for entry in entries:
        uid = str(entry.get("upload_id", ""))
        expired = False
        try:
            # Python 3.10 needs an explicit UTC offset for our RFC 3339 timestamps.
            stamp = str(entry.get("expires_at", ""))
            if stamp.endswith("Z"):
                stamp = stamp[:-1] + "+00:00"
            expired = _dt.fromisoformat(stamp) <= now
        except (TypeError, ValueError):
            expired = True
        if expired and uid not in referenced:
            target = directory / f"{uid}.pdf"
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        survivors.append(entry)
    if len(survivors) != len(entries):
        _save_manifest_locked(root, survivors)
    return survivors


def _prune_uploads(root, *, keep_ids: set[str] | None = None) -> list[dict]:
    """Drop expired entries (and their files) unless pinned by a live job.

    Returns the surviving manifest. Referenced-by-job uploads are found by
    scanning job payloads, so a cleanup right after submit never deletes a
    file the worker still needs. The load-modify-write is serialized with
    ``_manifest_lock`` against upload finish, other prunes and replays.
    """
    with _manifest_lock(root):
        return _prune_uploads_locked(root, keep_ids=keep_ids)


def _upload_entry(root, upload_id: str) -> dict | None:
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id or ""):
        return None
    for entry in _prune_uploads(root):
        if entry.get("upload_id") == upload_id:
            return entry
    return None


def _job_view(status: dict, root) -> dict:
    view = {
        "job_id": status["job_id"],
        "status": status["status"],
        "counts": status.get("counts", {}),
        "items": [{
            "ordinal": it["ordinal"],
            "status": it["status"],
            "attempts": it["attempts"],
            "result": it.get("result"),
            "error": it.get("error"),
            "error_code": it.get("error_code"),
            "retryable": bool(it.get("retryable", False)),
        } for it in status.get("items", [])],
        "dense_index": _dense_state(root),
    }
    return view


def _size_bucket(size: int) -> str:
    for limit, label in ((1024, "0-1k"), (10240, "1-10k"), (102400, "10-100k"),
                         (1048576, "100k-1m"), (10485760, "1-10m"),
                         (104857600, "10-100m")):
        if size <= limit:
            return label
    return ">100m"


def _client_trace(request: Request) -> str | None:
    value = (request.headers.get("x-trace-id") or "").strip().lower()
    return value if activity.valid_trace(value) else None


def _activity_store(root) -> Path:
    return activity.store_for(root)


def _trace_for_response(root) -> str:
    incoming = activity.current_trace()
    if incoming and activity.valid_trace(incoming):
        return incoming
    return activity.new_trace()


def _job_created(root, job_id: str):
    try:
        with closing(sqlite3.connect(
                (root / "pustaka.db").resolve().as_uri() + "?mode=ro", uri=True)) as con:
            con.execute("BEGIN")
            if _has_table(con, "library_jobs"):
                row = con.execute(
                    "SELECT created FROM library_jobs WHERE job_id=?", (job_id,)).fetchone()
                return float(row[0]) if row else None
    except (sqlite3.Error, OSError):
        return None
    return None


def _result_status_code(status_value: str, created: bool) -> int:
    return 202 if created else 200


# --------------------------------------------------------------------------
# Handlers
# --------------------------------------------------------------------------

async def capabilities(request: Request) -> JSONResponse:
    try:
        _guard(request)
        return _json(_capabilities_payload(_root() is not None), trace_id=_trace_for_response(_root()))
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc, trace_id=_trace_for_response(_root()))


def _require_root():
    root = _root()
    if root is None:
        raise _disabled()
    return root


def _pagination(request: Request):
    raw_page = request.query_params.get("page", "1")
    raw_size = request.query_params.get("page_size", "25")
    try:
        page, page_size = int(raw_page), int(raw_size)
    except ValueError:
        raise _err("invalid_request", "page and page_size must be integers.", 400) from None
    if page < 1 or not 1 <= page_size <= 100:
        raise _err("invalid_request", "page must be >= 1 and page_size between 1 and 100.", 400)
    return page, page_size


async def _body_json(request: Request) -> dict:
    length = request.headers.get("content-length")
    if length is not None:
        try:
            if int(length) > _MAX_REQUEST_BYTES:
                raise _err("payload_too_large", "Request body too large.", 413)
        except ValueError:
            raise _err("invalid_request", "Invalid Content-Length.", 400) from None
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise _err("invalid_request", "Request body must be valid JSON.", 400) from None
    if not isinstance(body, dict):
        raise _err("invalid_request", "Request body must be a JSON object.", 400)
    return body


async def stats(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        return _json(await asyncio.to_thread(_stats, root))
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


async def list_papers(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        page, page_size = _pagination(request)
        status_filter = request.query_params.get("status", "all")
        if status_filter not in ("all", "pending", "verified", "needs_ocr"):
            raise _err("invalid_request", "status must be all, pending, verified or needs_ocr.", 400)
        sort = request.query_params.get("sort", "key")
        if sort not in ("title", "year_desc", "key"):
            raise _err("invalid_request", "sort must be title, year_desc or key.", 400)
        items, total = await asyncio.to_thread(
            _list_papers, root, page, page_size, status_filter, sort)
        return _json({"items": items, "total": total, "page": page, "page_size": page_size})
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


async def paper_detail(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        key = request.path_params.get("key", "")
        if not key or len(key) > 256 or "\x00" in key:
            raise _err("invalid_request", "Invalid paper key.", 400)
        return _json(await asyncio.to_thread(_paper_detail, root, key))
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


async def search(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        body = await _body_json(request)
        query = body.get("query")
        mode = body.get("mode", "hybrid")
        limit = body.get("limit", 10)
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise _err("invalid_request", "query must be 1-500 characters.", 400)
        if mode not in ("hybrid", "bm25", "dense", "metadata"):
            raise _err("invalid_request", "mode must be hybrid, bm25, dense or metadata.", 400)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise _err("invalid_request", "limit must be between 1 and 20.", 400)
        fn = _search(root, query.strip(), mode, limit)
        # S2: opt-in search log wins; a read-only library logs only there
        # and never creates/writes anything under the library root (R5).
        store = activity.safe_search_log_path("web")
        if store is None:
            return _json(await asyncio.to_thread(fn))
        trace_id = activity.new_trace()
        clean_query = query.strip()

        def _run_bound():
            with activity.bind(store, trace_id):
                with activity.span(
                    "library_search", channel="web",
                    query_digest=activity.query_digest(clean_query),
                    mode=mode, limit=limit) as handle:
                    result = fn()
                    try:
                        count = len(result.get("items") or [])
                    except Exception:  # noqa: BLE001
                        count = 0
                    handle.detail["result_count"] = count
                    handle.detail["count"] = count
                    return result

        return _json(await asyncio.to_thread(_run_bound), trace_id=trace_id)
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


def _is_pdf_bytes(head: bytes) -> bool:
    return b"%PDF-" in head[:1024]


async def upload(request: Request) -> JSONResponse:
    trace_id = activity.new_trace()
    try:
        _guard(request)
        root = _require_root()
        _guard_mutation(request, writable=_writable())
        ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/pdf":
            raise _err("unsupported_media_type", "Upload must be application/pdf.", 415)
        from urllib.parse import unquote

        raw_name = request.headers.get("x-filename") or "upload.pdf"
        try:
            alias = unquote(raw_name)
        except Exception:  # noqa: BLE001
            alias = "upload.pdf"
        alias = alias.replace("\x00", "").strip() or "upload.pdf"
        if len(alias) > 512:
            alias = alias[-512:]
        upload_id = uuid.uuid4().hex
        directory = _uploads_dir(root)
        target = directory / f"{upload_id}.pdf"
        expires = datetime.now(timezone.utc) + timedelta(seconds=UPLOAD_TTL_SECONDS)
        size = 0
        head = b""
        try:
            with target.open("xb") as out:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > MAX_PDF_BYTES:
                        raise _err("payload_too_large", "PDF exceeds the maximum size.", 413)
                    if len(head) < 1024:
                        head += chunk[: 1024 - len(head)]
                    out.write(chunk)
            if size == 0 or not _is_pdf_bytes(head):
                raise _err("unsupported_media_type", "File is not a PDF.", 415)
        except _ApiError:
            target.unlink(missing_ok=True)
            raise
        except OSError:
            target.unlink(missing_ok=True)
            raise _err("internal_error", "Could not store the upload.", 500) from None
        expires_iso = expires.strftime("%Y-%m-%dT%H:%M:%SZ")

        digest = hashlib.sha256()
        with target.open("rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(block)
        sha = digest.hexdigest()

        def _finish() -> bool:
            # Prune + duplicate-check + append + save as one locked RMW:
            # parallel uploads (threads or processes) can no longer drop
            # each other's manifest entries or collide on a shared tmp.
            # The SHA is computed above, outside the lock, so the critical
            # section stays short.
            with _manifest_lock(root):
                entries = _prune_uploads_locked(root)
                duplicate = any(e.get("sha256") == sha for e in entries)
                entries.append({
                    "upload_id": upload_id, "alias": alias, "sha256": sha,
                    "size": size, "expires_at": expires_iso,
                })
                _save_manifest_locked(root, entries)
                return duplicate

        duplicate = await asyncio.to_thread(_finish)
        # Span upload; filename never reaches the log (alias can be sensitive).
        # No empty validate_pdf child: the signature check above is real
        # work inside this handler and is not wrapped in a placeholder span.
        def _record_upload() -> None:
            # R5: read-only web never writes .activity (uploads are refused
            # read-only anyway; gate here too so no path can create it).
            if not _writable():
                return
            with activity.bind(_activity_store(root), trace_id):
                with activity.span("upload", size_bucket=_size_bucket(size),
                                   duplicate=bool(duplicate), bytes=size) as _up:
                    _up.detail["duplicate"] = bool(duplicate)
        await asyncio.to_thread(_record_upload)
        return _json({"upload_id": upload_id, "alias": alias,
                      "duplicate": duplicate, "expires_at": expires_iso}, status=201,
                     trace_id=trace_id)
    except Exception as exc:  # noqa: BLE001
        # R12: rejected uploads are logged as upload spans with an error code
        # (415 not_pdf, 413 too_large). Never the filename or body.
        try:
            root = _root()
            if root is not None and _writable() and isinstance(exc, _ApiError):
                code = {415: "not_pdf", 413: "too_large"}.get(exc.status)
                if code:
                    status_code = exc.status

                    def _record_failed() -> None:
                        with activity.bind(_activity_store(root), trace_id):
                            with activity.span("upload") as _up:
                                _up.error_code = code
                                _up.detail["http_status"] = status_code
                                _up.detail["status_code"] = status_code
                                _up.detail["error_code"] = code
                    await asyncio.to_thread(_record_failed)
        except Exception:  # noqa: BLE001 - logging must never break the response
            pass
        return _fail_open(exc, trace_id=trace_id)


def _validate_identifier(value) -> str:
    if not isinstance(value, str):
        raise _err("invalid_request", "Identifiers must be strings.", 400)
    text = value.strip()
    if _DOI_RE.match(text) or _ARXIV_RE.match(text):
        return text
    raise _err("invalid_request", "Only DOI or arXiv identifiers are accepted.", 400)


def _existing_job_payload_upload_ids(root, job_id: str) -> list[str]:
    """Upload IDs encoded in an existing job's staged paths, in ordinal order."""
    ids: list[str] = []
    try:
        with closing(sqlite3.connect(
                (root / "pustaka.db").resolve().as_uri() + "?mode=ro", uri=True)) as con:
            con.execute("BEGIN")
            if not _has_table(con, "library_items"):
                return ids
            for (payload,) in con.execute(
                    "SELECT payload FROM library_items WHERE job_id=? ORDER BY ordinal",
                    (job_id,)):
                try:
                    item = json.loads(payload)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                if item.get("upload_id"):
                    ids.append(str(item["upload_id"]))
                    continue
                path = str(item.get("path") or "")
                stem = Path(path).name[:-4] if path.endswith(".pdf") else ""
                if re.fullmatch(r"[0-9a-f]{32}", stem):
                    ids.append(stem)
    except (sqlite3.Error, OSError):
        return ids
    return ids


def _kick_worker(root) -> None:
    """Start the existing single-host queue processor, once per queue drain.

    ``jobs.start`` spawns the detached worker process; ``jobs.run`` inside
    it takes the ``.worker.lock`` flock, so a second call while one worker
    runs is a no-op in the child. That is the anti-double-writer guarantee:
    only one process ever drains the queue for a root. Failures to spawn
    must not fail the request that queued the job; the job stays queued and
    the next submit (or server start) retries the kick.
    """
    try:
        library_jobs.start(root)
    except Exception:  # noqa: BLE001 - queue kick is best-effort at submit time
        pass


def _create_job(root, request_id: str, identifiers, upload_ids) -> tuple[dict, bool]:
    # The whole check-submit-record sequence runs under the manifest lock
    # so the "did this request_id already create a job?" decision is atomic
    # with submit + upload-request recording. Without the outer lock, N
    # racing callers all pass the exists-check before any of them submits,
    # then `jobs.submit` (itself idempotent by request_id) hands each one
    # the same job with created=True and every caller answers 202. Inside
    # the lock only the first caller creates; the rest see the recorded
    # job and answer 200 as replays. This also serializes submit against
    # upload finish/prune, so a job can never reference a manifest entry
    # that a concurrent prune has just dropped.
    with _manifest_lock(root):
        return _create_job_locked(root, request_id, identifiers, upload_ids)


def _create_job_locked(root, request_id: str, identifiers, upload_ids) -> tuple[dict, bool]:
    """``_create_job`` body; caller must hold ``_manifest_lock``."""
    # Replay after staged-file cleanup: if this request_id already made a job
    # from uploads, compare against the upload ids stored in that job's
    # payloads before requiring the (possibly deleted) files to still exist.
    existing_job_id = _job_id_for_request(root, request_id)
    if upload_ids is not None and existing_job_id:
        recorded = _load_upload_requests(root).get(str(request_id))
        old_ids = recorded if isinstance(recorded, list) else _existing_job_payload_upload_ids(root, existing_job_id)
        if old_ids == list(upload_ids):
            status = library_jobs.status(root, existing_job_id)
            # A replay of a still-queued job (e.g. after a web restart)
            # re-kicks the processor; the flock keeps one writer.
            if status.get("counts", {}).get("queued") or status.get("counts", {}).get("running"):
                _kick_worker(root)
            view = _job_view(status, root)
            created = _job_created(root, existing_job_id)
            view["created"] = created if created is not None else 0
            return view, False
        if old_ids:
            raise _err("conflict", "request_id was already used for a different batch.", 409)
    items: list[dict] = []
    if identifiers is not None:
        for ident in identifiers:
            items.append({"identifier": ident, "alias": ident})
    else:
        entries = {e.get("upload_id"): e for e in _prune_uploads_locked(root)}
        for uid in upload_ids:
            entry = entries.get(uid)
            if entry is None:
                raise _err("not_found", "Upload not found or expired.", 404)
            path = _uploads_dir(root) / f"{uid}.pdf"
            if not path.is_file() or path.is_symlink():
                raise _err("not_found", "Upload file is unavailable.", 404)
            items.append({
                "path": str(path.resolve()),
                "alias": str(entry.get("alias") or "upload.pdf"),
                "expected_sha256": str(entry.get("sha256") or ""),
            })
    try:
        result = library_jobs.submit(root, request_id, items)
    except ValueError as exc:
        msg = str(exc)
        if "different batch" in msg:
            raise _err("conflict", "request_id was already used for a different batch.", 409) from None
        raise _err("invalid_request", "Job request is invalid.", 400) from None
    if upload_ids is not None:
        _save_upload_request_locked(root, request_id, list(upload_ids))
    # Kick the shared queue processor so the job actually runs. jobs.start
    # is flock-guarded inside the child (jobs.run), so concurrent kicks
    # cannot create a second writer.
    _kick_worker(root)
    created = _job_created(root, result["job_id"])
    view = _job_view(result, root)
    view["created"] = created if created is not None else 0
    return view, existing_job_id is None


async def create_job(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        _guard_mutation(request, writable=_writable())
        body = await _body_json(request)
        request_id = body.get("request_id")
        identifiers = body.get("identifiers")
        upload_ids = body.get("upload_ids")
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 256:
            raise _err("invalid_request", "request_id must be 1-256 characters.", 400)
        if (identifiers is None) == (upload_ids is None):
            raise _err("invalid_request",
                       "Supply exactly one of identifiers or upload_ids.", 400)
        if identifiers is not None:
            if not isinstance(identifiers, list) or not 1 <= len(identifiers) <= MAX_IDENTIFIERS:
                raise _err("invalid_request",
                           f"identifiers must contain 1-{MAX_IDENTIFIERS} items.", 400)
            identifiers = [_validate_identifier(v) for v in identifiers]
        else:
            if not isinstance(upload_ids, list) or not 1 <= len(upload_ids) <= MAX_UPLOADS_PER_JOB:
                raise _err("invalid_request",
                           f"upload_ids must contain 1-{MAX_UPLOADS_PER_JOB} items.", 400)
            if not all(isinstance(u, str) and re.fullmatch(r"[0-9a-f]{32}", u) for u in upload_ids):
                raise _err("invalid_request", "upload_ids must be upload identifiers.", 400)
        identifiers_validated = identifiers
        client_trace = _client_trace(request)
        ident_count = len(identifiers_validated) if identifiers_validated is not None else 0
        upload_count = len(upload_ids) if upload_ids is not None else 0
        view, created_now = await asyncio.to_thread(
            _create_job, root, request_id.strip(), identifiers, upload_ids)
        job_id = view.get("job_id") or ""
        trace_id = job_id if activity.valid_trace(job_id) else activity.new_trace()
        def _record_job() -> None:
            if not _writable():
                return
            with activity.bind(_activity_store(root), trace_id):
                with activity.span("save_to_library",
                                   identifiers=ident_count, uploads=upload_count,
                                   identifier_count=ident_count, upload_count=upload_count,
                                   job_id=job_id):
                    pass
                if client_trace:
                    activity.event("client_trace", client_trace=client_trace, job_id=job_id)
        await asyncio.to_thread(_record_job)
        return _json(view, status=202 if created_now else 200, trace_id=trace_id)
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


def _job_id_for_request(root, request_id: str):
    try:
        with closing(sqlite3.connect(
                (root / "pustaka.db").resolve().as_uri() + "?mode=ro", uri=True)) as con:
            con.execute("BEGIN")
            if _has_table(con, "library_jobs"):
                row = con.execute(
                    "SELECT job_id FROM library_jobs WHERE request_id=?",
                    (request_id,)).fetchone()
                return row[0] if row else None
    except (sqlite3.Error, OSError):
        return None
    return None


def _list_jobs(root, page: int, page_size: int):
    # Read-only scan of the queue tables; newest first by created then job_id.
    with closing(sqlite3.connect(
            (root / "pustaka.db").resolve().as_uri() + "?mode=ro", uri=True)) as con:
        con.execute("BEGIN")
        con.row_factory = sqlite3.Row
        if not _has_table(con, "library_jobs"):
            return [], 0
        total = con.execute("SELECT count(*) FROM library_jobs").fetchone()[0]
        rows = con.execute(
            "SELECT job_id, created FROM library_jobs ORDER BY created DESC, job_id DESC "
            "LIMIT ? OFFSET ?", (page_size, (page - 1) * page_size)).fetchall()
        items = []
        for row in rows:
            job_id = row["job_id"]
            counts_rows = con.execute(
                "SELECT state, count(*) FROM library_items WHERE job_id=? GROUP BY state",
                (job_id,)).fetchall()
            counts = {r[0]: int(r[1]) for r in counts_rows}
            if counts.get("running") or counts.get("queued"):
                status = "running" if counts.get("running") else "queued"
            elif len(counts) == 1:
                status = next(iter(counts))
            elif counts:
                status = "partial"
            else:
                status = "queued"
            items.append({"job_id": job_id, "status": status, "counts": counts,
                          "created": float(row["created"])})
    return items, int(total)


async def list_jobs(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        page, page_size = _pagination(request)
        items, total = await asyncio.to_thread(_list_jobs, root, page, page_size)
        return _json({"items": items, "total": total, "page": page, "page_size": page_size})
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


def _get_job(root, job_id: str) -> dict:
    try:
        status = library_jobs.status(root, job_id)
    except ValueError:
        raise _err("not_found", "Job not found.", 404) from None
    view = _job_view(status, root)
    created = _job_created(root, job_id)
    view["created"] = created if created is not None else 0
    return view


async def get_job(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        job_id = request.path_params.get("job_id", "")
        if not _JOB_ID_RE.match(job_id or ""):
            raise _err("invalid_request", "Invalid job identifier.", 400)
        return _json(await asyncio.to_thread(_get_job, root, job_id))
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


async def cancel_job(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        _guard_mutation(request, writable=_writable())
        job_id = request.path_params.get("job_id", "")
        if not _JOB_ID_RE.match(job_id or ""):
            raise _err("invalid_request", "Invalid job identifier.", 400)

        def run() -> dict:
            try:
                status = library_jobs.cancel(root, job_id)
            except ValueError:
                raise _err("not_found", "Job not found.", 404) from None
            view = _job_view(status, root)
            created = _job_created(root, job_id)
            view["created"] = created if created is not None else 0
            return view

        return _json(await asyncio.to_thread(run))
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


async def retry_job(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        _guard_mutation(request, writable=_writable())
        job_id = request.path_params.get("job_id", "")
        if not _JOB_ID_RE.match(job_id or ""):
            raise _err("invalid_request", "Invalid job identifier.", 400)

        def run() -> dict:
            try:
                status = library_jobs.retry(root, job_id)
            except ValueError as exc:
                if "Unknown job" in str(exc):
                    raise _err("not_found", "Job not found.", 404) from None
                raise _err("invalid_request", "Invalid job identifier.", 400) from None
            view = _job_view(status, root)
            created = _job_created(root, job_id)
            view["created"] = created if created is not None else 0
            return view

        view = await asyncio.to_thread(run)
        _kick_worker(root)
        return _json(view, trace_id=job_id)
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


def _activity_recent(root, limit, status_filter, name, since):
    return activity.recent(_activity_store(root), limit=limit, status=status_filter,
                           name=name, since=since)


def _activity_errors(root, hours):
    return activity.errors(_activity_store(root), hours=hours)


def _activity_trace(root, trace_id):
    return activity.trace(_activity_store(root), trace_id)


async def activity_recent(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        raw_limit = request.query_params.get("limit", "50")
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            raise _err("invalid_request", "limit must be an integer.", 400) from None
        if not 1 <= limit <= 1000:
            raise _err("invalid_request", "limit must be between 1 and 1000.", 400)
        status_filter = request.query_params.get("status") or None
        if status_filter is not None and status_filter not in ("info", "success", "running", "error"):
            raise _err("invalid_request", "status must be info, success, running or error.", 400)
        name = (request.query_params.get("name") or "").strip() or None
        if name is not None and len(name) > 128:
            raise _err("invalid_request", "name is too long.", 400)
        since_raw = request.query_params.get("since")
        since = None
        if since_raw is not None and str(since_raw) != "":
            try:
                since = float(since_raw)
            except (TypeError, ValueError):
                raise _err("invalid_request", "since must be a Unix timestamp.", 400) from None
        traces = await asyncio.to_thread(_activity_recent, root, limit, status_filter, name, since)
        return _json({"traces": traces})
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


async def activity_errors(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        raw_hours = request.query_params.get("hours", "24")
        try:
            hours = float(raw_hours)
        except (TypeError, ValueError):
            raise _err("invalid_request", "hours must be a number.", 400) from None
        if not 0 < hours <= 24 * 30:
            raise _err("invalid_request", "hours must be positive and at most 720.", 400)
        rows = await asyncio.to_thread(_activity_errors, root, hours)
        return _json({"errors": rows})
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


async def activity_trace(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        trace_id = (request.path_params.get("trace_id", "") or "").strip().lower()
        if not activity.valid_trace(trace_id):
            raise _err("invalid_request", "Invalid trace identifier.", 400)
        result = await asyncio.to_thread(_activity_trace, root, trace_id)
        if not result.get("spans"):
            raise _err("not_found", "Trace not found.", 404)
        return _json(result)
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


def routes() -> list[Route]:
    # W3 (9B) PDF reader routes register themselves via routes(); imported
    # locally so personal_library_routes stays importable while W3 lands.
    # W3 (wave 10) candidate routes register the same way.
    from . import library_details, library_reader, library_workflow
    from .library_candidates import routes as candidate_routes

    return [
        Route("/api/library/capabilities", capabilities, methods=["GET"]),
        Route("/api/library/stats", stats, methods=["GET"]),
        Route("/api/library/papers", list_papers, methods=["GET"]),
        Route("/api/library/papers/{key}", paper_detail, methods=["GET"]),
        Route("/api/library/papers/{key}/metadata", library_details.get_metadata,
              methods=["GET"]),
        Route("/api/library/papers/{key}/metadata", library_details.post_metadata,
              methods=["POST"]),
        Route("/api/library/papers/{key}/citations", library_details.get_citations,
              methods=["GET"]),
        Route("/api/library/projects", library_workflow.list_projects, methods=["GET"]),
        Route("/api/library/projects", library_workflow.project_action, methods=["POST"]),
        Route("/api/library/projects/matrix", library_workflow.project_matrix, methods=["GET"]),
        Route("/api/library/projects/verify", library_workflow.project_verify, methods=["POST"]),
        Route("/api/library/search", search, methods=["POST"]),
        Route("/api/library/uploads", upload, methods=["POST"]),
        Route("/api/library/jobs", create_job, methods=["POST"]),
        Route("/api/library/jobs", list_jobs, methods=["GET"]),
        Route("/api/library/jobs/{job_id}", get_job, methods=["GET"]),
        Route("/api/library/jobs/{job_id}/cancel", cancel_job, methods=["POST"]),
        Route("/api/library/jobs/{job_id}/retry", retry_job, methods=["POST"]),
        Route("/api/library/activity", activity_recent, methods=["GET"]),
        Route("/api/library/activity/errors", activity_errors, methods=["GET"]),
        Route("/api/library/activity/{trace_id}", activity_trace, methods=["GET"]),
        *library_reader.routes(),
        *candidate_routes(),
    ]


async def cleanup_expired_uploads(root) -> None:
    """Best-effort sweep; safe to call at startup and after job completion."""
    try:
        await asyncio.to_thread(_prune_uploads, root)
    except Exception:  # noqa: BLE001
        pass


async def resume_queued_jobs() -> None:
    """On web startup, drain jobs left queued by a previous web process.

    Only runs when the web root is explicit and write is allowed; a
    read-only web process must never start a writer. The queue flock in
    ``jobs.run`` keeps this to one writer per root.
    """
    root = _root()
    if root is None or not _writable():
        return
    try:
        await asyncio.to_thread(_kick_worker, root)
    except Exception:  # noqa: BLE001 - startup resume is best-effort
        pass
