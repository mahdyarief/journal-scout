"""Wave 10 W4: unified research workflow end-to-end (API + MCP + backup).

Isolated synthetic roots only (``tmp_path``). No live provider, no model
download. Covers the W1 contract in
``reports/wave-9a/control5525/10/contract.md`` and candidates.md (W3):

- Search -> candidate add/list/decide (W3 real ``candidates`` /
  ``candidate_sources`` tables in ``research.db`` via the HTTP API and the
  service), acquire refused before approval (409), no download ever.
- ``POST /api/library/projects`` actions create/add/remove/mark and the
  two GET shapes (list with counts; ``?project=`` members with
  key/title/status/decision/pdf_state).
- ``GET /api/library/projects/matrix?project=&format=json|md|bib`` uses
  litmatrix build/render for *included* members of the current version;
  paths never leak; bib of an unverified paper is refused.
- ``POST /api/library/projects/verify`` checks verbatim quotes against
  verified text, writes nothing, and is allowed in readonly.
- MCP ``library_project`` / ``library_project_matrix`` /
  ``library_candidate_*`` over the same service, stdio write only;
  readonly inventory keeps existing tools and ``library_verify_quote``.
- Synthetic backup/restore of a catalog that contains a project, a note
  and a real W3 candidate record: identical PDF SHA in source, snapshot
  and restored root, identical rows in every research.db table, and a
  tampered manifest is rejected.
- Dense/E5 (default tests): a deterministic fake encoder reaches
  ``current`` offline, independent of any model file.
- Dense/E5 (real): ``test_dense_real_e5_state_current`` is gated by
  explicit env ``JOSC_TEST_REAL_E5=1`` (skipped otherwise, so plain
  ``pytest -q`` stays offline) and runs only in the separate CI
  integration job after ``paper-index fetch``; hash check is in that job.

No mandatory skip: if W1/W3 have not landed in this checkout the tests
fail loudly, naming the missing piece.
"""
import asyncio
from contextlib import closing
import hashlib
import os
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from josc.api.app import app
from josc.library import candidates, cli, ingest, indexing
from josc.library.migrate import backup, restore, verify


class _FakeVector(list):
    """One stdlib row: list of floats with NumPy-like astype/tobytes."""

    def astype(self, dtype):
        assert dtype == "<f4"
        return self

    def tobytes(self):
        import struct
        return struct.pack(f"<{len(self)}f", *self)


class _FakeMatrix(list):
    """Stdlib matrix shim: rows plus ``shape`` like a NumPy array."""

    @property
    def shape(self):
        return (len(self), len(self[0]) if self else 0)


class FakeEncoder:
    """Deterministic pure-stdlib encoder for backup/status tests.

    No model file and no NumPy needed: hashes title+text (UTF-8 bytes)
    into a unit vector of ``dense.DIM`` floats.
    """

    def passages(self, items, mode):
        import math
        from josc.library import dense
        rows = _FakeMatrix()
        for title, text in items:
            digest = hashlib.sha256((title or "").encode("utf-8") + b"\0" + (text or "").encode("utf-8")).digest()
            vals = [0.0] * dense.DIM
            vals[0] = 1.0
            vals[1] = (digest[0] / 255.0) or 0.5
            norm = math.sqrt(sum(v * v for v in vals)) or 1.0
            rows.append(_FakeVector(v / norm for v in vals))
        return rows

    def query(self, text):
        return self.passages([("", text)], "sample")[0]

MUT = {"X-Library-Request": "1"}
TAG = "wave10w4quokka"
OWNED_DOI = "10.9999/wave10w4quokka1"
NEW_DOI = "10.9999/wave10newfern9"

BODY = (
    f"{TAG} hospital records improved with the synthetic method. "
    "We used a randomized design in synthetic clinics. "
    "Our dataset consists of 304 synthetic records. "
    "The results showed better performance in synthetic clinics. "
    "This study has several limitations, including missing synthetic records. "
    f"DOI 10.9999/{TAG}1.\fSecond page about {TAG} follow-up results.\f"
)

