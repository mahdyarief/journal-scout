"""Private candidates API (wave 10 W3): /api/library/candidates.

Registered by W1 (local import in personal_library_routes.routes). Uses the
9A guards/helpers unchanged. Acquisition goes through the jobs queue only
after explicit approval; candidates live in root/research.db.
"""
from __future__ import annotations

import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import personal_library_routes as plr
from ..library import candidates as cand


def _run(fn):
    try:
        return fn()
    except LookupError:
        raise plr._err("not_found", "Candidate not found.", 404) from None
    except ValueError as exc:
        msg = str(exc)
        if "approved before" in msg or "already owned" in msg or "already acquired" in msg \
                or "already queued" in msg or "has no DOI" in msg:
            raise plr._err("conflict", msg, 409) from None
        raise plr._err("invalid_request", msg, 400) from None


async def list_candidates(request: Request) -> JSONResponse:
    try:
        plr._guard(request)
        root = plr._require_root()
        decision = request.query_params.get("decision") or None
        if decision is not None and decision not in cand.DECISIONS:
            raise plr._err("invalid_request", "Unknown candidate decision.", 400)
        result = await asyncio.to_thread(lambda: _run(lambda: cand.list_candidates(root, decision)))
        return plr._json(result)
    except Exception as exc:  # noqa: BLE001
        return plr._fail_open(exc)


async def post_candidates(request: Request) -> JSONResponse:
    try:
        plr._guard(request)
        root = plr._require_root()
        plr._guard_mutation(request, writable=plr._writable())
        body = await plr._body_json(request)
        action = body.get("action")
        if action == "add":
            items = body.get("items")
            kind = body.get("source_kind") or "manual"
            ref = body.get("source_ref") or ""
            if kind not in cand.SOURCE_KINDS:
                raise plr._err("invalid_request", "Unknown source_kind.", 400)
            if not isinstance(items, list) or not 1 <= len(items) <= 20:
                raise plr._err("invalid_request", "items must contain 1-20 entries.", 400)
            result = await asyncio.to_thread(lambda: _run(
                lambda: cand.add_candidates(root, items, kind, ref)))
            return plr._json(result, status=201)
        if action == "from_watch":
            watch_id = body.get("watch_id")
            if not isinstance(watch_id, str) or not watch_id.strip():
                raise plr._err("invalid_request", "watch_id is required.", 400)
            store = getattr(request.app.state, "watches", None)
            watches = []
            if isinstance(store, list):
                watches = [w for w in store if str(w.get("id")) == watch_id]
            elif store is not None and hasattr(store, "list"):
                rows = await store.list()
                watches = [w for w in rows if str(w.get("id")) == watch_id]
            if not watches and store is not None and not isinstance(store, list):
                attached = getattr(store, "watches", None) or getattr(store, "rows", None)
                if isinstance(attached, list):
                    watches = [w for w in attached if str(w.get("id")) == watch_id]
            if not watches:
                raise plr._err("not_found", "Watch not found.", 404)
            result = await asyncio.to_thread(lambda: _run(lambda: cand.from_watches(root, watches)))
            return plr._json(result, status=201)
        if action == "decide":
            cid = body.get("id")
            decision = body.get("decision")
            if not isinstance(cid, str) or not cid.strip():
                raise plr._err("invalid_request", "id is required.", 400)
            if decision not in ("approved", "rejected", "pending"):
                raise plr._err("invalid_request", "decision must be approved, rejected, or pending.", 400)
            result = await asyncio.to_thread(lambda: _run(lambda: cand.decide(root, cid, decision)))
            return plr._json(result)
        if action == "acquire":
            cid = body.get("id")
            request_id = body.get("request_id")
            if not isinstance(cid, str) or not cid.strip():
                raise plr._err("invalid_request", "id is required.", 400)
            if request_id is not None and (not isinstance(request_id, str) or not request_id.strip()
                                           or len(request_id) > 256):
                raise plr._err("invalid_request", "request_id must be 1-256 characters.", 400)
            result = await asyncio.to_thread(lambda: _run(lambda: cand.acquire(root, cid, request_id)))
            return plr._json(result)
        raise plr._err("invalid_request", "Unknown action.", 400)
    except Exception as exc:  # noqa: BLE001
        return plr._fail_open(exc)


def routes() -> list[Route]:
    return [
        Route("/api/library/candidates", list_candidates, methods=["GET"]),
        Route("/api/library/candidates", post_candidates, methods=["POST"]),
    ]
