"""Shared research-workflow service (wave 10 W1).

Used by both the private web API (``src/josc/api/library_workflow.py``) and
the MCP write tools registered in ``bridge.py``. Everything here is local:
the catalog is ``root/pustaka.db`` (read through ``open_catalog``), project
membership/screening lives in ``ResearchStore`` at ``root/research.db``,
and quote verification reads only verified extracted text. No network, no
model downloads, no absolute paths in results.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from . import evidence, litmatrix
from .paper_mcp import open_catalog
from .research_store import DECISIONS, STATUSES, ResearchStore

_MAX_PROJECT = 256
_MAX_KEY = 256
_MAX_QUOTE = 2000
_FORMATS = ("json", "md", "bib")
_PAGE_WINDOW = 8000  # same cap as mcp_retrieval.verify_quote


class WorkflowError(ValueError):
    """Caller-facing validation error (400 at the HTTP layer)."""


class NotFoundError(WorkflowError):
    """Missing project or paper (404 at the HTTP layer)."""


def _safe_message(exc) -> str:
    """Fixed message for a failed project operation; never echoes ``exc``.

    OSError/sqlite3 messages can carry absolute paths or SQL text, and
    ResearchStore messages quote caller-supplied names/keys, so no part
    of the original exception text reaches the caller.
    """
    return "Project operation failed."

def _check_project(name) -> str:
    if not isinstance(name, str) or not name.strip() or name != name.strip() \
            or len(name) > _MAX_PROJECT or "\x00" in name:
        raise WorkflowError("Project name must be 1-256 characters without surrounding space.")
    return name


def _check_key(key) -> str:
    if not isinstance(key, str) or not key.strip() or len(key) > _MAX_KEY or "\x00" in key:
        raise WorkflowError("Paper key must be 1-256 characters.")
    return key


def _check_quote(quote) -> str:
    if not isinstance(quote, str) or not quote.strip() or len(quote) > _MAX_QUOTE \
            or "\x00" in quote:
        raise WorkflowError("Quote must be 1-2000 characters without NUL.")
    return quote


def _check_page(page):
    if page is None:
        return None
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise WorkflowError("Page must be a positive integer.")
    return page


def research_path(root, research_db=None) -> Path:
    """Research-store path: the explicit ``research_db`` when given, else
    ``root/research.db``. A symlinked store is never used, and an explicit
    path is never silently replaced by the root default."""
    path = Path(research_db) if research_db is not None else Path(root) / "research.db"
    if path.is_symlink():
        raise WorkflowError("Research store is not available.")
    return path


def _store(path, *, read_only: bool = False):
    if read_only and not path.is_file():
        return None
    return ResearchStore(path, read_only=read_only)


def list_projects(root, research_db=None) -> list[dict]:
    """[{name, count}] for active members, sorted by name; [] without a store."""
    path = research_path(root, research_db)
    if not path.is_file():
        return []
    with _store(path, read_only=True) as store:
        return [{"name": r["name"], "count": int(r["count"])} for r in store.collections()]


def project_items(root, project: str, research_db=None) -> list[dict]:
    """[{key,title,status,decision,pdf_state}] for one project."""
    _check_project(project)
    path = research_path(root, research_db)
    if not path.is_file():
        raise WorkflowError("Research store is not available yet.")
    with open_catalog(Path(root) / "pustaka.db") as catalog, \
            _store(path, read_only=True) as store:
        try:
            rows = store.items(project, catalog)
        except ValueError as exc:
            raise NotFoundError("Project not found.") from exc
    return [{"key": r["key"], "title": r["title"] or "", "status": r["status"],
             "decision": r["decision"], "pdf_state": r["pdf_state"],
             **({"current_pdf_sha256": r["current_pdf_sha256"],
                 "recorded_pdf_sha256": r["pdf_sha256"]} if r["pdf_state"] == "changed" else {})}
            for r in rows]


def _catalog_key_exists(catalog, key: str) -> bool:
    return catalog.execute("SELECT 1 FROM papers WHERE key=?", (key,)).fetchone() is not None


def apply_action(root, action: str, *, project, key=None, status=None, decision=None,
                 expected_pdf_sha256=None, research_db=None) -> None:
    """One project mutation. ``create`` ignores ``key``; others need it.

    ``confirm_version`` rebinds a member to the catalog's current PDF
    version; it requires ``expected_pdf_sha256`` to equal the catalog's
    current hash (stale confirmations are refused, nothing auto-accepts).
    """
    _check_project(project)
    path = research_path(root, research_db)
    try:
        with _store(path) as store:
            if action == "create":
                store.create(project)
                return
            key = _check_key(key)
            store._require(project)  # noqa: SLF001 - same package service layer
            if action == "add":
                with open_catalog(Path(root) / "pustaka.db") as catalog:
                    if not _catalog_key_exists(catalog, key):
                        raise NotFoundError("Paper not found in the catalog.")
                    store.add(project, key, catalog)
            elif action == "confirm_version":
                with open_catalog(Path(root) / "pustaka.db") as catalog:
                    store.confirm_version(project, key, catalog, expected_pdf_sha256)
            elif action == "remove":
                store.remove(project, key)
            elif action == "mark":
                if status is None and decision is None:
                    raise WorkflowError("Supply status and/or decision to mark.")
                if status is not None and status not in STATUSES:
                    raise WorkflowError("Unknown reading status.")
                if decision is not None and decision not in DECISIONS:
                    raise WorkflowError("Unknown screening decision.")
                store.mark(project, key, status=status, decision=decision)
            else:
                raise WorkflowError("Unknown project action.")
    except NotFoundError:
        raise
    except WorkflowError:
        raise
    except (ValueError, sqlite3.Error, OSError) as exc:
        raise WorkflowError(_safe_message(exc)) from exc


def _clean_rows(rows):
    """Drop the catalog file path (``pdf``) from every evidence span.

    ``litmatrix.build`` embeds the stored source path in each span dict;
    the API and MCP must return spans without it, for both the ``rows``
    payload and the rendered ``json``/``md``/``bib`` content.
    """
    for row in rows:
        for field in ("method", "dataset", "findings", "limitations"):
            span = row.get(field)
            if isinstance(span, dict):
                span.pop("pdf", None)
    return rows


def _check_bib_verified(catalog, keys) -> None:
    """Refuse BibTeX export for any unverified paper, raw_bib or not."""
    for key in keys:
        row = catalog.execute(
            "SELECT terverifikasi FROM papers WHERE key=?", (key,)).fetchone()
        if row is None or not row[0]:
            raise WorkflowError("BibTeX export requires verified papers.")


def matrix(root, project: str, fmt: str, research_db=None) -> dict:
    """{rows, content} for the included, current-version members.

    Only members with decision="included" whose recorded PDF version is
    still current enter the matrix. ``bib`` additionally requires every
    row to be verified (``terverifikasi=1``) with a stored BibTeX entry.
    """
    _check_project(project)
    if fmt not in _FORMATS:
        raise WorkflowError("Format must be json, md or bib.")
    path = research_path(root, research_db)
    if not path.is_file():
        raise WorkflowError("Research store is not available yet.")
    with open_catalog(Path(root) / "pustaka.db") as catalog, \
            _store(path, read_only=True) as store:
        try:
            items = store.items(project, catalog)
        except ValueError as exc:
            raise NotFoundError("Project not found.") from exc
        keys = [r["key"] for r in items
                if r["decision"] == "included" and r["pdf_state"] == "current"]
        if fmt == "bib":
            _check_bib_verified(catalog, keys)
        try:
            rows = _clean_rows(litmatrix.build(catalog, keys))
            content = litmatrix.render(catalog, rows, fmt).decode("utf-8")
        except ValueError as exc:
            raise WorkflowError("Literature matrix operation failed.") from exc
    return {"rows": rows, "content": content}


def _page_bounds(body: str, page: int):
    """(start, end) of a physical page, same rule as mcp_retrieval._page."""
    if "\f" not in body:
        if page != 1:
            raise WorkflowError("Verified text has no page separators.")
        return 0, len(body)
    starts = [0] + [m.end() for m in re.finditer("\f", body)]
    if not body[starts[-1]:].strip():
        starts.pop()
    if page > len(starts):
        raise WorkflowError("Page is outside the document.")
    start = starts[page - 1]
    end = body.find("\f", start)
    return start, len(body) if end == -1 else end


def verify_quote(root, key: str, quote: str, page=None) -> dict:
    """{matched, page, quote} against verified text only; never writes.

    Exact match first; on miss, a whitespace-tolerant match (same rule as
    the MCP ``verify_quote`` tool). On a match, ``page`` is the integer
    physical page where the match starts (``page_end`` added when the
    span crosses a page boundary), or None when the text has no page
    separators. On no match: ``page`` echoes the requested page, and is
    None when no page was requested. Never the last page of the paper.
    """
    _check_key(key)
    quote = _check_quote(quote)
    page = _check_page(page)
    with open_catalog(Path(root) / "pustaka.db") as con:
        exists = con.execute("SELECT 1 FROM papers WHERE key=?", (key,)).fetchone()
        if exists is None:
            raise NotFoundError("Paper not found.")
        body = evidence.text(con, key)
        if body is None:
            raise WorkflowError("Verified text is not available for this paper.")
        first, last = (0, len(body)) if page is None else _page_bounds(body, page)
        span = None
        pos = body.find(quote, first, last)
        if pos >= 0:
            span = (pos, pos + len(quote))
        else:
            pattern = re.compile(r"\s+".join(re.escape(term) for term in quote.split()))
            match = pattern.search(body, first, last)
            if match and match.end() - match.start() <= _PAGE_WINDOW:
                span = match.span()
            elif match:
                raise WorkflowError("Source span is too long; use a shorter quote.")
        if span is None:
            return {"matched": False, "page": page, "page_end": page, "quote": quote}
        start, end = span
        if "\f" not in body:
            return {"matched": True, "page": None, "page_end": None, "quote": quote}
        first_page = 1 + body.count("\f", 0, start)
        last_page = 1 + body.count("\f", 0, max(start, end - 1))
        return {"matched": True, "page": first_page, "page_end": last_page,
                "quote": quote}
