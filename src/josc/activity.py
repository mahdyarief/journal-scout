"""Private, bounded activity log store (SQLite spans).

Writers append spans; readers open read-only. Logging never raises into
the caller. With nothing bound, all write helpers are no-ops.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time
import uuid

MAX_ROWS = 50000
# Per-process key for query_digest (R14): HMAC keeps repeat queries
# correlatable within one process lifetime only; digests are not stable
# across restarts and cannot be dictionary-attacked offline.
_QUERY_DIGEST_KEY = os.urandom(32)
_HOURLY = 3600.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS spans(
    span_id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, parent_id TEXT,
    name TEXT NOT NULL, status TEXT NOT NULL, started REAL NOT NULL,
    ended REAL, duration_ms REAL, error_code TEXT, message TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS spans_trace ON spans(trace_id);
CREATE INDEX IF NOT EXISTS spans_started ON spans(started);
"""

_STATUS_RANK = {"info": 0, "success": 1, "running": 2, "error": 3}

# Bind state: (store_conn_factory_path, trace_id, parent_span_id)
_binding: ContextVar[tuple | None] = ContextVar("josc_activity_binding", default=None)
_last_prune: dict[str, float] = {}

_HINTS = {
    "offline": "No network access. Transfer the PDF from a trusted client or upload it.",
    "network_unavailable": "DNS or connection failed. Check the network and try again.",
    "http_429": "The provider asked to slow down. Wait and retry.",
    "http_5xx": "The provider had a temporary error. Retry later.",
    "timeout": "The operation took too long. Retry later.",
    "not_pdf": "The file is not a valid PDF.",
    "no_open_pdf": "No open-access PDF is available for this paper.",
    "paper_not_found": "The paper was not found. Check the identifier.",
    "too_large": "The file exceeds the size limit.",
    "download_refused": "The provider refused the download.",
    "sha_mismatch": "The file hash does not match the expected version.",
    "needs_ocr": "The PDF has no extractable text. Run OCR first.",
    "extract_failed": "Text extraction failed. The PDF may be damaged.",
    "index_failed": "Indexing failed. BM25 search still works.",
    "processing_error": "Processing failed unexpectedly. See the trace for the failing step.",
    "provider_error": "The provider failed. Retry later or try another source.",
    "invalid_source": "The source was not accepted. Check the identifier or file.",
}


def _worst(a, b):
    return a if _STATUS_RANK.get(a, 0) >= _STATUS_RANK.get(b, 0) else b


def new_trace() -> str:
    return uuid.uuid4().hex


def valid_trace(s) -> bool:
    return isinstance(s, str) and re.fullmatch(r"[0-9a-f]{32}", s or "") is not None


def _retention_days() -> int:
    try:
        days = int(os.environ.get("JOSC_ACTIVITY_RETENTION_DAYS") or 14)
    except (TypeError, ValueError):
        days = 14
    return max(7, min(30, days))


def store_for(root) -> Path:
    """Path to the activity DB for a library root (env override wins)."""
    override = os.environ.get("JOSC_ACTIVITY_DB") or ""
    if override.strip():
        return Path(override).expanduser()
    return Path(root) / ".activity" / "activity.db"


SEARCH_CHANNELS = frozenset({"web", "mcp"})
SEARCH_ERROR_CODES = frozenset({
    "provider_error", "http_429", "http_5xx", "timeout", "offline",
    "network_unavailable", "processing_error",
})


def search_log_path(channel) -> Path | None:
    """Opt-in production search log path for ``channel`` ("web"/"mcp").

    Reads ``JOSC_SEARCH_LOG_DIR``; empty/unset -> ``None`` (nothing logged,
    behaviour unchanged). Otherwise ``<dir>/search-<channel>.db``. Web and
    MCP are separate files so either channel can be read/pruned alone.
    Raises ``ValueError`` for any other channel. Reuses the same store
    machinery as library activity (``_open_db``/``_prune``/``MAX_ROWS``)
    when callers bind to the returned path.
    """
    if channel not in SEARCH_CHANNELS:
        raise ValueError(f"Unknown search log channel: {channel!r}")
    raw = os.environ.get("JOSC_SEARCH_LOG_DIR") or ""
    if not raw.strip():
        return None
    return Path(raw).expanduser() / f"search-{channel}.db"