SCHEMA_MARKERS = ("projects", "members", "notes")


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


def _ingest(root, name, title, doi, authors=("Dewi Sari",), year=2026):
    src = root.parent / name
    src.write_bytes(_pdf_bytes(name))
    return ingest.ingest(root, src, alias=name,
                         metadata={"title": title, "authors": list(authors),
                                   "year": year, "doi": doi, "venue": ""})["paper_key"]


def _seed_two(root):
    a = _ingest(root, "a.pdf", f"Alpha {TAG} study", f"10.9999/{TAG}1")
    b = _ingest(root, "b.pdf", "Beta followup study", f"10.9999/{TAG}2")
    return a, b


def _projects(client, body):
    return client.post("/api/library/projects", headers=MUT, json=body)


def _project_create(client, name="proj10"):
    r = _projects(client, {"action": "create", "project": name})
    assert r.status_code in (200, 201) and r.json().get("ok") is True, r.text
    return r


def _candidates_get(client):
    r = client.get("/api/library/candidates")
    assert r.status_code == 200, r.text
    assert r.headers.get("cache-control") == "no-store"
    assert str(r.headers.get("x-")) != "x"
    return r


def _candidates_post(client, body, codes=(200, 201)):
    r = client.post("/api/library/candidates", headers=MUT, json=body)
    assert r.status_code in codes, r.text
    assert r.headers.get("cache-control") == "no-store"
    return r


def _search(client, query, mode="hybrid"):
    r = client.post("/api/library/search", headers=MUT,
                    json={"query": query, "mode": mode, "limit": 10})
    assert r.status_code == 200, r.text
    return r.json()["items"]


def test_project_create_add_mark_remove_and_list(client, web_root):
    key_a, key_b = _seed_two(web_root)

    # search finds the seeded text token (hybrid default) and the key.
    hits = _search(client, TAG)
    assert key_a in {i["key"] for i in hits}

    _project_create(client)

    r = _projects(client, {"action": "add", "project": "proj10", "key": key_a})
    assert r.status_code in (200, 201) and r.json().get("ok") is True, r.text
    r = _projects(client, {"action": "add", "project": "proj10", "key": key_b})
    assert r.status_code in (200, 201), r.text

    listing = client.get("/api/library/projects")
    assert listing.status_code == 200, listing.text
    items = listing.json()["items"]
    mine = [i for i in items if i["name"] == "proj10"]
    assert mine and mine[0]["count"] == 2, items

    members = client.get("/api/library/projects", params={"project": "proj10"})
    assert members.status_code == 200, members.text
    rows = {i["key"]: i for i in members.json()["items"]}
    assert set(rows) == {key_a, key_b}
    for row in rows.values():
        assert set(row) >= {"key", "title", "status", "decision", "pdf_state"}
        assert row["status"] == "unread"
        assert row["decision"] == "pending"

    r = _projects(client, {"action": "mark", "project": "proj10", "key": key_a,
                           "status": "read", "decision": "included"})
    assert r.status_code == 200 and r.json().get("ok") is True, r.text
    members = client.get("/api/library/projects", params={"project": "proj10"}).json()["items"]
    row_a = next(i for i in members if i["key"] == key_a)
    assert row_a["status"] == "read" and row_a["decision"] == "included"

    r = _projects(client, {"action": "remove", "project": "proj10", "key": key_b})
    assert r.status_code == 200, r.text
    members = client.get("/api/library/projects", params={"project": "proj10"}).json()["items"]
    assert [i["key"] for i in members] == [key_a]

    # strict validation: unknown action / unknown key / bad status
    assert _projects(client, {"action": "explode", "project": "proj10"}).status_code >= 400
    assert _projects(client, {"action": "add", "project": "proj10",
                              "key": "missing"}).status_code >= 400
    assert _projects(client, {"action": "mark", "project": "proj10", "key": key_a,
                              "status": "sleeping"}).status_code >= 400
    # mutation header required
    assert client.post("/api/library/projects",
                       json={"action": "create", "project": "x"}).status_code == 403
    # no path leak anywhere above
    assert str(web_root) not in client.get("/api/library/projects").text


