"""Wave 10 W1: project workflow API + MCP tools over a synthetic root."""
import asyncio
from contextlib import closing
import sqlite3

import pytest
from starlette.testclient import TestClient

from josc.api.app import app
from josc.library import cli, ingest, workflow
from josc.library.bridge import Library

MUT = {"X-Library-Request": "1"}
TAG = "wave10w1synth"
BODY = (
    f"{TAG} hospital records improved with the synthetic method. "
    "We used a randomized design in synthetic clinics. "
    "Our dataset consists of 304 synthetic records. "
    "The results showed better performance in synthetic clinics. "
    "This study has several limitations, including missing synthetic records. "
    f"DOI 10.9999/{TAG}1.\fSecond page about {TAG} follow-up results.\f"
)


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


@pytest.fixture
def web_root(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    cli.init(root)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(root))
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "1")
    monkeypatch.delenv("JOSC_LIBRARY_ROOT", raising=False)
    monkeypatch.delenv("JOSC_LIBRARY_WRITE", raising=False)
    monkeypatch.setattr(ingest, "_extract", lambda path: (BODY, ""))
    return root


@pytest.fixture
def client():
    with TestClient(app, base_url="http://127.0.0.1:8794",
                    raise_server_exceptions=False) as c:
        yield c


def _seed(root, name="a.pdf"):
    src = root.parent / name
    src.write_bytes(_pdf_bytes(name))
    return ingest.ingest(root, src, alias=name, metadata={
        "title": f"Alpha {TAG} study", "authors": ["Dewi Sari"], "year": 2026,
        "doi": f"10.9999/{TAG}1", "venue": "", })["paper_key"]


def _act(client, body):
    return client.post("/api/library/projects", headers=MUT, json=body)


def _setup_project(client, root):
    key = _seed(root)
    assert _act(client, {"action": "create", "project": "p1"}).json() == {"ok": True}
    assert _act(client, {"action": "add", "project": "p1", "key": key}).json() == {"ok": True}
    assert _act(client, {"action": "mark", "project": "p1", "key": key,
                         "status": "read", "decision": "included"}).json() == {"ok": True}
    return key


def test_projects_list_items_and_actions(client, web_root):
    key = _setup_project(client, web_root)
    r = client.get("/api/library/projects")
    assert r.status_code == 200 and r.json()["items"] == [{"name": "p1", "count": 1}]
    assert r.headers.get("cache-control") == "no-store"
    r = client.get("/api/library/projects", params={"project": "p1"})
    assert r.json()["items"] == [{"key": key, "title": f"Alpha {TAG} study",
                                  "status": "read", "decision": "included",
                                  "pdf_state": "current"}]
    assert client.get("/api/library/projects", params={"project": "nope"}).status_code == 404
    assert _act(client, {"action": "add", "project": "p1", "key": "missing"}).status_code == 404
    assert _act(client, {"action": "mark", "project": "p1", "key": key,
                         "status": "sleeping"}).status_code == 400
    assert "sleeping" not in _act(client, {"action": "mark", "project": "p1", "key": key,
                                           "status": "sleeping"}).text
    assert client.post("/api/library/projects",
                       json={"action": "create", "project": "x"}).status_code == 403
    assert str(web_root) not in client.get("/api/library/projects").text


