import asyncio
from argparse import Namespace

import pytest

from josc.library import acquisition, cli, ingest, jobs
from josc.library.bridge import Library


def test_download_to_search(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    cli.init(root)
    monkeypatch.delenv("JOSC_LIBRARY_AUTO_EMBED", raising=False)
    monkeypatch.setattr(jobs, "start", lambda root: None)
    monkeypatch.setattr(jobs, "_download", lambda url, path: path.write_bytes(b"%PDF-1.4"))
    monkeypatch.setattr(ingest, "_extract", lambda path: ("Study of quokkas in forests.\f", ""))

    async def lookup(identifier, sources):
        return dict(doi=identifier, title="Forest study", authors=["Dewi Sari"], year=2026,
                    pdf_url="https://example.org/test.pdf", is_open_access=True)

    monkeypatch.setattr(acquisition, "_lookup", lookup)
    lib = Library(root, [], write=True, auto=True)
    asyncio.run(lib.tools())

    def call(name, **args):
        return asyncio.run(lib.call(name, args)).structuredContent

    download = dict(identifier="10.1111/abc", request_id="download-test")
    job = call("get_pdf", **download)["job_id"]
    jobs.run(root)
    assert call("get_pdf", **download)["job_id"] == job
    status = call("library_job_status", job_id=job)
    assert status["counts"] == {"done": 1}
    assert status["items"][0]["result"]["chunks"] == 1
    assert call("search_unified", query="quokkas")["local"]
    reader = Library(root, [])
    asyncio.run(reader.tools())
    assert not {"get_pdf", "library_acquire", "library_cancel_job"}.intersection(reader.names)
    with pytest.raises(ValueError):
        Library(root, [], auto=True)


def test_preview_pins_inputs(tmp_path):
    root = tmp_path / "lib"
    cli.init(root)
    folder = tmp_path / "source"
    folder.mkdir()
    for name in ("a.pdf", "b.PDF"):
        (folder / name).write_bytes(b"%PDF-1.4")
    (folder / "orphan.txt").touch()
    report, _ = cli.preview(root, folder)
    assert report["unique_pdfs"] == 1 and report["missing_pdf"] == ["orphan.txt"]
    (folder / "a.pdf").write_bytes(b"%PDF-1.5")
    with pytest.raises(ValueError, match="Input changed"):
        cli.register(root, Namespace(folder=folder, apply=report["request_id"], wait=True))


def test_recover_page_boundaries(monkeypatch):
    def poppler(path, tool, args, cap):
        if tool == "pdfinfo":
            return "Pages: 2"
        if "-f" not in args:
            return "a\fb\fc\0d\f"
        return "a\fb\f" if args[1] == "1" else "c\0d\f"

    monkeypatch.setattr(ingest, "_poppler", poppler)
    assert ingest._extract(None)[0] == "a b\fc d\f"
