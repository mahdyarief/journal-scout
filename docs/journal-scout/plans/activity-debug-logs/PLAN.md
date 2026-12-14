# Activity & Debug Logs — implementation plan

Source: audit item 91 (2026-12-14). Base: GitHub `main` 385e750, branch
`feat/activity-debug-logs`. Planning and review: Claude Opus 5.5. Execution:
Freebuff (Muse Ember 1.1), one phase at a time.

## Goals

1. One Trace ID follows a request from search/provider calls through DOI
   resolution, download, PDF validation, Save to Library/upload, queue,
   extraction, metadata/FTS and E5 indexing.
2. Owner can see live logs, trace detail, error diagnosis and durations in the
   Web UI and through read-only MCP tools, and can retry failed items safely.
3. Logs are private, redacted and bounded (7–30 days).
4. The private offline server stays offline: Save to Library there fails fast
   with a clear message, and PDFs arrive through an explicit transfer from a
   trusted client or a manual upload.

## Non-goals

No push, deploy, active catalog change or server change. No cross-user
accounts (the library stays single-owner). No new dependency.

## Design

### Store — `src/josc/activity.py`

- SQLite file `<library root>/.activity/activity.db` (override:
  `JOSC_ACTIVITY_DB`). Directory 0700, file 0600, symlinks refused,
  rollback journal (no WAL, so read-only mounts can read it),
  `PRAGMA secure_delete=ON` so pruned rows do not linger.
- Table `spans(span_id, trace_id, parent_id, name, status, started, ended,
  duration_ms, error_code, message, detail)`; `status` is `running`,
  `success`, `error` or `info`. Index on `(trace_id)` and `(started)`.
- `bind(store, trace_id)` context manager sets a ContextVar; `span(name, **detail)`
  records a `running` row on entry and closes it with status/duration on exit;
  `event(name, status, **detail)` records a point event. With nothing bound
  they do nothing, so library code stays usable without logging.
- Logging never raises into the caller.
- Redaction before every write: sensitive keys (`key`, `token`, `secret`,
  `password`, `authorization`, `cookie`, `signature`, `email`, `api`…) become
  `[redacted]`; URLs lose userinfo, query and fragment; e-mail addresses,
  IP addresses and bearer/API-key-shaped strings are masked; absolute local
  paths keep only the file name; strings ≤ 300 chars; detail ≤ 4 KiB.
  Search query text is stored only as length + short hash unless
  `JOSC_DEBUG=1`, and then truncated and still redacted.
- Retention `JOSC_ACTIVITY_RETENTION_DAYS` (default 14, clamped 7–30) plus a
  row cap; pruning runs on open and at most hourly per process.
- Readers open `mode=ro`: `recent()`, `trace()` (tree + diagnosis),
  `errors()` (grouped by stage/code). Diagnosis maps error codes to hints.

### Instrumentation

| Stage | Where | Span |
|---|---|---|
| Provider search | `aggregator._gather` | `provider:<name>` with count / error code / HTTP status |
| Dedup | `aggregator` search | `deduplicate` |
| Web search request | `/api/search` | binds a trace when a store is configured |
| Upload | `POST /api/library/uploads` | `upload` (+ `validate_pdf`) |
| Job create | `POST /api/library/jobs` | `save_to_library` / `queue` |
| Worker item | `jobs._execute` | trace = job id; `resolve_doi`, `download_pdf`, `validate_pdf`, `ingest` |
| Ingest | `ingest.ingest` | `extract_text`, `save_metadata_fts` (no code between `_poppler` and `_extract`: the private overlay splices that range) |
| E5 | `jobs.run` index refresh | `e5_embedding` in its own trace |
| HTTP access | ASGI middleware, `/api/library/*` only | `http` event: method, route shape, status, duration; no query, IP or UA |

Responses carry `X-Trace-Id`; a valid inbound `X-Trace-Id` (32 hex) is adopted
so the trusted client and the server share one trace. Uvicorn's access log
gets a filter that drops query strings and client addresses.

### Offline Save to Library

- `JOSC_OFFLINE=1`, or DNS/network failure, makes identifier/URL items fail
  immediately with code `offline` and message "This library has no network
  access. Transfer the PDF from a trusted client or upload it." (no retries).
- `/api/library/capabilities` adds `network`, `activity`, `retry`.
- Web `SaveToLibraryButton`: when `network` is false it does not submit a DOI
  job; it explains why and links to the upload page and the transfer command.
- `josc-library transfer IDENTIFIER --server URL --password-file FILE`
  (or `--file PDF`): runs on the owner's machine, resolves only open-access
  PDFs through existing providers, downloads with the existing SSRF-pinned
  HTTPS downloader and size cap, checks the PDF signature, uploads to
  `/api/library/uploads`, then creates a job with a deterministic
  `request_id` (idempotent). Loopback HTTP or HTTPS only; password read from
  a 0600 file, never argv; prints job and trace ids.

### Retry

- Failed identifier items and upload items whose upload still exists keep
  their payload; raw URL items still clear it.
- `jobs.retry(root, job_id)` moves retryable failed items back to `queued`
  with `attempts=0`; repeating it is a no-op. Items report `retryable`.
- `POST /api/library/jobs/{job_id}/retry` (host/origin guard, mutation
  header, writable root) then wakes the single worker.

### MCP

Read-only tools on the private stdio library server only:
`library_activity_recent`, `library_activity_trace`,
`library_activity_errors`. `library_activity_retry` appears only with
`JOSC_LIBRARY_WRITE=1`, so the private read-only MCP keeps the web as the
single writer. Public HTTP MCP never lists them.

### Web UI

Route `/library/activity`: live list (2 s polling, pause toggle), filters by
status/stage, trace detail tree with durations and diagnosis, retry button
when writable. Links from the imports page job rows.

### Access control

All log endpoints live under `/api/library/activity*`, use the existing
host/origin guard, are absent when no library root is configured (public
deployment), and pass the private gate's Basic Auth. Logs live in the
owner-only library tree.

## Phases (Freebuff, sequential)

1. Store + worker/ingest/acquisition instrumentation + retry + offline + unit tests.
2. Routes, middleware, capabilities, search spans, transfer CLI + tests.
3. Web UI page, Save to Library fallback, Playwright e2e on isolated fixtures.
4. MCP tools, docs (usage + deployment), full regression.

Each phase is reviewed by Claude; findings go back to the same session until
the review passes.

## Deviations

- Phase 3 review fix R6: the "Save PDF" button removed from
  `web/src/routes/pdf.tsx` during Phase 3 was restored; the removal was out
  of scope. The e2e specs already select the fetch button with
  `exact: true`, so no selector change was needed.
- Phase 4: `library_activity_retry` uses the HTTP retry annotations
  (WRITE group, idempotent) and returns `jobs.status` after `jobs.retry`
  plus `jobs.start`, mirroring `cancel_job`. Otherwise the implementation
  follows this plan as written.