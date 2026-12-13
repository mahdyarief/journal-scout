"""End-to-end acquisition chain on a private fixture library.

Offline boundary, stated plainly: the download and PDF extraction are faked
in-process (jobs._download / ingest._extract), so this file proves the queue,
ingest, chunking, search and evidence chain, not a real network download.
The stdio test spawns the real launcher MCP server but only exercises tool
discovery, empty search and input guards; it never triggers a real download.
Real provider downloads live in the opt-in scripts/test_provider_live.py.
No test here writes outside its tmp_path fixture root.
"""
import asyncio
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

import anyio

import pytest

from josc.library import acquisition, cli, ingest, jobs
from josc.library.bridge import Library

DOI = "10.1234/xa-5"
BODY = ("Fraud detection in hospitals with quokkaforestzebra method. "
        "Dewi Sari 2026. DOI 10.1234/xa-5. Records from hospitals improved.\f"
        "Second page about quokkaforestzebra results in hospitals.\f")
META = {"title": "Fraud detection in hospitals", "authors": ["Dewi Sari"],
        "year": 2026, "doi": DOI}
KEY = "sari2026fraud"
REAL_EXTRACT = ingest._extract  # captured before fixtures fake it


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


VALID_PDF = pdf_bytes(BODY.split("\f")[0])


def counts(root):
    uri = (Path(root) / "pustaka.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        return {t: (db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                    if t in tables else 0)
                for t in ("papers", "paper_chunks", "chunks_fts", "paper_teks",
                          "files", "library_aliases", "library_jobs", "library_items")}


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.delenv("JOSC_LIBRARY_AUTO_EMBED", raising=False)
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("JOSC_LIBRARY_RESEARCH_DB", raising=False)
    lib = tmp_path / "lib"
    cli.init(lib)
    monkeypatch.setattr(jobs, "start", lambda root: None)
    monkeypatch.setattr(jobs, "_download", lambda url, path: path.write_bytes(VALID_PDF))
    monkeypatch.setattr(ingest, "_extract", lambda path: (BODY, ""))
    return lib


@pytest.fixture
def library(root, monkeypatch):
    async def lookup(identifier, sources):
        return dict(doi=identifier, title=META["title"], authors=META["authors"],
                    year=META["year"], pdf_url="https://example.org/paper.pdf",
                    is_open_access=True)

    monkeypatch.setattr(acquisition, "_lookup", lookup)
    lib = Library(root, [], write=True, auto=True)
    asyncio.run(lib.tools())
    return lib


def call(lib, name, **args):
    return asyncio.run(lib.call(name, args)).structuredContent


def test_mcp_get_pdf_to_evidence_and_verified_quotes(root, library):
    job = call(library, "get_pdf", identifier=DOI, request_id="e2e-1")["job_id"]
    jobs.run(root)
    status = call(library, "library_job_status", job_id=job)
    assert status["counts"] == {"done": 1}
    result = status["items"][0]["result"]
    assert result["paper_key"] == KEY and result["status"] == "ready"
    assert result["metadata_pending"] is False and result["duplicate"] is False
    assert result["chunks"] >= 1
    stored = root / "paper" / (KEY + ".pdf")
    digest = hashlib.sha256(stored.read_bytes()).hexdigest()
    assert digest == result["pdf_sha256"] == hashlib.sha256(VALID_PDF).hexdigest()
    assert status["dense_index"] in ("missing", "stale", "invalid", "current")

    before = counts(root)
    hits = call(library, "library_search_papers", query="quokkaforestzebra",
                mode="bm25")["results"]
    assert [h["paper_key"] for h in hits] == [KEY]
    evidence = call(library, "library_get_evidence", query="quokkaforestzebra",
                    mode="bm25")["results"]
    assert [e["paper_key"] for e in evidence] == [KEY]
    assert counts(root) == before  # search and evidence write nothing

    paper = call(library, "library_get_paper", key=KEY)
    assert paper["status"] == "ready" and paper["metadata_pending"] is False
    assert paper["text_verified"] is True
    quote = "Dewi Sari 2026. DOI 10.1234/xa-5."
    verified = call(library, "library_verify_quote", key=KEY, quote=quote)
    assert verified["verified"] is True
    assert verified["source"]["pdf_sha256"] == digest
    wrong = call(library, "library_verify_quote", key=KEY,
                 quote="a sentence that never appears anywhere xyz")
    assert wrong["verified"] is False

    page = call(library, "library_get_fulltext", key=KEY, page=1)
    assert page["page_count"] == 2 and "quokkaforestzebra" in page["text"]


