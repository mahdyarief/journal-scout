"""Discovery routes: search, author search, single paper and citation edges."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

from .. import activity
from .. import aggregator
from ..providers import provider_names
from . import history
from .responses import _cache_stats, _error, _store_stats
from .state import (
    _cached,
    _flag,
    _identifier,
    _int,
    _params_of,
    _providers,
    _scalar_str,
    _sources,
    _store,
    _text,
)

_MAX_SEARCH_BODY_BYTES = 64 * 1024


async def searches(request: Request) -> JSONResponse:
    """Return recent searches, newest first."""
    store = _store()
    lister = getattr(store, "list_searches", None)
    if not callable(lister):
        return JSONResponse({"searches": [], "persistent": False})
    try:
        rows = await lister(limit=_int(request, "limit", 20) or 20)
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    return JSONResponse({"searches": rows, "persistent": True})


async def health(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "status": "ok",
            "sources": provider_names(),
            "cache": _cache_stats(),
            "store": await _store_stats(),
            "capabilities": {
                p.name: {
                    "search": getattr(p, "supports_search", False),
                    "citations": getattr(p, "supports_citations", False),
                    "references": getattr(p, "supports_references", False),
                    "related": getattr(p, "supports_related", False),
                    "author_search": getattr(p, "supports_author_search", False),
                    "tech_only": getattr(p, "supports_tech_only", False),
                    "filters": sorted(getattr(p, "supports_filters", ()) or ()),
                }
                for p in _providers()
            },
        }
    )


async def _form_params(request: Request):
    """Return ``(params, error)`` for GET or POST search routes.

    GET keeps using the request itself. POST requires a JSON object body
    of at most 64 KiB with the same parameter names as the query string.
    """
    if getattr(request, "method", "GET") != "POST":
        return request, None
    headers = getattr(request, "headers", None) or {}
    content_type = str(headers.get("content-type", ""))
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        return None, _error(ValueError("Expected Content-Type application/json."), status=415)
    length = headers.get("content-length")
    if length is not None:
        try:
            size = int(length)
        except (TypeError, ValueError):
            return None, _error(ValueError("Invalid Content-Length."))
        if size > _MAX_SEARCH_BODY_BYTES:
            return None, _error(ValueError("Request body too large."), status=413)
    body = b""
    try:
        # Stream with a cap: a chunked body without Content-Length must not
        # be buffered past the limit.
        async for chunk in request.stream():
            body += chunk
            if len(body) > _MAX_SEARCH_BODY_BYTES:
                return None, _error(ValueError("Request body too large."), status=413)
    except Exception:  # noqa: BLE001
        return None, _error(ValueError("Request body must be valid JSON."))
    try:
        parsed = json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None, _error(ValueError("Request body must be valid JSON."))
    if not isinstance(parsed, dict):
        return None, _error(ValueError("Request body must be a JSON object."))
    return parsed, None


def _conditions(source) -> Optional[List[Dict[str, Any]]]:
    raw = _params_of(source).get("conditions")
    if isinstance(raw, list):
        return raw
    raw = (_scalar_str(raw) or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"'conditions' must be a JSON array: {exc.msg}") from exc
    if not isinstance(parsed, list):
        raise ValueError("'conditions' must be a JSON array.")
    return parsed


def _web_search_binding():
    """(store_path | None, trace_id | None) for a web search root span.

    S2 store choice: an opt-in ``JOSC_SEARCH_LOG_DIR`` wins
    (``search-web.db``); otherwise today's behaviour stands -- the writable
    library store, or nothing. A read-only library with no search log env
    still gets a trace id for the header (R5) but binds nothing, so
    ``.activity`` is never created under the library root.
    """
    search_path = activity.safe_search_log_path("web")
    if search_path is not None:
        return search_path, activity.new_trace()
    try:
        from .personal_library_routes import _resolve_root, _writable

        root = _resolve_root()
        if root is not None and not _writable():
            return None, activity.new_trace()
        if root is not None:
            return activity.store_for(root), activity.new_trace()
    except Exception:  # noqa: BLE001 - logging must never break a search
        return None, None
    return None, None


async def _run_bound_search(store, trace_id, span_name, query_text, detail, factory):
    """Run ``factory()`` under a root search span when a store is bound.

    The payload is returned unchanged. An exception or an error payload
    ends the span with a code from the fixed allowed set and a fixed
    message -- never a class name, never raw text carrying the query.
    """
    if store is None:
        return await factory()
    with activity.bind(store, trace_id):
        with activity.span(span_name, channel="web",
                           query_digest=activity.query_digest(query_text),
                           **detail) as handle:
            try:
                payload = await factory()
            except Exception as exc:  # noqa: BLE001
                handle.error_code = activity.search_error_code(exc)
                handle.message = "Search failed."
                raise
            if isinstance(payload, dict):
                count = len(payload.get("results") or payload.get("items") or [])
                handle.detail["result_count"] = count
                handle.detail["count"] = count
                if payload.get("stale"):
                    handle.detail["stale"] = True
                if payload.get("error"):
                    handle.error_code = activity.search_error_code(payload=payload)
                    handle.message = "Search failed."
            return payload


async def search(request: Request) -> JSONResponse:
    params, error = await _form_params(request)
    if error is not None:
        return error
    query = _text(params, "query") or ""
    try:
        conditions = _conditions(params)
    except ValueError as exc:
        return _error(exc)
    if not query and not conditions:
        return _error(
            ValueError("Provide either 'query' or a non-empty 'conditions' array.")
        )
    limit_per_source = _int(params, "limit_per_source", 10)
    year_from = _int(params, "year_from")
    year_to = _int(params, "year_to")
    tech_only = _flag(params, "tech_only")
    sources = _sources(params)
    offset = _int(params, "offset", 0)
    author = _text(params, "author")
    venue = _text(params, "venue")
    affiliation = _text(params, "affiliation")
    issn = _text(params, "issn")
    orcid = _text(params, "orcid")
    doi = _text(params, "doi")
    sort = _text(params, "sort")
    order = _text(params, "order") or "desc"
    topic = _text(params, "topic")
    key = ("search", query, conditions, limit_per_source, year_from, year_to,
           tech_only, sources, offset, author, venue, affiliation, issn, orcid,
           doi, sort, order, topic)
    offline = _flag(params, "offline")
    store, trace_id = _web_search_binding()

    def _factory():
        return _cached(
            key,
            lambda: aggregator.search_all(
                _providers(), query, limit_per_source=limit_per_source,
                year_from=year_from, year_to=year_to, tech_only=tech_only,
                sources=sources, offset=offset, author=author, venue=venue,
                affiliation=affiliation, issn=issn, orcid=orcid, doi=doi,
                sort=sort, order=order, topic=topic, conditions=conditions),
            offline=offline)

    try:
        payload = await _run_bound_search(
            store, trace_id, "search", query,
            {"sources": list(sources) if sources else [p.name for p in _providers()],
             "limit_per_source": limit_per_source, "offline": bool(offline)},
            _factory)
    except Exception as exc:  # noqa: BLE001 - surfaced as a JSON error to the UI
        response = _error(exc)
        if trace_id:
            response.headers["X-Trace-Id"] = trace_id
        return response
    if not offline:
        filters = {"author": author, "venue": venue,
                   "affiliation": affiliation, "issn": issn,
                   "orcid": orcid, "doi": doi, "topic": topic}
        fingerprint = history.search_fingerprint(
            query=query,
            sources=sources,
            limit_per_source=limit_per_source,
            year_from=year_from,
            year_to=year_to,
            tech_only=tech_only,
            offset=offset,
            author=author,
            venue=venue,
            affiliation=affiliation,
            issn=issn,
            orcid=orcid,
            doi=doi,
            sort=sort,
            order=order,
            topic=topic,
            conditions=conditions,
        )
        await history._remember(
            query=query,
            sources=sources,
            filters=filters,
            payload=payload,
            fingerprint=fingerprint,
        )
    response = JSONResponse(payload)
    if trace_id:
        response.headers["X-Trace-Id"] = trace_id
    return response


async def landscape(request: Request) -> JSONResponse:
    params, error = await _form_params(request)
    if error is not None:
        return error
    query = _text(params, "query") or ""
    if not query:
        return _error(ValueError("Missing required query parameter 'query'."))
    try:
        payload = await aggregator.build_landscape(
            query,
            providers=_providers(),
            n_clusters=_int(params, "n_clusters"),
            limit_per_source=_int(params, "limit_per_source", 50),
            year_from=_int(params, "year_from"),
            year_to=_int(params, "year_to"),
            sources=_sources(params),
            tech_only=_flag(params, "tech_only"),
            topic=_text(params, "topic"),
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    return JSONResponse(payload)


async def search_author(request: Request) -> JSONResponse:
    params, error = await _form_params(request)
    if error is not None:
        return error
    author = _text(params, "author") or ""
    if not author:
        return _error(ValueError("Missing required query parameter 'author'."))
    limit_per_source = _int(params, "limit_per_source", 10)
    year_from = _int(params, "year_from")
    year_to = _int(params, "year_to")
    sources = _sources(params)
    offset = _int(params, "offset", 0)
    key = ("search_author", author, limit_per_source, year_from, year_to, sources, offset)
    offline = _flag(params, "offline")
    store, trace_id = _web_search_binding()

    def _factory():
        return _cached(
            key,
            lambda: aggregator.search_author(
                _providers(),
                author,
                limit_per_source=limit_per_source,
                year_from=year_from,
                year_to=year_to,
                sources=sources,
                offset=offset,
            ),
            offline=offline,
        )

    try:
        payload = await _run_bound_search(
            store, trace_id, "search_author", author,
            {"sources": list(sources) if sources else [p.name for p in _providers()],
             "limit_per_source": limit_per_source, "offline": bool(offline)},
            _factory)
    except Exception as exc:  # noqa: BLE001
        response = _error(exc)
        if trace_id and store is not None:
            response.headers["X-Trace-Id"] = trace_id
        return response
    response = JSONResponse(payload)
    if trace_id and store is not None:
        response.headers["X-Trace-Id"] = trace_id
    return response


async def paper(request: Request) -> JSONResponse:
    try:
        payload = await aggregator.get_paper(
            _providers(), _identifier(request), sources=_sources(request)
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    return JSONResponse(payload)


async def citations(request: Request) -> JSONResponse:
    identifier = _identifier(request)
    try:
        payload = await aggregator.get_citations(
            _providers(),
            identifier,
            limit=_int(request, "limit", 20),
            sources=_sources(request),
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    if _flag(request, "save"):
        await history._remember(
            query=f"citations:{identifier}",
            sources=None,
            filters={},
            payload=payload,
        )
    return JSONResponse(payload)


async def references(request: Request) -> JSONResponse:
    try:
        payload = await aggregator.get_references(
            _providers(),
            _identifier(request),
            limit=_int(request, "limit", 20),
            sources=_sources(request),
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    return JSONResponse(payload)


async def related(request: Request) -> JSONResponse:
    try:
        payload = await aggregator.get_related(
            _providers(),
            _identifier(request),
            limit=_int(request, "limit", 20),
            sources=_sources(request),
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)
    return JSONResponse(payload)


async def network(request: Request) -> Response:
    identifier = _identifier(request)
    limit = _int(request, "limit", 20)
    citing_limit = _int(request, "citing_limit", 10)
    max_nodes = _int(request, "max_nodes", 200)
    reference_limit = _int(request, "reference_limit", 10)
    graph_format = request.query_params.get("format", "json")
    key = (
        "network",
        identifier,
        limit,
        citing_limit,
        max_nodes,
        reference_limit,
        graph_format,
    )
    offline = _flag(request, "offline")
    try:
        payload = await _cached(
            key,
            lambda: aggregator.build_citation_network(
                _providers(),
                identifier,
                limit=limit,
                citing_limit=citing_limit,
                max_nodes=max_nodes,
                graph_format=graph_format,
                reference_limit=reference_limit,
            ),
            offline=offline,
        )
    except Exception as exc:  # noqa: BLE001
        return _error(exc)

    if payload.get("format") == "graphml":
        return PlainTextResponse(
            payload["graphml"],
            media_type="application/xml",
            headers={
                "Content-Disposition": 'attachment; filename="citation-network.graphml"'
            },
        )
    return JSONResponse(payload)
