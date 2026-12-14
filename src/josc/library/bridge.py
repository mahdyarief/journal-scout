"""Register private tools on the existing stdio dispatcher, bypassing provider caches."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
from typing import Annotated, Any

from mcp import types
from pydantic import Field

from .. import activity, aggregator
from ..utils import normalize_doi
from . import indexing
from .acquisition import ARXIV
from .paper_mcp import Options, MAX_BYTES, create_server, open_catalog

Short = Annotated[str, Field(min_length=1, max_length=256)]
ReadLimit = Annotated[int, Field(ge=1, le=20, strict=True)]
ActivityLimit = Annotated[int, Field(ge=1, le=200, strict=True)]
ActivityHours = Annotated[int, Field(ge=1, le=720, strict=True)]
READ = types.ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                             idempotentHint=True, openWorldHint=False)
WRITE = types.ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                              idempotentHint=True, openWorldHint=True)


def _item(identifier, sources=None):
    identifier = identifier.strip()
    if not (aggregator._looks_like_doi(identifier) or ARXIV.fullmatch(identifier)):
        raise ValueError("Expected DOI or arXiv ID")
    item = dict(identifier=identifier, alias=identifier.replace("/", "_"))
    if sources:
        item["sources"] = sources
    return item


def _submit(root, request_id, items):
    from . import jobs
    report = jobs.submit(root, request_id, items)
    jobs.start(root)
    return report


def _register_writes(api, root, auto, research_db=None):
    from . import jobs, workflow
    from .candidates import register as register_candidates
    from .workflow import WorkflowError

    store_path = research_db  # explicit MCP research DB wins; workflow never falls back
    register_candidates(api, root)

    @api.tool(annotations=WRITE)
    def project(action: str, project_name: str | None = None, key: str | None = None,
                status: str | None = None, decision: str | None = None,
                expected_pdf_sha256: str | None = None) -> dict[str, Any]:
        """Research projects against the shared workflow service.

        action="list" -> {items:[{name,count}]} (project_name not needed);
        action="items" -> {items:[{key,title,status,decision,pdf_state}]};
        action="create"|"add"|"remove"|"mark"|"confirm_version" -> {ok:true}.
        confirm_version requires expected_pdf_sha256 equal to the catalog's
        current PDF hash; stale hashes are refused. No path returned.
        """
        try:
            if action == "list":
                return {"items": workflow.list_projects(root, store_path)}
            if action == "items":
                return {"items": workflow.project_items(root, project_name, store_path)}
            workflow.apply_action(root, action, project=project_name, key=key,
                                  status=status, decision=decision,
                                  expected_pdf_sha256=expected_pdf_sha256, research_db=store_path)
            return {"ok": True}
        except WorkflowError as exc:
            raise ValueError(str(exc)) from exc

    @api.tool(annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def project_matrix(project_name: str, fmt: str = "json") -> dict[str, Any]:
        """Literature matrix {rows, content} for included, current-version members.

        fmt is json, md or bib. Local paths and the BibTeX ``file`` field are
        stripped from the export. BibTeX requires verified papers.
        """
        try:
            return workflow.matrix(root, project_name, fmt, store_path)
        except WorkflowError as exc:
            raise ValueError(str(exc)) from exc

    try:
        from ..api.library_details import _apply as _metadata_apply
        from ..api.library_details import _preview as _metadata_preview
        from ..api.library_details import _row_payload as _metadata_current
        from ..api.library_details import _validate_body as _metadata_validate
        from ..api.personal_library_routes import _ApiError as _MetaApiError

        def _meta_error(exc):
            return ValueError(getattr(exc, "message", "Metadata operation failed."))

        def _meta_current(key):
            with open_catalog(root / "pustaka.db") as con:
                return _metadata_current(con, key)

        def _meta_body(fields, current, do_apply):
            body = dict(fields or {})
            if not do_apply:
                # Preview only: {} returns the current payload (current
                # revision). Apply never defaults — revision is required.
                body.setdefault("revision", current["revision"])
            body["apply"] = do_apply
            return _metadata_validate(body, current)

        @api.tool(annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False))
        def metadata_get(key: Short) -> dict[str, Any]:
            """Current metadata including the revision needed for preview/apply."""
            try:
                return _meta_current(key)
            except Exception as exc:
                raise _meta_error(exc) from exc

        @api.tool(annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False))
        def metadata_preview(key: Short, fields: dict[str, Any] | None = None) -> dict[str, Any]:
            """Validate a metadata edit without writing; empty fields returns current.

            Without ``revision`` in fields the current revision is used, so
            preview {} returns the current metadata.
            """
            try:
                current = _meta_current(key)
                proposal = _meta_body(fields, current, False)
                return _metadata_preview(root, key, proposal)
            except _MetaApiError as exc:
                raise ValueError(exc.message) from exc

        @api.tool(annotations=WRITE)
        def metadata_apply(key: Short, fields: dict[str, Any] | None = None) -> dict[str, Any]:
            """Apply a validated metadata edit atomically; ``revision`` is required.

            Like the HTTP endpoint, apply without the caller's revision
            (from metadata_get) is refused; a stale revision conflicts.
            """
            try:
                current = _meta_current(key)
                proposal = _meta_body(fields, current, True)
                return _metadata_apply(root, key, proposal)
            except _MetaApiError as exc:
                raise ValueError(exc.message) from exc
    except ImportError:  # metadata bridge unavailable; project tools still register
        pass

    @api.tool(annotations=WRITE)
    def acquire(request_id: Short, identifiers: Annotated[list[Short], Field(min_length=1, max_length=20)]) -> dict[str, Any]:
        """Queue approved DOI/arXiv downloads and indexing. Reuse request_id on retry."""
        return _submit(root, request_id, [_item(value) for value in identifiers])

    @api.tool(annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def job_status(job_id: Short) -> dict[str, Any]:
        """Check downloads, pending metadata, OCR, chunk counts and E5 freshness."""
        result = jobs.status(root, job_id)
        result["dense_index"] = indexing.state(root)
        return result

    @api.tool(annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    def cancel_job(job_id: Short) -> dict[str, Any]:
        """Cancel pending work. Already saved papers are retained."""
        jobs.cancel(root, job_id)
        return jobs.status(root, job_id)

    @api.tool(annotations=WRITE)
    def activity_retry(job_id: Short) -> dict[str, Any]:
        """Requeue the failed retryable items of a job and restart the worker.

        Registered only with JOSC_LIBRARY_WRITE=1. Idempotent: a job with no
        failed retryable items is returned unchanged."""
        jobs.retry(root, job_id)
        jobs.start(root)
        return jobs.status(root, job_id)

    if auto:
        @api.tool(annotations=WRITE)
        def get_pdf(identifier: Short, sources: list[Short] | None = None,
                    request_id: Short | None = None) -> dict[str, Any]:
            """Download one public DOI/arXiv PDF to the personal library and index it.
            Returns a durable job_id. Poll library_job_status. No arbitrary path or URL.
            """
            item = _item(identifier, sources)
            token = request_id or hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
            return _submit(root, token, [item])


def _register_activity_reads(api, root):
    """Read-only activity tools; safe on read-only mounts (mode=ro readers).

    The readers never create the store: a missing activity.db yields empty
    results, so this path works without JOSC_LIBRARY_WRITE=1.
    """
    store = activity.store_for(root)

    @api.tool(annotations=READ)
    def activity_recent(limit: ActivityLimit = 100, status: str | None = None,
                        name: str | None = None) -> dict[str, Any]:
        """Most recent activity traces, newest first. Limit 1-200.

        status filters by the trace's worst span status (info, success,
        running, error); name filters by the root span name (e.g. upload,
        save_to_library, search). Returns {traces:[...]}; empty when the
        activity store does not exist yet.
        """
        return {"traces": activity.recent(store, limit=limit, status=status, name=name)}

    @api.tool(annotations=READ)
    def activity_trace(trace_id: Short) -> dict[str, Any]:
        """One trace by id: flat spans, span tree and diagnosis hints.

        trace_id is a 32-char hex id (also the id in the X-Trace-Id response
        header and, for library jobs, the job_id). Unknown ids return empty
        spans, not an error.
        """
        if not activity.valid_trace(trace_id):
            raise ValueError("Invalid trace_id")
        return activity.trace(store, trace_id)

    @api.tool(annotations=READ)
    def activity_errors(hours: ActivityHours = 24) -> dict[str, Any]:
        """Error counts by span name and error code over the last hours (1-720).

        Returns {errors:[{name,error_code,count,last_seen}]}.
        """
        return {"errors": activity.errors(store, hours=hours)}


class Library:
    def __init__(self, root, providers, *, write=False, auto=False, research_db=None):
        if auto and not write:
            raise ValueError("Auto-registration requires JOSC_LIBRARY_WRITE=1")
        self.root = root
        self.auto = auto
        self.names = {}
        self.providers = providers
        self.options = Options(root / "pustaka.db", research_db, root / "indexes" / "dense.db")
        with open_catalog(self.options.db) as db:
            db.execute("SELECT key FROM papers LIMIT 1")
        self.api = create_server(self.options)
        _register_activity_reads(self.api, root)
        if write:
            _register_writes(self.api, root, auto, research_db=research_db)

        @self.api.tool(annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=True))
        async def search_unified(query: Annotated[str, Field(min_length=1, max_length=500)],
                                 limit: ReadLimit = 5, external: bool = False) -> dict[str, Any]:
            """Search local text first. Only external=true sends the query to providers.
            The limit applies separately to local and external records.
            """
            _, local = await _call_api_tool(self.api, "search_papers", dict(query=query, limit=limit))
            local_results = list(local["results"])[:limit]
            if not external:
                # Default path: no provider is contacted, nothing leaves the host.
                return dict(local=local_results, external=[], failed_sources=[])
            # Only the caller's query string goes out. Local results, snippets
            # and files are never sent to a provider, and external hits are
            # metadata only: no PDF is downloaded and the collection is not
            # modified. A failing provider must not erase local results.
            try:
                remote = await aggregator.search_all(self.providers, query, limit_per_source=limit)
            except Exception as exc:  # keep local results on total failure
                return dict(local=local_results, external=[],
                            failed_sources=[getattr(exc, "name", "all providers")],
                            external_error=str(exc)[:200])
            with open_catalog(self.options.db) as db:
                # Build DOI -> keys; ambiguous DOIs (more than one local key)
                # are never mapped to an arbitrary key.
                by_doi = {}
                for key, doi in db.execute(
                        "SELECT key,doi FROM papers WHERE doi IS NOT NULL AND doi<>''"):
                    norm = normalize_doi(doi)
                    if norm:
                        by_doi.setdefault(norm, set()).add(key)
            external_hits = []
            for hit in remote.get("results", [])[:limit]:
                row = {k: hit.get(k) for k in ("title", "doi", "year", "sources")}
                norm = normalize_doi(hit.get("doi")) if hit.get("doi") else None
                keys_for_doi = by_doi.get(norm) if norm else None
                row["local_key"] = next(iter(keys_for_doi)) if keys_for_doi and len(keys_for_doi) == 1 else None
                row["ambiguous_doi"] = bool(keys_for_doi and len(keys_for_doi) > 1)
                external_hits.append(row)
            return dict(local=local_results, external=external_hits,
                        failed_sources=list(remote.get("errors", {})))

    async def tools(self):
        output = []
        for tool in await self.api.list_tools():
            name = tool.name if tool.name in ("get_pdf", "search_unified") else "library_" + tool.name
            self.names[name] = tool.name
            schema = dict(tool.inputSchema, additionalProperties=False)
            output.append(tool.model_copy(update={"name": name, "inputSchema": schema}))
        return output

    async def call(self, name, args):
        blocks, data = await _call_api_tool(self.api, self.names[name], args)
        if data is None:
            texts = [getattr(b, "text", "") for b in blocks]
            try:
                data = json.loads(texts[0]) if texts else {}
            except Exception:
                raise ValueError("Tool returned no structured result.") from None
        if len(json.dumps(data, ensure_ascii=False).encode()) > MAX_BYTES:
            raise ValueError("Result too large, reduce limit")
        return types.CallToolResult(content=blocks, structuredContent=data)


async def _call_api_tool(api, name, args):
    """Call a FastMCP tool; accept CallToolResult or the legacy tuple."""
    result = await api.call_tool(name, args)
    if isinstance(result, tuple) and len(result) == 2:
        blocks, data = result
        return blocks, data
    if isinstance(result, types.CallToolResult):
        if result.isError:
            text = " ".join(getattr(b, "text", "") for b in (result.content or []))
            raise ValueError(text.strip() or "Tool call failed.")
        return result.content or [], result.structuredContent
    # FastMCP may return only the content blocks (structured output off);
    # decode the first text block as JSON in Library.call.
    return result, None


async def attach(server, providers):
    configured = os.getenv("JOSC_LIBRARY_ROOT")
    if not configured:
        return None, []
    root = Path(configured).expanduser().resolve()
    write = os.getenv("JOSC_LIBRARY_WRITE") == "1"
    projects = os.getenv("JOSC_LIBRARY_RESEARCH_DB")
    library = Library(root, providers, write=write, auto=os.getenv("JOSC_LIBRARY_AUTO_REGISTER") == "1",
                      research_db=Path(projects) if projects else None)

    @server.list_resources()
    async def resources():
        return await library.api.list_resources()

    @server.read_resource()
    async def resource(uri):
        return await library.api.read_resource(uri)

    if write:
        from . import jobs
        await asyncio.to_thread(jobs.start, root)
    return library, await library.tools()
