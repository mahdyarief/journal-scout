"""Queue durability and restricted HTTPS with synthetic documents and offline transports."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys

import httpx
import pytest

from josc.library import acquisition, indexing, ingest, jobs


LOCAL = {"alias": "paper", "path": "/private/data.pdf", "expected_sha256": "a" * 64}
REMOTE = {"alias": "article", "url": "https://papers.example/paper.pdf?signature=private"}
OK = {"status": "ready", "paper_key": "paper", "chunks": 2}


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.delenv("JOSC_LIBRARY_AUTO_EMBED", raising=False)
    sqlite3.connect(tmp_path / "pustaka.db").close()
    return tmp_path


def test_concurrent_replay_and_conflict(root):
    def enqueue(_):
        return jobs.submit(root, "unique", [LOCAL])["job_id"]

    with ThreadPoolExecutor(5) as pool:
        ids = set(pool.map(enqueue, range(10)))
    assert len(ids) == 1
    with pytest.raises(ValueError, match="different batch"):
        jobs.submit(root, "unique", [dict(LOCAL, expected_sha256="1" * 64)])
    with pytest.raises(ValueError):
        jobs.submit(root, "bad", [LOCAL, dict(LOCAL, url="https://example.org")])
    with closing(jobs._db(root)) as db:
        assert db.execute("SELECT COUNT(*) FROM library_jobs").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM library_items").fetchone()[0] == 1
    job_id = ids.pop()
    assert jobs.cancel(root, job_id)["status"] == "cancelled"
    jobs.run(root)
    assert jobs.status(root, job_id)["items"][0]["attempts"] == 0


def test_interruption_recovery_and_status_redaction(root, monkeypatch):
    seen = []
    job_id = jobs.submit(root, "resolve", [LOCAL, REMOTE])["job_id"]

    def stopped(base, path, *, alias, metadata):
        assert metadata["_expected_sha256"] == LOCAL["expected_sha256"]
        assert jobs.status(root, job_id)["status"] == "running"
        jobs.run(root)  # a second worker must not claim the item
        seen.append(alias)
        raise KeyboardInterrupt()

    monkeypatch.setattr(ingest, "ingest", stopped)
    with pytest.raises(KeyboardInterrupt):
        jobs.run(root)

    def resume(base, path, *, alias, metadata):
        seen.append(alias)
        return dict(OK, path=path)

    def fail_download(*args):
        raise ValueError("private details")

    monkeypatch.setattr(ingest, "ingest", resume)
    monkeypatch.setattr(jobs, "_download", fail_download)
    jobs.run(root)
    assert seen == ["paper", "paper"]
    report = jobs.status(root, job_id)
    assert report["status"] == "partial"
    assert report["counts"] == {"done": 1, "failed": 1}
    assert report["items"][0]["result"] == OK
    assert [item["attempts"] for item in report["items"]] == [2, 1]
    assert "private" not in json.dumps(report)
    assert jobs.submit(root, "resolve", [LOCAL, REMOTE]) == report
    with closing(jobs._db(root)) as db:
        assert not db.execute("SELECT 1 FROM library_items WHERE payload!=''").fetchone()


def test_retry_backoff_and_limit(root, monkeypatch):
    clock = [100]
    monkeypatch.setattr(jobs.time, "time", lambda: clock[0])
    monkeypatch.setattr(jobs.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    seen = []

    def unavailable(url, path):
        seen.append(clock[0])
        raise httpx.ConnectError("private details")

    monkeypatch.setattr(jobs, "_download", unavailable)
    job_id = jobs.submit(root, "retry", [REMOTE])["job_id"]
    jobs.run(root)
    assert seen == [100, 101, 103]
    assert jobs.status(root, job_id)["status"] == "failed"


def test_identifier_resolution_and_refresh(root, monkeypatch):
    monkeypatch.setenv("JOSC_LIBRARY_AUTO_EMBED", "1")
    calls = []
    monkeypatch.setattr(indexing, "state", lambda path: "missing" if not calls else "current")
    monkeypatch.setattr(indexing, "refresh", calls.append)
    jobs.run(root)
    assert calls == []
    monkeypatch.setattr(acquisition, "resolve", lambda item: dict(REMOTE, metadata={"year": 2026}))
    monkeypatch.setattr(jobs, "_download", lambda url, path: path.write_bytes(b"data"))

    def accept(base, pdf, *, alias, metadata):
        assert metadata["year"] == 2026 and pdf.read_bytes() == b"data"
        return OK

    monkeypatch.setattr(ingest, "ingest", accept)
    job = jobs.submit(root, "id", [dict(alias="article", identifier="arxiv:2401.12345")])
    jobs.run(root)
    jobs.run(root)
    assert jobs.status(root, job["job_id"])["items"][0]["result"] == OK
    assert calls == [root]
    assert not list(root.glob(".incoming-*"))


@pytest.mark.parametrize("url", ["file:///tmp/x", "http://example.org", "https://me@papers.example",
                                 "https://example.org:9443", "https://[::1%25eth0]/x"])
def test_reject_bad_url_before_queue(root, url):
    with pytest.raises(ValueError):
        jobs.submit(root, "bad", [dict(REMOTE, url=url)])


def _dns(monkeypatch, *destinations):
    def lookup(host, port, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (addr, port)) for addr in destinations]
    monkeypatch.setattr(socket, "getaddrinfo", lookup)


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.0.1", "10.2.3.4", "::1", "::ffff:127.0.0.1",
                                "fd12::1", "224.0.0.1", "0.0.0.0", "fe80::2"])
def test_reject_mixed_public_and_internal_answers(root, monkeypatch, ip):
    _dns(monkeypatch, "1.1.1.1", ip)
    with pytest.raises(ValueError, match="Destination"):
        jobs._download(REMOTE["url"], root / "incoming.pdf")


def _mock_client(monkeypatch, handler, client=httpx.Client):
    monkeypatch.setattr(jobs.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))


def test_pin_address_and_revalidate_redirect(root, monkeypatch):
    requests = []
    _dns(monkeypatch, "1.1.1.1")

    def redirect(request):
        requests.append(request)
        assert request.url.host == "1.1.1.1"
        assert request.headers["host"] == request.extensions["sni_hostname"] == "papers.example"
        _dns(monkeypatch, "127.0.0.1")
        return httpx.Response(302, headers={"Location": "https://cdn.example/file.pdf"})

    _mock_client(monkeypatch, redirect)
    with pytest.raises(ValueError, match="Destination"):
        jobs._download(REMOTE["url"], root / "incoming.pdf")
    assert len(requests) == 1


def test_enforce_streamed_size_without_content_length(root, monkeypatch):
    _dns(monkeypatch, "1.1.1.1")
    monkeypatch.setattr(jobs, "MAX_BYTES", 8)
    _mock_client(monkeypatch, lambda request: httpx.Response(200, stream=httpx.ByteStream(b"x" * 9)))
    with pytest.raises(ValueError, match="too large"):
        jobs._download(REMOTE["url"], root / "oversize.pdf")
    _mock_client(monkeypatch, lambda request: httpx.Response(200, stream=httpx.ByteStream(b"abc")))
    fresh = root / "new.pdf"
    jobs._download(REMOTE["url"], fresh)
    assert fresh.read_bytes() == b"abc"
    with pytest.raises(FileExistsError):
        jobs._download(REMOTE["url"], fresh)


@pytest.mark.skipif(os.name != "posix", reason="POSIX only")
def test_worker_drains_without_stdio(root, monkeypatch):
    # Simulate a wheel installed away from the CWD. -I deliberately ignores PYTHONPATH.
    import subprocess

    installed = subprocess.run([sys.executable, "-I", "-c", "import josc.library.jobs"], capture_output=True)
    if installed.returncode:
        pytest.skip("requires installed journal-scout")
    source = root / "invalid.pdf"
    source.write_bytes(b"not a PDF")
    job_id = jobs.submit(root, "worker", [dict(alias="input", path=str(source))])["job_id"]
    monkeypatch.chdir(root)
    worker = jobs.start(root)
    assert worker.wait(timeout=20) == 0
    assert jobs.status(root, job_id)["status"] == "failed"
    assert Path(source).read_bytes() == b"not a PDF"


def test_replay_after_catalog_commit_does_not_repeat_download(root, monkeypatch):
    from josc.library.schema import initialize
    with closing(jobs._db(root)) as db:
        initialize(db)
    downloads = []

    def save(url, path):
        downloads.append(url)
        path.write_bytes(b"%PDF-1.4 synthetic test")

    monkeypatch.setattr(jobs, "_download", save)
    monkeypatch.setattr(ingest, "_extract", lambda path: ("Recovered document text.\f", ""))
    register = ingest.ingest

    def stop(*args, **kwargs):
        register(*args, **kwargs)
        raise KeyboardInterrupt()

    monkeypatch.setattr(ingest, "ingest", stop)
    job_id = jobs.submit(root, "commit", [REMOTE])["job_id"]
    with pytest.raises(KeyboardInterrupt):
        jobs.run(root)
    monkeypatch.setattr(ingest, "ingest", register)
    jobs.run(root)
    report = jobs.status(root, job_id)
    assert report["status"] == "done" and report["items"][0]["result"]["duplicate"]
    assert len(downloads) == 1
    assert not list(root.glob(".acquire-*"))
    with closing(jobs._db(root)) as db:
        for table in ("papers", "paper_chunks", "chunks_fts", "library_aliases"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1


def test_refuse_catalog_symlink(root):
    file = root / "pustaka.db"
    outside = root / "other.db"
    file.rename(outside)
    file.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        jobs.submit(root, "bad", [LOCAL])
    assert outside.read_bytes() == b""
