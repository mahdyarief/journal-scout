"""Starlette application assembly for josc-web.

Thin wrapper around :mod:`josc.aggregator`. Every route maps to one aggregator
call so the browser app and the MCP server stay on the same code path.
Identifiers are passed as query parameters rather than path segments because
DOIs contain slashes.

Run with::

    uv run josc-web               # or: uvicorn josc.api:app --port 8793
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import os
import time
from pathlib import Path

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from .pdf_routes import pdf_download
from .recognize_routes import identify
from .library_routes import (
    export,
    import_external,
    merge,
    quota,
    search_export,
    search_import,
    workspace_export,
    workspace_import,
)
from .cache_routes import (
    cache_clear,
    cache_info,
    search_delete,
    search_duplicate,
    search_replay,
    search_split,
)
from .discovery_routes import (
    graphml_export,
    metrics,
    metrics_export,
    metrics_report,
)
from .search_routes import (
    citations,
    health,
    landscape,
    network,
    paper,
    references,
    related,
    search,
    search_author,
    searches,
)
from .personal_library_routes import _resolve_root, _writable
from .personal_library_routes import routes as personal_library_routes
from .personal_library_routes import resume_queued_jobs
from .watch_routes import watch_delete, watch_feed, watches_list_create
from starlette.types import ASGIApp, Receive, Send

from .. import activity
from ..watches import WatchStore
from .state import _store, setup_state, teardown_state


class PrivateLibraryCorsStrip:
    """Remove public wildcard CORS headers from the private namespace."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or not scope.get("path", "").startswith("/api/library/"):
            await self.app(scope, receive, send)
            return

        async def send_no_cors(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = [
                    (k, v) for k, v in message.get("headers", [])
                    if not k.lower().decode("latin-1").startswith("access-control-")
                ]
            await send(message)

        await self.app(scope, receive, send_no_cors)


class LibraryAccessLogFilter(logging.Filter):
    """Strip query strings and client addresses from uvicorn access logs.

    Uvicorn's access record is ``(client, method, full_path, version,
    status)`` where ``full_path`` includes the query string for *every*
    route (``/mcp``, ``/api/search``, ...). Replace the client address and
    cut the path at the first ``?`` without assuming a route prefix, so
    no query text, e-mail, token or IP survives, while method, route and
    status are kept.
    """

    def filter(self, record):
        try:
            args = list(record.args or ())
            if args:
                args[0] = "-"
                for index, value in enumerate(args):
                    if isinstance(value, str) and "/" in value:
                        args[index] = value.split("?", 1)[0]
            record.args = tuple(args)
        except Exception:
            pass
        return True


_access_logger = logging.getLogger("uvicorn.access")
if not any(isinstance(f, LibraryAccessLogFilter) for f in _access_logger.filters):
    _access_logger.addFilter(LibraryAccessLogFilter())


def _route_shape(path: str) -> str:
    parts = [p for p in (path or "").split("/") if p]
    if len(parts) <= 3:
        return "/".join(parts)
    return "/".join(parts[:3] + ["{id}"] * (len(parts) - 3))


class LibraryAccessLog:
    """Record one privacy-safe http event per /api/library/* request.

    Activity reader paths (/api/library/activity*) are never recorded:
    the live page polls every 2 s and would log itself forever (R8a).
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (scope.get("type") != "http" or not path.startswith("/api/library/")
                or path == "/api/library/activity"
                or path.startswith("/api/library/activity/") ):
            await self.app(scope, receive, send)
            return
        try:
            root = _resolve_root()
        except Exception:
            root = None
        if root is None:
            await self.app(scope, receive, send)
            return
        status = 500
        started = time.monotonic()
        response_trace = None

        async def send_with_trace(message):
            nonlocal status, response_trace
            if message["type"] == "http.response.start":
                status = int(message.get("status", 500))
                headers = list(message.get("headers", []))
                # R8b: capture the handler's X-Trace-Id so the http event
                # attaches to that trace instead of a fresh one.
                for k, v in headers:
                    if k.lower() == b"x-trace-id":
                        response_trace = v.decode("latin-1", "ignore").strip() or None
                        break
                if not any(k.lower() == b"x-trace-id" for k, _v in headers):
                    trace_id = activity.current_trace() or activity.new_trace()
                    response_trace = trace_id
                    headers.append((b"x-trace-id", trace_id.encode("latin-1")))
                    message = dict(message)
                    message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace)
        finally:
            try:
                # R5: a read-only web must never create/write .activity.
                # The X-Trace-Id header above may still be sent.
                if not _writable():
                    return
                duration_ms = round((time.monotonic() - started) * 1000.0, 3)
                trace_id = (response_trace or activity.current_trace()
                            or activity.new_trace())
                with activity.bind(activity.store_for(root), trace_id):
                    # Pass status via detail (not event's own status
                    # kwarg) so the span status stays 'info' and the
                    # HTTP code is recorded in the detail JSON.
                    activity.event("http", method=scope.get("method", ""),
                                   route=_route_shape(scope.get("path", "")),
                                   http_status=status, status_code=status,
                                   duration_ms=duration_ms)
            except Exception:
                pass

_dist_env = os.getenv("JOSC_WEB_DIST")
WEB_DIST = (
    Path(_dist_env)
    if _dist_env
    else Path(__file__).resolve().parents[3] / "web" / "dist"
)


class SPAStaticFiles(StaticFiles):
    """Serve ``index.html`` for client-side routes.

    TanStack Router keeps every page under one HTML shell, so ``/history`` is
    not a file in ``web/dist``. Plain ``StaticFiles`` answers 404 for it; this
    subclass hands back the shell instead and lets the router resolve the path.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404 or scope["method"] not in ("GET", "HEAD"):
                raise
            if path.startswith("api/") or Path(path).suffix:
                raise
            return await super().get_response("index.html", scope)


@asynccontextmanager
async def lifespan(app: Starlette):
    await setup_state()
    app.state.watches = WatchStore(_store()) if _store() is not None else None
    # Drain private-library jobs a previous web process left queued.
    # No-ops unless JOSC_WEB_LIBRARY_ROOT is set and write is allowed;
    # the queue flock keeps one writer per root.
    await resume_queued_jobs()
    try:
        yield
    finally:
        await teardown_state()


routes = [
    Route("/api/health", health),
    Route("/api/quota", quota),
    Route("/api/search", search, methods=["GET", "POST"]),
    Route("/api/search-author", search_author, methods=["GET", "POST"]),
    Route("/api/landscape", landscape, methods=["GET", "POST"]),
    Route("/api/paper", paper),
    Route("/api/citations", citations),
    Route("/api/references", references),
    Route("/api/related", related),
    Route("/api/network", network),
    Route("/api/metrics", metrics),
    Route("/api/metrics/export", metrics_export),
    Route("/api/metrics/report", metrics_report),
    Route("/api/searches", searches),
    Route("/api/searches/import", search_import, methods=["POST"]),
    Route("/api/searches/export", workspace_export),
    Route("/api/searches/import-workspace", workspace_import, methods=["POST"]),
    Route("/api/searches/{search_id}/export", search_export),
    Route("/api/searches/{search_id}/split", search_split, methods=["POST"]),
    Route("/api/searches/{search_id}/duplicate", search_duplicate, methods=["POST"]),
    Route("/api/searches/{search_id}/replay", search_replay),
    Route("/api/searches/{search_id}", search_delete, methods=["DELETE"]),
    Route("/api/import", import_external, methods=["POST"]),
    Route("/api/cache/clear", cache_clear, methods=["POST"]),
    Route("/api/cache/info", cache_info),
    Route("/api/merge", merge, methods=["POST"]),
    Route("/api/export/graphml", graphml_export),
    Route("/api/export", export, methods=["POST"]),
    Route("/api/identify", identify, methods=["POST"]),
    Route("/api/pdf", pdf_download),
    Route("/api/watches", watches_list_create, methods=["GET", "POST"]),
    Route("/api/watches/{watch_id}", watch_delete, methods=["DELETE"]),
    Route("/api/watches/{watch_id}/feed", watch_feed),
]

# Private library namespace (wave 9A): registered before the SPA mount.
# It is inert (404 disabled) unless JOSC_WEB_LIBRARY_ROOT is configured;
# it never inherits the public wildcard CORS for its own responses
# (each handler sets Cache-Control: no-store and no CORS headers).
routes.extend(personal_library_routes())

if WEB_DIST.is_dir():
    routes.append(
        Mount("/", app=SPAStaticFiles(directory=str(WEB_DIST), html=True), name="web")
    )

app = Starlette(routes=routes, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)
app.add_middleware(PrivateLibraryCorsStrip)
app.add_middleware(LibraryAccessLog)


def start() -> None:
    import uvicorn

    uvicorn.run("josc.api:app", host="127.0.0.1", port=8793, reload=False)
