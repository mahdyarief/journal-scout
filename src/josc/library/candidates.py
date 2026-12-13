"""Acquisition candidates: watch/search results awaiting an explicit decision.

Candidates live in ``root/research.db`` (the same file as projects and notes,
so ``migrate.backup``/``restore`` carry them) in two private tables,
``candidates`` and ``candidate_sources``. Ownership is recomputed from the
catalog on every read: an owned DOI is reported, never silently acquired;
an ambiguous DOI (several local keys) is never mapped to one key. Acquisition
runs only through the jobs queue after approval and never overwrites an
existing PDF, quote, or note — ingest creates its own managed copy.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from ..utils import normalize_doi, normalize_title, parse_year
from .acquisition import ARXIV
from .paper_mcp import open_catalog

DECISIONS = ("pending", "approved", "rejected", "queued", "failed", "acquired")

try:  # module-global annotation aliases: MCP resolves annotations in globals
    from typing import Annotated as _Annotated
    from pydantic import Field as _Field
    Short = _Annotated[str, _Field(min_length=1, max_length=512)]
except Exception:  # pragma: no cover
    Short = str  # type: ignore[assignment]
SOURCE_KINDS = ("watch", "search", "manual", "mcp")
_MAX_ITEMS = 20
_MAX_TITLE = 1024
_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS candidates (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    doi TEXT,
    arxiv TEXT,
    year INTEGER,
    author TEXT,
    venue TEXT,
    decision TEXT NOT NULL DEFAULT 'pending'
        CHECK(decision IN ('pending','approved','rejected','queued','failed','acquired')),
    job_id TEXT,
    acquired_key TEXT,
    acquired_sha256 TEXT,
    sha256 TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS candidate_sources (
    candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    ref TEXT NOT NULL DEFAULT '',
    seen_at REAL NOT NULL,
    PRIMARY KEY(candidate_id, kind, ref)
);
CREATE INDEX IF NOT EXISTS candidates_decision ON candidates(decision);
CREATE TABLE IF NOT EXISTS candidate_attempts (
    candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
    job_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY(candidate_id, request_id)
);
"""

# application_id/user_version are set by ResearchStore on first use.


def _ensure_store(root):
    """Create/validate root/research.db via ResearchStore (also creates the file)."""
    from .research_store import ResearchStore
    path = Path(root) / "research.db"
    if path.is_symlink():
        raise ValueError("Research store is not available.")
    with ResearchStore(path):
        pass
    return path


