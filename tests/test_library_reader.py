"""Wave 9B W3: private library reader on synthetic fixture roots only.

Covers GET pdf (managed bytes, hash/mime/nosniff, symlink+traversal rejection),
GET pages (verified text per physical page, filename basename, range errors),
GET/POST notes (ResearchStore, page validation, pdf_state, readonly 403,
disabled 404). Registration is W1's job; here routes() is mounted on a
minimal Starlette app so this module is tested standalone per the contract.
"""
import hashlib
import sqlite3
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from josc.api import library_reader as lr
from josc.library import cli, ingest

BODY = ("Page one evidence about hospital records quokkaforestzebra.\f"
        "Page two evidence about clinic study results.\f"
        "Page three closing evidence.\f")


def _pdf_bytes(text="hello"):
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


VALID_PDF = _pdf_bytes("reader fixture")


@pytest.fixture
def reader_root(tmp_path, monkeypatch):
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
    app = Starlette(routes=lr.routes())
    with TestClient(app, base_url="http://127.0.0.1:8793",
                    raise_server_exceptions=False) as c:
        yield c


MUT = {"X-Library-Request": "1"}


def _ingest(reader_root, body=BODY, alias="reader.pdf"):
    src = reader_root.parent / "src.pdf"
    src.write_bytes(VALID_PDF)
    result = ingest.ingest(reader_root, src, alias=alias,
                           metadata={"title": "Reader fixture paper",
                                     "authors": ["W3 Author"], "year": 2026,
                                     "doi": "10.9999/w3reader"})
    return result["paper_key"]


def test_pdf_serves_validated_bytes(reader_root, client):
    key = _ingest(reader_root)
    r = client.get(f"/api/library/papers/{key}/pdf")
    assert r.status_code == 200, r.text
    assert r.content == VALID_PDF
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    disposition = r.headers["content-disposition"]
    assert str(reader_root) not in disposition and "\r" not in disposition
    assert f"paper/{key}.pdf" not in disposition  # basename only


def test_pdf_rejects_hash_mismatch_and_non_pdf(reader_root, client):
    key = _ingest(reader_root)
    managed = reader_root / f"paper/{key}.pdf"
    managed.write_bytes(_pdf_bytes("tampered"))
    r = client.get(f"/api/library/papers/{key}/pdf")
    assert r.status_code == 409 and r.json()["code"] == "conflict"
    assert str(reader_root) not in r.text

    managed.write_bytes(b"not a pdf at all")
    r = client.get(f"/api/library/papers/{key}/pdf")
    assert r.status_code == 415


def test_pdf_rejects_symlink_file_and_dir(reader_root, client, tmp_path):
    key = _ingest(reader_root)
    managed = reader_root / f"paper/{key}.pdf"
    victim = tmp_path / "outside.pdf"
    victim.write_bytes(VALID_PDF)
    managed.unlink()
    managed.symlink_to(victim)
    r = client.get(f"/api/library/papers/{key}/pdf")
    assert r.status_code == 404

    managed.unlink()
    managed.write_bytes(VALID_PDF)
    real_dir = reader_root / "paper"
    moved = tmp_path / "paper-real"
    real_dir.rename(moved)
    Path(reader_root / "paper").symlink_to(moved, target_is_directory=True)
    r = client.get(f"/api/library/papers/{key}/pdf")
    assert r.status_code == 404


def test_pdf_traversal_and_unknown_keys(reader_root, client):
    assert client.get("/api/library/papers/..%2F..%2Fsecret/pdf").status_code in (400, 404)
    assert client.get("/api/library/papers/missing/pdf").status_code == 404
    assert client.get("/api/library/papers/missing/pdf").json()["code"] == "not_found"


def test_pages_verified_text_per_page(reader_root, client):
    key = _ingest(reader_root)
    p1 = client.get(f"/api/library/papers/{key}/pages?page=1")
    assert p1.status_code == 200, p1.text
    body = p1.json()
    assert body["page"] == 1 and body["pages"] == 3
    assert "Page one" in body["text"]
    assert "/" not in body["filename"] and body["filename"].endswith(".pdf")
    assert str(reader_root) not in p1.text

    p2 = client.get(f"/api/library/papers/{key}/pages?page=2").json()
    assert p2["page"] == 2 and "Page two" in p2["text"]

    bad = client.get(f"/api/library/papers/{key}/pages?page=9999")
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_request"
    assert client.get(f"/api/library/papers/{key}/pages?page=0").status_code == 400
    assert client.get(f"/api/library/papers/{key}/pages?page=abc").status_code == 400
    assert client.get("/api/library/papers/missing/pages?page=1").status_code == 404