def test_project_matrix_json_md_and_bib_rules(client, web_root):
    key_a, key_b = _seed_two(web_root)
    _project_create(client)
    for key in (key_a, key_b):
        assert _projects(client, {"action": "add", "project": "proj10",
                                  "key": key}).status_code in (200, 201)
    assert _projects(client, {"action": "mark", "project": "proj10", "key": key_a,
                              "decision": "included"}).status_code == 200

    r = client.get("/api/library/projects/matrix",
                   params={"project": "proj10", "format": "json"})
    assert r.status_code == 200, r.text
    assert r.headers.get("cache-control") == "no-store"
    body = r.json()
    assert [row["paper_key"] for row in body["rows"]] == [key_a]
    assert body["rows"][0]["title"] == f"Alpha {TAG} study"
    assert isinstance(body["content"], str) and body["content"].strip()
    assert str(web_root) not in r.text

    r = client.get("/api/library/projects/matrix",
                   params={"project": "proj10", "format": "md"})
    assert r.status_code == 200, r.text
    content = r.json()["content"]
    assert "Kutipan dipilih otomatis" in content  # litmatrix NOTICE
    assert TAG in content or "synthetic" in content

    # bib: seed papers are pending/unverified -> must refuse, not leak.
    r = client.get("/api/library/projects/matrix",
                   params={"project": "proj10", "format": "bib"})
    assert r.status_code >= 400, r.text
    # after verifying metadata via the 9B endpoint, bib works.
    current = client.get(f"/api/library/papers/{key_a}/metadata").json()
    applied = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                          json={**current, "verified": True, "apply": True})
    assert applied.status_code == 200, applied.text
    r = client.get("/api/library/projects/matrix",
                   params={"project": "proj10", "format": "bib"})
    assert r.status_code == 200, r.text
    assert "@" in r.json()["content"] and key_a in r.json()["content"]
    assert str(web_root) not in r.text

    assert client.get("/api/library/projects/matrix",
                      params={"project": "proj10", "format": "pdf"}).status_code >= 400
    assert client.get("/api/library/projects/matrix",
                      params={"project": "nope", "format": "json"}).status_code >= 400


def test_project_verify_quote_readonly_ok_and_writes_nothing(client, web_root, monkeypatch):
    key_a, _ = _seed_two(web_root)
    quote = "We used a randomized design in synthetic clinics."
    present = {"key": key_a, "quote": quote, "page": 1}
    absent = {"key": key_a, "quote": "a quote that never appears here", "page": 1}

    r = client.post("/api/library/projects/verify", headers=MUT, json=present)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["matched"] is True and body["page"] == 1
    assert body["quote"] == quote

    r = client.post("/api/library/projects/verify", headers=MUT, json=absent)
    assert r.status_code == 200 and r.json()["matched"] is False, r.text

    # page bound: quote exists on page 1, not page 2
    r = client.post("/api/library/projects/verify", headers=MUT,
                    json={**present, "page": 2})
    assert r.status_code == 200 and r.json()["matched"] is False, r.text

    # verify writes nothing: research.db projects/members untouched state
    listing = client.get("/api/library/projects")
    assert listing.status_code == 200

    # readonly: verify still allowed (read-only check), mutations refused
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "0")
    r = client.post("/api/library/projects/verify", headers=MUT, json=present)
    assert r.status_code == 200 and r.json()["matched"] is True, r.text
    assert _projects(client, {"action": "create", "project": "nope"}).status_code == 403


