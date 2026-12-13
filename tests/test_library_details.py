"""Wave 9B W1: paper detail metadata edit + local citations.

Fixture roots are synthetic and private (tmp_path). Covers GET metadata
shape and nullability, the drawer detail's ``managed_filename``
(basename-only, null unless the managed PDF is present and valid:
``file_path`` shape, no symlinks, hash match), preview (no write),
atomic apply (papers/fields/authors/identifiers/raw_bib/library_ingests
consistent), revision and DOI conflicts, strict validation,
readonly/disabled/other-root behaviour, citations from the local graph
(citations table and graph_edges), and no-store on success and failure.
"""
import hashlib
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from josc.api.app import app
from josc.library import cli, ingest

BODY = ("Fraud detection in hospitals with quokkaforestzebra method. "
        "Dewi Sari 2026. DOI 10.1234/xa-5. Records improved.\f"
        "Second page about quokkaforestzebra results.\f")

MUT = {"X-Library-Request": "1"}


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
    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as c:
        yield c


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


def _ingest(root, name, title, authors, year, doi, venue=""):
    src = root.parent / name
    src.write_bytes(pdf_bytes(name))
    return ingest.ingest(root, src, alias=name,
                         metadata={"title": title, "authors": authors,
                                   "year": year, "doi": doi, "venue": venue})


def _seed_two(root):
    first = _ingest(root, "a.pdf", "Alpha paper on quokkaforestzebra",
                    ["Dewi Sari"], 2026, "10.1234/xa-5")
    second = _ingest(root, "b.pdf", "Beta followup study",
                     ["Rina Prasetyo"], 2025, "10.1234/xb-9")
    return first["paper_key"], second["paper_key"]


def _db(root):
    return sqlite3.connect(root / "pustaka.db")


def test_get_metadata_shape_nullable_and_revision(client, web_root):
    key_a, key_b = _seed_two(web_root)
    r = client.get(f"/api/library/papers/{key_a}/metadata")
    assert r.status_code == 200, r.text
    assert r.headers.get("cache-control") == "no-store"
    body = r.json()
    assert set(body) == {"title", "author", "year", "doi", "journal",
                         "verified", "revision"}
    assert body["title"] == "Alpha paper on quokkaforestzebra"
    assert body["author"] == "Dewi Sari"
    assert body["year"] == 2026
    assert body["doi"] == "10.1234/xa-5"
    assert body["journal"] is None  # nullable, ingest stored venue in howpublished
    assert body["verified"] is False  # pending ingest
    assert isinstance(body["revision"], str) and len(body["revision"]) == 64
    assert str(web_root) not in r.text
    assert client.get(f"/api/library/papers/{key_b}/metadata").json()["doi"] == "10.1234/xb-9"
    assert client.get("/api/library/papers/missing/metadata").status_code == 404


def test_preview_validates_but_writes_nothing(client, web_root):
    key_a, _ = _seed_two(web_root)
    current = client.get(f"/api/library/papers/{key_a}/metadata").json()
    proposal = {**current, "title": "Renamed alpha paper", "year": 2027,
                "apply": False}
    r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT, json=proposal)
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Renamed alpha paper"
    assert r.json()["year"] == 2027
    # preview carries the proposed state's revision; nothing was written,
    # so the stored revision is still the current one.
    assert r.json()["revision"] != current["revision"]
    after = client.get(f"/api/library/papers/{key_a}/metadata").json()
    assert after == current
    with _db(web_root) as con:
        assert con.execute("SELECT title FROM papers WHERE key=?",
                           (key_a,)).fetchone()[0] == current["title"]