def test_request_id_replay_conflict_and_identical_reimport(root, library):
    first = call(library, "get_pdf", identifier=DOI, request_id="e2e-2")
    jobs.run(root)
    replay = call(library, "get_pdf", identifier=DOI, request_id="e2e-2")
    assert replay["job_id"] == first["job_id"]
    before = counts(root)

    with pytest.raises(Exception):
        call(library, "get_pdf", identifier="10.9999/other", request_id="e2e-2")
    with pytest.raises(ValueError, match="different batch"):
        jobs.submit(root, "e2e-2", [dict(alias="10.9999_other", identifier="10.9999/other")])

    second = call(library, "get_pdf", identifier=DOI, request_id="e2e-2b")["job_id"]
    assert second != first["job_id"]
    jobs.run(root)
    result = jobs.status(root, second)["items"][0]["result"]
    assert result["duplicate"] is True and result["paper_key"] == KEY
    after = counts(root)
    assert after["papers"] == before["papers"] == 1
    assert after["paper_chunks"] == before["paper_chunks"]
    assert after["chunks_fts"] == before["chunks_fts"]
    assert after["library_aliases"] == before["library_aliases"]
    assert after["library_jobs"] == before["library_jobs"] + 1


def test_arxiv_only_identity_stays_metadata_pending(root, library):
    job = call(library, "get_pdf", identifier="arXiv:2401.00001",
               request_id="e2e-arxiv")["job_id"]
    jobs.run(root)
    result = jobs.status(root, job)["items"][0]["result"]
    assert result["status"] == "ready" and result["metadata_pending"] is True
    uri = (root / "pustaka.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        raw_bib, doi = db.execute("SELECT raw_bib,doi FROM papers WHERE key=?",
                                  (result["paper_key"],)).fetchone()
    assert raw_bib == "" and doi is None


def test_cancel_queued_items_never_register(root, tmp_path):
    source = tmp_path / "input.pdf"
    source.write_bytes(VALID_PDF)
    job = jobs.submit(root, "e2e-cancel",
                      [dict(alias="a.pdf", path=str(source)),
                       dict(alias="b.pdf", path=str(source))])["job_id"]
    cancelled = jobs.cancel(root, job)
    assert cancelled["status"] == "cancelled"
    jobs.run(root)
    report = jobs.status(root, job)
    assert report["counts"] == {"cancelled": 2}
    assert [i["attempts"] for i in report["items"]] == [0, 0]
    assert counts(root)["papers"] == 0


def test_restart_after_commit_before_status_update_deduplicates(root, tmp_path,
                                                                monkeypatch):
    source = tmp_path / "input.pdf"
    source.write_bytes(VALID_PDF)
    real = ingest.ingest

    def stop_after_commit(base, path, *, alias, metadata):
        real(base, path, alias=alias, metadata=metadata)
        raise KeyboardInterrupt

    monkeypatch.setattr(ingest, "ingest", stop_after_commit)
    job = jobs.submit(root, "e2e-restart",
                      [dict(alias="input.pdf", path=str(source))])["job_id"]
    with pytest.raises(KeyboardInterrupt):
        jobs.run(root)
    before = counts(root)
    monkeypatch.setattr(ingest, "ingest", real)
    jobs.run(root)
    report = jobs.status(root, job)
    item = report["items"][0]
    assert report["status"] == "done" and item["attempts"] == 2
    assert item["result"]["duplicate"] is True
    after = counts(root)
    assert after["papers"] == before["papers"] == 1
    assert after["paper_chunks"] == before["paper_chunks"]
    assert after["library_aliases"] == before["library_aliases"]


def test_corrupt_pdf_real_extractor_rejected(root, tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "_extract", REAL_EXTRACT)

    source = tmp_path / "bad2.pdf"
    source.write_bytes(b"%PDF-1.4\ninvalid")
    job = jobs.submit(root, "e2e-corrupt2", [dict(alias="bad2.pdf", path=str(source))])["job_id"]
    jobs.run(root)
    report = jobs.status(root, job)
    assert report["status"] == "failed"
    assert counts(root)["papers"] == 0
    assert not list((root / "paper").glob("*.pdf"))
    assert not list(root.glob(".acquire-*"))


def test_ocr_only_pdf_registers_without_text_or_chunks(root, tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "_extract", lambda path: ("   \f", ""))
    source = tmp_path / "scan.pdf"
    source.write_bytes(VALID_PDF)
    job = jobs.submit(root, "e2e-ocr", [dict(alias="scan.pdf", path=str(source))])["job_id"]
    jobs.run(root)
    result = jobs.status(root, job)["items"][0]["result"]
    assert result["status"] == "needs_ocr"
    assert result["chunks"] == 0 and result["metadata_pending"] is True
    totals = counts(root)
    assert totals["papers"] == 1 and totals["files"] == 1
    assert totals["paper_teks"] == 0 and totals["paper_chunks"] == 0


def test_download_failure_is_redacted_and_registers_nothing(root, monkeypatch):
    def refuse(url, path):
        raise ValueError("Download refused for secret-signature-url")

    monkeypatch.setattr(jobs, "_download", refuse)

    async def lookup(identifier, sources):
        return dict(pdf_url="https://example.org/paper.pdf?signature=private-stuff",
                    is_open_access=True)

    monkeypatch.setattr(acquisition, "_lookup", lookup)
    job = jobs.submit(root, "e2e-dlfail",
                      [dict(alias="x", identifier=DOI)])["job_id"]
    jobs.run(root)
    report = jobs.status(root, job)
    assert report["status"] == "failed"
    assert "private" not in json.dumps(report)
    assert counts(root)["papers"] == 0
    assert not list(root.glob(".acquire-*"))