def safe_search_log_path(channel) -> Path | None:
    """``search_log_path`` that never raises into callers."""
    try:
        return search_log_path(channel)
    except Exception:  # noqa: BLE001 - logging must never break a search
        return None


def search_error_code(exc=None, payload=None) -> str:
    """Map an exception/payload to a code from the existing allowed set.

    Never returns a Python class name and never echoes raw text: only the
    fixed codes in ``SEARCH_ERROR_CODES``. HTTP status is read from an
    attribute or a ``HTTP <code>`` prefix in the message, mirroring
    ``aggregator._provider_error``.
    """
    for candidate in (getattr(exc, "_activity_code", None),
                      getattr(exc, "error_code", None),
                      getattr(exc, "code", None)):
        if isinstance(candidate, str) and candidate in SEARCH_ERROR_CODES:
            return candidate
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    if not isinstance(status, int):
        status = None
    texts = []
    if isinstance(payload, dict):
        for key in ("error", "message", "external_error"):
            if payload.get(key):
                texts.append(str(payload[key]))
        if status is None:
            for key in ("http_status", "status_code", "status"):
                if isinstance(payload.get(key), int):
                    status = payload[key]
                    break
    if exc is not None:
        texts.append(str(getattr(exc, "message", None) or exc))
    text = " ".join(texts)
    if status is None:
        match = re.search(r"HTTP\s+(\d{3})", text)
        status = int(match.group(1)) if match else None
    if status == 429:
        return "http_429"
    if status is not None and status >= 500:
        return "http_5xx"
    low = text.lower()
    if "offline" in low:
        return "offline"
    if isinstance(exc, (TimeoutError,)) or "timeout" in low or "timed out" in low:
        return "timeout"
    if "network" in low or "dns" in low or "connection" in low:
        return "network_unavailable"
    if exc is not None:
        # ProviderError carries a provider attribute; anything else that
        # escaped build_json is a processing failure, not a provider one.
        if getattr(exc, "provider", None) or exc.__class__.__name__ == "ProviderError":
            return "provider_error"
        return "processing_error"
    if isinstance(payload, dict) and payload.get("provider"):
        return "provider_error"
    return "provider_error"


def _check_no_symlink(path: Path) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Activity store path may not be a symlink")


def _open_db(path: Path):
    _check_no_symlink(path)
    existed_parent = path.parent.exists()
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if not existed_parent or path.parent.name == ".activity":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    if path.is_symlink():
        raise ValueError("Activity store path may not be a symlink")
    existed = path.exists()
    db = sqlite3.connect(str(path), timeout=10)
    db.row_factory = sqlite3.Row
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    db.execute("PRAGMA journal_mode=DELETE")
    db.execute("PRAGMA secure_delete=ON")
    db.execute("PRAGMA foreign_keys=OFF")
    db.executescript(_SCHEMA)
    if not existed:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return db


def _enforce_cap(db) -> None:
    total = db.execute("SELECT count(*) FROM spans").fetchone()[0]
    if total > MAX_ROWS:
        excess = total - MAX_ROWS
        db.execute(
            "DELETE FROM spans WHERE span_id IN "
            "(SELECT span_id FROM spans ORDER BY started ASC, span_id ASC LIMIT ?)",
            (excess,),
        )


def _prune(db, path: Path, *, force: bool = False) -> None:
    now = time.time()
    key = str(path)
    last = _last_prune.get(key, 0.0)
    if not force and now - last < _HOURLY:
        return
    _last_prune[key] = now
    cutoff = now - _retention_days() * 86400.0
    db.execute("DELETE FROM spans WHERE started < ?", (cutoff,))
    _enforce_cap(db)
    db.commit()


