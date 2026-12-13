"""Private library reader API (wave 9B W3): /api/library/papers/{key}/pdf|pages|notes.

Uses the 9A guards and helpers from ``personal_library_routes`` (W1 owns
that module and final registration; this module only exposes ``routes()``).
Every response is ``Cache-Control: no-store``, errors are structured
``{code, error}`` and never leak absolute paths. PDFs come only from the
managed ``root/paper`` directory, validated against the catalog hash;
notes go through ``ResearchStore`` at ``root/research.db``.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import sqlite3
from pathlib import Path
from urllib.parse import quote as _url_quote

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import personal_library_routes as plr
from ..library import evidence
from ..library.paper_mcp import open_catalog
from ..library.research_store import ResearchStore

_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_MAX_NOTE_CHARS = 4000
_MAX_PROJECT_CHARS = 256


def _valid_key(key: str) -> bool:
    return bool(key) and len(key) <= 256 and "\x00" not in key and Path(key).name == key


def _paper_row(root, key: str) -> dict:
    with open_catalog(root / "pustaka.db") as con:
        row = con.execute(
            "SELECT key, file_path, sha256, pdf_present FROM papers WHERE key=?",
            (key,),
        ).fetchone()
    if row is None:
        raise plr._err("not_found", "Paper not found.", 404)
    return dict(row)


def _managed_pdf(root, row: dict) -> Path:
    """Managed PDF path under root/paper, or raise a safe ApiError."""
    key = row["key"]
    rel = row.get("file_path") or ""
    # Managed files are always root/paper/{key}.pdf (ingest/migrate invariant).
    if rel != f"paper/{key}.pdf" or not _valid_key(key):
        raise plr._err("not_found", "Managed PDF is not available.", 404)
    folder = root / "paper"
    if folder.is_symlink() or not folder.is_dir():
        raise plr._err("not_found", "Managed PDF is not available.", 404)
    path = folder / f"{key}.pdf"
    if path.is_symlink() or not path.is_file():
        raise plr._err("not_found", "Managed PDF is not available.", 404)
    if path.resolve().parent != folder.resolve():
        raise plr._err("not_found", "Managed PDF is not available.", 404)
    return path


def _checked_pdf_bytes(root, key: str) -> tuple[bytes, dict]:
    row = _paper_row(root, key)
    if not row.get("pdf_present"):
        raise plr._err("not_found", "Managed PDF is not available.", 404)
    path = _managed_pdf(root, row)
    expected = (row.get("sha256") or "").strip().lower()
    if not _SHA_RE.match(expected):
        raise plr._err("not_found", "Managed PDF is not available.", 404)
    try:
        data = path.read_bytes()
    except OSError:
        raise plr._err("not_found", "Managed PDF is not available.", 404) from None
    if len(data) > plr.MAX_PDF_BYTES or not plr._is_pdf_bytes(data[:1024]):
        raise plr._err("unsupported_media_type", "Managed file is not a valid PDF.", 415)
    if hashlib.sha256(data).hexdigest() != expected:
        raise plr._err("conflict", "Managed PDF changed since it was cataloged.", 409)
    return data, row


def _verified_text_pages(root, key: str) -> tuple[list[str], str]:
    """(page texts, managed filename) from verified evidence text only."""
    with open_catalog(root / "pustaka.db") as con:
        row = con.execute(
            "SELECT file_path FROM papers WHERE key=?", (key,)).fetchone()
        if row is None:
            raise plr._err("not_found", "Paper not found.", 404)
        body = evidence.text(con, key)
    if body is None:
        raise plr._err("not_found", "Verified page text is not available.", 404)
    filename = Path(row[0] or "").name
    if not filename.endswith(".pdf"):
        raise plr._err("not_found", "Managed PDF is not available.", 404)
    pages = _split_pages(body)
    return pages, filename


def _split_pages(body: str) -> list[str]:
    if "\f" not in body:
        return [body]
    parts = body.split("\f")
    # pdftotext ends every page with \f; a trailing empty segment is not a page.
    while parts and not parts[-1].strip():
        parts.pop()
    return parts or [body]


def _page_count(root, key: str) -> int:
    pages, _ = _verified_text_pages(root, key)
    return len(pages)


def _research_path(root) -> Path:
    path = root / "research.db"
    if path.is_symlink():
        raise plr._err("conflict", "Research store is not available.", 409)
    if path.exists() and not path.is_file():
        raise plr._err("conflict", "Research store is not available.", 409)
    return path


def _list_notes(root, key: str) -> dict:
    _paper_row(root, key)  # 404 for unknown papers even with no store yet
    path = _research_path(root)
    if not path.is_file():
        return {"items": []}
    try:
        with ResearchStore(path, read_only=True) as store, \
                open_catalog(root / "pustaka.db") as catalog:
            projects = [r["name"] for r in store.db.execute(
                "SELECT name FROM projects ORDER BY name")]
            items = []
            for project in projects:
                if not store.db.execute(
                    "SELECT 1 FROM members WHERE project=? AND key=? AND active=1",
                    (project, key),
                ).fetchone():
                    continue
                for note in store.notes(project, catalog, key):
                    # pdf_state (current|changed|unknown|missing) lets the UI
                    # refuse to present a stale-version note as current evidence.
                    items.append({
                        "page": note.get("page"),
                        "text": note.get("text") or "",
                        "project": project,
                        "pdf_state": note.get("pdf_state") or "unknown",
                    })
            return {"items": items}
    except (ValueError, sqlite3.Error, OSError):
        raise plr._err("internal_error", "Local library request failed.", 500) from None


def _save_note(root, key: str, page, text, project) -> dict:
    row = _paper_row(root, key)
    # Page must exist in verified text; this also rejects unverified papers.
    pages, _ = _verified_text_pages(root, key)
    if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= len(pages):
        raise plr._err("invalid_request", "page is outside the document.", 400)
    if not isinstance(text, str) or not text.strip() or len(text) > _MAX_NOTE_CHARS:
        raise plr._err("invalid_request", "text must be 1-4000 characters.", 400)
    if (not isinstance(project, str) or not project.strip()
            or project != project.strip() or len(project) > _MAX_PROJECT_CHARS
            or "\x00" in project):
        raise plr._err("invalid_request", "project must be 1-256 characters without surrounding space.", 400)
    path = _research_path(root)
    if path.exists() and path.is_symlink():
        raise plr._err("conflict", "Research store is not available.", 409)
    try:
        with ResearchStore(path) as store, open_catalog(root / "pustaka.db") as catalog:
            _paper_row_from(catalog, key, row)
            store.create(project)
            store.add(project, key, catalog)
            store.note(project, key, text, catalog, page=page)
    except plr._ApiError:
        raise
    except (ValueError, sqlite3.Error, OSError):
        raise plr._err("internal_error", "Local library request failed.", 500) from None
    return {"page": page, "text": text, "project": project}


def _paper_row_from(catalog, key: str, row: dict) -> None:
    found = catalog.execute("SELECT sha256 FROM papers WHERE key=?", (key,)).fetchone()
    if found is None or (found[0] or "").lower() != (row.get("sha256") or "").lower():
        raise plr._err("conflict", "Paper version changed.", 409)


def _content_disposition(filename: str) -> str:
    """Header-safe inline disposition: ASCII fallback + RFC 5987 filename*."""
    base = Path(filename).name
    ascii_only = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in base
    ).strip() or "paper.pdf"
    if not ascii_only.lower().endswith(".pdf"):
        ascii_only += ".pdf"
    encoded = _url_quote(base, safe="")
    return f"inline; filename=\"{ascii_only}\"; filename*=UTF-8''{encoded}"


def _reader_response(data: bytes, filename: str) -> Response:
    resp = Response(data, media_type="application/pdf")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Disposition"] = _content_disposition(filename)
    return resp


async def get_pdf(request: Request) -> Response:
    try:
        plr._guard(request)
        root = plr._require_root()
        key = request.path_params.get("key", "")
        if not _valid_key(key):
            raise plr._err("invalid_request", "Invalid paper key.", 400)
        data, row = await asyncio.to_thread(_checked_pdf_bytes, root, key)
        return _reader_response(data, Path(row["file_path"]).name)
    except Exception as exc:  # noqa: BLE001
        return plr._fail_open(exc)


async def get_pages(request: Request) -> JSONResponse:
    try:
        plr._guard(request)
        root = plr._require_root()
        key = request.path_params.get("key", "")
        if not _valid_key(key):
            raise plr._err("invalid_request", "Invalid paper key.", 400)
        raw = request.query_params.get("page", "1")
        try:
            page = int(raw)
        except ValueError:
            raise plr._err("invalid_request", "page must be an integer.", 400) from None
        if page < 1:
            raise plr._err("invalid_request", "page must be >= 1.", 400)

        def run() -> dict:
            pages, filename = _verified_text_pages(root, key)
            if page > len(pages):
                raise plr._err("invalid_request", "page is outside the document.", 400)
            return {"page": page, "pages": len(pages),
                    "text": pages[page - 1], "filename": filename}

        return plr._json(await asyncio.to_thread(run))
    except Exception as exc:  # noqa: BLE001
        return plr._fail_open(exc)


async def get_notes(request: Request) -> JSONResponse:
    try:
        plr._guard(request)
        root = plr._require_root()
        key = request.path_params.get("key", "")
        if not _valid_key(key):
            raise plr._err("invalid_request", "Invalid paper key.", 400)
        return plr._json(await asyncio.to_thread(_list_notes, root, key))
    except Exception as exc:  # noqa: BLE001
        return plr._fail_open(exc)


async def post_note(request: Request) -> JSONResponse:
    try:
        plr._guard(request)
        root = plr._require_root()
        plr._guard_mutation(request, writable=plr._writable())
        key = request.path_params.get("key", "")
        if not _valid_key(key):
            raise plr._err("invalid_request", "Invalid paper key.", 400)
        body = await plr._body_json(request)
        result = await asyncio.to_thread(
            _save_note, root, key, body.get("page"), body.get("text"), body.get("project"))
        return plr._json(result, status=201)
    except Exception as exc:  # noqa: BLE001
        return plr._fail_open(exc)


def routes() -> list[Route]:
    return [
        Route("/api/library/papers/{key}/pdf", get_pdf, methods=["GET"]),
        Route("/api/library/papers/{key}/pages", get_pages, methods=["GET"]),
        Route("/api/library/papers/{key}/notes", get_notes, methods=["GET"]),
        Route("/api/library/papers/{key}/notes", post_note, methods=["POST"]),
    ]