def test_provider_timeout_retries_then_fails_without_registration(root, monkeypatch):
    def slow(item):
        raise RuntimeError("Provider timeout")

    monkeypatch.setattr(acquisition, "resolve", slow)
    job = jobs.submit(root, "e2e-slow", [dict(alias="x", identifier=DOI)])["job_id"]
    jobs.run(root)
    report = jobs.status(root, job)
    assert report["status"] == "failed"
    assert report["items"][0]["attempts"] == 3
    assert counts(root)["papers"] == 0


def test_input_without_doi_or_arxiv_is_rejected(root, library):
    with pytest.raises(Exception):
        call(library, "get_pdf", identifier="hello world", request_id="e2e-nodoi")
    job = jobs.submit(root, "e2e-nodoi2",
                      [dict(alias="x", identifier="hello world")])["job_id"]
    jobs.run(root)
    assert jobs.status(root, job)["status"] == "failed"
    assert counts(root)["papers"] == 0
    # The MCP server surface is still alive after the rejected calls.
    assert call(library, "library_search_papers", query="quokkaforestzebra",
                mode="bm25")["results"] == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX launcher only")
async def test_stdio_launcher_surface_without_download(root, tmp_path):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    repo = Path(__file__).resolve().parents[1]
    launcher = Path(sys.executable).with_name("journal-scout")
    if not launcher.exists():
        pytest.fail("journal-scout launcher missing from the test environment")
    env = {k: v for k, v in os.environ.items()
           if k not in ("JOSC_LIBRARY_ROOT", "JOSC_LIBRARY_RESEARCH_DB", "JOSC_TRANSPORT")}
    env.update({
        "JOSC_LIBRARY_ROOT": str(root),
        "JOSC_LIBRARY_WRITE": "1",
        "JOSC_LIBRARY_AUTO_REGISTER": "1",
        "JOSC_LIBRARY_AUTO_EMBED": "0",
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    })
    params = StdioServerParameters(command=str(launcher), args=[], env=env,
                                   cwd=str(repo))
    before = counts(root)
    with anyio.fail_after(60):
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = {t.name for t in (await session.list_tools()).tools}
                assert {"get_pdf", "library_acquire", "library_job_status",
                        "library_cancel_job", "library_search_papers",
                        "library_get_evidence", "library_verify_quote",
                        "library_get_paper", "search_unified"} <= tools
                empty = await session.call_tool(
                    "library_search_papers",
                    {"query": "quokkaforestzebra", "mode": "bm25"})
                assert empty.isError is False
                assert empty.structuredContent["results"] == []
                bad = await session.call_tool(
                    "get_pdf", {"identifier": "hello world", "request_id": "stdio-bad"})
                assert bad.isError is True
                unknown = await session.call_tool(
                    "library_job_status", {"job_id": "0" * 32})
                assert unknown.isError is True
    after = counts(root)
    assert after["papers"] == before["papers"] == 0
    assert after["paper_chunks"] == before["paper_chunks"]
    assert after["library_jobs"] == before["library_jobs"]


def test_provider_html_pdf_url_fails_with_distinct_error(root, monkeypatch):
    """Provider returns a landing page as pdf_url: job must say so, distinctly."""
    async def lookup(identifier, sources):
        return dict(pdf_url="https://example.org/abstract.html", is_open_access=True)

    monkeypatch.setattr(acquisition, "_lookup", lookup)
    job = jobs.submit(root, "e2e-html-url", [dict(alias="x", identifier=DOI)])["job_id"]
    jobs.run(root)
    report = jobs.status(root, job)
    assert report["status"] == "failed"
    assert report["items"][0]["error"] == "Provider gave an HTML page, not a PDF"
    assert "example.org" not in json.dumps(report)
    assert counts(root)["papers"] == 0


def test_downloaded_html_body_fails_with_distinct_error(root, monkeypatch):
    """Downloaded bytes are HTML (no .html suffix): signature check classifies."""
    def fake_download(url, path):
        path.write_bytes(b"<html><head><title>landing</title></head><body>not pdf</body></html>")

    monkeypatch.setattr(jobs, "_download", fake_download)

    async def lookup(identifier, sources):
        return dict(pdf_url="https://example.org/paper", is_open_access=True)

    monkeypatch.setattr(acquisition, "_lookup", lookup)
    job = jobs.submit(root, "e2e-html-body", [dict(alias="x", identifier=DOI)])["job_id"]
    jobs.run(root)
    report = jobs.status(root, job)
    assert report["status"] == "failed"
    assert report["items"][0]["error"] == "Provider gave an HTML page, not a PDF"
    assert counts(root)["papers"] == 0
    assert not list(root.glob(".acquire-*"))