def ensure_store(path) -> Path:
    """Create/open the store once (used by bind callers); returns path."""
    p = Path(path)
    db = _open_db(p)
    try:
        _prune(db, p, force=True)
    finally:
        db.close()
    return p


# ---------------------------------------------------------------- redaction

_SENSITIVE = {
    "key", "token", "secret", "password", "authorization", "cookie",
    "signature", "email", "api", "apikey", "api_key", "access_token",
    "refresh_token", "auth", "passwd", "pwd", "credential", "credentials",
    "private", "session", "bearer",
}
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[^\s,;\"']+")
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")
_KEYLIKE_RE = re.compile(r"\b[A-Za-z0-9_\-]{40,}\b")
_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.I)
_ABS_PATH_RE = re.compile(r"((?:^|[\s\"'=(,])/(?:[^\s\"'<>]+))")


def _mask_url(m):
    url = m.group(0)
    try:
        from urllib.parse import urlsplit, urlunsplit
        parts = urlsplit(url)
        host = parts.hostname or ""
        netloc = host
        if parts.port:
            netloc = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except Exception:
        return "[redacted-url]"


def _redact_str(value: str) -> str:
    s = _URL_RE.sub(_mask_url, value)
    s = _BEARER_RE.sub(r"\1[redacted]", s)
    s = _SK_RE.sub("[redacted]", s)
    s = _EMAIL_RE.sub("[redacted-email]", s)
    # IPv6 first, anchored on full tokens so partial matches do not leak tails.
    s = re.sub(r"\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}\b", "[redacted-ip]", s)
    s = re.sub(r"\b(?:[0-9a-fA-F]{1,4}:){2,}[0-9a-fA-F:\.]*", "[redacted-ip]", s)
    s = re.sub(r"(?<![0-9a-fA-F:])::[0-9a-fA-F:\.]+(?![0-9a-fA-F:])", "[redacted-ip]", s)
    s = re.sub(r"\b[0-9a-fA-F]{1,4}::[0-9a-fA-F:.]*", "[redacted-ip]", s)
    s = _IPV4_RE.sub("[redacted-ip]", s)
    # Absolute paths -> basename only.
    def _path_sub(m):
        whole = m.group(1)
        # Split leading separator (kept) from the path itself.
        for i, ch in enumerate(whole):
            if ch == "/":
                prefix, p = whole[:i], whole[i:]
                break
        else:
            prefix, p = "", whole
        name = Path(p).name
        if not name or name in (".", ".."):
            return prefix + "[redacted-path]"
        return prefix + name
    s = _ABS_PATH_RE.sub(_path_sub, s)
    # Long key-like tokens (40+ chars, no spaces) that remain.
    s = _KEYLIKE_RE.sub(lambda m: m.group(0) if len(m.group(0)) <= 40 else "[redacted]", s)
    if len(s) > 300:
        s = s[:300]
    return s


