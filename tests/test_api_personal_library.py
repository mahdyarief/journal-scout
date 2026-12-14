"""Wave 9A W1: private library API on fixture roots only.

Covers capabilities (off/read-only/write), origin and host guards including
GET, catalog list/detail/stats/search, staged upload validation, job
create/replay/conflict, list/get/cancel, no-store + no wildcard CORS on
success and failure, and separation from the MCP environment/root.

Regression (audit cd60411, P0): a job created through the web API must be
processed without anyone running the CLI worker by hand. The routes must
kick the shared queue processor (jobs.start, flock-guarded in jobs.run);
these tests replace that kick with a synchronous jobs.run in-process so
the suite stays fast, but the route under test never calls run itself.
"""
import asyncio
import concurrent.futures
import json
import multiprocessing as mp
import time

import pytest
from starlette.testclient import TestClient

from josc.api.app import app
from josc.api import personal_library_routes as plr
from josc.library import acquisition, cli, ingest, jobs

BODY = ("Fraud detection in hospitals with quokkaforestzebra method. "
        "Dewi Sari 2026. DOI 10.1234/xa-5. Records improved."
        "Second page about quokkaforestzebra results.")


def pdf_bytes(text):
    stream = f"BT /F1 11 Tf 20 700 Td ({text}) Tj ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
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


def _fail_resolve(item):
    # Deterministic local stub: no live provider may be called from this
    # suite. ValueError is terminal in jobs._execute (no retry loop), so
    # an identifier job that is actually run fails fast as "failed".
    raise ValueError("Paper not found")


@pytest.fixture
def web_root(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    cli.init(root)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(root))
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "1")
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("JOSC_LIBRARY_WRITE", raising=False)
    monkeypatch.setattr(ingest, "_extract", lambda path: (BODY, ""))
    monkeypatch.setattr(acquisition, "resolve", _fail_resolve)
    monkeypatch.setattr(jobs, "start", lambda root: None)
    return root


@pytest.fixture
def client():
    with TestClient(app, base_url="http://127.0.0.1:8793", raise_server_exceptions=False) as c:
        yield c


MUT = {"X-Library-Request": "1"}


def test_capabilities_disabled_without_web_root(client, monkeypatch):
    monkeypatch.delenv("JOSC_WEB_LIBRARY_ROOT", raising=False)
    monkeypatch.setenv("JOSC_LIBRARY_ROOT", "/some/mcp/root")  # must not open web
    r = client.get("/api/library/capabilities")
    assert r.status_code == 200
    assert r.json() == {"enabled": False, "writable": False,
                        "max_pdf_bytes": 0, "max_identifiers": 0,
                        "network": False, "activity": False, "retry": False}
    assert client.get("/api/library/stats").status_code == 404
    assert client.get("/api/library/stats").json()["code"] == "disabled"
    assert client.get("/api/library/papers").status_code == 404
    assert client.post("/api/library/search", json={"query": "x"}).status_code == 404


def test_capabilities_readonly_and_write(client, web_root, monkeypatch):
    r = client.get("/api/library/capabilities")
    assert r.json()["enabled"] is True and r.json()["writable"] is True
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "0")
    r = client.get("/api/library/capabilities")
    assert r.json() == {"enabled": True, "writable": False,
                        "max_pdf_bytes": plr.MAX_PDF_BYTES,
                        "max_identifiers": plr.MAX_IDENTIFIERS,
                        "network": True, "activity": True, "retry": False}
    # read-only still allows reads, blocks mutations
    assert client.get("/api/library/stats").status_code == 200
    up = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf"})
    assert up.status_code == 403 and up.json()["code"] == "read_only"
    job = client.post("/api/library/jobs", headers=MUT,
                      json={"request_id": "r1", "identifiers": ["10.1234/xa-5"]})
    assert job.status_code == 403 and job.json()["code"] == "read_only"


def test_empty_catalog_stats_and_list(client, web_root):
    s = client.get("/api/library/stats")
    assert s.status_code == 200
    assert s.json()["papers"] == 0 and s.json()["dense_index"] in (
        "missing", "invalid", "stale", "current")
    lst = client.get("/api/library/papers")
    assert lst.json() == {"items": [], "total": 0, "page": 1, "page_size": 25}
    assert client.get("/api/library/jobs").json()["total"] == 0
    assert client.get("/api/library/papers/nope").status_code == 404
    bad = client.get("/api/library/papers?page=0")
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_request"
    bad2 = client.get("/api/library/papers?page_size=101")
    assert bad2.status_code == 400
    bad3 = client.get("/api/library/papers?status=bogus")
    assert bad3.status_code == 400


