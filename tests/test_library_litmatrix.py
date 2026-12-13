import hashlib
from io import BytesIO
import json
import sqlite3

import pytest

from josc.library import litmatrix


BODY = ("Penelitian ini menggunakan metode survei.\nData diperoleh dari 20 rekam medis.\f"
        "Hasil penelitian menunjukkan\nperubahan sebesar 8%. "
        "Keterbatasan penelitian ini adalah ukuran sampel.")


@pytest.fixture
def catalog():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE papers(key PRIMARY KEY,title,author,year,sha256,file_path,raw_bib);
        CREATE TABLE paper_teks(paper_key,teks,pdf_sha256,text_sha256,perlu_tinjau);
        CREATE TABLE paper_chunks(paper_key,idx,mulai,selesai);
    """)
    sha = hashlib.sha256(b"PDF").hexdigest()
    for key, body in [
        ("a_b", BODY),
        ("b", "We used a randomized design. Our dataset consists of 304 records. "
              "The results showed better performance. This study has several limitations, including missing records.\n"
              "References\nThis study used a survey."),
        ("c", "Previous results show a large gain.\nDaftar Pustaka\nWe used a public dataset."),
        ("d", "Methods: We ran simulations. Results: Scores increased by 10%."),
    ]:
        con.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?)",
                    (key, "=A1|B & <X>", "Dewi #1", 2025, sha, key + ".pdf",
                     "@article{" + key + ", title={Paper}}"))
        con.execute("INSERT INTO paper_teks VALUES (?,?,?,?,0)",
                    (key, body, sha, hashlib.sha256(body.encode()).hexdigest()))
        con.execute("INSERT INTO paper_chunks VALUES (?,0,0,?)", (key, len(body)))
    yield con
    con.close()


def test_traceability_both_languages_and_missing(catalog):
    rows = litmatrix.build(catalog, ["b", "a_b", "b", "c", "d"])
    assert [row["paper_key"] for row in rows] == ["b", "a_b", "c", "d"]
    for col in ("method", "dataset", "findings", "limitations"):
        assert rows[0][col]["page_start"] is None
        cell = rows[1][col]
        assert cell["quote"] == BODY[cell["start"]:cell["end"]]
        assert cell["paper_key"] == "a_b" and cell["idx"] == 0
        assert cell["text_sha256"] == hashlib.sha256(BODY.encode()).hexdigest()
        assert rows[2][col] is None
    assert rows[1]["findings"]["page_start"] == 2
    assert rows[1]["method"]["page_end"] == 1
    assert rows[3]["findings"]["quote"] == "Results: Scores increased by 10%."


def test_no_unverified_claims(catalog):
    catalog.execute("UPDATE papers SET sha256='changed' WHERE key='a_b'")
    catalog.execute("UPDATE paper_teks SET teks='This study used a different model.' WHERE paper_key='b'")
    catalog.execute("UPDATE paper_teks SET perlu_tinjau=1 WHERE paper_key='d'")
    for row in litmatrix.build(catalog, ["a_b", "b", "d"]):
        assert all(row[name] is None for name in ("method", "dataset", "findings", "limitations"))
    with pytest.raises(ValueError, match="Kunci"):
        litmatrix.build(catalog, ["missing"])


def test_table_exports(catalog):
    rows = litmatrix.build(catalog, ["a_b", "c"])
    assert json.loads(litmatrix.render(catalog, rows, "json")) == rows
    md = litmatrix.render(catalog, rows, "md").decode()
    assert r"=A1\|B &amp; &lt;X&gt;" in md and "Belum tersedia" in md
    tex = litmatrix.render(catalog, rows, "tex").decode()
    assert r"a\_b" in tex and r"8\%" in tex and r"Dewi \#1" in tex
    for table in [md, tex]:
        assert f"hlm. 2, karakter {rows[0]['findings']['start']}–" in table
    assert litmatrix.render(catalog, rows, "bib").decode().splitlines() == [
        "@article{a_b, title={Paper}}", "", "@article{c, title={Paper}}"]
    catalog.execute("UPDATE papers SET raw_bib=NULL")
    with pytest.raises(ValueError, match="BibTeX"):
        litmatrix.render(catalog, rows, "bib")
    with pytest.raises(ValueError, match="Format"):
        litmatrix.render(catalog, rows, "unknown")


def test_excel_literals(catalog):
    openpyxl = pytest.importorskip("openpyxl")
    rows = litmatrix.build(catalog, ["a_b", "b"])
    sheet = openpyxl.load_workbook(BytesIO(litmatrix.render(catalog, rows, "xlsx"))).active
    assert sheet["B2"].data_type == "s" and sheet["B2"].value == "=A1|B & <X>"
    assert "hlm. 2" in sheet["G2"].value and "hlm. tidak diketahui" in sheet["G3"].value


def test_limits_and_noisy_text():
    lead = "Despite its effectiveness, this study has certain limitations."
    explanation = " The dataset used may not fully represent real-world fraud patterns."
    body = lead + explanation + " More details follow."
    assert litmatrix._extract(body) == {"limitations": (0, len(lead + explanation))}
    assert not litmatrix._extract(lead + "\f" + explanation)
    assert not litmatrix._extract("Section 3 discusses the limitations of our study.")
    assert not litmatrix._extract("The results showed improved accuracy in \x10folds.")