def test_notes_roundtrip_pdf_state_and_validation(reader_root, client):
    key = _ingest(reader_root)
    empty = client.get(f"/api/library/papers/{key}/notes")
    assert empty.json() == {"items": []}

    created = client.post(f"/api/library/papers/{key}/notes", headers=MUT,
                          json={"page": 2, "text": "Evidence note w3", "project": "proj9b"})
    assert created.status_code == 201, created.text
    assert created.json() == {"page": 2, "text": "Evidence note w3", "project": "proj9b"}

    listed = client.get(f"/api/library/papers/{key}/notes").json()
    assert listed["items"] == [{"page": 2, "text": "Evidence note w3",
                                 "project": "proj9b", "pdf_state": "current"}]

    # Stored through ResearchStore with the catalog hash version.
    with sqlite3.connect(reader_root / "research.db") as db:
        row = db.execute("SELECT page, pdf_sha256 FROM notes").fetchone()
    sha = hashlib.sha256(VALID_PDF).hexdigest()
    assert row[0] == 2 and row[1] == sha

    # Validation happens against the still-current verified text.
    for payload in ({"page": 9999, "text": "bad", "project": "proj9b"},
                    {"page": 0, "text": "bad", "project": "proj9b"},
                    {"page": 1, "text": "   ", "project": "proj9b"},
                    {"page": 1, "text": "ok", "project": " padded "},
                    {"page": True, "text": "ok", "project": "proj9b"},
                    {"page": 1, "text": "x" * 4001, "project": "proj9b"}):
        r = client.post(f"/api/library/papers/{key}/notes", headers=MUT, json=payload)
        assert r.status_code == 400, (payload, r.text)

    # A later catalog version marks the note changed, never current.
    with sqlite3.connect(reader_root / "pustaka.db") as db, db:
        db.execute("UPDATE papers SET sha256=? WHERE key=?", ("0" * 64, key))
    stale = client.get(f"/api/library/papers/{key}/notes").json()
    assert stale["items"][0]["pdf_state"] == "changed"

    # Missing mutation header is rejected before validation.
    r = client.post(f"/api/library/papers/{key}/notes",
                    json={"page": 1, "text": "no header", "project": "proj9b"})
    assert r.status_code == 403


def test_notes_readonly_and_disabled(reader_root, client, monkeypatch):
    key = _ingest(reader_root)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "0")
    r = client.post(f"/api/library/papers/{key}/notes", headers=MUT,
                    json={"page": 1, "text": "readonly probe", "project": "proj9b"})
    assert r.status_code == 403 and r.json()["code"] == "read_only"
    assert client.get(f"/api/library/papers/{key}/pdf").status_code == 200

    monkeypatch.delenv("JOSC_WEB_LIBRARY_ROOT")
    assert client.get(f"/api/library/papers/{key}/pdf").status_code == 404
    assert client.get(f"/api/library/papers/{key}/pages?page=1").status_code == 404
    assert client.get(f"/api/library/papers/{key}/pdf").json()["code"] == "disabled"


def test_research_symlink_rejected(reader_root, client, tmp_path):
    key = _ingest(reader_root)
    target = tmp_path / "elsewhere.db"
    Path(reader_root / "research.db").symlink_to(target)
    r = client.post(f"/api/library/papers/{key}/notes", headers=MUT,
                    json={"page": 1, "text": "symlink probe", "project": "proj9b"})
    assert r.status_code in (409, 500), r.text
    assert not target.exists()


def test_content_disposition_unicode_and_controls():
    value = lr._content_disposition('résumé\r\n"quoted".pdf')
    assert "\r" not in value and "\n" not in value
    assert "filename*=UTF-8''" in value
    fallback = value.split("; filename*=")[0]
    assert fallback.count('"') == 2  # only the delimiters, no raw quote inside
