"""Wave 9B W1: paper detail metadata edit + local citations.

Endpoints (all under the 9A guards / no-store namespace):

- ``GET  /api/library/papers/{key}/metadata`` ->
  ``{title, author, year, doi, journal, verified, revision}``;
  every field is nullable except ``title``, ``verified`` and ``revision``.
- ``POST /api/library/papers/{key}/metadata`` with
  ``{title, author, year, doi, journal, verified, revision, apply}``.
  ``apply=false`` is a pure preview: the same validation runs (types, DOI
  shape, DOI conflict, revision match) but nothing is written. The reply
  carries the *proposed* state's revision (the revision the new values
  would have after an apply), not the current stored revision, so the
  preview can differ from GET until the edit is applied.
  ``apply=true`` rewrites the paper atomically in one SQLite transaction
  (``papers``, ``fields``, ``authors``, DOI ``identifiers``,
  ``library_ingests.metadata_pending`` and ``raw_bib`` stay consistent)
  after re-checking the revision inside the transaction. Reply has the
  GET shape with the new revision.
- ``GET  /api/library/papers/{key}/citations`` ->
  ``{incoming: [{key, title, external}], outgoing: [...]}`` from the
  local graph only (``citations`` table union ``graph_edges`` with
  ``rel='cites'``, resolved like ``citation_walk._Catalog``).

``revision`` is a deterministic SHA-256 over the current metadata tuple:
optimistic concurrency for the edit form, not a stored column.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import hashlib
import json
import re
import sqlite3

from starlette.requests import Request
from starlette.responses import JSONResponse

from ..library.build_chunks import build_one
from ..library.ingest import _norm
from ..library.paper_mcp import open_catalog
from ..utils import normalize_doi
from .personal_library_routes import (
    _ApiError,
    _DOI_RE,
    _body_json,
    _err,
    _fail_open,
    _guard,
    _guard_mutation,
    _has_table,
    _json,
    _require_root,
    _writable,
)

_MAX_TITLE = 512
_MAX_AUTHOR = 2048
_MAX_JOURNAL = 512
_MAX_AUTHORS = 500
_MANAGED_FIELDS = ("title", "author", "year", "doi", "journal")
_ALLOWED_KEYS = frozenset(_MANAGED_FIELDS) | {"verified", "revision", "apply"}
_WORK_RE = re.compile(r"(?:https?://openalex\.org/)?(W[0-9]+)/?", re.I)


def _revision(key, title, author, year, doi, journal, verified) -> str:
    payload = json.dumps(
        [key, title, author, year, doi, journal, int(bool(verified))],
        ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _payload(key, title, author, year, doi, journal, verified) -> dict:
    return {
        "title": title,
        "author": author,
        "year": year,
        "doi": doi,
        "journal": journal,
        "verified": bool(verified),
        "revision": _revision(key, title, author, year, doi, journal, verified),
    }


def _row_payload(con, key: str) -> dict:
    row = con.execute(
        "SELECT title, author, year, doi, journal, terverifikasi "
        "FROM papers WHERE key=?", (key,)).fetchone()
    if row is None:
        raise _err("not_found", "Paper not found.", 404)
    authors = [r[0] for r in con.execute(
        "SELECT name FROM authors WHERE paper_key=? ORDER BY pos", (key,))]
    author = " and ".join(authors) if authors else (row[1] or None)
    journal = row[4] or None
    if journal is None and _has_table(con, "fields"):
        found = con.execute(
            "SELECT value FROM fields WHERE paper_key=? AND name='journal'",
            (key,)).fetchone()
        journal = (found[0] or None) if found else None
    return _payload(key, row[0] or "", author, row[2], row[3] or None,
                    journal, bool(row[5]))


def _valid_key(request: Request) -> str:
    key = request.path_params.get("key", "")
    if not key or len(key) > 256 or "\x00" in key:
        raise _err("invalid_request", "Invalid paper key.", 400)
    return key


async def get_metadata(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        key = _valid_key(request)

        def run() -> dict:
            with open_catalog(root / "pustaka.db") as con:
                return _row_payload(con, key)

        return _json(await asyncio.to_thread(run))
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


def _clean_text(value, field: str, *, maximum: int):
    if value is None:
        return None
    if not isinstance(value, str):
        raise _err("invalid_request", f"{field} must be a string or null.", 400)
    text = " ".join(value.split())
    if len(text) > maximum:
        raise _err("invalid_request", f"{field} is too long.", 400)
    return text or None


def _bibtex_typed(key, entry_type, fields):
    # Same escaping as ingest._bibtex, but keeps the catalog's entry type
    # (e.g. @article) instead of forcing every entry to @misc.
    def escape(value):
        special = {"\\": r"\textbackslash{}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
        return re.sub(r"[\\{}%_&$#~^]", lambda m: special.get(m[0], "\\" + m[0]), value)
    kind = (entry_type or "misc").strip().lower() or "misc"
    if not re.fullmatch(r"[a-z]+", kind):
        kind = "misc"
    lines = [f"  {name} = {{{escape(value)}}}" for name, value in fields.items()]
    return "@" + kind + "{" + key + ",\n" + ",\n".join(lines) + "\n}"


def _bib_entry_type(raw_bib, fallback) -> str:
    match = re.match(r"\s*@([A-Za-z]+)\s*\{", raw_bib or "")
    if match:
        return match.group(1).lower()
    return (fallback or "misc").strip().lower() or "misc"


def _validate_body(body: dict, current: dict) -> dict:
    """Partial updates: an absent field keeps its current value; only an
    explicit null clears a nullable field (title can never be cleared)."""
    unknown = set(body) - _ALLOWED_KEYS
    if unknown:
        raise _err("invalid_request", "Unknown metadata fields.", 400)
    for required in ("revision", "apply"):
        if required not in body:
            raise _err("invalid_request", f"{required} is required.", 400)
    if "title" in body:
        title = _clean_text(body.get("title"), "title", maximum=_MAX_TITLE)
        if title is None:
            raise _err("invalid_request", "title must be a non-empty string.", 400)
    else:
        title = current["title"]
    if "author" in body:
        author = _clean_text(body.get("author"), "author", maximum=_MAX_AUTHOR)
    else:
        author = current["author"]
    authors = author.split(" and ") if author else []
    if len(authors) > _MAX_AUTHORS:
        raise _err("invalid_request", "author lists at most 500 names.", 400)
    if "year" in body:
        year = body.get("year")
        if year is not None and (isinstance(year, bool) or not isinstance(year, int)
                                 or not 1000 <= year <= 9999):
            raise _err("invalid_request", "year must be an integer between 1000 and 9999, or null.", 400)
    else:
        year = current["year"]
    if "doi" in body:
        doi = None
        if body.get("doi") is not None:
            if not isinstance(body["doi"], str):
                raise _err("invalid_request", "doi must be a string or null.", 400)
            doi = normalize_doi(body["doi"])
            if doi is not None and not _DOI_RE.match(doi):
                raise _err("invalid_request", "doi is not a valid DOI.", 400)
    else:
        doi = current["doi"]
    if "journal" in body:
        journal = _clean_text(body.get("journal"), "journal", maximum=_MAX_JOURNAL)
    else:
        journal = current["journal"]
    verified = body.get("verified", current["verified"])
    if not isinstance(verified, bool):
        raise _err("invalid_request", "verified must be a boolean.", 400)
    revision = body.get("revision")
    if not isinstance(revision, str) or not revision:
        raise _err("invalid_request", "revision must be a non-empty string.", 400)
    apply_flag = body.get("apply")
    if not isinstance(apply_flag, bool):
        raise _err("invalid_request", "apply must be a boolean.", 400)
    return {
        "title": title, "author": author, "authors": authors, "year": year,
        "doi": doi, "journal": journal, "verified": verified,
        "revision": revision, "apply": apply_flag,
    }


def _check_doi_conflict(con, key: str, doi) -> None:
    if not doi:
        return
    norm = _norm(doi)
    clash = con.execute(
        "SELECT key FROM papers WHERE key<>? AND doi_norm=? LIMIT 1",
        (key, norm)).fetchone()
    if clash is None and _has_table(con, "identifiers"):
        clash = con.execute(
            "SELECT paper_key FROM identifiers WHERE paper_key<>? "
            "AND kind='doi' AND value_norm=? LIMIT 1", (key, norm)).fetchone()
    if clash is not None:
        raise _err("conflict", "Another paper in the local library already uses this DOI.", 409)


def _preview(root, key: str, proposal: dict) -> dict:
    with open_catalog(root / "pustaka.db") as con:
        current = _row_payload(con, key)
        if proposal["revision"] != current["revision"]:
            raise _err("conflict", "This paper changed since it was loaded. Reload before editing.", 409)
        _check_doi_conflict(con, key, proposal["doi"])
    return _payload(key, proposal["title"], proposal["author"], proposal["year"],
                    proposal["doi"], proposal["journal"], proposal["verified"])


def _apply(root, key: str, proposal: dict) -> dict:
    uri = (root / "pustaka.db").as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        try:
            with con:
                con.execute("BEGIN IMMEDIATE")
                current = _row_payload(con, key)
                if proposal["revision"] != current["revision"]:
                    raise _err("conflict",
                               "This paper changed since it was loaded. Reload before editing.", 409)
                _check_doi_conflict(con, key, proposal["doi"])
                author = proposal["author"]
                doi = proposal["doi"]
                verified = proposal["verified"]
                values = {"title": proposal["title"], "author": author,
                          "year": proposal["year"], "doi": doi,
                          "journal": proposal["journal"]}
                con.execute(
                    "UPDATE papers SET title=?, title_norm=?, author=?, year=?, "
                    "doi=?, doi_norm=?, journal=?, terverifikasi=? WHERE key=?",
                    (proposal["title"], _norm(proposal["title"]), author,
                     proposal["year"], doi, _norm(doi or ""), proposal["journal"],
                     int(verified), key))
                placeholders = ",".join("?" * len(_MANAGED_FIELDS))
                con.execute(
                    f"DELETE FROM fields WHERE paper_key=? AND name IN ({placeholders})",
                    (key, *_MANAGED_FIELDS))
                con.executemany(
                    "INSERT INTO fields VALUES (?,?,?)",
                    [(key, name, str(val)) for name, val in values.items() if val])
                con.execute("DELETE FROM authors WHERE paper_key=?", (key,))
                con.executemany(
                    "INSERT INTO authors VALUES (?,?,?)",
                    [(key, i, name) for i, name in enumerate(proposal["authors"])])
                con.execute(
                    "DELETE FROM identifiers WHERE paper_key=? AND kind='doi'", (key,))
                if doi:
                    con.execute("INSERT INTO identifiers VALUES (?,'doi',?,?)",
                                (key, doi, _norm(doi)))
                bib_fields = {
                    name: value for name, value in con.execute(
                        "SELECT name, value FROM fields WHERE paper_key=?", (key,))
                    if name != "doi_hint"
                }
                stored = con.execute(
                    "SELECT type, raw_bib FROM papers WHERE key=?", (key,)).fetchone()
                raw_bib = (_bibtex_typed(key, _bib_entry_type(stored[1], stored[0]),
                                         bib_fields) if verified else "")
                con.execute("UPDATE papers SET raw_bib=? WHERE key=?", (raw_bib, key))
                if _has_table(con, "library_ingests"):
                    ingest = con.execute(
                        "SELECT status FROM library_ingests WHERE paper_key=?",
                        (key,)).fetchone()
                    if ingest is not None:
                        status = ingest[0]
                        if verified and status == "review":
                            paper_sha = con.execute(
                                "SELECT sha256 FROM papers WHERE key=?", (key,)).fetchone()[0]
                            teks = con.execute(
                                "SELECT teks, pdf_sha256, text_sha256 FROM paper_teks WHERE paper_key=?",
                                (key,)).fetchone() if _has_table(con, "paper_teks") else None
                            if (teks and (teks[0] or "").strip() and teks[1] == paper_sha
                                    and teks[2] == hashlib.sha256(teks[0].encode()).hexdigest()):
                                con.execute(
                                    "UPDATE paper_teks SET perlu_tinjau=0 WHERE paper_key=?", (key,))
                                built = build_one(con, key)
                                if not built:
                                    raise _err("internal_error",
                                               "Could not index the stored text.", 500)
                                status = "ready"
                            else:
                                status = "needs_ocr"
                            con.execute(
                                "UPDATE library_ingests SET metadata_pending=0, status=? "
                                "WHERE paper_key=?", (status, key))
                        else:
                            con.execute(
                                "UPDATE library_ingests SET metadata_pending=? "
                                "WHERE paper_key=?", (int(not verified), key))
                if _has_table(con, "papers_fts"):
                    updated = con.execute(
                        "UPDATE papers_fts SET title=?, author=? WHERE key=?",
                        (proposal["title"], author or "", key))
                    if not updated.rowcount:
                        con.execute(
                            "INSERT INTO papers_fts(key,title,author,note) VALUES (?,?,?,'')",
                            (key, proposal["title"], author or ""))
                return _payload(key, proposal["title"], author, proposal["year"],
                                doi, proposal["journal"], verified)
        except _ApiError:
            raise
        except sqlite3.Error:
            raise _err("internal_error", "Could not save the metadata.", 500) from None



async def post_metadata(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        _guard_mutation(request, writable=_writable())
        key = _valid_key(request)
        body = await _body_json(request)

        def current() -> dict:
            with open_catalog(root / "pustaka.db") as con:
                return _row_payload(con, key)

        current_payload = await asyncio.to_thread(current)
        proposal = _validate_body(body, current_payload)
        if proposal["apply"]:
            return _json(await asyncio.to_thread(_apply, root, key, proposal))
        return _json(await asyncio.to_thread(_preview, root, key, proposal))
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)


def _work_id(value):
    match = _WORK_RE.fullmatch(value or "")
    return match.group(1).upper() if match else None


def _citations_for(root, key: str) -> dict:
    with open_catalog(root / "pustaka.db") as con:
        exists = con.execute("SELECT 1 FROM papers WHERE key=?", (key,)).fetchone()
        if exists is None:
            raise _err("not_found", "Paper not found.", 404)
        titles: dict[str, str] = {}
        matches: dict[str, list[str]] = {}
        has_meta = _has_table(con, "paper_meta")
        for pkey, title, work in con.execute(
                "SELECT p.key, p.title, "
                + ("m.openalex_id" if has_meta else "NULL")
                + " FROM papers p"
                + (" LEFT JOIN paper_meta m ON p.key=m.paper_key" if has_meta else "")
                + " ORDER BY p.key"):
            titles[pkey] = title or ""
            work = _work_id(work)
            if work:
                matches.setdefault(work, []).append(pkey)
        labels: dict[str, str] = {}
        if _has_table(con, "graph_nodes"):
            for ref, label in con.execute(
                    "SELECT ref_key, label FROM graph_nodes "
                    "WHERE kind='paper' AND ref_key IS NOT NULL"):
                labels.setdefault(ref, label or "")

        def resolve(ref):
            if ref in titles:
                return ref
            work = _work_id(ref)
            found = matches.get(work, ()) if work else ()
            return found[0] if len(found) == 1 else work or ref

        edges: set[tuple[str, str]] = set()
        raw_refs: dict[str, set[str]] = {}

        def add(citing, cited):
            if not citing or not cited:
                return
            a, b = resolve(citing), resolve(cited)
            if a == b:
                return
            edges.add((a, b))
            raw_refs.setdefault(a, set()).update({citing, resolve(a)})
            raw_refs.setdefault(b, set()).update({cited, resolve(b)})

        if _has_table(con, "citations"):
            for citing, cited in con.execute("SELECT citing, cited FROM citations"):
                add(citing, cited)
        if _has_table(con, "graph_edges") and _has_table(con, "graph_nodes"):
            for citing, cited in con.execute("""
                SELECT a.ref_key, b.ref_key FROM graph_edges e
                JOIN graph_nodes a ON e.src=a.id JOIN graph_nodes b ON e.dst=b.id
                WHERE e.rel='cites' AND a.kind='paper' AND b.kind='paper'"""):
                add(citing, cited)

        def item(other: str) -> dict:
            if other in titles:
                return {"key": other, "title": titles[other] or None, "external": False}
            label = None
            for ref in raw_refs.get(other, {other}):
                candidate = labels.get(ref)
                if candidate and candidate != ref and candidate != _work_id(ref):
                    label = candidate
                    break
            return {"key": other, "title": label, "external": True}

        incoming = sorted({a for a, b in edges if b == key})
        outgoing = sorted({b for a, b in edges if a == key})
        return {
            "incoming": [item(other) for other in incoming],
            "outgoing": [item(other) for other in outgoing],
        }


async def get_citations(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        key = _valid_key(request)
        return _json(await asyncio.to_thread(_citations_for, root, key))
    except Exception as exc:  # noqa: BLE001
        return _fail_open(exc)