def test_origin_and_host_guards(client, web_root):
    # untrusted origin rejected even on GET
    r = client.get("/api/library/stats", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "forbidden_origin"
    assert r.headers.get("cache-control") == "no-store"
    assert r.headers.get("access-control-allow-origin") is None
    # non-loopback host rejected
    r = client.get("/api/library/stats", headers={"Host": "evil.example:8793"})
    assert r.status_code == 403 and r.json()["code"] == "forbidden_host"
    # dev origin allowed
    r = client.get("/api/library/stats", headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 200
    # mutation without library header rejected
    r = client.post("/api/library/jobs",
                    json={"request_id": "x", "identifiers": ["10.1234/xa-5"]})
    assert r.status_code == 403 and r.json()["code"] == "forbidden_origin"


def test_upload_validation_and_duplicate(client, web_root):
    # wrong media type
    r = client.post("/api/library/uploads", content=b"hello", headers=MUT)
    assert r.status_code == 415
    # not a pdf
    r = client.post("/api/library/uploads", content=b"not a pdf at all",
                    headers={**MUT, "Content-Type": "application/pdf"})
    assert r.status_code == 415 and r.json()["code"] == "unsupported_media_type"
    # valid
    name = "My Paper (final).pdf"
    from urllib.parse import quote
    r = client.post("/api/library/uploads", content=VALID_PDF,
                    headers={**MUT, "Content-Type": "application/pdf",
                             "X-Filename": quote(name)})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["alias"] == name and body["duplicate"] is False
    assert len(body["upload_id"]) == 32
    # same bytes again -> duplicate true, no absolute path leaked
    r2 = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf",
                              "X-Filename": quote("other.pdf")})
    assert r2.json()["duplicate"] is True
    assert str(web_root) not in r2.text


def test_upload_too_large(client, web_root, monkeypatch):
    monkeypatch.setattr(plr, "MAX_PDF_BYTES", 10)
    r = client.post("/api/library/uploads", content=b"%PDF-" + b"x" * 100,
                    headers={**MUT, "Content-Type": "application/pdf"})
    assert r.status_code == 413 and r.json()["code"] == "payload_too_large"


def _ingest_one(root):
    src = root.parent / "src.pdf"
    src.write_bytes(VALID_PDF)
    return ingest.ingest(root, src, alias="sari.pdf",
                         metadata={"title": "Fraud detection in hospitals",
                                   "authors": ["Dewi Sari"], "year": 2026,
                                   "doi": "10.1234/xa-5"})


def test_catalog_list_detail_search(client, web_root):
    result = _ingest_one(web_root)
    key = result["paper_key"]
    lst = client.get("/api/library/papers?status=all&sort=key")
    assert lst.status_code == 200
    item = lst.json()["items"][0]
    assert item["key"] == key and item["chunks"] >= 1
    assert "teks" not in lst.text and str(web_root) not in lst.text
    stats = client.get("/api/library/stats").json()
    assert stats["papers"] == 1 and stats["chunks"] >= 1
    detail = client.get(f"/api/library/papers/{key}")
    assert detail.status_code == 200
    d = detail.json()
    assert d["doi"] == "10.1234/xa-5" and d["authors"] == ["Dewi Sari"]
    assert d["bibtex_available"] is True
    # search: metadata mode, body carries query (not URL)
    r = client.post("/api/library/search",
                    json={"query": "quokkaforestzebra fraud", "mode": "bm25", "limit": 5})
    assert r.status_code == 200, r.text
    assert r.json()["items"], "bm25 should find ingested chunk"
    assert r.json()["items"][0]["snippet"]
    bad = client.post("/api/library/search", json={"query": "x", "mode": "bogus"})
    assert bad.status_code == 400
    bad2 = client.post("/api/library/search", json={"query": "x", "limit": 99})
    assert bad2.status_code == 400


