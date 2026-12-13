"""GitHub fallback in legacy paperlib must be explicit opt-in only.

Synthetic fixtures only: a temp cache with one fake paper row.
"""
import sqlite3

import pytest

from josc.library import paperlib


def _cache(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    db = sqlite3.connect(cache / "pustaka.db")
    db.execute("CREATE TABLE papers (key TEXT, file_path TEXT)")
    db.execute("INSERT INTO papers VALUES ('synthetic-key', 'paper/synthetic.pdf')")
    db.commit()
    db.close()
    return cache


def _no_network(monkeypatch):
    calls = []
    monkeypatch.setattr(paperlib, "_download", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(paperlib, "_request",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("network used")))
    return calls


def test_download_blocked_without_optin(tmp_path, monkeypatch):
    monkeypatch.delenv("PAPER_LIB_GITHUB_FALLBACK", raising=False)
    cache = _cache(tmp_path)
    _no_network(monkeypatch)
    with pytest.raises(ValueError, match="GitHub PDF fallback is off"):
        paperlib.download_pdf("synthetic-key", cache, tmp_path / "out")
    assert not (tmp_path / "out" / "synthetic.pdf").exists()


def test_pdf_url_blocked_without_optin(tmp_path, monkeypatch):
    monkeypatch.delenv("PAPER_LIB_GITHUB_FALLBACK", raising=False)
    cache = _cache(tmp_path)
    with pytest.raises(ValueError, match="GitHub PDF fallback is off"):
        paperlib.pdf_url("synthetic-key", cache)
    with pytest.raises(ValueError, match="GitHub PDF fallback is off"):
        paperlib.pdf_url("synthetic-key", cache, allow_github=False)


def test_env_optin_allows_url(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_LIB_GITHUB_FALLBACK", "1")
    cache = _cache(tmp_path)
    url = paperlib.pdf_url("synthetic-key", cache)
    assert url.endswith("/paper/synthetic.pdf")
    assert "raw.githubusercontent.com" in url


def test_explicit_arg_overrides_env_off(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_LIB_GITHUB_FALLBACK", "0")
    cache = _cache(tmp_path)
    assert paperlib.pdf_url("synthetic-key", cache, allow_github=True).endswith(
        "/paper/synthetic.pdf")
    monkeypatch.setenv("PAPER_LIB_GITHUB_FALLBACK", "1")
    with pytest.raises(ValueError, match="GitHub PDF fallback is off"):
        paperlib.pdf_url("synthetic-key", cache, allow_github=False)


def test_local_managed_pdf_needs_no_optin(tmp_path, monkeypatch):
    monkeypatch.delenv("PAPER_LIB_GITHUB_FALLBACK", raising=False)
    cache = _cache(tmp_path)
    (cache / "paper").mkdir()
    (cache / "paper" / "synthetic.pdf").write_bytes(b"%PDF-synthetic")
    out = paperlib.download_pdf("synthetic-key", cache, tmp_path / "out")
    assert out.read_bytes() == b"%PDF-synthetic"
    assert paperlib.pdf_url("synthetic-key", cache).startswith("file://")


def test_download_with_arg_optin_uses_download(tmp_path, monkeypatch):
    monkeypatch.delenv("PAPER_LIB_GITHUB_FALLBACK", raising=False)
    cache = _cache(tmp_path)
    seen = {}

    def fake_download(url, target):
        seen["url"] = url
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"%PDF-from-github-fixture")

    monkeypatch.setattr(paperlib, "_download", fake_download)
    out = paperlib.download_pdf("synthetic-key", cache, tmp_path / "out", allow_github=True)
    assert out.read_bytes() == b"%PDF-from-github-fixture"
    assert seen["url"].endswith("/paper/synthetic.pdf")
