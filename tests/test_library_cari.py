"""Search compatibility with the former cari.py flags."""
import json
import sqlite3
import sys
from contextlib import closing
from unittest.mock import patch

import pytest

from josc.library import cli, paper, paperlib


@pytest.fixture
def catalog(tmp_path):
    cache = tmp_path / "lib"
    cli.init(cache)
    with closing(sqlite3.connect(cache / "pustaka.db")) as con, con:
        con.executescript("""
            INSERT INTO papers(key,type,title,year,doi_norm,raw_bib) VALUES
              ('k1','article','Fraud Detection in Synthetic Clinics',2026,'109999cafe',''),
              ('k2','article','Billing Patterns Study',2025,'109999synth2','');
            INSERT INTO authors VALUES ('k1',1,'Ana Karpas'),('k2',1,'Budi Fern');
            INSERT INTO paper_meta(paper_key,topics) VALUES ('k1','clinic');
        """)
    return cache


def _run(capsys, cache, *argv):
    with patch.object(sys, "argv", ["paper", "--cache", str(cache), *argv]):
        assert paper.main() in (0, None)
    return capsys.readouterr().out


def test_combined_filters_and_doi_normalization(catalog, capsys):
    out = _run(capsys, catalog, "search", "--author", "Karpas", "--keyword",
               "clinic", "--tahun", "2026", "--doi", "10.9999/Café", "--ringkas")
    assert out.strip() == "k1 | Fraud Detection in Synthetic Clinics"


def test_search_alias_author_equals_nama(catalog, capsys):
    out_alias = _run(capsys, catalog, "search", "--author", "Karpas")
    assert "k1" in out_alias
    out_nama = _run(capsys, catalog, "search", "--nama", "Karpas")
    assert out_alias == out_nama


def test_search_alias_keyword_equals_kata_kunci(catalog, capsys):
    out_alias = _run(capsys, catalog, "search", "--keyword", "fraud")
    assert "k1" in out_alias
    out_id = _run(capsys, catalog, "search", "--kata-kunci", "fraud")
    assert out_alias == out_id


def test_search_ringkas_only_key_and_title(catalog, capsys):
    out = _run(capsys, catalog, "search", "--author", "Karpas", "--ringkas")
    line = out.strip()
    assert line.startswith("k1 | ")
    assert "Fraud Detection" in line
    assert "2026" not in line  # ringkas drops year/doi like old cari.py


def test_search_ringkas_preserves_json(catalog, capsys):
    out = _run(capsys, catalog, "search", "--keyword", "fraud",
               "--ringkas", "--json")
    rows = json.loads(out)
    assert [r["key"] for r in rows] == ["k1"]
    assert rows[0]["title"] == "Fraud Detection in Synthetic Clinics"
    assert rows[0]["year"] == 2026  # JSON unchanged by --ringkas


def test_paperlib_search_direct(catalog):
    con = paperlib.connect(catalog, force=False)
    try:
        rows = paperlib.search(con, nama="Karpas", kata_kunci="fraud", limit=10)
    finally:
        con.close()
    assert [r["key"] for r in rows] == ["k1"]


@pytest.mark.parametrize("doi", ["///---", "ßß"])
def test_doi_without_ascii_letters_or_digits_returns_no_rows(catalog, capsys, doi):
    out = _run(capsys, catalog, "search", "--doi", doi, "--json")
    assert json.loads(out) == []