def test_apply_updates_all_tables_consistently(client, web_root):
    key_a, _ = _seed_two(web_root)
    current = client.get(f"/api/library/papers/{key_a}/metadata").json()
    proposal = {
        **current,
        "title": "Alpha paper, revised title",
        "author": "Dewi Sari and Budi Hartono",
        "year": 2027,
        "doi": "10.9999/new-doi-1",
        "journal": "Journal of Synthetic Studies",
        "verified": True,
        "apply": True,
    }
    r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT, json=proposal)
    assert r.status_code == 200, r.text
    applied = r.json()
    assert applied["title"] == proposal["title"]
    assert applied["author"] == "Dewi Sari and Budi Hartono"
    assert applied["year"] == 2027
    assert applied["doi"] == "10.9999/new-doi-1"
    assert applied["journal"] == "Journal of Synthetic Studies"
    assert applied["verified"] is True
    assert applied["revision"] != current["revision"]
    with _db(web_root) as con:
        row = con.execute(
            "SELECT title, author, year, doi, journal, terverifikasi, raw_bib "
            "FROM papers WHERE key=?", (key_a,)).fetchone()
        assert row[:6] == (proposal["title"], proposal["author"], 2027,
                           "10.9999/new-doi-1", "Journal of Synthetic Studies", 1)
        assert "Alpha paper, revised title" in row[6]
        assert "10.9999/new-doi-1" in row[6]
        fields = dict(con.execute(
            "SELECT name, value FROM fields WHERE paper_key=?", (key_a,)))
        assert fields["title"] == proposal["title"]
        assert fields["journal"] == "Journal of Synthetic Studies"
        assert fields["doi"] == "10.9999/new-doi-1"
        authors = [r[0] for r in con.execute(
            "SELECT name FROM authors WHERE paper_key=? ORDER BY pos", (key_a,))]
        assert authors == ["Dewi Sari", "Budi Hartono"]
        ids = con.execute(
            "SELECT value FROM identifiers WHERE paper_key=? AND kind='doi'",
            (key_a,)).fetchall()
        assert [i[0] for i in ids] == ["10.9999/new-doi-1"]
        pending = con.execute(
            "SELECT metadata_pending FROM library_ingests WHERE paper_key=?",
            (key_a,)).fetchone()[0]
        assert pending == 0
    # GET agrees with the apply reply.
    assert client.get(f"/api/library/papers/{key_a}/metadata").json() == applied
    detail = client.get(f"/api/library/papers/{key_a}").json()
    assert detail["authors"] == ["Dewi Sari", "Budi Hartono"]
    assert detail["metadata_pending"] is False


def test_apply_unverify_clears_bib_and_pending(client, web_root):
    key_a, _ = _seed_two(web_root)
    current = client.get(f"/api/library/papers/{key_a}/metadata").json()
    proposal = {**current, "verified": True, "apply": True}
    assert client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                       json=proposal).status_code == 200
    now = client.get(f"/api/library/papers/{key_a}/metadata").json()
    proposal2 = {**now, "verified": False, "apply": True}
    assert client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                       json=proposal2).status_code == 200
    with _db(web_root) as con:
        row = con.execute(
            "SELECT terverifikasi, raw_bib FROM papers WHERE key=?",
            (key_a,)).fetchone()
        assert row == (0, "")
        assert con.execute(
            "SELECT metadata_pending FROM library_ingests WHERE paper_key=?",
            (key_a,)).fetchone()[0] == 1


def test_stale_revision_conflicts_preview_and_apply(client, web_root):
    key_a, _ = _seed_two(web_root)
    current = client.get(f"/api/library/papers/{key_a}/metadata").json()
    stale = {**current, "title": "Stale edit", "revision": "0" * 64, "apply": True}
    r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT, json=stale)
    assert r.status_code == 409 and r.json()["code"] == "conflict"
    stale_preview = {**stale, "apply": False}
    assert client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                       json=stale_preview).status_code == 409
    # two editors: first apply wins, second (old revision) conflicts
    first = {**current, "title": "First editor wins", "apply": True}
    assert client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                       json=first).status_code == 200
    second = {**current, "title": "Second editor loses", "apply": True}
    assert client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                       json=second).status_code == 409
    assert client.get(f"/api/library/papers/{key_a}/metadata").json()["title"] \
        == "First editor wins"


def test_doi_validation_and_conflict(client, web_root):
    key_a, key_b = _seed_two(web_root)
    current = client.get(f"/api/library/papers/{key_a}/metadata").json()
    bad = {**current, "doi": "not-a-doi", "apply": True}
    r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT, json=bad)
    assert r.status_code == 400 and r.json()["code"] == "invalid_request"
    clash = {**current, "doi": "10.1234/xb-9", "apply": True}  # key_b owns it
    r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT, json=clash)
    assert r.status_code == 409 and r.json()["code"] == "conflict"
    clash_preview = {**clash, "apply": False}
    assert client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                       json=clash_preview).status_code == 409
    # keeping own DOI is fine; clearing it is fine
    own = {**current, "apply": True}
    assert client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                       json=own).status_code == 200
    now = client.get(f"/api/library/papers/{key_a}/metadata").json()
    cleared = {**now, "doi": None, "apply": True}
    r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT, json=cleared)
    assert r.status_code == 200 and r.json()["doi"] is None


