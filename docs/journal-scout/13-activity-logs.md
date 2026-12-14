# Activity and debug logs

The library keeps a private, bounded activity log. One **Trace ID** follows
a request from search through download, PDF check, Save to Library, the
queue, text extraction and indexing. The owner sees live traces, errors and
plain-language hints in the Web UI and through MCP tools, and can retry
failed items safely.

## What is logged

Each trace is a set of timed **spans** (one step of work). The store records:

- Stage name (`provider:<name>`, `deduplicate`, `upload`, `validate_pdf`,
  `save_to_library`, `library_item`, `resolve_doi`, `download_pdf`, `ingest`,
  `e5_embedding`, `http`, `search`)
- Status (`running`, `success`, `error`, `info`), start/end time, duration ms
- Counts and sizes in buckets (for example file size bucket, item count)
- Error code and a short, fixed diagnosis hint for known codes
- HTTP access events for `/api/library/*`: method, route shape with ids
  replaced by `{id}`, status code, duration ms

## What is never logged

- Passwords, tokens, cookies, authorization headers, API keys
- Upload and local file names; absolute paths keep only the file name
- Full URLs: user info, query string and fragment are removed
- Search query text (only length plus a keyed digest, unless `JOSC_DEBUG=1`;
  the digest uses an HMAC-SHA256 key generated per process, so repeat
  queries correlate only within one process lifetime and the digest is
  not stable across restarts)
- Client IP addresses, user agents, request bodies
- E-mail addresses and long key-shaped strings

Redaction runs before every write. Detail is capped at 4 KiB per span and
300 characters per string.

## Trace ID flow

```text
client                server                              store (.activity)
  |  POST /api/library/uploads                          |
  |  X-Trace-Id: <32 hex> (optional, adopted if valid)  |
  |---------------------------------------------------->|
  |                     bind(trace_id) + span "upload"   -> spans
  |  X-Trace-Id: <same id>                               |
  |<----------------------------------------------------|
  |  POST /api/library/jobs  {upload_ids:[...]}          |
  |---------------------------------------------------->|
  |                     span "save_to_library",          |
  |                     trace id = job_id                -> spans
  |  worker: library_item > resolve_doi > download_pdf  |
  |          > validate_pdf > ingest                    -> spans
  |  GET /library/activity?trace=<job_id>                |
  |---------------------------------------------------->|
  |                     read-only (mode=ro)              |
  |<----------------------------------------------------|
```

Every `/api/library/*` response carries `X-Trace-Id`. A valid inbound
`X-Trace-Id` (32 hex chars) is adopted so a trusted client and the server
share one trace. For library jobs the trace id is the job id.

## Web UI

Open **Activity** in the left menu (or go to `/library/activity`):

- **Live list** polls every 2 seconds. The Live toggle pauses it, and
  polling stops while the browser tab is hidden.
- **Filters**: status (all / running / error / success) and stage name.
- **Errors (24 h)** summary groups failures by stage and error code.
- **Detail**: open a trace (the URL keeps `?trace=<id>`, so links work) to
  see the indented span tree, per-span durations, error codes, messages and
  a diagnosis hint. The copy button copies the trace id.
- **Retry**: on job traces with failed retryable items, a Retry button
  re-queues them (only when the server reports `retry` capability). It is
  disabled while a retry is pending and is safe to click twice.
- **Imports page**: job rows link to their trace and show the first error
  code; failed jobs offer the same retry.

States: loading, empty (no traces yet), error (request failed), disabled
(no library root configured: the page says activity logging is unavailable),
and read-only (retry hidden, logs still readable).

## MCP tools

On the private stdio library server only (needs `JOSC_LIBRARY_ROOT`):

| Tool | Write needed | What it does |
|---|---|---|
| `library_activity_recent(limit<=200, status?, name?)` | no | Newest traces first; `status` filters by worst span status, `name` by root stage |
| `library_activity_trace(trace_id)` | no | Spans, tree and diagnosis hints for one trace; unknown id returns empty spans |
| `library_activity_errors(hours<=720)` | no | Error counts by stage and code over the last hours |
| `library_activity_retry(job_id)` | yes (`JOSC_LIBRARY_WRITE=1`) | Re-queues failed retryable items and restarts the worker; idempotent |

The read tools never create or write the store. On a read-only mount with
no activity DB they return empty results. The public HTTP MCP transport
never lists any of them.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `JOSC_ACTIVITY_DB` | `<root>/.activity/activity.db` | Override the store path |
| `JOSC_ACTIVITY_RETENTION_DAYS` | 14 (clamped 7-30) | Delete spans older than this many days |
| `JOSC_DEBUG` | off | `1` stores redacted search query text next to its hash |
| `JOSC_OFFLINE` | off | `1` makes identifier/URL downloads fail fast with code `offline` |
| `JOSC_SEARCH_LOG_DIR` | unset (no search log) | Directory for the opt-in production search log: `<dir>/search-web.db` and `<dir>/search-mcp.db` (see below) |

