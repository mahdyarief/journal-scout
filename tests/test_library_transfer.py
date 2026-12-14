"""Phase 2: trusted-client transfer CLI with MockTransport, no network."""
import base64
import hashlib
import json
import os
import stat

import httpx
import pytest

from josc.library import acquisition, cli, jobs

PDF_BYTES = b"%PDF-1.4\n% fake transfer body for tests\n%%EOF\n"
SHA = hashlib.sha256(PDF_BYTES).hexdigest()
SERVER = "http://127.0.0.1:8793"


def _password_file(tmp_path, mode=0o600, text="test-password-123\n"):
    path = tmp_path / "pw.txt"
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)
    return path


def _run_cli(monkeypatch, capsys, argv):
    monkeypatch.setattr("sys.argv", ["josc-library"] + argv)
    code = cli.main()
    out = capsys.readouterr()
    return code, out.out, out.err


def _mock_client_factory(handler):
    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def factory(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_client(transport=transport, trust_env=False)

    return factory


def test_transfer_success_idempotent_request_id(tmp_path, monkeypatch, capsys):
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path == "/api/library/uploads":
            assert request.headers.get("x-library-request") == "1"
            assert request.headers.get("content-type") == "application/pdf"
            assert request.headers.get("x-filename")
            auth = request.headers.get("authorization", "")
            assert auth.startswith("Basic ")
            decoded = base64.b64decode(auth.split(" ", 1)[1]).decode()
            assert decoded == "owner:test-password-123"
            trace = request.headers.get("x-trace-id", "")
            assert len(trace) == 32
            return httpx.Response(201, json={"upload_id": "up-123"})
        if request.url.path == "/api/library/jobs":
            body = json.loads(request.content.decode())
            assert body["request_id"] == "transfer-" + SHA[:32]
            assert body["upload_ids"] == ["up-123"]
            return httpx.Response(202, json={"job_id": "job-42", "status": "queued"})
        return httpx.Response(404, json={})

    monkeypatch.setattr(cli.httpx, "Client", _mock_client_factory(handler))
    pw = _password_file(tmp_path)
    code, out, err = _run_cli(monkeypatch, capsys, [
        "transfer", "10.1234/transfer-test", "--server", SERVER,
        "--password-file", str(pw)])
    # Identifier path downloads via jobs._download; stub it to write the PDF.
    # (Patched below in the retry of this flow if the stub was missing.)
    assert code == 0, err
    payload = json.loads(out)
    assert payload["job_id"] == "job-42"
    assert payload["status"] == "queued"
    assert len(payload["trace_id"]) == 32
    assert "test-password-123" not in out
    assert len(calls) == 2
    first_request_id = json.loads(calls[1].content.decode())["request_id"]
    # Second run: same deterministic request_id (idempotent transfer).
    calls.clear()
    code, out, err = _run_cli(monkeypatch, capsys, [
        "transfer", "10.1234/transfer-test", "--server", SERVER,
        "--password-file", str(pw)])
    assert code == 0, err
    second_request_id = json.loads(calls[1].content.decode())["request_id"]
    assert first_request_id == second_request_id == "transfer-" + SHA[:32]


@pytest.fixture(autouse=True)
def _stub_download(monkeypatch):
    def fake_download(url, dest):
        dest.write_bytes(PDF_BYTES)

    monkeypatch.setattr(jobs, "_download", fake_download)
    monkeypatch.setattr(acquisition, "resolve",
                        lambda item: {"url": "https://example.org/paper.pdf",
                                      "alias": item.get("alias", ""), "metadata": {}})


def test_transfer_file_success(tmp_path, monkeypatch, capsys):
    seen = {}

    def handler(request):
        if request.url.path == "/api/library/uploads":
            seen["filename"] = request.headers.get("x-filename")
            assert request.content == PDF_BYTES
            return httpx.Response(201, json={"upload_id": "up-file"})
        body = json.loads(request.content.decode())
        seen["request_id"] = body["request_id"]
        return httpx.Response(202, json={"job_id": "job-file", "status": "queued"})

    monkeypatch.setattr(cli.httpx, "Client", _mock_client_factory(handler))
    pdf = tmp_path / "my paper.pdf"
    pdf.write_bytes(PDF_BYTES)
    pw = _password_file(tmp_path)
    code, out, err = _run_cli(monkeypatch, capsys, [
        "transfer", "--file", str(pdf), "--server", SERVER,
        "--password-file", str(pw), "--user", "alice"])
    assert code == 0, err
    assert json.loads(out)["job_id"] == "job-file"
    assert seen["request_id"] == "transfer-" + SHA[:32]
    assert seen["filename"] == "my-paper.pdf"


def test_transfer_refuses_non_loopback_http(tmp_path, monkeypatch, capsys):
    called = []

    def handler(request):
        called.append(request)
        return httpx.Response(201, json={"upload_id": "x"})

    monkeypatch.setattr(cli.httpx, "Client", _mock_client_factory(handler))
    pw = _password_file(tmp_path)
    code, out, err = _run_cli(monkeypatch, capsys, [
        "transfer", "10.1234/x", "--server", "http://example.com:8793",
        "--password-file", str(pw)])
    assert code != 0
    assert "loopback" in err
    assert called == []


def test_transfer_refuses_readable_password_file(tmp_path, monkeypatch, capsys):
    called = []

    def handler(request):
        called.append(request)
        return httpx.Response(201, json={"upload_id": "x"})

    monkeypatch.setattr(cli.httpx, "Client", _mock_client_factory(handler))
    pw = _password_file(tmp_path, mode=0o644)
    code, out, err = _run_cli(monkeypatch, capsys, [
        "transfer", "10.1234/x", "--server", SERVER,
        "--password-file", str(pw)])
    assert code != 0
    assert "readable" in err or "permission" in err.lower()
    assert "test-password-123" not in err
    assert called == []
    # Mode sanity: fixture really is group/world readable.
    assert stat.S_IMODE(pw.stat().st_mode) & 0o077


@pytest.mark.parametrize("status,needle", [(401, "401"), (415, "415")])
def test_transfer_server_error_statuses(tmp_path, monkeypatch, capsys, status, needle):
    def handler(request):
        return httpx.Response(status, json={"code": "nope"})

    monkeypatch.setattr(cli.httpx, "Client", _mock_client_factory(handler))
    pw = _password_file(tmp_path)
    code, out, err = _run_cli(monkeypatch, capsys, [
        "transfer", "10.1234/x", "--server", SERVER,
        "--password-file", str(pw)])
    assert code != 0
    assert needle in err
    assert "test-password-123" not in err


def test_transfer_html_landing_page_refused(tmp_path, monkeypatch, capsys):
    called = []

    def handler(request):
        called.append(request)
        return httpx.Response(201, json={"upload_id": "x"})

    monkeypatch.setattr(cli.httpx, "Client", _mock_client_factory(handler))
    monkeypatch.setattr(acquisition, "resolve",
                        lambda item: {"url": "https://example.org/landing",
                                      "alias": item.get("alias", ""), "metadata": {}})

    def html_download(url, dest):
        dest.write_bytes(b"<html><body>landing page</body></html>")

    monkeypatch.setattr(jobs, "_download", html_download)
    pw = _password_file(tmp_path)
    code, out, err = _run_cli(monkeypatch, capsys, [
        "transfer", "10.1234/html-test", "--server", SERVER,
        "--password-file", str(pw)])
    assert code != 0
    assert "PDF" in err or "HTML" in err
    assert called == [], "HTML page must never be uploaded"


def test_transfer_file_twice_against_real_app(tmp_path, monkeypatch, capsys):
    # R11: real Starlette app (TestClient-backed httpx transport). The
    # second run gets 409 on job creation (new upload_id, same
    # request_id) and must report already_transferred with exit 0.
    from starlette.testclient import TestClient

    from josc.api.app import app
    from josc.library import ingest as _ingest
    from josc.library import jobs as _jobs

    web_root = tmp_path / "lib"
    cli.init(web_root)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(web_root))
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "1")
    monkeypatch.delenv("JOSC_ACTIVITY_DB", raising=False)
    monkeypatch.delenv("JOSC_OFFLINE", raising=False)
    monkeypatch.setattr(_ingest, "_extract", lambda path: ("body text\f", ""))
    monkeypatch.setattr(_jobs, "start", lambda root: None)

    tc = TestClient(app, base_url=SERVER, raise_server_exceptions=False)

    class _Transport(httpx.BaseTransport):
        def handle_request(self, request):
            resp = tc.request(request.method, str(request.url),
                              content=request.content,
                              headers=dict(request.headers))
            return httpx.Response(resp.status_code, headers=resp.headers,
                                  content=resp.content, request=request)

    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(PDF_BYTES)
    pw = _password_file(tmp_path)

    first = cli.transfer(file=pdf, server=SERVER, password_file=pw,
                         transport=_Transport())
    assert first["status"] in ("queued", "running")
    assert first["job_id"]

    second = cli.transfer(file=pdf, server=SERVER, password_file=pw,
                          transport=_Transport())
    assert second == {
        "job_id": None,
        "status": "already_transferred",
        "trace_id": second["trace_id"],
        "note": "Already transferred. Check the Activity page or retry there.",
    }
    assert len(second["trace_id"]) == 32

    # Exactly one job exists for the file hash request_id.
    status = _jobs.status(web_root, first["job_id"])
    assert status["job_id"] == first["job_id"]

    # CLI exits 0 for the already-transferred shape. Patch the Client
    # class itself so transfer()'s transport=None path uses it.
    real_client = httpx.Client
    transport = _Transport()

    def _factory(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_client(transport=transport, trust_env=False)

    monkeypatch.setattr(cli.httpx, "Client", _factory)
    code, out, _err = _run_cli(monkeypatch, capsys, [
        "transfer", "--file", str(pdf), "--server", SERVER,
        "--password-file", str(pw)])
    assert code == 0
    payload = json.loads(out)
    assert payload["status"] == "already_transferred"
    assert payload["job_id"] is None
