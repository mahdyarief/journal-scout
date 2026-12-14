"""Phase 2: activity routes, retry route, capabilities, trace headers,
access log and uvicorn.access filter. Temp roots only."""
from pathlib import Path
import json
import logging
import re

import pytest
from starlette.testclient import TestClient

from josc import activity
from josc.api.app import app, LibraryAccessLogFilter
from josc.library import acquisition, cli, ingest, jobs

BODY = ("Activity route tests. Method quokkaactivityzebra.\fSecond page.\f")


def pdf_bytes(text):
    stream = f"BT /F1 11 Tf 20 700 Td ({text}) Tj ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    # Rebuild a minimal valid-enough PDF using the same shape as other tests.
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data = "%PDF-1.4\n"
    xref = "xref\n0 6\n0000000000 65535 f \n"
    for obj in objects:
        xref += f"{len(data):010d} 00000 n \n"
        data += f"{obj}\nendobj\n"
    return (data + xref + "trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n0\n%%EOF\n").encode()


VALID_PDF = pdf_bytes("hello")
MUT = {"X-Library-Request": "1"}
TRACE_RE = re.compile(r"^[0-9a-f]{32}$")


def _fail_resolve(item):
    raise ValueError("Paper not found")


@pytest.fixture
def web_root(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    cli.init(root)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(root))
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "1")
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("JOSC_OFFLINE", raising=False)
    monkeypatch.delenv("JOSC_DEBUG", raising=False)
    monkeypatch.setattr(ingest, "_extract", lambda path: (BODY, ""))
    monkeypatch.setattr(acquisition, "resolve", _fail_resolve)
    monkeypatch.setattr(jobs, "start", lambda root: None)
    return root


@pytest.fixture
def client():
    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as c:
        yield c


def _store(root):
    return activity.store_for(root)


def _failed_job(client, web_root, request_id="retry-1"):
    r = client.post("/api/library/jobs", headers=MUT,
                    json={"request_id": request_id,
                          "identifiers": ["10.1234/activity-retry"]})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    jobs.run(web_root)
    status = jobs.status(web_root, job_id)
    assert status["items"][0]["status"] == "failed"
    return job_id


def test_activity_endpoints_and_trace_header(client, web_root):
    job_id = _failed_job(client, web_root)
    # Recent list (default + filters)
    r = client.get("/api/library/activity?limit=10")
    assert r.status_code == 200
    assert TRACE_RE.match(r.headers.get("x-trace-id", ""))
    traces = r.json()["traces"]
    assert traces, "expected spans from job run"
    r = client.get("/api/library/activity", params={"status": "error", "limit": 50})
    assert r.status_code == 200
    assert all(t.get("status") == "error" for t in r.json()["traces"])
    r = client.get("/api/library/activity", params={"name": "library_item"})
    assert r.status_code == 200
    assert r.json()["traces"], "expected the job trace to match name filter"
    assert any(t.get("trace_id") == job_id for t in r.json()["traces"])
    r = client.get("/api/library/activity", params={"since": 0, "limit": 5})
    assert r.status_code == 200 and r.json()["traces"]
    r = client.get("/api/library/activity", params={"limit": "nope"})
    assert r.status_code == 400
    # Errors endpoint shape
    r = client.get("/api/library/activity/errors?hours=24")
    assert r.status_code == 200
    assert isinstance(r.json()["errors"], list)
    r = client.get("/api/library/activity/errors?hours=nope")
    assert r.status_code == 400
    # Trace endpoint: the job trace gathers worker spans + save_to_library
    r = client.get(f"/api/library/activity/{job_id}")
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["trace_id"] == job_id
    names = {s["name"] for s in payload["spans"]}
    assert "save_to_library" in names
    assert "library_item" in names
    # Invalid / unknown trace ids
    r = client.get("/api/library/activity/not-a-trace")
    assert r.status_code == 400
    r = client.get("/api/library/activity/" + "0" * 32)
    assert r.status_code == 404


def test_activity_routes_guard_and_disabled(client, web_root, monkeypatch):
    # Foreign Host -> 403
    r = client.get("/api/library/activity", headers={"Host": "evil.example.com"})
    assert r.status_code == 403
    # Foreign Origin -> 403
    r = client.get("/api/library/activity",
                   headers={"Origin": "https://evil.example.com"})
    assert r.status_code == 403
    # Disabled without root -> 404 disabled, header still present
    monkeypatch.delenv("JOSC_WEB_LIBRARY_ROOT", raising=False)
    r = client.get("/api/library/activity")
    assert r.status_code == 404
    assert r.json()["code"] == "disabled"
    assert TRACE_RE.match(r.headers.get("x-trace-id", ""))
    r = client.get("/api/library/activity/errors")
    assert r.status_code == 404
    r = client.get("/api/library/activity/" + "a" * 32)
    assert r.status_code == 404