def test_jobs_lifecycle_and_upload_job(client, web_root):
    # identifier validation
    r = client.post("/api/library/jobs", headers=MUT,
                    json={"request_id": "bad1", "identifiers": ["not-a-doi"]})
    assert r.status_code == 400
    r = client.post("/api/library/jobs", headers=MUT,
                    json={"request_id": "bad2", "identifiers": ["10.1234/x"] ,
                          "upload_ids": ["0" * 32]})
    assert r.status_code == 400  # exactly one list
    # upload then job from upload
    up = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf",
                              "X-Filename": "up.pdf"}).json()
    r = client.post("/api/library/jobs", headers=MUT,
                    json={"request_id": "job-1", "upload_ids": [up["upload_id"]]})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["status"] == "queued" and job["counts"] == {"queued": 1}
    assert str(web_root) not in r.text  # no server path, no payload leak
    # replay identical -> same job (200), conflict -> 409
    r2 = client.post("/api/library/jobs", headers=MUT,
                     json={"request_id": "job-1", "upload_ids": [up["upload_id"]]})
    assert r2.status_code == 200 and r2.json()["job_id"] == job["job_id"]
    r3 = client.post("/api/library/jobs", headers=MUT,
                     json={"request_id": "job-1", "identifiers": ["10.1234/other"]})
    assert r3.status_code == 409 and r3.json()["code"] == "conflict"
    # run worker synchronously, then read status
    jobs.run(web_root)
    got = client.get(f"/api/library/jobs/{job['job_id']}")
    assert got.status_code == 200
    assert got.json()["status"] == "done"
    assert got.json()["items"][0]["status"] == "done"
    assert got.json()["dense_index"] in ("missing", "invalid", "stale", "current")
    lst = client.get("/api/library/jobs").json()
    assert lst["total"] == 1 and lst["items"][0]["job_id"] == job["job_id"]
    # paper now in catalog
    assert client.get("/api/library/papers").json()["total"] == 1


def test_job_cancel_and_not_found(client, web_root):
    r = client.post("/api/library/jobs", headers=MUT,
                    json={"request_id": "c1", "identifiers": ["10.1234/xa-5"]})
    job_id = r.json()["job_id"]
    c = client.post(f"/api/library/jobs/{job_id}/cancel", headers=MUT, json={})
    assert c.status_code == 200 and c.json()["status"] == "cancelled"
    assert client.get("/api/library/jobs/" + "0" * 32).status_code == 404
    assert client.post("/api/library/jobs/" + "0" * 32 + "/cancel",
                       headers=MUT, json={}).status_code == 404
    assert client.get("/api/library/jobs/nothex").status_code == 400


def test_separate_roots_do_not_leak(client, web_root, tmp_path, monkeypatch):
    _ingest_one(web_root)
    other = tmp_path / "other"
    cli.init(other)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(other))
    assert client.get("/api/library/papers").json()["total"] == 0
    assert client.get("/api/library/stats").json()["papers"] == 0


def test_no_store_and_no_wildcard_cors_on_success_and_error(client, web_root):
    ok = client.get("/api/library/stats")
    assert ok.headers.get("cache-control") == "no-store"
    assert ok.headers.get("access-control-allow-origin") != "*"
    err = client.get("/api/library/papers/missing")
    assert err.status_code == 404
    assert err.headers.get("cache-control") == "no-store"
    assert err.headers.get("access-control-allow-origin") != "*"
    # public API still works and keeps its own CORS
    pub = client.get("/api/health")
    assert pub.status_code == 200


def test_replay_after_upload_cleanup(client, web_root):
    up = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf",
                              "X-Filename": "up.pdf"}).json()
    r = client.post("/api/library/jobs", headers=MUT,
                    json={"request_id": "replay-cleanup", "upload_ids": [up["upload_id"]]})
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    # expire + prune the staged file (job is done via run, so pin releases)
    # first run worker so job completes
    jobs.run(web_root)
    manifest = web_root / "web-uploads" / "web-uploads.json"
    entries = json.loads(manifest.read_text())
    for e in entries:
        e["expires_at"] = "2000-01-01T00:00:00Z"
    manifest.write_text(json.dumps(entries))
    client.post("/api/library/uploads", content=pdf_bytes("second"),
                headers={**MUT, "Content-Type": "application/pdf"})
    assert not (web_root / "web-uploads" / f"{up['upload_id']}.pdf").exists()
    # replay identical request_id + upload_ids after cleanup -> same job 200
    replay = client.post("/api/library/jobs", headers=MUT,
                         json={"request_id": "replay-cleanup", "upload_ids": [up["upload_id"]]})
    assert replay.status_code == 200, replay.text
    assert replay.json()["job_id"] == job_id
    # conflicting batch after cleanup -> 409, not 404
    conflict = client.post("/api/library/jobs", headers=MUT,
                           json={"request_id": "replay-cleanup", "identifiers": ["10.1234/other"]})
    assert conflict.status_code == 409