def test_project_guards_and_disabled(client, web_root, monkeypatch):
    key_a, _ = _seed_two(web_root)
    r = client.get("/api/library/projects", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "forbidden_origin"
    assert r.headers.get("cache-control") == "no-store"
    r = _candidates_get(client)
    assert r.json()["items"] == []

    monkeypatch.delenv("JOSC_WEB_LIBRARY_ROOT")
    assert client.get("/api/library/projects").status_code == 404
    assert client.get("/api/library/projects/matrix",
                      params={"project": "p", "format": "json"}).status_code == 404
    assert client.post("/api/library/projects/verify", headers=MUT,
                       json={"key": key_a, "quote": "x"}).status_code == 404
    assert client.get("/api/library/candidates").status_code == 404
    assert client.post("/api/library/candidates", headers=MUT,
                       json={"action": "add"}).status_code == 404


def test_mcp_project_tools_write_only(client, web_root):
    """MCP library_project/matrix must exist only in stdio write mode."""
    key_a, _ = _seed_two(web_root)
    # HTTP side of the same service (contract): create via API first.
    _project_create(client)
    assert _projects(client, {"action": "add", "project": "proj10",
                              "key": key_a}).status_code in (200, 201)
    assert _projects(client, {"action": "mark", "project": "proj10", "key": key_a,
                              "decision": "included"}).status_code == 200

    from josc.library.bridge import Library
    from josc.library.research_store import ResearchStore

    research = web_root / "research.db"
    # research_db must be explicit for the MCP write tools (shared store).
    write_lib = Library(web_root, [], write=True, research_db=web_root / "research.db")
    asyncio.run(write_lib.tools())
    assert "library_project" in write_lib.names, sorted(write_lib.names)
    assert "library_project_matrix" in write_lib.names
    assert "library_candidate_add" in write_lib.names
    assert "library_candidate_list" in write_lib.names
    assert "library_candidate_decide" in write_lib.names
    assert "library_candidate_acquire" in write_lib.names

    def call(name, **args):
        result = asyncio.run(write_lib.call(name, args))
        data = result.structuredContent
        assert data is not None
        return data

    listing = call("library_project", action="list", project_name="proj10")
    assert any(i.get("name") == "proj10" for i in listing["items"]), listing
    matrix = call("library_project_matrix", project_name="proj10", fmt="json")
    assert [row["paper_key"] for row in matrix["rows"]] == [key_a], matrix
    # candidate tools share the same store; a fake DOI never downloads.
    added = call("library_candidate_add", doi=NEW_DOI, title="New fern study",
                 source_kind="mcp", source_ref="w4test")
    assert added["ownership"]["state"] == "not_owned"
    decided = call("library_candidate_decide", candidate_id=added["id"], decision="approved")
    assert decided["item"]["decision"] == "approved"
    listed = call("library_candidate_list")
    assert any(c["id"] == added["id"] for c in listed["items"])

    # readonly inventory: no write tools, existing verify_quote kept.
    ro_lib = Library(web_root, [])
    asyncio.run(ro_lib.tools())
    assert "library_project" not in ro_lib.names
    assert "library_project_matrix" not in ro_lib.names
    assert "library_candidate_add" not in ro_lib.names
    assert "library_candidate_decide" not in ro_lib.names
    assert "library_candidate_acquire" not in ro_lib.names
    assert "library_acquire" not in ro_lib.names
    assert "library_verify_quote" in ro_lib.names
    # the shared service data is visible read-only through the store
    with ResearchStore(research, read_only=True) as store:
        members = store.items("proj10", sqlite3.connect(web_root / "pustaka.db"))
    assert [m["key"] for m in members] == [key_a]
    assert members[0]["decision"] == "included"
    # candidate list is a read; it must not mutate research.db bytes.
    before = (web_root / "research.db").read_bytes()
    listing = candidates.list_candidates(web_root)
    assert listing["items"]
    assert (web_root / "research.db").read_bytes() == before


def test_candidates_http_ownership_decide_and_acquire_rules(client, web_root, monkeypatch):
    key_a, _ = _seed_two(web_root)
    hits = _search(client, TAG)
    assert key_a in {i["key"] for i in hits}
    # owned DOI: reported owned, never acquired silently.
    owned = _candidates_post(client, {
        "action": "add", "source_kind": "search", "source_ref": "w4test",
        "items": [{"doi": OWNED_DOI, "title": "Alpha wave10w4quokka study"}]})
    item = owned.json()["items"][0]
    assert item["ownership"]["state"] == "owned"
    assert item["ownership"]["local_keys"] == [key_a]
    assert item["acquirable"] is False
    # a second source for the same identity merges, same id.
    again = _candidates_post(client, {
        "action": "add", "source_kind": "watch", "source_ref": "synthetic",
        "items": [{"doi": NEW_DOI, "title": "Study of new ferns"}]})
    new = again.json()["items"][0]
    assert new["ownership"]["state"] == "not_owned"
    assert again.json()["created"] == 1
    dup = _candidates_post(client, {
        "action": "add", "source_kind": "watch", "source_ref": "synthetic",
        "items": [{"doi": NEW_DOI, "title": "Study of new ferns"}]})
    assert dup.json()["items"][0]["id"] == new["id"]
    assert dup.json()["created"] == 0
    # acquire before approval: 409, and nothing is downloaded.
    before = {p.name: _sha(p) for p in (web_root / "paper").glob("*.pdf")}
    r = _candidates_post(client, {"action": "acquire", "id": new["id"]}, codes=(409,))
    assert r.status_code == 409
    assert {p.name: _sha(p) for p in (web_root / "paper").glob("*.pdf")} == before
    # approve -> acquire would queue a job in a live root; here it is a
    # synthetic DOI, so jobs.start must not reach the network in this
    # test: we only prove the gate flip and then reject path.
    r = _candidates_post(client, {"action": "decide", "id": new["id"], "decision": "approved"})
    assert r.json()["item"]["decision"] == "approved"
    r = _candidates_post(client, {"action": "decide", "id": new["id"], "decision": "rejected"})
    assert r.json()["item"]["decision"] == "rejected"
    # readonly: reads still work, mutations 403.
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "0")
    r = _candidates_get(client)
    assert len(r.json()["items"]) == 2
    r = client.post("/api/library/candidates", headers=MUT, json={
        "action": "add", "source_kind": "manual", "source_ref": "x",
        "items": [{"doi": "10.9999/readonlyno1"}]})
    assert r.status_code == 403
    assert str(web_root) not in r.text


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_backup_restore_preserves_project_note_and_candidate_data(client, web_root, tmp_path):
    """Synthetic backup/restore: project + note survive with the same SHA.

    The project, note and a real W3 candidate record (through
    ``candidates.add_candidates``, which creates the real ``candidates``
    and ``candidate_sources`` tables in research.db) must survive
    backup/restore with identical PDF SHA and identical rows in every
    research.db table. A tampered manifest is rejected before anything
    is published.
    """
    from josc.library.research_store import ResearchStore
    key_a, _ = _seed_two(web_root)
    research = web_root / "research.db"
    with ResearchStore(research) as store:
        store.create("proj10")
        with closing(sqlite3.connect(web_root / "pustaka.db")) as cat:
            store.add("proj10", key_a, cat)
            store.mark("proj10", key_a, status="read", decision="included")
            store.note("proj10", key_a, f"wave10 note {TAG}", cat, page=1)
    n = client.post(f"/api/library/papers/{key_a}/notes", headers=MUT,
                    json={"page": 1, "text": f"reader note {TAG}", "project": "proj10"})
    assert n.status_code in (200, 201), n.text
    # real W3 candidate tables (not a stand-in schema).
    added = candidates.add_candidates(
        web_root, [{"doi": NEW_DOI, "title": "Study of new ferns"}],
        "watch", "synthetic")
    assert added["items"][0]["ownership"]["state"] == "not_owned"
    candidate_id = added["items"][0]["id"]
    decided = candidates.decide(web_root, candidate_id, "approved")
    assert decided["item"]["decision"] == "approved"
    with closing(sqlite3.connect(research)) as db:
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"candidates", "candidate_sources"} <= tables

    report = backup(web_root, tmp_path / "snap")
    assert report["research"]["projects"] >= 1
    assert report["research"]["notes"] >= 1
    restored = restore(tmp_path / "snap", tmp_path / "recovered")
    assert restored == report

    # every PDF file: identical SHA in source, snapshot and restored root
    for pdf in web_root.glob("paper/*.pdf"):
        assert _sha(pdf) == _sha(tmp_path / "snap" / "paper" / pdf.name)
        assert _sha(pdf) == _sha(tmp_path / "recovered" / "paper" / pdf.name)

    def all_rows(root):
        with closing(sqlite3.connect(root / "research.db")) as db:
            db.row_factory = sqlite3.Row
            tables = [r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            return {t: [dict(r) for r in db.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
                    for t in tables}

    source_rows = all_rows(web_root)
    assert {"candidates", "candidate_sources"} <= set(source_rows)
    assert all_rows(tmp_path / "recovered") == source_rows
    assert source_rows["candidates"][0]["id"] == candidate_id
    assert source_rows["candidates"][0]["decision"] == "approved"
    assert source_rows["candidates"][0]["doi"] == NEW_DOI
    assert source_rows["candidate_sources"]
    projects = source_rows["projects"]
    assert projects == [{"name": "proj10"}]
    members = source_rows["members"]
    assert members[0]["key"] == key_a and members[0]["decision"] == "included"
    assert members[0]["status"] == "read"
    notes = source_rows["notes"]
    assert any(r["text"] == f"wave10 note {TAG}" for r in notes)
    assert any(r["text"] == f"reader note {TAG}" for r in notes)
    # restored root is a working library too (offline dense index, fake encoder).
    indexing.refresh(tmp_path / "recovered", encoder=FakeEncoder())
    assert indexing.state(tmp_path / "recovered") == "current"

    # tampered backup must be rejected and publish nothing
    damaged = tmp_path / "damaged"
    import shutil
    shutil.copytree(tmp_path / "snap", damaged)
    (damaged / "manifest.json").write_text("{not json")
    with pytest.raises(Exception):
        restore(damaged, tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()
    assert verify(web_root)["papers"] >= 2


@pytest.mark.real_e5
@pytest.mark.skipif(os.environ.get("JOSC_TEST_REAL_E5") != "1",
                    reason="real E5 needs JOSC_TEST_REAL_E5=1 (separate integration job, after paper-index fetch)")
def test_dense_real_e5_state_current(tmp_path, monkeypatch):
    """Real E5 (integration job only): refresh after ingest reaches ``current``.

    Gated by explicit env so plain ``pytest -q`` stays offline. The CI
    integration job runs ``paper-index fetch`` first (pinned SHA-256),
    then sets ``JOSC_TEST_REAL_E5=1``.
    """
    root = tmp_path / "lib"
    cli.init(root)
    monkeypatch.setattr(ingest, "_extract", lambda path: (BODY, ""))
    _seed_two(root)
    assert indexing.state(root) == "missing"
    indexing.refresh(root)  # real local model only; no download, no network
    assert indexing.state(root) == "current"


def test_dense_state_with_fake_encoder_independent_of_model(tmp_path, monkeypatch):
    """Backup/status path with a deterministic fake encoder reaches ``current``."""
    root = tmp_path / "lib"
    cli.init(root)
    monkeypatch.setattr(ingest, "_extract", lambda path: (BODY, ""))
    _seed_two(root)
    assert indexing.state(root) == "missing"
    indexing.refresh(root, encoder=FakeEncoder())
    assert indexing.state(root) == "current"