def test_strict_body_validation(client, web_root):
    key_a, _ = _seed_two(web_root)
    current = client.get(f"/api/library/papers/{key_a}/metadata").json()
    cases = [
        {**current, "apply": True, "surprise": 1},
        {**current, "apply": True, "title": ""},
        {**current, "apply": True, "title": 42},
        {**current, "apply": True, "year": "2026"},
        {**current, "apply": True, "year": True},
        {**current, "apply": True, "year": 999},
        {**current, "apply": True, "verified": "yes"},
        {**current, "apply": "true"},
        {k: v for k, v in current.items() if k != "revision"} | {"apply": True},
        {**current, "apply": True, "title": None},
    ]
    for body in cases:
        r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT, json=body)
        assert r.status_code == 400, (body, r.text)


def test_partial_update_keeps_absent_fields(client, web_root):
    """Regression (independent probe1): absent author/year/doi/journal keep
    their current values; only explicit null clears a nullable field."""
    key_a, _ = _seed_two(web_root)
    current = client.get(f"/api/library/papers/{key_a}/metadata").json()
    # first set a journal so "kept" is observable, via a full verified apply
    full = {**current, "journal": "Journal of Synthetic Studies",
            "verified": True, "apply": True}
    assert client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                       json=full).status_code == 200
    now = client.get(f"/api/library/papers/{key_a}/metadata").json()
    # partial: only title changes; author/year/doi/journal/verified absent
    partial = {"title": "Only the title changed", "revision": now["revision"],
               "apply": True}
    r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT, json=partial)
    assert r.status_code == 200, r.text
    applied = r.json()
    assert applied["title"] == "Only the title changed"
    assert applied["author"] == now["author"]
    assert applied["year"] == now["year"]
    assert applied["doi"] == now["doi"]
    assert applied["journal"] == now["journal"]
    assert applied["verified"] is True
    with _db(web_root) as con:
        authors = [row[0] for row in con.execute(
            "SELECT name FROM authors WHERE paper_key=? ORDER BY pos", (key_a,))]
        assert authors == ["Dewi Sari"]
        fields = dict(con.execute(
            "SELECT name, value FROM fields WHERE paper_key=?", (key_a,)))
        assert fields["doi"] == now["doi"] and fields["journal"] == now["journal"]
        ids = [row[0] for row in con.execute(
            "SELECT value FROM identifiers WHERE paper_key=? AND kind='doi'", (key_a,))]
        assert ids == [now["doi"]]
    # explicit nulls clear nullable fields, absent author keeps vs null clears
    now2 = client.get(f"/api/library/papers/{key_a}/metadata").json()
    cleared = {"author": None, "year": None, "doi": None, "journal": None,
               "revision": now2["revision"], "apply": True}
    r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT, json=cleared)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["title"] == now2["title"]  # absent title also keeps current
    assert body["author"] is None and body["year"] is None
    assert body["doi"] is None and body["journal"] is None
    # partial preview behaves the same and writes nothing
    now3 = client.get(f"/api/library/papers/{key_a}/metadata").json()
    preview = {"year": 2030, "revision": now3["revision"], "apply": False}
    r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT, json=preview)
    assert r.status_code == 200 and r.json()["year"] == 2030
    assert r.json()["doi"] is None  # absent again -> current cleared value
    assert client.get(f"/api/library/papers/{key_a}/metadata").json() == now3


