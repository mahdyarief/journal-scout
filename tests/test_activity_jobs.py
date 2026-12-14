"""Worker activity tracing, offline/DNS classification, retry retention."""
import hashlib
import json
import socket

import pytest

from josc import activity
from josc.library import acquisition, cli, ingest, jobs


def _pdf_bytes(text):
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


BODY = ("Fraud detection in hospitals with quokkaforestzebra method. "
        "Dewi Sari 2026. DOI 10.1234/xa-5. Records from hospitals improved.\f"
        "Second page about quokkaforestzebra results in hospitals.\f")
META = {"title": "Fraud detection in hospitals", "authors": ["Dewi Sari"],
        "year": 2026, "doi": "10.1234/xa-5"}
VALID_PDF = _pdf_bytes(BODY.split("\f")[0])


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("JOSC_OFFLINE", raising=False)
    monkeypatch.delenv("JOSC_ACTIVITY_DB", raising=False)
    monkeypatch.delenv("JOSC_LIBRARY_AUTO_EMBED", raising=False)
    activity._last_prune.clear()


@pytest.fixture
def root(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    cli.init(lib)
    monkeypatch.setattr(jobs, "start", lambda root: None)
    monkeypatch.setattr(ingest, "_extract", lambda path: (BODY, ""))
    return lib


def _trace(root, job_id):
    return activity.trace(activity.store_for(root), job_id)


def test_worker_trace_for_existing_local_pdf(root, tmp_path):
    source = tmp_path / "input.pdf"
    source.write_bytes(VALID_PDF)
    job = jobs.submit(root, "trace-local", [dict(alias="input.pdf", path=str(source))])
    jobs.run(root)
    report = jobs.status(root, job["job_id"])
    assert report["status"] == "done"
    assert report["trace_id"] == report["job_id"] == job["job_id"]
    assert report["items"][0]["error_code"] is None
    assert report["items"][0]["retryable"] is False
    assert str(source) not in json.dumps(report)

    traced = _trace(root, job["job_id"])
    roots = traced["tree"]
    assert [node["name"] for node in roots] == ["library_item"]
    names = [s["name"] for s in traced["spans"]]
    assert names[0] == "library_item"
    assert "ingest" in names
    assert "validate_pdf" in names  # from ingest()
    assert "extract_text" in names
    assert "save_metadata_fts" in names
    by_name = {s["name"]: s for s in traced["spans"]}
    assert by_name["library_item"]["detail"]["ordinal"] == 0
    assert by_name["extract_text"]["detail"]["chars"] == len(BODY)
    assert by_name["ingest"]["parent_id"] == by_name["library_item"]["span_id"]
    assert all(s["status"] == "success" for s in traced["spans"])


def test_identifier_spans_host_only(root, monkeypatch):
    async def lookup(identifier, sources):
        return dict(pdf_url="https://example.org/paper.pdf?signature=private-stuff",
                    is_open_access=True, title="T")

    monkeypatch.setattr(acquisition, "_lookup", lookup)
    monkeypatch.setattr(jobs, "_download", lambda url, path: path.write_bytes(VALID_PDF))
    job = jobs.submit(root, "trace-id", [dict(alias="x", identifier="10.1234/xa-5")])
    jobs.run(root)
    report = jobs.status(root, job["job_id"])
    assert report["status"] == "done"
    traced = _trace(root, job["job_id"])
    names = [s["name"] for s in traced["spans"]]
    assert "resolve_doi" in names and "download_pdf" in names and "validate_pdf" in names
    download = next(s for s in traced["spans"] if s["name"] == "download_pdf")
    assert download["detail"]["host"] == "example.org"
    assert download["detail"]["bytes"] == len(VALID_PDF)
    blob = json.dumps(traced)
    assert "signature" not in blob and "private-stuff" not in blob
    assert "paper.pdf?" not in blob


def test_offline_fails_fast_without_retry(root, monkeypatch):
    monkeypatch.setenv("JOSC_OFFLINE", "1")
    calls = []
    monkeypatch.setattr(acquisition, "resolve", lambda item: calls.append(item))
    monkeypatch.setattr(jobs, "_download", lambda url, path: calls.append(url))
    job = jobs.submit(root, "offline-id", [dict(alias="x", identifier="10.1234/xa-5")])
    jobs.run(root)
    report = jobs.status(root, job["job_id"])
    item = report["items"][0]
    assert report["status"] == "failed" and item["attempts"] == 1
    assert item["error"] == jobs.OFFLINE_MESSAGE
    assert item["error_code"] == "offline"
    assert item["retryable"] is True  # identifier payload retained
    assert calls == []
    traced = _trace(root, job["job_id"])
    assert traced["spans"][0]["name"] == "library_item"
    assert traced["spans"][0]["error_code"] == "offline"


def test_offline_url_item_fails_without_download(root, monkeypatch):
    monkeypatch.setenv("JOSC_OFFLINE", "1")
    calls = []
    monkeypatch.setattr(jobs, "_download", lambda url, path: calls.append(url))
    job = jobs.submit(root, "offline-url",
                      [dict(alias="x", url="https://example.org/paper.pdf")])
    jobs.run(root)
    report = jobs.status(root, job["job_id"])
    item = report["items"][0]
    assert item["error_code"] == "offline" and item["attempts"] == 1
    assert item["retryable"] is False  # url payloads are cleared on final failure
    assert calls == []


def test_dns_failure_classified_without_retry(root, monkeypatch):
    def broken(host, port, **kw):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", broken)
    job = jobs.submit(root, "dns-fail", [dict(alias="x", url="https://example.org/paper.pdf")])
    jobs.run(root)
    report = jobs.status(root, job["job_id"])
    item = report["items"][0]
    assert report["status"] == "failed" and item["attempts"] == 1
    assert item["error"] == jobs.OFFLINE_MESSAGE
    assert item["error_code"] == "network_unavailable"
    assert "example.org" not in json.dumps(report)


def test_retry_idempotency_and_flags(root, monkeypatch):
    real_resolve = acquisition.resolve

    def slow(item):
        raise RuntimeError("Provider timeout")

    monkeypatch.setattr(acquisition, "resolve", slow)
    monkeypatch.setattr(jobs.time, "sleep", lambda seconds: None)
    job = jobs.submit(root, "retry-id", [dict(alias="x", identifier="10.1234/xa-5")])
    jobs.run(root)
    report = jobs.status(root, job["job_id"])
    item = report["items"][0]
    assert report["status"] == "failed" and item["attempts"] == 3
    assert item["retryable"] is True

    retried = jobs.retry(root, job["job_id"])
    assert retried["status"] == "queued"
    assert retried["items"][0]["attempts"] == 0
    assert retried["items"][0]["error"] is None and retried["items"][0]["error_code"] is None
    assert retried["items"][0]["retryable"] is False
    again = jobs.retry(root, job["job_id"])
    assert again == retried  # second call is a no-op

    digest = hashlib.sha256(VALID_PDF).hexdigest()
    monkeypatch.setattr(acquisition, "resolve", real_resolve)

    async def lookup(identifier, sources):
        return dict(pdf_url="https://example.org/paper.pdf", is_open_access=True)

    monkeypatch.setattr(acquisition, "_lookup", lookup)
    monkeypatch.setattr(jobs, "_download", lambda url, path: path.write_bytes(VALID_PDF))
    # The provider now returns a real PDF: clear the failure by re-running
    # after retry(). The retry re-downloads from scratch.
    jobs.run(root)
    final = jobs.status(root, job["job_id"])
    assert final["status"] == "done" and final["items"][0]["result"]["pdf_sha256"] == digest
    assert jobs.retry(root, job["job_id"]) == final  # done items untouched


def test_retryable_uploads_path_item(root, tmp_path, monkeypatch):
    uploads = root / "web-uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    source = uploads / ("a" * 32 + ".pdf")
    source.write_bytes(b"not a pdf at all")
    job = jobs.submit(root, "retry-upload", [dict(alias="u.pdf", path=str(source))])
    jobs.run(root)
    report = jobs.status(root, job["job_id"])
    assert report["status"] == "failed"
    assert report["items"][0]["retryable"] is True
    assert str(source) not in json.dumps(report)

    source.unlink()
    report2 = jobs.status(root, job["job_id"])
    assert report2["items"][0]["retryable"] is False


def test_staged_download_missing_file_not_retryable(root, monkeypatch):
    downloads = []

    def fake_download(url, path):
        downloads.append(url)
        path.write_bytes(b"<html>not a pdf</html>")

    async def lookup(identifier, sources):
        return dict(pdf_url="https://example.org/paper.pdf", is_open_access=True)

    monkeypatch.setattr(acquisition, "_lookup", lookup)
    monkeypatch.setattr(jobs, "_download", fake_download)
    job = jobs.submit(root, "staged-html", [dict(alias="x", identifier="10.1234/xa-5")])
    jobs.run(root)
    report = jobs.status(root, job["job_id"])
    item = report["items"][0]
    assert report["status"] == "failed"
    assert item["error"] == "Provider gave an HTML page, not a PDF"
    assert item["error_code"] == "not_pdf"
    # The whole-batch payload was replaced by the staged form, but ingest
    # rejected it and the staged file was removed for download_sha256 items
    # whose file no longer exists: not retryable, payload cleared.
    assert item["retryable"] is False
    assert jobs.retry(root, job["job_id"])["items"][0]["attempts"] == item["attempts"]
    # R2: no staged leftover is kept after a final failure.
    leftovers = list(root.glob(".acquire-*.pdf"))
    assert leftovers == []
    # R1: the error code is stored in result as JSON, result stays None.
    assert item["result"] is None and item["error_code"] == "not_pdf"


def test_status_on_read_only_catalog(root):
    # R1: status() works when the catalog file is read-only.
    import os
    import sqlite3 as _sq
    source = root / "in.pdf"
    source.write_bytes(VALID_PDF)
    job = jobs.submit(root, "ro-status", [dict(alias="in.pdf", path=str(source))])
    jobs.run(root)
    catalog = root / "pustaka.db"
    os.chmod(catalog, 0o444)
    try:
        report = jobs.status(root, job["job_id"])
        assert report["status"] == "done"
        # No catalog schema change: no error_code column, no ALTER.
        con = _sq.connect(str(catalog))
        try:
            cols = {r[1] for r in con.execute("PRAGMA table_info(library_items)")}
        finally:
            con.close()
        assert "error_code" not in cols
    finally:
        os.chmod(catalog, 0o644)


def test_worker_most_specific_error_code_wins(root, monkeypatch):
    # R10: an inner span code (extract_failed) beats invalid_source /
    # the exception class for both the job item and enclosing spans.
    def boom(path):
        raise ValueError("PDF processing failed or exceeded sandbox limits")

    monkeypatch.setattr(ingest, "_extract", boom)
    source = root / "in.pdf"
    source.write_bytes(VALID_PDF)
    job = jobs.submit(root, "code-wins", [dict(alias="in.pdf", path=str(source))])
    jobs.run(root)
    report = jobs.status(root, job["job_id"])
    item = report["items"][0]
    assert item["status"] == "failed"
    assert item["error_code"] == "extract_failed"
    traced = _trace(root, job["job_id"])
    by_name = {s["name"]: s for s in traced["spans"]}
    assert by_name["extract_text"]["error_code"] == "extract_failed"
    assert by_name["library_item"]["error_code"] == "extract_failed"
    assert item["error_code"] not in ("ValueError", "invalid_source")


def test_worker_unknown_error_is_processing_error(root, tmp_path, monkeypatch):
    # R10: a bare unknown ValueError becomes processing_error, never a
    # class name and never invalid_source.
    def bad_resolve(item):
        raise ValueError("something odd happened")

    monkeypatch.setattr(acquisition, "resolve", bad_resolve)
    job = jobs.submit(root, "unknown-code", [dict(alias="x", identifier="10.1234/xa-5")])
    jobs.run(root)
    report = jobs.status(root, job["job_id"])
    item = report["items"][0]
    assert item["status"] == "failed"
    assert item["error_code"] == "processing_error"
    assert item["error_code"] not in ("ValueError", "invalid_source")
    traced = _trace(root, job["job_id"])
    codes = {s["error_code"] for s in traced["spans"] if s["error_code"]}
    assert "ValueError" not in codes
    assert "processing_error" in codes