def test_expired_upload_pruned_on_next_upload(client, web_root):
    up = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf"}).json()
    uid = up["upload_id"]
    assert (web_root / "web-uploads" / f"{uid}.pdf").is_file()
    # expire it in the manifest, then trigger prune with another upload
    manifest = web_root / "web-uploads" / "web-uploads.json"
    entries = json.loads(manifest.read_text())
    for e in entries:
        e["expires_at"] = "2000-01-01T00:00:00Z"
    manifest.write_text(json.dumps(entries))
    client.post("/api/library/uploads", content=pdf_bytes("second"),
                headers={**MUT, "Content-Type": "application/pdf"})
    assert not (web_root / "web-uploads" / f"{uid}.pdf").exists()
    # job referencing expired upload fails cleanly
    r = client.post("/api/library/jobs", headers=MUT,
                    json={"request_id": "exp1", "upload_ids": [uid]})
    assert r.status_code == 404


def test_pending_and_needs_ocr_before_ingests_and_legacy_after_import(client, web_root):
    """Legacy catalog (no library_ingests yet): filters must not use alias i.
    After first import creates the table, legacy rows with no ingest row
    still match list fallback and stats counts them the same way."""
    import sqlite3 as _sq
    with _sq.connect(web_root / "pustaka.db") as con, con:
        con.execute("INSERT INTO papers(key,title,type,file_path,pdf_present,terverifikasi,raw_bib) "
                    "VALUES ('legacy1','Legacy pending','misc','paper/legacy1.pdf',1,0,'')")
        con.execute("INSERT INTO papers(key,title,type,file_path,pdf_present,terverifikasi,raw_bib) "
                    "VALUES ('legacy2','Legacy verified','misc','paper/legacy2.pdf',1,1,'')")
    for status, expect in (("pending", {"legacy1"}), ("needs_ocr", {"legacy1", "legacy2"}), ("verified", {"legacy2"})):
        r = client.get(f"/api/library/papers?status={status}")
        assert r.status_code == 200, (status, r.text)
        assert {i["key"] for i in r.json()["items"]} == expect
        assert r.json()["total"] == len(expect)
    s = client.get("/api/library/stats").json()
    assert s["metadata_pending"] == 1 and s["needs_ocr"] == 2
    # first import creates library_ingests; legacy rows now have no ingest row
    _ingest_one(web_root)
    for status, expect in (("pending", {"legacy1"}), ("needs_ocr", {"legacy1", "legacy2"})):
        r = client.get(f"/api/library/papers?status={status}")
        assert r.status_code == 200, (status, r.text)
        assert {i["key"] for i in r.json()["items"]} == expect
    s = client.get("/api/library/stats").json()
    # The imported paper has complete metadata. Only legacy1 is pending.
    assert s["metadata_pending"] == 1, s
    assert s["needs_ocr"] == 2, s


@pytest.fixture
def auto_root(tmp_path, monkeypatch):
    """Web root where the route's worker kick really drains the queue.

    The production kick is ``jobs.start`` (detached subprocess). Here it is
    replaced by a synchronous ``jobs.run`` so the suite stays fast and
    in-process; crucially the *route* must call it — the test never calls
    run() by hand. If the route stops kicking, these tests fail queued.
    """
    root = tmp_path / "lib-auto"
    cli.init(root)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(root))
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "1")
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("JOSC_LIBRARY_WRITE", raising=False)
    monkeypatch.setattr(ingest, "_extract", lambda path: (BODY, ""))
    monkeypatch.setattr(acquisition, "resolve", _fail_resolve)
    monkeypatch.setattr(jobs, "start", lambda r: jobs.run(r))
    return root