def test_bibtex_entry_type_preserved_on_apply(client, web_root):
    """Regression: applying metadata must not force @misc onto @article."""
    key_a, _ = _seed_two(web_root)
    with _db(web_root) as con:
        con.execute(
            "UPDATE papers SET type='article', raw_bib=? WHERE key=?",
            ("@article{" + key_a + ",\n  title = {Old}\n}", key_a))
        con.commit()
    current = client.get(f"/api/library/papers/{key_a}/metadata").json()
    proposal = {**current, "title": "Article title, updated", "verified": True,
                "apply": True}
    assert client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                       json=proposal).status_code == 200
    with _db(web_root) as con:
        raw = con.execute("SELECT raw_bib FROM papers WHERE key=?",
                          (key_a,)).fetchone()[0]
    assert raw.startswith("@article{" + key_a + ",")
    assert "Article title, updated" in raw
    # a paper with no stored bib falls back to its column type, not @misc
    key_b = client.get("/api/library/papers?status=all&sort=key").json()["items"]
    key_b = next(i["key"] for i in key_b if i["key"] != key_a)
    with _db(web_root) as con:
        con.execute("UPDATE papers SET type='inproceedings' WHERE key=?", (key_b,))
        con.commit()
    cur_b = client.get(f"/api/library/papers/{key_b}/metadata").json()
    proposal_b = {**cur_b, "verified": True, "apply": True}
    assert client.post(f"/api/library/papers/{key_b}/metadata", headers=MUT,
                       json=proposal_b).status_code == 200
    with _db(web_root) as con:
        raw_b = con.execute("SELECT raw_bib FROM papers WHERE key=?",
                            (key_b,)).fetchone()[0]
    assert raw_b.startswith("@inproceedings{" + key_b + ",")


def test_readonly_disabled_and_other_root(client, web_root, tmp_path, monkeypatch):
    key_a, _ = _seed_two(web_root)
    current = client.get(f"/api/library/papers/{key_a}/metadata").json()
    # readonly: even preview is a POST mutation and is refused
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "0")
    r = client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                    json={**current, "apply": False})
    assert r.status_code == 403 and r.json()["code"] == "read_only"
    assert client.get(f"/api/library/papers/{key_a}/metadata").status_code == 200
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "1")
    # mutation header required
    r = client.post(f"/api/library/papers/{key_a}/metadata",
                    json={**current, "apply": True})
    assert r.status_code == 403
    # disabled: no root at all
    monkeypatch.delenv("JOSC_WEB_LIBRARY_ROOT")
    assert client.get(f"/api/library/papers/{key_a}/metadata").status_code == 404
    assert client.post(f"/api/library/papers/{key_a}/metadata", headers=MUT,
                       json={**current, "apply": True}).status_code == 404
    assert client.get(f"/api/library/papers/{key_a}/citations").status_code == 404
    # other explicit root: paper key does not exist there
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(web_root))
    other = tmp_path / "other"
    cli.init(other)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(other))
    assert client.get(f"/api/library/papers/{key_a}/metadata").status_code == 404