def redact(value):
    """Redact one value for storage. Dicts/lists recurse; sensitive keys masked."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            ks = str(k)
            low = ks.lower()
            if low in _SENSITIVE or any(part in low for part in ("password", "secret", "token", "api_key", "apikey")):
                out[ks] = "[redacted]"
            else:
                out[ks] = redact(v)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _redact_str(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return _redact_str(str(value))


def _detail_json(detail: dict) -> str:
    try:
        text = json.dumps(redact(dict(detail or {})), ensure_ascii=False, sort_keys=True)
    except Exception:
        text = "{}"
    raw = text.encode("utf-8", "replace")
    if len(raw) > 4096:
        # Truncate to a valid-ish prefix; readers tolerate it.
        text = raw[:4096].decode("utf-8", "ignore")
    return text


def query_digest(text) -> dict:
    """Length + keyed 12-hex digest only, unless JOSC_DEBUG=1.

    The digest is HMAC-SHA256 under a per-process random key, so the same
    query correlates within one process lifetime but not across restarts.
    """
    text = "" if text is None else str(text)
    out = {"length": len(text),
           "sha": hmac.new(_QUERY_DIGEST_KEY,
                           text.encode("utf-8", "replace"),
                           hashlib.sha256).hexdigest()[:12]}
    if os.environ.get("JOSC_DEBUG") == "1":
        out["text"] = _redact_str(text)[:300]
    return out


def diagnose(error_code) -> str:
    if not error_code:
        return ""
    return _HINTS.get(str(error_code), "An error occurred. Check the trace detail.")


# ---------------------------------------------------------------- writing

class _SpanHandle:
    __slots__ = ("error_code", "detail", "message")

    def __init__(self, detail):
        self.error_code = None
        self.detail = dict(detail or {})
        self.message = None


def _resolve_store_path(store_path) -> Path:
    p = Path(store_path)
    if p.suffix == ".db":
        return p
    return store_for(p)


@contextmanager
def bind(store_path, trace_id):
    """Bind a store path + trace for this context. See _resolve_store_path."""
    value = (_resolve_store_path(store_path), str(trace_id), None)
    token = _binding.set(value)
    _ensure_open(value[0])
    try:
        yield
    finally:
        _binding.reset(token)


def _ensure_open(path: Path):
    # Open once per bind by creating the file/schema; writers reopen per span
    # (cheap, short-lived) to stay fork/thread safe.
    try:
        db = _open_db(path)
        try:
            _prune(db, path)
        finally:
            db.close()
    except Exception:
        pass


def current_trace():
    b = _binding.get()
    return b[1] if b else None


@contextmanager
def span(name, **detail):
    b = _binding.get()
    if b is None:
        yield _SpanHandle(detail)
        return
    path, trace_id, parent_id = b
    handle = _SpanHandle(detail)
    span_id = uuid.uuid4().hex
    started = time.time()
    _write(path, span_id, trace_id, parent_id, name, "running", started, None, None, None, None,
           _detail_json(detail))
    token = _binding.set((path, trace_id, span_id))
    clean_exc = None
    try:
        yield handle
    except BaseException as exc:
        clean_exc = exc
    finally:
        _binding.reset(token)
    ended = time.time()
    merged = dict(detail)
    merged.update(handle.detail)
    if clean_exc is not None:
        # R10: never store a Python exception class name. Prefer an explicit
        # handle code, then a code recorded by an inner span on the
        # exception, then a coded exception attribute; else processing_error.
        attr_code = getattr(clean_exc, "code", None)
        code = (handle.error_code or getattr(clean_exc, "_activity_code", None)
                or (attr_code if isinstance(attr_code, str) and attr_code else None)
                or "processing_error")
        if not getattr(clean_exc, "_activity_code", None):
            try:
                clean_exc._activity_code = str(code)
            except Exception:
                pass
        msg = handle.message or str(clean_exc)
        _write(path, span_id, trace_id, parent_id, name, "error", started, ended,
               (ended - started) * 1000.0, str(code), msg, _detail_json(merged))
        raise clean_exc
    _write(path, span_id, trace_id, parent_id, name,
           "error" if handle.error_code else "success", started, ended,
           (ended - started) * 1000.0, handle.error_code,
           handle.message, _detail_json(merged))


def _write(path, span_id, trace_id, parent_id, name, status, started, ended,
           duration_ms, error_code, message, detail):
    try:
        db = _open_db(path)
        try:
            if duration_ms is None and ended is not None:
                duration_ms = (ended - started) * 1000.0
            db.execute(
                "INSERT OR REPLACE INTO spans VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (span_id, trace_id, parent_id, name, status, started, ended,
                 duration_ms, error_code,
                 message and _redact_str(str(message))[:300],
                 detail),
            )
            _enforce_cap(db)
            db.commit()
        finally:
            db.close()
    except Exception:
        pass


def event(name, status="info", error_code=None, message=None, **detail):
    b = _binding.get()
    if b is None:
        return
    path, trace_id, parent_id = b
    now = time.time()
    _write(path, uuid.uuid4().hex, trace_id, parent_id, name, status, now, now, 0.0,
           error_code, message and _redact_str(str(message))[:300], _detail_json(detail))


# ---------------------------------------------------------------- reading

def _ro_connect(path):
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        return None
    uri = p.resolve().as_uri() + "?mode=ro"
    try:
        db = sqlite3.connect(uri, uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='spans'"
        ).fetchone():
            db.close()
            return None
        return db
    except sqlite3.Error:
        return None


def _row_dict(r):
    detail = None
    if r["detail"]:
        try:
            detail = json.loads(r["detail"])
        except Exception:
            detail = None
    return {
        "span_id": r["span_id"], "trace_id": r["trace_id"], "parent_id": r["parent_id"],
        "name": r["name"], "status": r["status"], "started": r["started"],
        "ended": r["ended"], "duration_ms": r["duration_ms"],
        "error_code": r["error_code"], "message": r["message"], "detail": detail,
    }


def recent(path, limit=100, status=None, name=None, since=None):
    db = _ro_connect(Path(path))
    if db is None:
        return []
    try:
        limit = max(1, min(1000, int(limit or 100)))
        # R9: worst status per trace in SQL, filtered before LIMIT.
        # R8c: by default skip traces whose spans are all "http" events.
        clauses, args = [], []
        if name:
            clauses.append("EXISTS (SELECT 1 FROM spans s2 WHERE s2.trace_id=t.trace_id AND s2.name=?)")
            args.append(str(name))
        if since is not None:
            clauses.append("t.latest>=?")
            args.append(float(since))
        if status:
            clauses.append("t.worst=?")
            args.append(str(status))
        if name != "http":
            clauses.append("EXISTS (SELECT 1 FROM spans s3 WHERE s3.trace_id=t.trace_id AND s3.name<>'http')")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rank = "CASE status WHEN 'error' THEN 3 WHEN 'running' THEN 2 WHEN 'success' THEN 1 ELSE 0 END"
        rows = db.execute(
            "WITH t AS (SELECT trace_id, max(started) AS latest, "
            f"CASE max({rank}) WHEN 3 THEN 'error' WHEN 2 THEN 'running' "
            "WHEN 1 THEN 'success' ELSE 'info' END AS worst "
            "FROM spans GROUP BY trace_id) "
            "SELECT trace_id, worst FROM t" + where + " ORDER BY latest DESC LIMIT ?",
            (*args, limit),
        ).fetchall()
        out = []
        for row in rows:
            tid = row["trace_id"]
            spans = db.execute(
                "SELECT * FROM spans WHERE trace_id=? ORDER BY started, span_id", (tid,)
            ).fetchall()
            worst = row["worst"]
            first_error = None
            for s in spans:
                if first_error is None and s["error_code"]:
                    first_error = s["error_code"]
            started = min(s["started"] for s in spans) if spans else None
            ended_vals = [s["ended"] for s in spans if s["ended"] is not None]
            duration = None
            if started is not None and ended_vals:
                duration = (max(ended_vals) - started) * 1000.0
            root_name = ""
            roots = [dict(s) for s in spans if not s["parent_id"]]
            if roots:
                root_name = roots[0]["name"]
            out.append({
                "trace_id": tid, "name": root_name, "root": root_name,
                "status": worst, "started": started, "duration_ms": duration,
                "spans": len(spans), "span_count": len(spans),
                "error_code": first_error,
            })
        return out
    except sqlite3.Error:
        return []
    finally:
        db.close()


def trace(path, trace_id):
    db = _ro_connect(Path(path))
    if db is None:
        return {"trace_id": trace_id, "spans": [], "tree": [], "diagnosis": []}
    try:
        rows = db.execute(
            "SELECT * FROM spans WHERE trace_id=? ORDER BY started, span_id", (trace_id,)
        ).fetchall()
        spans = [_row_dict(r) for r in rows]
        children = {}
        for s in spans:
            children.setdefault(s["parent_id"], []).append(s)
        def build(parent):
            return [
                {**s, "children": build(s["span_id"])}
                for s in children.get(parent, [])
            ]
        tree = build(None)
        known = {s["span_id"] for s in spans}
        tree += [
            {**s, "children": build(s["span_id"])}
            for s in spans if s["parent_id"] and s["parent_id"] not in known
        ]
        diagnosis = []
        seen = set()
        for s in spans:
            code = s["error_code"]
            if code and code not in seen:
                seen.add(code)
                diagnosis.append({"error_code": code, "hint": diagnose(code), "span": s["name"]})
        return {"trace_id": trace_id, "spans": spans, "tree": tree, "diagnosis": diagnosis}
    except sqlite3.Error:
        return {"trace_id": trace_id, "spans": [], "tree": [], "diagnosis": []}
    finally:
        db.close()


def errors(path, hours=24):
    db = _ro_connect(Path(path))
    if db is None:
        return []
    try:
        try:
            hours = float(hours)
        except (TypeError, ValueError):
            hours = 24.0
        since = time.time() - hours * 3600.0
        rows = db.execute(
            "SELECT name, coalesce(error_code,'(none)') AS code, count(*) AS n, "
            "max(started) AS last FROM spans WHERE status='error' AND started>=? "
            "GROUP BY name, code ORDER BY last DESC", (since,),
        ).fetchall()
        return [{"name": r["name"], "error_code": r["code"], "count": int(r["n"]),
                 "last_seen": r["last"]} for r in rows]
    except sqlite3.Error:
        return []
    finally:
        db.close()


def _reset_prune_for_tests():
    _last_prune.clear()


# ---------------------------------------------------------------- reader CLI


def _unreadable_db(path) -> bool:
    """True when ``path`` exists but cannot be stat'ed or opened (R17).

    A missing path is not unreadable: FileNotFoundError (including a
    dangling symlink) returns False so readers keep their empty result.
    Non-regular files keep the readers' current empty result too.
    """
    try:
        info = path.stat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if not stat.S_ISREG(info.st_mode):
        return False
    try:
        with path.open("rb"):
            pass
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def main(argv=None) -> int:
    """Operator reader: ``python -m josc.activity {recent,trace,errors}``.

    Prints JSON via the existing ``mode=ro`` readers. Never creates the
    database and exposes nothing over HTTP.
    """
    parser = argparse.ArgumentParser(prog="josc.activity",
                                     description="Read a search/activity log (read-only).")
    sub = parser.add_subparsers(dest="command", required=True)
    p_recent = sub.add_parser("recent", help="Most recent traces, newest first.")
    p_recent.add_argument("--db", required=True)
    p_recent.add_argument("--limit", type=int, default=100)
    p_recent.add_argument("--status", default=None)
    p_trace = sub.add_parser("trace", help="One trace by id.")
    p_trace.add_argument("--db", required=True)
    p_trace.add_argument("--trace-id", required=True)
    p_errors = sub.add_parser("errors", help="Error counts over the last hours.")
    p_errors.add_argument("--db", required=True)
    p_errors.add_argument("--hours", type=float, default=24)
    args = parser.parse_args(argv)
    db = Path(args.db).expanduser()
    if _unreadable_db(db):
        print(json.dumps({"error": "cannot_read", "db": db.name,
                          "hint": "run as the owner of the log volume"}),
              file=sys.stderr)
        return 2
    if args.command == "recent":
        payload = {"traces": recent(db, limit=args.limit, status=args.status),
                   "db": db.name}
    elif args.command == "trace":
        payload = trace(db, args.trace_id)
    else:  # errors
        payload = {"errors": errors(db, hours=args.hours)}
    print(json.dumps(payload, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