def _wait_for_job(client, job_id, timeout=15.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        r = client.get(f"/api/library/jobs/{job_id}")
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in ("done", "partial", "failed", "cancelled"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} never reached a terminal state: {last}")


def test_uploaded_job_runs_without_manual_worker(client, auto_root):
    """P0 regression: upload -> job must finish with no manual worker run."""
    up = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf",
                              "X-Filename": "auto.pdf"})
    assert up.status_code == 201, up.text
    upload_id = up.json()["upload_id"]
    created = client.post("/api/library/jobs", headers=MUT,
                          json={"request_id": "auto-1",
                                "upload_ids": [upload_id]})
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    # The test never calls jobs.run: only the route kick can finish this.
    final = _wait_for_job(client, job_id)
    assert final["status"] == "done", final
    item = final["items"][0]
    assert item["status"] == "done" and item["attempts"] >= 1
    result = item["result"]
    assert isinstance(result, dict), result
    assert result.get("paper_key")
    assert result.get("chunks", 0) >= 1
    # The paper is really in the catalog under the uploaded alias.
    lst = client.get("/api/library/papers").json()
    assert lst["total"] == 1
    detail = client.get(f"/api/library/papers/{lst['items'][0]['key']}").json()
    assert "auto.pdf" in detail["aliases"]
    # And it is findable through the same search the UI uses.
    found = client.post("/api/library/search",
                        json={"query": "quokkaforestzebra", "mode": "bm25",
                              "limit": 5}).json()
    assert any(i["key"] == lst["items"][0]["key"] for i in found["items"]), found


def test_job_dto_matches_contract_types(client, auto_root):
    """counts keyed by status, created is Unix seconds, dense_index is a
    string, result is a structured object — the shapes the UI consumes."""
    up = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf"}).json()
    before = time.time()
    created = client.post("/api/library/jobs", headers=MUT,
                          json={"request_id": "dto-1",
                                "upload_ids": [up["upload_id"]]}).json()
    final = _wait_for_job(client, created["job_id"])
    assert isinstance(final["created"], (int, float))
    assert before - 60 <= final["created"] <= time.time() + 60
    assert final["counts"] == {"done": 1}
    assert isinstance(final["dense_index"], str)
    assert isinstance(final["items"][0]["result"], dict)
    listing = client.get("/api/library/jobs").json()
    listed = [j for j in listing["items"] if j["job_id"] == created["job_id"]][0]
    assert listed["counts"] == {"done": 1}
    assert isinstance(listed["created"], (int, float))
    # List DTOs carry no items/dense_index obligation, but types stay sane.
    assert listed["status"] == "done"


def test_resume_queued_jobs_on_startup(client, auto_root):
    """A job left queued (previous web process stopped) drains on resume."""
    # Submit directly, deliberately without any kick, as a dead web
    # process would have left it.
    submitted = jobs.submit(auto_root, "left-behind-1",
                            [{"identifier": "10.1234/left-behind",
                              "alias": "10.1234/left-behind"}])
    job_id = submitted["job_id"]
    assert jobs.status(auto_root, job_id)["status"] == "queued"
    asyncio.run(plr.resume_queued_jobs())
    final = _wait_for_job(client, job_id)
    # The fake provider is absent here, so the identifier item may fail;
    # what matters is it was *processed*, not stuck queued forever.
    assert final["status"] in ("done", "failed", "partial"), final
    assert final["items"][0]["attempts"] >= 1


# ---------------------------------------------------------------------------
# W1 race regression (control5525/out1): parallel valid+corrupt uploads
# returned [201, 500] and manifest entries vanished (jobs 404). The fix is
# a cross-process flock (`.manifest.lock`) around every manifest /
# upload-request read-modify-write plus per-writer temp files.
# ---------------------------------------------------------------------------

def _proc_save_request(root, prefix, count):
    for i in range(count):
        plr._save_upload_request(root, f"{prefix}-{i}", ["a" * 32])


def test_parallel_uploads_never_lose_manifest_entries(client, web_root):
    """12 parallel uploads: all 201, all in manifest, all job-usable."""
    def up(i):
        payload = VALID_PDF if i % 2 == 0 else pdf_bytes(f"parallel {i}")
        return client.post("/api/library/uploads", content=payload,
                           headers={**MUT, "Content-Type": "application/pdf",
                                    "X-Filename": f"p{i}.pdf"})
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        results = list(ex.map(up, range(12)))
    assert [r.status_code for r in results] == [201] * 12
    ids = [r.json()["upload_id"] for r in results]
    manifest_ids = {e["upload_id"] for e in plr._load_manifest(web_root)}
    assert set(ids) <= manifest_ids
    job = client.post("/api/library/jobs", headers=MUT,
                      json={"request_id": "parallel-1", "upload_ids": ids[:20]})
    assert job.status_code == 202, job.text