## Production search log (no writable library)

A public instance (no library root) and a private read-only/offline
instance otherwise log no searches: web search spans today go to the
writable library store only. `JOSC_SEARCH_LOG_DIR` closes that gap as a
separate, opt-in log:

- Unset or empty: nothing is logged, behaviour unchanged.
- Set: web searches (`/api/search`, `/api/search-author`, and the private
  `POST /api/library/search`) write to `<dir>/search-web.db`; MCP search
  tools (`search_all`, `search_author`, every per-source `search_<source>`,
  and the library bridge `search_unified` / `library_search_papers`) write
  to `<dir>/search-mcp.db`. Web and MCP are separate files so either can
  be read, pruned or backed up alone. The search log takes precedence over
  the writable-library store for web search; without the env var the
  library store (or nothing) is used exactly as before.
- A read-only/offline library search logs only to the search log dir and
  never creates or writes anything under the library root (no `.activity`).
- Root spans: `search` / `search_author` / `library_search` (web, with
  `X-Trace-Id` on the response when a trace was recorded) and
  `mcp:<tool_name>` (MCP), each with `channel` (`web`/`mcp`), a query
  digest (length + keyed 12-hex HMAC-SHA256; query text only when
  `JOSC_DEBUG=1`), sources or mode/limit, `result_count`, status and
  duration ms. Provider child spans come from the aggregator as usual.
  An error ends its span with a fixed code from the existing set
  (`provider_error`, `http_429`, `http_5xx`, `timeout`, `offline`,
  `network_unavailable`, `processing_error`) and a fixed message -- never
  a Python class name, never raw text carrying the query.
- The same store machinery is reused: directory 0700, file 0600, symlink
  refusal, retention `JOSC_ACTIVITY_RETENTION_DAYS` (clamped 7-30,
  default 14) and the 50,000-row cap.
- No new public MCP tool and no new HTTP route: the search log is
  operator-only (below).

### Reading the search log (operator)

The log is not exposed over HTTP. An operator who can exec into the
container (or read the 0700 volume) uses the read-only CLI, which prints
JSON via the existing `mode=ro` readers and never creates the database:

```bash
docker exec <container> python -m josc.activity recent --db /path/search-web.db
docker exec <container> python -m josc.activity trace --db /path/search-web.db --trace-id <id>
docker exec <container> python -m josc.activity errors --db /path/search-mcp.db --hours 24
```

Access is limited to whoever can exec into the container or read the
0700 search-log volume, the same trust boundary as the container itself.
If the operator lacks read permission (the wrong user id), the CLI prints
`{"error":"cannot_read","db":"<basename>","hint":"run as the owner of the log volume"}`
to stderr and exits 2; a missing database still prints the empty result
with exit 0.

### Search privacy in logs

The web client sends searches (`/api/search`, `/api/search-author`,
`/api/landscape`) as a POST with a JSON body, so search text never appears
in the request URL. The server accepts the same parameters on GET (the
query string) and POST (a JSON object, `Content-Type: application/json`,
at most 64 KiB; `conditions` may be a JSON array directly, numbers and
booleans are normalised to the GET values). Both methods produce the same
cache keys, history rows, payloads and activity spans.

What still sees what:

- The reverse proxy (Traefik, untouched by this change) sees the method,
  path, status and duration, and the client IP at the proxy. With POST
  bodies it does not see the search text.
- The application access log records method, path, status and duration
  only. The uvicorn filter strips any query string and replaces the
  client address with `-` for every route, including `/mcp` (whose
  arguments already travel in the JSON-RPC body).
- The search log database stores only a query digest (length plus the
  per-process keyed HMAC described above) and counters. An offline
  cached response is recorded as detail `stale=true`, not as a cache hit.

Residual risks:

- Legacy GET callers still put search text in the URL. Proxies and
  browsers may log it there; the application access-log filter still
  strips it on the server side.
- The SPA keeps search state in the address bar (`/?q=...`). A reload or
  a shared link sends `q` to the proxy in the page request.
- The proxy still sees the client IP for every request; only the
  application log drops it.

How to verify: run a search with a unique marker word, then check that
the marker is absent from the proxy and application access logs and from
the search log database (only its digest and length are stored), and
present in no request URL. The pytest suite covers this in
`tests/test_search_post.py`.

## Retention and privacy rules

