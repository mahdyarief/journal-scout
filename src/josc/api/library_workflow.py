"""Wave 10 W1: research-project workflow API.

Endpoints (9A guards + no-store throughout):

- ``GET  /api/library/projects`` -> ``{items: [{name, count}]}``;
  ``?project=...`` -> ``{items: [{key, title, status, decision, pdf_state}]}``.
- ``POST /api/library/projects``
  ``{action: create|add|remove|mark, project, key?, status?, decision?}``
  -> ``{ok: true}``. Mutation guard (header + writable) applies.
- ``GET  /api/library/projects/matrix?project=...&format=json|md|bib``
  -> ``{rows, content}`` for included, current-version members.
- ``POST /api/library/projects/verify`` ``{key, quote, page?}``
  -> ``{matched, page, quote}``. Read-only check; allowed in readonly
  mode, no mutation header needed, writes nothing.

All work goes through the shared ``josc.library.workflow`` service, so the
stored paths never appear in a response and the MCP tools behave the same.
"""

from __future__ import annotations

import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse

from ..library import workflow
from .personal_library_routes import (
    _body_json,
    _err,
    _fail_open,
    _guard,
    _guard_mutation,
    _json,
    _require_root,
    _writable,
)

_ACTIONS = ("create", "add", "remove", "mark", "confirm_version")
_ALLOWED_KEYS = frozenset({"action", "project", "key", "status", "decision", "expected_pdf_sha256"})
_VERIFY_KEYS = frozenset({"key", "quote", "page"})
_MAX_PROJECT = 256
_MAX_KEY = 256


def _fail(exc: Exception) -> JSONResponse:
    if isinstance(exc, workflow.NotFoundError):
        return _json({"code": "not_found", "error": str(exc)}, status=404)
    if isinstance(exc, workflow.WorkflowError):
        return _json({"code": "invalid_request", "error": str(exc)}, status=400)
    return _fail_open(exc)


def _project_param(request: Request) -> str:
    project = request.query_params.get("project")
    if not isinstance(project, str) or not project or len(project) > _MAX_PROJECT:
        raise _err("invalid_request", "project query parameter is required.", 400)
    return project


async def list_projects(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        project = request.query_params.get("project")
        if project is None:
            items = await asyncio.to_thread(workflow.list_projects, root)
            return _json({"items": items})
        _project_param(request)
        items = await asyncio.to_thread(workflow.project_items, root, project)
        return _json({"items": items})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)


async def project_action(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        _guard_mutation(request, writable=_writable())
        body = await _body_json(request)
        unknown = set(body) - _ALLOWED_KEYS
        if unknown:
            raise _err("invalid_request", "Unknown project fields.", 400)
        action = body.get("action")
        if action not in _ACTIONS:
            raise _err("invalid_request", "action must be create, add, remove, mark or confirm_version.", 400)
        project = body.get("project")
        if not isinstance(project, str) or not project or len(project) > _MAX_PROJECT:
            raise _err("invalid_request", "project is required.", 400)
        key = body.get("key")
        if action != "create":
            if not isinstance(key, str) or not key or len(key) > _MAX_KEY or "\x00" in key:
                raise _err("invalid_request", "key is required for this action.", 400)
        status = body.get("status")
        decision = body.get("decision")
        expected = body.get("expected_pdf_sha256")
        if expected is not None and not isinstance(expected, str):
            raise _err("invalid_request", "expected_pdf_sha256 must be a string.", 400)
        if action == "confirm_version" and not expected:
            raise _err("invalid_request", "expected_pdf_sha256 is required to confirm a changed PDF version.", 400)
        if status is not None and not isinstance(status, str):
            raise _err("invalid_request", "status must be a string.", 400)
        if decision is not None and not isinstance(decision, str):
            raise _err("invalid_request", "decision must be a string.", 400)
        await asyncio.to_thread(
            workflow.apply_action, root, action,
            project=project, key=key, status=status, decision=decision,
            expected_pdf_sha256=expected)
        return _json({"ok": True})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)


async def project_matrix(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        project = _project_param(request)
        fmt = request.query_params.get("format", "json")
        if fmt not in ("json", "md", "bib"):
            raise _err("invalid_request", "format must be json, md or bib.", 400)
        result = await asyncio.to_thread(workflow.matrix, root, project, fmt)
        return _json(result)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)


async def project_verify(request: Request) -> JSONResponse:
    try:
        _guard(request)
        root = _require_root()
        # Read-only check: no mutation header, allowed when not writable.
        body = await _body_json(request)
        unknown = set(body) - _VERIFY_KEYS
        if unknown:
            raise _err("invalid_request", "Unknown verify fields.", 400)
        key = body.get("key")
        quote = body.get("quote")
        if not isinstance(key, str) or not key:
            raise _err("invalid_request", "key is required.", 400)
        if not isinstance(quote, str) or not quote:
            raise _err("invalid_request", "quote is required.", 400)
        page = body.get("page")
        result = await asyncio.to_thread(workflow.verify_quote, root, key, quote, page)
        return _json(result)
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