def test_concurrent_save_upload_request_threads_and_processes(web_root):
    """RMW writers in threads and in other processes must not overwrite."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(lambda i: plr._save_upload_request(web_root, f"thr-{i}", ["b" * 32]),
                    range(16)))
    ctx = mp.get_context("fork")
    procs = [ctx.Process(target=_proc_save_request,
                         args=(web_root, f"proc{p}", 5)) for p in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    records = plr._load_upload_requests(web_root)
    assert all(f"thr-{i}" in records for i in range(16))
    assert all(f"proc{p}-{i}" in records for p in range(4) for i in range(5))


def test_kick_failure_then_resume_drains(client, auto_root, monkeypatch):
    """If the kick cannot spawn, the job stays queued; startup resume drains it."""
    def boom(root):
        raise OSError("spawn refused")
    monkeypatch.setattr(jobs, "start", boom)
    up = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf"}).json()
    created = client.post("/api/library/jobs", headers=MUT,
                          json={"request_id": "kickfail-1",
                                "upload_ids": [up["upload_id"]]})
    assert created.status_code == 202, created.text
    assert created.json()["status"] == "queued"
    monkeypatch.setattr(jobs, "start", lambda r: jobs.run(r))
    asyncio.run(plr.resume_queued_jobs())
    assert _wait_for_job(client, created.json()["job_id"])["status"] == "done"


def test_leftover_running_item_is_drained(client, auto_root):
    """Worker killed mid-item leaves `running`; next run resets and drains."""
    import sqlite3
    up = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf"}).json()
    monkeypatch_start = jobs.start
    jobs.start = lambda r: None  # queue only, do not drain yet
    try:
        created = client.post("/api/library/jobs", headers=MUT,
                              json={"request_id": "leftover-1",
                                    "upload_ids": [up["upload_id"]]}).json()
    finally:
        jobs.start = monkeypatch_start
    with sqlite3.connect(auto_root / "pustaka.db") as con:
        con.execute("UPDATE library_items SET state='running' WHERE job_id=?",
                    (created["job_id"],))
    jobs.run(auto_root)
    assert _wait_for_job(client, created["job_id"])["status"] == "done"


def test_worker_flock_blocks_second_runner(auto_root):
    """While one worker holds `.worker.lock`, another run() is a no-op."""
    import fcntl
    import os
    lock_path = auto_root / ".worker.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        start = time.time()
        jobs.run(auto_root)  # must return immediately, not block or drain twice
        assert time.time() - start < 10
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    jobs.run(auto_root)  # after release, a runner proceeds (no-op on empty queue)


def test_concurrent_duplicate_submit_one_job(client, auto_root):
    """Same request_id racing: every caller gets the one created job."""
    up = client.post("/api/library/uploads", content=VALID_PDF,
                     headers={**MUT, "Content-Type": "application/pdf"}).json()
    body = {"request_id": "dup-race", "upload_ids": [up["upload_id"]]}
    def submit(_):
        return client.post("/api/library/jobs", headers=MUT, json=body)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(submit, range(6)))
    assert all(r.status_code in (200, 202) for r in results)
    assert len({r.json()["job_id"] for r in results}) == 1
    assert sorted(r.status_code for r in results).count(202) == 1
    assert client.get("/api/library/jobs").json()["total"] == 1


def test_identifier_replay_returns_200(client, web_root):
    """Regression: identifier replay must be 200, not 202.

    `_create_job_locked` ends with `return view, existing_job_id is None`.
    For identifier jobs there is no early replay branch, so an existing
    job falls through to `jobs.submit`, which returns the original job
    idempotently; created_now must therefore be False when a job already
    existed at entry, and True only for a genuinely new request_id.
    """
    body = {"request_id": "ident-replay", "identifiers": ["10.1234/xa-5"]}
    first = client.post("/api/library/jobs", headers=MUT, json=body)
    assert first.status_code == 202, first.text
    replay = client.post("/api/library/jobs", headers=MUT, json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["job_id"] == first.json()["job_id"]
    # A different request_id is a creation again (202, new job).
    other = client.post("/api/library/jobs", headers=MUT,
                        json={"request_id": "ident-new",
                              "identifiers": ["10.1234/xa-5"]})
    assert other.status_code == 202, other.text
    assert other.json()["job_id"] != first.json()["job_id"]
    # Concurrent identifier replays: exactly one 202.
    race = {"request_id": "ident-race", "identifiers": ["10.1234/race"]}
    def submit(_):
        return client.post("/api/library/jobs", headers=MUT, json=race)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(submit, range(6)))
    assert all(r.status_code in (200, 202) for r in results)
    assert len({r.json()["job_id"] for r in results}) == 1
    assert sorted(r.status_code for r in results).count(202) == 1