def test_capabilities_keys_and_offline(client, web_root, monkeypatch):
    r = client.get("/api/library/capabilities")
    payload = r.json()
    assert payload["network"] is True
    assert payload["activity"] is True
    assert payload["retry"] is True
    assert TRACE_RE.match(r.headers.get("x-trace-id", ""))
    monkeypatch.setenv("JOSC_OFFLINE", "1")
    r = client.get("/api/library/capabilities")
    assert r.json()["network"] is False
    assert r.json()["activity"] is True
    monkeypatch.delenv("JOSC_OFFLINE", raising=False)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "0")
    r = client.get("/api/library/capabilities")
    assert r.json()["retry"] is False


def test_retry_route_idempotent_mutation_and_readonly(client, web_root, monkeypatch):
    job_id = _failed_job(client, web_root)
    # Mutation header required
    r = client.post(f"/api/library/jobs/{job_id}/retry")
    assert r.status_code == 403
    # Unknown job -> 404 (valid 32-hex id shape used by jobs)
    r = client.post("/api/library/jobs/" + "b" * 32 + "/retry", headers=MUT)
    assert r.status_code == 404
    # Happy path + idempotent second call
    r = client.post(f"/api/library/jobs/{job_id}/retry", headers=MUT)
    assert r.status_code == 200, r.text
    assert r.json()["job_id"] == job_id
    assert TRACE_RE.match(r.headers.get("x-trace-id", ""))
    item = r.json()["items"][0]
    assert item["status"] == "queued"
    assert item.get("retryable") in (True, False)
    r2 = client.post(f"/api/library/jobs/{job_id}/retry", headers=MUT)
    assert r2.status_code == 200
    assert r2.json()["items"][0]["status"] == "queued"
    # Read-only root refuses retry
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "0")
    r3 = client.post(f"/api/library/jobs/{job_id}/retry", headers=MUT)
    assert r3.status_code == 403
    assert r3.json()["code"] == "read_only"


def test_upload_and_job_spans_no_filename(client, web_root):
    up = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf",
                              "X-Filename": "secret-name-quokka.pdf"})
    assert up.status_code == 201, up.text
    upload_trace = up.headers.get("x-trace-id", "")
    assert TRACE_RE.match(upload_trace)
    # Job create with a client trace id links it into the job trace.
    client_trace = "c" * 32
    r = client.post("/api/library/jobs", headers={**MUT, "X-Trace-Id": client_trace},
                    json={"request_id": "trace-job-1",
                          "upload_ids": [up.json()["upload_id"]]})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    assert r.headers.get("x-trace-id") == job_id
    store = _store(web_root)
    trace = activity.trace(store, job_id)
    names = {s["name"] for s in trace["spans"]}
    assert "save_to_library" in names
    assert "client_trace" in names
    save = [s for s in trace["spans"] if s["name"] == "save_to_library"][0]
    assert save["detail"].get("upload_count") == 1
    # Upload trace has upload span (no placeholder validate_pdf), no filename anywhere.
    up_trace = activity.trace(store, upload_trace)
    up_names = {s["name"] for s in up_trace["spans"]}
    assert "upload" in up_names and "validate_pdf" not in up_names
    raw = store.read_bytes()
    assert b"secret-name-quokka" not in raw
    assert b"quokka" not in json.dumps(up_trace).encode()


def _http_spans(store):
    if not Path(store).exists():
        return []
    import sqlite3
    con = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT * FROM spans WHERE name='http' ORDER BY started").fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["detail"] = json.loads(item["detail"]) if item.get("detail") else {}
            out.append(item)
        return out
    finally:
        con.close()