- Store lives in `<library root>/.activity/` (directory 0700, file 0600).
- Rollback journal mode (DELETE, no WAL), so read-only mounts can read it.
- `PRAGMA secure_delete=ON`: pruned rows do not linger in free pages.
- Retention 7-30 days (default 14) plus a 50,000-row cap, pruned on open and
  at most hourly per process.
- Symlinked store paths are refused. Readers always open `mode=ro`.
- A read-only web server (`JOSC_WEB_LIBRARY_WRITE` off) never creates or
  writes `.activity`; it still sends `X-Trace-Id` response headers (R5).

## Access control

- Activity endpoints live under `/api/library/activity*` and use the same
  host/origin guard as the rest of the library API (foreign `Origin` gets
  403) and the mutation header for writes (`X-Library-Request: 1`).
- With no library root configured the routes are not registered at all
  (404). This keeps activity logs off the public deployment. The opt-in
  search log (`JOSC_SEARCH_LOG_DIR`) is the exception: it is reachable
  only from inside the container/volume, never over HTTP.
- Access to the search log is limited to whoever can exec into the
  container or read the 0700 search-log directory/volume; the reader CLI
  (`python -m josc.activity ...`) opens the DB read-only and creates
  nothing.
- Behind the private gate, Basic Auth protects the web UI and API. The
  library tree itself is owner-only, and the store adds no new exposure
  beyond the existing library files.
- MCP activity tools exist only on the private stdio server
  (`JOSC_LIBRARY_ROOT` set). The public HTTP MCP transport never lists them.

## Offline private server

With `JOSC_OFFLINE=1` the server has no network. Save to Library does not
submit a DOI job; the Web UI shows the transfer command instead:

- From a trusted client (your computer):

  ```bash
  josc-library transfer <DOI> --server http://127.0.0.1:PORT --password-file <password-file>
  ```

  The password comes from a file (group/world-readable files are refused),
  never from the command line. The server URL must be loopback HTTP or
  HTTPS. The command resolves an open-access PDF, checks the `%PDF-`
  signature and size, uploads it, creates the job, and prints the job and
  trace ids. It never prints the password, URL query or server paths.

- Or upload the PDF file by hand on the Imports page, then create a job
  from the upload.

## Deployment notes

- The store is a normal library file: `<root>/.activity/activity.db`. Treat
  it like other library files in snapshots and backups (copy it with the
  catalog, or leave it behind; it rebuilds on the next write).
- Journal mode DELETE means a backup copy is a single consistent file, and
  read-only mounts work without write access.
- Set `JOSC_OFFLINE=1` for network-less containers so identifier downloads
  fail fast with a clear message instead of timing out.
- Read-only web (`JOSC_WEB_LIBRARY_WRITE=0`) still serves the activity
  reader but writes nothing (see R5 above).

## Troubleshooting by error code

| Error code | Meaning | What to do |
|---|---|---|
| `offline` | Server has no network (`JOSC_OFFLINE=1` or no route) | Transfer from a trusted client or upload the PDF |
| `network_unavailable` | DNS or connection failed | Check network/DNS and retry |
| `http_429` | Provider asked to slow down | Wait and retry |
| `http_5xx` | Provider had a temporary error | Retry later |
| `timeout` | Operation took too long | Retry later |
| `not_pdf` | Provider gave an HTML page, not a PDF | Try another source or upload the PDF |
| `no_open_pdf` | No open-access PDF for this paper | Upload the PDF by hand |
| `paper_not_found` | Identifier not found | Check the DOI/arXiv id |
| `too_large` | File exceeds the size limit | Upload a smaller file or split it |
| `download_refused` | Provider refused the download | Try another source |
| `sha_mismatch` | File hash differs from the expected version | Re-download and retry |
| `needs_ocr` | PDF has no extractable text | Run OCR first, then upload |
| `extract_failed` | Text extraction failed; PDF may be damaged | Re-download or repair the PDF |
| `index_failed` | E5 indexing failed | BM25 search still works; retry later |
| `invalid_source` | Bad or unsupported source | Check the identifier or file |
| `processing_error` | Unexpected failure while processing | Open the trace detail for the failing step |
| `provider_error` | Provider failed (unknown error) | Retry later or try another source |

## Testing notes

Web end-to-end tests run through `web/e2e/fixtures/run_e2e.sh <scenario>`
(write, readonly, disabled, other-root, offline). The project Python
defaults to `$REPO/.venv/bin/python`. When the venv lives elsewhere, set
`JOSC_W4_PY`:

```bash
JOSC_W4_PY=/path/to/venv/bin/python JOSC_W4_DIST=/path/to/web-dist \
  PORT=19554 bash web/e2e/fixtures/run_e2e.sh write
```

Use a fresh `PORT` per run. The harness refuses a port that is already in
use and never touches existing library roots.