def test_matrix_bib_requires_verified_and_strips_local_file(client, web_root):
    key = _setup_project(client, web_root)
    r = client.get("/api/library/projects/matrix", params={"project": "p1", "format": "json"})
    assert r.status_code == 200
    body = r.json()
    assert [row["paper_key"] for row in body["rows"]] == [key]
    for span in body["rows"][0].values():
        if isinstance(span, dict):
            assert "pdf" not in span  # stored source path never shared
    assert str(web_root) not in r.text
    r = client.get("/api/library/projects/matrix", params={"project": "p1", "format": "bib"})
    assert r.status_code >= 400  # unverified paper: refused
    current = client.get(f"/api/library/papers/{key}/metadata").json()
    assert client.post(f"/api/library/papers/{key}/metadata", headers=MUT,
                       json={**current, "verified": True, "apply": True}).status_code == 200
    r = client.get("/api/library/projects/matrix", params={"project": "p1", "format": "bib"})
    assert r.status_code == 200, r.text
    content = r.json()["content"]
    assert f"file = {{paper/{key}.pdf}}" not in content and "file =" not in content
    assert "paper/" not in content and str(web_root) not in r.text
    with closing(sqlite3.connect(web_root / "pustaka.db")) as con:
        raw = con.execute("SELECT raw_bib FROM papers WHERE key=?", (key,)).fetchone()[0]
    assert raw  # catalog untouched by the export sanitizer


def test_verify_quote_unmatched_without_page_is_null(client, web_root):
    key = _seed(web_root)
    present = {"key": key, "quote": "We used a randomized design in synthetic clinics."}
    r = client.post("/api/library/projects/verify", headers=MUT, json=present)
    assert r.status_code == 200
    assert r.json() == {"matched": True, "page": 1, "page_end": 1, "quote": present["quote"]}
    r = client.post("/api/library/projects/verify", headers=MUT,
                    json={**present, "quote": "a quote that never appears"})
    assert r.json() == {"matched": False, "page": None, "page_end": None,
                        "quote": "a quote that never appears"}
    # multi-page span: page is the start page (int), page_end the last page
    multi = workflow.verify_quote(web_root, key,
                                  "records. DOI 10.9999/wave10w1synth1.\fSecond page", None)
    assert multi["matched"] is True and multi["page"] == 1 and multi["page_end"] == 2


def test_mcp_project_tools_write_only_and_explicit_research_db(client, web_root, tmp_path):
    key = _setup_project(client, web_root)
    write_lib = Library(web_root, [], write=True)
    asyncio.run(write_lib.tools())
    assert "library_project" in write_lib.names
    assert "library_project_matrix" in write_lib.names
    assert "library_candidate_add" in write_lib.names
    assert "library_metadata_preview" in write_lib.names
    assert "library_metadata_get" in write_lib.names
    assert "library_metadata_apply" in write_lib.names
    listed = asyncio.run(write_lib.call("library_project", {"action": "list"}))
    assert any(i["name"] == "p1" for i in listed.structuredContent["items"])
    matrix = asyncio.run(write_lib.call(
        "library_project_matrix", {"project_name": "p1", "fmt": "json"}))
    assert [r["paper_key"] for r in matrix.structuredContent["rows"]] == [key]
    ro_lib = Library(web_root, [])
    asyncio.run(ro_lib.tools())
    assert "library_project" not in ro_lib.names
    assert "library_metadata_preview" not in ro_lib.names
    assert "library_metadata_get" not in ro_lib.names
    assert "library_verify_quote" in ro_lib.names
    # explicit research_db must not silently fall back to root/research.db
    other = tmp_path / "other.db"
    workflow.apply_action(web_root, "create", project="other", research_db=other)
    assert other.is_file()
    names = {i["name"] for i in workflow.list_projects(web_root, other)}
    assert names == {"other"}
    assert {i["name"] for i in workflow.list_projects(web_root)} == {"p1"}