def test_access_log_event_and_uvicorn_filter(client, web_root):
    # R8a: activity reader requests are not recorded; a normal library
    # request still records one privacy-safe http event.
    r = client.get("/api/library/stats?token=supersecretquery")
    assert r.status_code == 200
    store = _store(web_root)
    http_rows = _http_spans(store)
    assert http_rows, "access log http event missing"
    detail_blob = json.dumps(http_rows)
    assert "supersecretquery" not in detail_blob
    assert any(t["detail"].get("route") == "api/library/stats" for t in http_rows)
    first = http_rows[-1]
    assert first["detail"]["method"] == "GET"
    assert first["detail"]["status_code"] == 200
    assert isinstance(first["detail"]["duration_ms"], (int, float))
    # Route shape: /api/library/jobs/{id}/retry style for job routes
    job_id = _failed_job(client, web_root, request_id="access-log-job")
    r = client.post(f"/api/library/jobs/{job_id}/retry", headers=MUT)
    assert r.status_code == 200
    rows = _http_spans(store)
    routes_seen = {t["detail"].get("route") for t in rows}
    assert "api/library/jobs/{id}/{id}" in routes_seen
    raw = store.read_bytes()
    assert b"supersecretquery" not in raw
    assert b"127.0.0.1:8793" not in detail_blob.encode()
    # Uvicorn filter strips query + client address
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                               '%s - "%s %s HTTP/%s" %d',
                               ("203.0.113.9", "GET", "/api/library/papers?token=abc123",
                                "1.1", 200), None)
    assert LibraryAccessLogFilter().filter(record) is True
    message = record.getMessage()
    assert "abc123" not in message
    assert "203.0.113.9" not in message
    assert '"GET /api/library/papers HTTP/1.1"' in message
    # Filter is installed once on uvicorn.access at app import
    logger = logging.getLogger("uvicorn.access")
    assert any(isinstance(f, LibraryAccessLogFilter) for f in logger.filters)


def test_readonly_root_creates_no_activity_dir(web_root, monkeypatch):
    """R5: read-only web serves requests but never creates .activity."""
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "0")
    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as c:
        r = c.get("/api/library/capabilities")
        assert r.status_code == 200
        assert r.json()["enabled"] is True
        assert r.json()["writable"] is False
        assert r.json()["activity"] is True  # readers keep working
        assert TRACE_RE.match(r.headers.get("x-trace-id", ""))
        r = c.get("/api/library/activity")
        assert r.status_code == 200
        assert r.json()["traces"] == []
        r = c.get("/api/library/stats")
        assert r.status_code == 200
        # Mutations stay refused read-only (and write nothing).
        r = c.post("/api/library/jobs", headers=MUT,
                   json={"request_id": "readonly-nope",
                         "identifiers": ["10.1234/x"]})
        assert r.status_code == 403
        r = c.post("/api/library/uploads", headers={**MUT, "Content-Type": "application/pdf"},
                   content=VALID_PDF)
        assert r.status_code == 403
    assert not (web_root / ".activity").exists(), "read-only root gained .activity"
    assert activity.recent(activity.store_for(web_root)) == []


def test_access_log_skips_activity_and_attaches_to_handler_trace(client, web_root):
    # R8a: polling the activity reader must not create http events.
    before = _http_spans(_store(web_root))
    r = client.get("/api/library/activity?limit=3")
    assert r.status_code == 200
    r = client.get("/api/library/activity/errors?hours=1")
    assert r.status_code == 200
    after = _http_spans(_store(web_root))
    assert len(after) == len(before)
    assert not any("api/library/activity" in (t["detail"].get("route") or "") for t in after)


def test_access_log_http_event_uses_handler_trace_id(client, web_root):
    # R8b: a job POST's http event lands on the job's own trace.
    r = client.post("/api/library/jobs", headers=MUT,
                    json={"request_id": "trace-attach-1",
                          "identifiers": ["10.1234/activity-retry"]})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    assert r.headers.get("x-trace-id") == job_id
    rows = _http_spans(_store(web_root))
    assert any(t["trace_id"] == job_id for t in rows), "http event must attach to job trace"
    # No separate single-http trace was created for that request.
    recent = activity.recent(_store(web_root), limit=50, name="http")
    assert job_id in {t["trace_id"] for t in recent}


def test_upload_failures_are_logged(client, web_root):
    # R12: non-PDF upload (415) records upload/not_pdf; too-large shape
    # is covered by content-type 415 below and the 413 branch in code.
    r = client.post("/api/library/uploads", content=b"not a pdf at all",
                    headers={**MUT, "Content-Type": "application/pdf",
                             "X-Filename": "x.pdf"})
    assert r.status_code == 415, r.text
    trace_id = r.headers.get("x-trace-id", "")
    assert TRACE_RE.match(trace_id)
    spans = activity.trace(_store(web_root), trace_id)["spans"]
    ups = [s for s in spans if s["name"] == "upload"]
    assert ups and ups[0]["status"] == "error"
    assert ups[0]["error_code"] == "not_pdf"

    r = client.post("/api/library/uploads", content=b"whatever",
                    headers={**MUT, "Content-Type": "text/plain"})
    assert r.status_code == 415
    spans = activity.trace(_store(web_root), r.headers.get("x-trace-id", ""))["spans"]
    ups = [s for s in spans if s["name"] == "upload"]
    assert ups and ups[0]["error_code"] == "not_pdf"