def test_guards_and_no_store_on_failure(client, web_root):
    key_a, _ = _seed_two(web_root)
    r = client.get(f"/api/library/papers/{key_a}/metadata",
                   headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "forbidden_origin"
    assert r.headers.get("cache-control") == "no-store"
    assert r.headers.get("access-control-allow-origin") != "*"
    r = client.get(f"/api/library/papers/{key_a}/citations",
                   headers={"Host": "evil.example:8793"})
    assert r.status_code == 403 and r.json()["code"] == "forbidden_host"
    err = client.get("/api/library/papers/missing/citations")
    assert err.status_code == 404
    assert err.headers.get("cache-control") == "no-store"


def _seed_citations(root, key_a, key_b):
    with _db(root) as con:
        # citations table: b cites a (local), a cites an external work id
        con.execute("INSERT INTO citations VALUES (?,?,0)", (key_b, key_a))
        con.execute("INSERT INTO citations VALUES (?,?,1)", (key_a, "W12345"))
        # graph edge: a cites b (local, distinct labelling path)
        con.execute(
            "INSERT INTO graph_nodes VALUES ('na','paper','Alpha paper on quokkaforestzebra',?)",
            (key_a,))
        con.execute(
            "INSERT INTO graph_nodes VALUES ('nb','paper','Beta followup study',?)",
            (key_b,))
        con.execute(
            "INSERT INTO graph_edges VALUES ('na','nb','cites',1.0,'fixture')")
        con.commit()


def test_citations_both_directions_from_local_graph(client, web_root):
    key_a, key_b = _seed_two(web_root)
    _seed_citations(web_root, key_a, key_b)
    r = client.get(f"/api/library/papers/{key_a}/citations")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["incoming"] == [
        {"key": key_b, "title": "Beta followup study", "external": False}]
    outgoing = {i["key"]: i for i in body["outgoing"]}
    assert outgoing[key_b] == {"key": key_b, "title": "Beta followup study",
                               "external": False}
    assert outgoing["W12345"]["external"] is True
    assert outgoing["W12345"]["title"] is None
    other = client.get(f"/api/library/papers/{key_b}/citations").json()
    assert other["outgoing"] == [
        {"key": key_a, "title": "Alpha paper on quokkaforestzebra", "external": False}]
    assert other["incoming"] == [
        {"key": key_a, "title": "Alpha paper on quokkaforestzebra", "external": False}]
    assert str(web_root) not in r.text


def test_citations_empty_without_edges(client, web_root):
    key_a, _ = _seed_two(web_root)
    r = client.get(f"/api/library/papers/{key_a}/citations")
    assert r.status_code == 200
    assert r.json() == {"incoming": [], "outgoing": []}
    assert client.get("/api/library/papers/missing/citations").status_code == 404


def _detail(client, key):
    r = client.get(f"/api/library/papers/{key}")
    assert r.status_code == 200, r.text
    return r


def test_managed_filename_basename_only_for_valid_managed_pdf(client, web_root):
    key_a, _ = _seed_two(web_root)
    managed = web_root / f"paper/{key_a}.pdf"
    with _db(web_root) as con:
        row = con.execute(
            "SELECT file_path, sha256, pdf_present FROM papers WHERE key=?", (key_a,)).fetchone()
    assert row[0] == f"paper/{key_a}.pdf" and row[2] == 1 and managed.is_file()
    r = _detail(client, key_a)
    name = r.json()["managed_filename"]
    assert name == f"{key_a}.pdf"
    assert "/" not in name and "\\" not in name
    assert str(web_root) not in r.text and str(managed) not in r.text
    # sanity: the catalog hash really is the file hash, and points elsewhere
    # is impossible without breaking the other cases below
    assert row[1] == hashlib.sha256(managed.read_bytes()).hexdigest()


def test_managed_filename_null_without_pdf_present(client, web_root):
    key_a, _ = _seed_two(web_root)
    with _db(web_root) as con:
        con.execute("UPDATE papers SET pdf_present=0 WHERE key=?", (key_a,))
        con.commit()
    detail = _detail(client, key_a).json()
    assert detail["pdf_present"] is False
    assert detail["managed_filename"] is None


def test_managed_filename_null_for_bad_file_path_and_bad_hash(client, web_root):
    key_a, _ = _seed_two(web_root)
    for patch in (
        {"file_path": f"../{key_a}.pdf"},
        {"file_path": f"elsewhere/{key_a}.pdf"},
        {"file_path": "paper/other.pdf"},
        {"file_path": ""},
        {"sha256": "0" * 64},
        {"sha256": "not-a-hash"},
        {"sha256": ""},
    ):
        with _db(web_root) as con:
            for col, val in patch.items():
                con.execute(f"UPDATE papers SET {col}=? WHERE key=?", (val, key_a))
            con.commit()
        assert _detail(client, key_a).json()["managed_filename"] is None, patch
        with _db(web_root) as con:
            con.execute(
                "UPDATE papers SET file_path=?, sha256=? WHERE key=?",
                (f"paper/{key_a}.pdf",
                 hashlib.sha256((web_root / f"paper/{key_a}.pdf").read_bytes()).hexdigest(),
                 key_a))
            con.commit()
    # valid again after restore
    assert _detail(client, key_a).json()["managed_filename"] == f"{key_a}.pdf"


def test_managed_filename_null_for_symlink_file_and_dir(client, web_root, tmp_path):
    key_a, _ = _seed_two(web_root)
    managed = web_root / f"paper/{key_a}.pdf"
    victim = tmp_path / "outside.pdf"
    data = managed.read_bytes()
    victim.write_bytes(data)
    managed.unlink()
    managed.symlink_to(victim)
    assert _detail(client, key_a).json()["managed_filename"] is None
    managed.unlink()
    managed.write_bytes(data)
    assert _detail(client, key_a).json()["managed_filename"] == f"{key_a}.pdf"
    # symlinked paper/ directory is not trusted even with a valid file inside
    real_dir = web_root / "paper"
    moved = tmp_path / "paper-real"
    real_dir.rename(moved)
    Path(web_root / "paper").symlink_to(moved, target_is_directory=True)
    assert _detail(client, key_a).json()["managed_filename"] is None


def test_managed_filename_null_for_missing_or_tampered_file(client, web_root):
    key_a, _ = _seed_two(web_root)
    managed = web_root / f"paper/{key_a}.pdf"
    data = managed.read_bytes()
    managed.unlink()
    assert _detail(client, key_a).json()["managed_filename"] is None
    managed.write_bytes(data + b"tampered")
    r = _detail(client, key_a)
    assert r.json()["managed_filename"] is None
    assert str(web_root) not in r.text and str(managed) not in r.text


def _force_review(root, key, *, text=None, pdf_sha=None, text_sha=None):
    """Make an ingested paper a review paper with controlled stored text."""
    with _db(root) as con, con:
        if pdf_sha is None:
            pdf_sha = con.execute("SELECT sha256 FROM papers WHERE key=?", (key,)).fetchone()[0]
        con.execute("DELETE FROM paper_chunks WHERE paper_key=?", (key,))
        con.execute("DELETE FROM chunks_fts WHERE paper_key=?", (key,))
        con.execute("DELETE FROM chunks_state WHERE paper_key=?", (key,))
        con.execute("DELETE FROM paper_teks WHERE paper_key=?", (key,))
        if text is not None:
            sha = hashlib.sha256(text.encode()).hexdigest() if text_sha is None else text_sha
            con.execute("INSERT INTO paper_teks(paper_key,teks,panjang,sumber,diekstrak,pdf_sha256,text_sha256,extractor_version,index_version,perlu_tinjau) "
                        "VALUES (?,?,?,'pdftotext','now',?,?, 'poppler-sandbox-v1','v2',1)",
                        (key, text, len(text), pdf_sha, sha))
        con.execute("UPDATE library_ingests SET status='review', metadata_pending=1 WHERE paper_key=?", (key,))
        con.execute("UPDATE papers SET terverifikasi=0 WHERE key=?", (key,))


def _approve(client, key):
    cur = client.get(f"/api/library/papers/{key}/metadata").json()
    return client.post(f"/api/library/papers/{key}/metadata", headers=MUT,
                       json={**cur, "verified": True, "apply": True})


def test_review_resolution_builds_chunks_and_searchable(client, web_root):
    _seed_two(web_root)
    conflict = _ingest(web_root, "conflict.pdf", "Beta followup study",
                       ["Test Author"], 2025, "10.1234/distinct")
    assert conflict["status"] == "review" and conflict["chunks"] == 0
    key_a = conflict["paper_key"]
    # not searchable before approval
    before = client.post("/api/library/search", json={"query": "quokkaforestzebra", "mode": "bm25", "limit": 5}).json()
    assert not any(i["key"] == key_a for i in before["items"])
    assert client.get(f"/api/library/papers/{key_a}").json()["chunks"] == 0
    r = _approve(client, key_a)
    assert r.status_code == 200, r.text
    detail = client.get(f"/api/library/papers/{key_a}").json()
    assert detail["status"] == "ready" and detail["chunks"] >= 1 and detail["metadata_pending"] is False
    with _db(web_root) as con:
        assert con.execute("SELECT perlu_tinjau FROM paper_teks WHERE paper_key=?", (key_a,)).fetchone()[0] == 0
        assert con.execute("SELECT status, metadata_pending FROM library_ingests WHERE paper_key=?", (key_a,)).fetchone() == ("ready", 0)
    found = client.post("/api/library/search", json={"query": "quokkaforestzebra", "mode": "bm25", "limit": 5}).json()
    assert any(i["key"] == key_a for i in found["items"]), found


def test_review_no_text_goes_needs_ocr(client, web_root):
    key_a, _ = _seed_two(web_root)
    _force_review(web_root, key_a, text=None)
    assert _approve(client, key_a).status_code == 200
    detail = client.get(f"/api/library/papers/{key_a}").json()
    assert detail["status"] == "needs_ocr" and detail["chunks"] == 0
    with _db(web_root) as con:
        assert con.execute("SELECT status FROM library_ingests WHERE paper_key=?", (key_a,)).fetchone()[0] == "needs_ocr"


def test_review_mismatched_text_hash_goes_needs_ocr(client, web_root):
    key_a, _ = _seed_two(web_root)
    _force_review(web_root, key_a, text=BODY, text_sha="0" * 64)
    assert _approve(client, key_a).status_code == 200
    detail = client.get(f"/api/library/papers/{key_a}").json()
    assert detail["status"] == "needs_ocr" and detail["chunks"] == 0
    # mismatched pdf hash also refused
    _force_review(web_root, key_a, text=BODY, pdf_sha="0" * 64)
    assert _approve(client, key_a).status_code == 200
    assert client.get(f"/api/library/papers/{key_a}").json()["status"] == "needs_ocr"