def test_mcp_metadata_get_preview_apply_and_stale(client, web_root):
    key = _seed(web_root)
    write_lib = Library(web_root, [], write=True)
    asyncio.run(write_lib.tools())

    def call(name, args):
        return asyncio.run(write_lib.call(name, args)).structuredContent

    current = call("library_metadata_get", {"key": key})
    assert current["key"] if "key" in current else True
    assert current["revision"] and current["title"] == f"Alpha {TAG} study"
    preview = call("library_metadata_preview", {"key": key, "fields": {}})
    assert preview == current
    # apply without a caller-supplied revision is refused (like HTTP)
    with pytest.raises(Exception):
        call("library_metadata_apply", {"key": key, "fields": {"title": "No revision"}})
    assert call("library_metadata_get", {"key": key})["title"] == current["title"]
    preview = call("library_metadata_preview",
                   {"key": key, "fields": {"title": "Renamed study",
                                             "revision": current["revision"]}})
    assert preview["title"] == "Renamed study" and preview["revision"] != current["revision"]
    assert call("library_metadata_get", {"key": key})["title"] == current["title"]
    applied = call("library_metadata_apply",
                   {"key": key, "fields": {"title": "Renamed study",
                                             "revision": current["revision"]}})
    assert applied["title"] == "Renamed study"
    assert call("library_metadata_get", {"key": key})["title"] == "Renamed study"
    # stale revision is refused, with no partial write
    with pytest.raises(Exception):
        call("library_metadata_apply",
             {"key": key, "fields": {"title": "Stale title",
                                       "revision": current["revision"]}})
    assert call("library_metadata_get", {"key": key})["title"] == "Renamed study"


@pytest.mark.parametrize("private", [
    'file={/private/inline.pdf},PDF="secret.pdf",FilePath={other.pdf}',
    'file={/private/{nested}/\nrecord.pdf},\npdf="secret\ncopy.pdf",filepath={other.pdf}',
])
def test_bibtex_public_fields_only_web_and_mcp(client, web_root, private):
    key = _setup_project(client, web_root)
    raw = f"@article{{{key}, title={{Public {{Study}}}}, {private},year=2025}}"
    with closing(sqlite3.connect(web_root / "pustaka.db")) as con, con:
        con.execute("UPDATE papers SET terverifikasi=1, raw_bib=? WHERE key=?", (raw, key))
    web = client.get("/api/library/projects/matrix", params={"project": "p1", "format": "bib"})
    assert web.status_code == 200
    lib = Library(web_root, [], write=True)
    asyncio.run(lib.tools())
    result = asyncio.run(lib.call("library_project_matrix", {"project_name": "p1", "fmt": "bib"}))
    expected = f"@article{{{key}, title={{Public {{Study}}}}, year=2025}}"
    assert web.json()["content"].strip() == result.structuredContent["content"].strip() == expected
    with closing(sqlite3.connect(web_root / "pustaka.db")) as con:
        assert con.execute("SELECT raw_bib FROM papers WHERE key=?", (key,)).fetchone()[0] == raw


def test_changed_version_requires_exact_confirmation_and_keeps_notes(client, web_root):
    from josc.library.research_store import ResearchStore
    key = _setup_project(client, web_root)
    with closing(sqlite3.connect(web_root / "pustaka.db")) as catalog, catalog:
        with ResearchStore(web_root / "research.db") as store:
            store.note("p1", key, "First edition", catalog)
        old = catalog.execute("SELECT sha256 FROM papers WHERE key=?", (key,)).fetchone()[0]
        catalog.execute("UPDATE papers SET sha256=? WHERE key=?", ("b" * 64, key))
    target = {"project": "p1", "key": key}
    for action in ("remove", "add"):
        assert _act(client, dict(target, action=action)).status_code == 200
    item = workflow.project_items(web_root, "p1")[0]
    assert item["pdf_state"] == "changed" and item["current_pdf_sha256"] == "b" * 64
    assert workflow.matrix(web_root, "p1", "json")["rows"] == []
    confirm = dict(target, action="confirm_version")
    assert _act(client, confirm).status_code == 400
    assert _act(client, dict(confirm, expected_pdf_sha256=old)).status_code == 400
    assert workflow.project_items(web_root, "p1")[0]["pdf_state"] == "changed"
    assert _act(client, dict(confirm, expected_pdf_sha256=item["current_pdf_sha256"])).status_code == 200
    assert workflow.project_items(web_root, "p1")[0]["pdf_state"] == "current"
    with closing(sqlite3.connect(web_root / "research.db")) as db:
        assert db.execute("SELECT text,pdf_sha256 FROM notes").fetchall() == [("First edition", old)]