def _db(root, *, read_only=False):
    path = Path(root) / "research.db"
    if path.is_symlink():
        raise ValueError("Research store is not available.")
    if path.exists() and not path.is_file():
        raise ValueError("Research store is not available.")
    if read_only and not path.is_file():
        # Empty answers without creating a file for a pure read.
        return None
    if not read_only:
        _ensure_store(root)
    conn = sqlite3.connect(path.resolve().as_uri() + f"?mode={'ro' if read_only else 'rw'}",
                           uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _connect(root, *, read_only=False):
    conn = _db(root, read_only=read_only)
    if conn is None:
        return None
    if not read_only:
        with conn:
            conn.executescript(_SCHEMA)
    return conn


def _norm_arxiv(value) -> str | None:
    if not isinstance(value, str):
        return None
    m = ARXIV.fullmatch(value.strip())
    return m.group(1).lower() if m else None


def _arxiv_base(value: str) -> str:
    return value.partition("v")[0]


def _author_text(item: dict) -> str:
    author = item.get("author")
    if isinstance(author, list):
        author = ", ".join(str(a).strip() for a in author if str(a).strip())
    if item.get("authors") is not None and not author:
        authors = item.get("authors")
        if isinstance(authors, list):
            author = ", ".join(str(a).strip() for a in authors if str(a).strip())
        elif isinstance(authors, str):
            author = authors
    if not isinstance(author, str):
        return ""
    return " ".join(author.split())[:512]


def _clean(item: dict) -> dict:
    if not isinstance(item, dict):
        raise ValueError("Each candidate item must be an object.")
    title = item.get("title")
    title = " ".join(str(title).split())[:_MAX_TITLE] if isinstance(title, str) else ""
    doi = normalize_doi(item.get("doi") if isinstance(item.get("doi"), str) else None)
    if doi and not _DOI_RE.match(doi):
        raise ValueError("Candidate DOI is invalid.")
    ids = item.get("ids") if isinstance(item.get("ids"), dict) else {}
    if not doi and isinstance(ids.get("doi"), str):
        doi = normalize_doi(ids["doi"])
        if doi and not _DOI_RE.match(doi):
            raise ValueError("Candidate DOI is invalid.")
    arxiv = _norm_arxiv(item.get("arxiv") or item.get("eprint") or ids.get("arxiv"))
    sha = item.get("sha256") or item.get("pdf_sha256")
    sha = sha.strip().lower() if isinstance(sha, str) and _SHA_RE.match(sha.strip()) else None
    if not doi and not arxiv and not sha and not title:
        raise ValueError("Candidate needs a DOI, arXiv ID, or title.")
    venue = item.get("venue") or item.get("journal") or ""
    return {
        "title": title,
        "doi": doi,
        "arxiv": arxiv,
        "year": parse_year(item.get("year")),
        "author": _author_text(item),
        "venue": " ".join(str(venue).split())[:512] if isinstance(venue, str) else "",
        "sha256": sha,
    }


def _identity(cleaned: dict) -> str:
    if cleaned["doi"]:
        key = f"doi:{cleaned['doi']}"
    elif cleaned["arxiv"]:
        key = f"arxiv:{cleaned['arxiv']}"
    elif cleaned.get("sha256"):
        key = f"sha:{cleaned['sha256']}"
    else:
        key = f"title:{cleaned['title']}"
    return hashlib.sha256(key.encode()).hexdigest()


_TOKEN_LIKE = re.compile(r"(?i)(token|secret|password|passwd|api[_-]?key|authorization|bearer|cookie)\s*[:=]")


def _safe_ref(value) -> str:
    """Source refs are provenance ids only; paths/tokens are never kept or shown."""
    if not isinstance(value, str):
        return ""
    ref = value.strip()
    if not ref or len(ref) > 128 or "\x00" in ref or "\n" in ref or "\r" in ref:
        return ""
    if "/" in ref or "\\" in ref or "://" in ref or ref.startswith(("~", ".")):
        return ""
    if _TOKEN_LIKE.search(ref) or "=" in ref:
        return ""
    if len(ref) > 40 and " " not in ref:
        return ""
    return ref


def _ownership(root, row) -> dict:
    doi = row["doi"]
    arxiv = row["arxiv"]
    sha = row["sha256"] if "sha256" in row.keys() else None
    with open_catalog(Path(root) / "pustaka.db") as con:
        if doi:
            keys = [r[0] for r in con.execute(
                "SELECT key FROM papers WHERE lower(doi)=?", (doi,))]
            if len(keys) == 1:
                return {"state": "owned", "local_keys": keys, "identifier": "doi"}
            if len(keys) > 1:
                return {"state": "ambiguous", "local_keys": sorted(keys), "identifier": "doi"}
        if arxiv:
            rows = con.execute(
                "SELECT key, eprint FROM papers WHERE eprint IS NOT NULL AND eprint<>''").fetchall()
            exact = [r[0] for r in rows if _norm_arxiv(str(r[1])) == arxiv]
            if len(exact) == 1:
                return {"state": "owned", "local_keys": exact, "identifier": "arxiv"}
            base = _arxiv_base(arxiv)
            other = [r[0] for r in rows
                     if _norm_arxiv(str(r[1])) and _arxiv_base(_norm_arxiv(str(r[1]))) == base]
            if other:
                return {"state": "other_version", "local_keys": sorted(set(other)), "identifier": "arxiv"}
        title_norm = normalize_title(row["title"])
        if title_norm:
            keys = sorted(r[0] for r in con.execute(
                "SELECT key FROM papers WHERE title_norm=?", (_title_norm_of(row["title"]),)))
            if keys:
                return {"state": "other_version", "local_keys": keys, "identifier": "title"}
        if sha:
            keys = [r[0] for r in con.execute(
                "SELECT key FROM papers WHERE lower(sha256)=?", (sha,))]
            if len(keys) == 1:
                return {"state": "owned", "local_keys": keys, "identifier": "sha256"}
    return {"state": "not_owned", "local_keys": [], "identifier": None}


def _title_norm_of(title: str) -> str:
    from .ingest import _norm
    return _norm(title)


def _job_view(root, row):
    """Dynamic (decision, acquired_key, job_state) for a queued row; no writes.

    job_state is one of queued/running/done/failed/cancelled/mixed/unknown.
    A fully failed/cancelled job makes the candidate 'failed' (retryable),
    a job whose item produced a paper makes it 'acquired'.
    """
    if row["decision"] != "queued" or not row["job_id"]:
        return (row["decision"], row["acquired_key"], None)
    try:
        with open_catalog(Path(root) / "pustaka.db") as con:
            states = [r[0] for r in con.execute(
                "SELECT state FROM library_items WHERE job_id=?", (row["job_id"],))]
            found = con.execute(
                "SELECT papers.key FROM library_items JOIN papers "
                "ON papers.key=json_extract(library_items.result,'$.paper_key') "
                "WHERE library_items.job_id=? "
                "AND json_extract(library_items.result,'$.paper_key') IS NOT NULL LIMIT 1",
                (row["job_id"],)).fetchone() if states else None
    except sqlite3.Error:
        return ("queued", row["acquired_key"], "unknown")
    if found:
        return ("acquired", found[0], "done")
    if not states:
        return ("queued", row["acquired_key"], "unknown")
    if "running" in states:
        return ("queued", row["acquired_key"], "running")
    if "queued" in states:
        return ("queued", row["acquired_key"], "queued")
    if all(s in ("failed", "cancelled") for s in states):
        return ("failed", row["acquired_key"], "failed" if "failed" in states else "cancelled")
    if "done" in states:
        return ("acquired", row["acquired_key"], "done")
    return ("queued", row["acquired_key"], "mixed")


def _public(root, row, sources) -> dict:
    ownership = _ownership(root, row)
    identifier = row["doi"] or row["arxiv"]
    decision, acquired_key, job_state = _job_view(root, row)
    return {
        "id": row["id"],
        "title": row["title"] or "",
        "doi": row["doi"],
        "arxiv": row["arxiv"],
        "year": row["year"],
        "author": row["author"] or "",
        "venue": row["venue"] or "",
        "decision": decision,
        "ownership": ownership,
        "identifier": identifier,
        "acquirable": bool(identifier) and ownership["state"] not in ("owned", "ambiguous"),
        "sources": sources,
        "job_id": row["job_id"],
        "job_state": job_state,
        "acquired_key": acquired_key,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _sources_of(conn, candidate_id: str) -> list[dict]:
    return [
        {"kind": r["kind"], "ref": _safe_ref(r["ref"]), "seen_at": r["seen_at"]}
        for r in conn.execute(
            "SELECT kind, ref, seen_at FROM candidate_sources "
            "WHERE candidate_id=? ORDER BY seen_at, kind, ref", (candidate_id,))
    ]


def _fetch(conn, candidate_id: str):
    return conn.execute("SELECT * FROM candidates WHERE id=?", (candidate_id,)).fetchone()


def add_candidates(root, items, source_kind="manual", source_ref="") -> dict:
    """Persist candidates; duplicates merge sources and keep their decision."""
    if source_kind not in SOURCE_KINDS:
        raise ValueError("Unknown candidate source.")
    if not isinstance(items, list) or not 1 <= len(items) <= _MAX_ITEMS:
        raise ValueError("Supply 1-20 candidate items.")
    cleaned = [_clean(item) for item in items]
    now = time.time()
    created = 0
    with _connect(root) as conn:
        with conn:
            for entry in cleaned:
                cid = _identity(entry)
                exists = _fetch(conn, cid)
                ref = _safe_ref(source_ref)
                if exists is None:
                    conn.execute(
                        "INSERT INTO candidates(id,title,doi,arxiv,year,author,venue,sha256,"
                        "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?, 'pending',?,?)",
                        (cid, entry["title"], entry["doi"], entry["arxiv"], entry["year"],
                         entry["author"], entry["venue"], entry["sha256"], now, now))
                    created += 1
                else:
                    conn.execute(
                        "UPDATE candidates SET title=CASE WHEN title='' THEN ? ELSE title END, "
                        "doi=coalesce(doi,?), arxiv=coalesce(arxiv,?), "
                        "year=coalesce(year,?), author=CASE WHEN author='' THEN ? ELSE author END, "
                        "venue=CASE WHEN venue='' THEN ? ELSE venue END, updated_at=? WHERE id=?",
                        (entry["title"], entry["doi"], entry["arxiv"], entry["year"],
                         entry["author"], entry["venue"], now, cid))
                conn.execute(
                    "INSERT OR IGNORE INTO candidate_sources(candidate_id,kind,ref,seen_at) "
                    "VALUES(?,?,?,?)", (cid, source_kind, ref, now))
        rows = [conn.execute("SELECT * FROM candidates WHERE id=?", (_identity(e),)).fetchone()
                for e in cleaned]
        return {"items": [_public(root, r, _sources_of(conn, r["id"])) for r in rows if r],
                "created": created}


def from_watches(root, watches) -> dict:
    """Import new results from watch dicts ({id, last_results}) as candidates."""
    if not isinstance(watches, list):
        raise ValueError("Watches must be a list.")
    added, created = [], 0
    for watch in watches[:50]:
        if not isinstance(watch, dict):
            continue
        results = watch.get("last_results") or []
        if not isinstance(results, list) or not results:
            continue
        for start in range(0, min(len(results), 200), _MAX_ITEMS):
            batch = results[start:start + _MAX_ITEMS]
            result = add_candidates(root, batch, "watch", str(watch.get("id") or ""))
            created += result["created"]
            added.extend(result["items"])
    return {"items": added, "created": created}


def list_candidates(root, decision=None) -> dict:
    if decision is not None and decision not in DECISIONS:
        raise ValueError("Unknown candidate decision.")
    conn = _db(root, read_only=True)
    if conn is None:
        return {"items": []}
    with closing(conn):
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='candidates' AND type='table'").fetchone()
        if not exists:
            return {"items": []}
        rows = conn.execute(
            "SELECT * FROM candidates ORDER BY created_at DESC, id LIMIT 500").fetchall()
        items = []
        for row in rows:
            public = _public(root, row, _sources_of(conn, row["id"]))
            if decision is None or public["decision"] == decision:
                items.append(public)
        return {"items": items}


def decide(root, candidate_id: str, decision: str) -> dict:
    if decision not in ("approved", "rejected", "pending"):
        raise ValueError("Decision must be approved, rejected, or pending.")
    with closing(_connect(root)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _fetch(conn, candidate_id)
        if row is None:
            raise LookupError("Candidate not found.")
        view_decision, _, _ = _job_view(root, row)
        if view_decision in ("queued", "acquired"):
            raise ValueError("Candidate already queued for acquisition.")
        # Keep the last job ID through decisions so re-approval gets a fresh
        # retry token. _job_view consults job status only while queued.
        conn.execute("UPDATE candidates SET decision=?, updated_at=? WHERE id=?",
                     (decision, time.time(), candidate_id))
        row = _fetch(conn, candidate_id)
        return {"ok": True, "item": _public(root, row, _sources_of(conn, row["id"]))}


def acquire(root, candidate_id: str, request_id: str | None = None) -> dict:
    """Queue an approved candidate through jobs; never overwrites local papers.

    The decision check, idempotent submit, and queued/job_id write run under
    one BEGIN IMMEDIATE transaction on research.db, so parallel acquires for
    the same candidate create exactly one job. The default token is stable
    per candidate; when retrying a failed candidate it also names the prior
    job_id, so a crash replay returns the same job instead of a duplicate.
    """
    from . import jobs

    root = Path(root)
    conn = _connect(root)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = _fetch(conn, candidate_id)
        if row is None:
            raise LookupError("Candidate not found.")
        public = _public(root, row, _sources_of(conn, row["id"]))
        if public["decision"] == "queued":
            conn.commit()
            return {"ok": True, "item": public}
        if public["decision"] == "acquired":
            raise ValueError("Candidate already acquired.")
        prior_failed_job = row["job_id"]
        if public["decision"] not in ("approved", "failed"):
            raise ValueError("Candidate must be approved before acquisition.")
        if public["ownership"]["state"] in ("owned", "ambiguous"):
            raise ValueError("Candidate identifiers are already owned locally.")
        identifier = row["doi"] or row["arxiv"]
        if not identifier:
            raise ValueError("Candidate has no DOI or arXiv identifier to acquire.")
        if request_id:
            token = request_id
        elif prior_failed_job:
            token = f"cand-{candidate_id}-{prior_failed_job}"
        else:
            token = f"cand-{candidate_id}"
        if not isinstance(token, str) or not token.strip() or len(token) > 256:
            raise ValueError("Invalid request_id.")
        item = {"identifier": identifier, "alias": identifier.replace("/", "_")}
        # Replaying an earlier explicit request must never replace a newer attempt.
        previous = conn.execute(
            "SELECT job_id FROM candidate_attempts WHERE candidate_id=? AND request_id=?",
            (candidate_id, token)).fetchone()
        if previous:
            conn.commit()
            return {"ok": True, "item": public}
        report = jobs.submit(root, token, [item])
        now = time.time()
        conn.execute(
            "INSERT INTO candidate_attempts(candidate_id,job_id,request_id,created_at) VALUES (?,?,?,?)",
            (candidate_id, report["job_id"], token, now))
        conn.execute(
            "UPDATE candidates SET decision='queued', job_id=?, updated_at=? WHERE id=?",
            (report["job_id"], now, candidate_id))
        conn.commit()
        try:
            jobs.start(root)
        except Exception:  # queue kick is best-effort; job stays queued durably
            pass
        row = _fetch(conn, candidate_id)
        return {"ok": True, "item": _public(root, row, _sources_of(conn, row["id"]))}
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()

def register(api, root) -> None:
    """Register stdio MCP write tools (W1 calls this inside _register_writes)."""
    try:
        from mcp import types
    except Exception:  # pragma: no cover - mcp extra absent in some test envs
        return
    WRITE = types.ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                  idempotentHint=True, openWorldHint=False)

    @api.tool(annotations=WRITE)
    def candidate_add(doi: Short | None = None, arxiv: Short | None = None,
                      title: Short | None = None, year: int | None = None,
                      author: Short | None = None, venue: Short | None = None,
                      source_kind: str = "mcp", source_ref: str = "") -> dict:
        """Add one candidate from an agent/user decision. Nothing is downloaded."""
        result = add_candidates(root, [{"doi": doi, "arxiv": arxiv, "title": title,
                                        "year": year, "author": author, "venue": venue}],
                                source_kind, source_ref)
        return result["items"][0]

    @api.tool(annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def candidate_list(decision: Short | None = None, limit: int = 50) -> dict:
        """List candidates with ownership state. Never downloads."""
        result = list_candidates(root, decision)
        result["items"] = result["items"][: max(1, min(limit, 500))]
        return result

    @api.tool(annotations=WRITE)
    def candidate_decide(candidate_id: Short, decision: Short) -> dict:
        """Approve, reject, or reset a candidate to pending."""
        return decide(root, candidate_id, decision)

    @api.tool(annotations=WRITE)
    def candidate_acquire(candidate_id: Short, request_id: Short | None = None) -> dict:
        """Queue download of an approved candidate. Explicit approval only."""
        return acquire(root, candidate_id, request_id)


def _payload_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
