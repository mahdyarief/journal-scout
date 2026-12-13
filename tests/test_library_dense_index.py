"""Index lifecycle on tiny catalogs. No remote model, downloads or active DB."""
import hashlib
import sqlite3
from contextlib import closing

import pytest

from josc.library import dense
from josc.library.schema import GRAPH_SCHEMA

np = pytest.importorskip('numpy')


class FixtureEncoder:
    def __init__(self):
        self.processed = []

    def passages(self, items, mode):
        self.processed.extend(items)
        values = np.zeros((len(items), dense.DIM), dtype="<f4")
        for i, (_, text) in enumerate(items):
            values[i, int("klaim" not in text)] = 1
        return values

    def query(self, text):
        return self.passages([("", text)], "sample")[0]


@pytest.fixture
def catalog(tmp_path):
    with closing(sqlite3.connect(tmp_path / "catalog.db")) as db:
        db.row_factory = sqlite3.Row
        db.executescript(GRAPH_SCHEMA)
        db.executescript("CREATE TABLE papers(key TEXT PRIMARY KEY, title TEXT);"
                         "INSERT INTO papers VALUES('a','Artikel'),('b','Buku');")
        for key, idx, body in (("a", 0, "rumah sakit"), ("a", 1, "klaim bpjs"), ("b", 0, "lain")):
            db.execute("INSERT INTO paper_chunks VALUES(?,?,?,0,?,2,'v1','now',2,3)",
                       (key, idx, body, len(body)))
        db.commit()
        yield db


def test_incremental_and_filter_before_limit(tmp_path, catalog):
    path = tmp_path / "dense.db"
    encoder = FixtureEncoder()
    assert dense.build(catalog, path, encoder=encoder)["reused"] == 0
    assert dense.build(catalog, path, encoder=encoder)["reused"] == 3
    assert len(encoder.processed) == 3
    with dense.Index(catalog, path, encoder=encoder) as engine:
        hits = dense.search(catalog, "klaim", index=engine)
        assert [(h["paper_key"], h["idx"]) for h in hits] == [("a", 1), ("b", 0)]
        assert hits[0]["page_start"] == 2 and hits[0]["page_end"] == 3
        assert dense.search(catalog, "klaim", 1, keys=["b"], index=engine)[0]["paper_key"] == "b"
        assert dense.search(catalog, "klaim", keys=[], index=engine) == []
    catalog.execute("UPDATE papers SET title='Buku baru' WHERE key='b'")
    with pytest.raises(ValueError, match="berbeda"):
        dense.Index(catalog, path, encoder=encoder)
    assert dense.build(catalog, path, encoder=encoder)["reused"] == 2
    catalog.execute("UPDATE paper_chunks SET hash='v2' WHERE paper_key='a'")
    assert dense.build(catalog, path, encoder=encoder)["reused"] == 1
    catalog.execute("DELETE FROM paper_chunks WHERE paper_key='b'")
    assert dense.build(catalog, path, encoder=encoder)["chunks"] == 2
    assert dense.build(catalog, path, mode="full", encoder=encoder)["reused"] == 0


def test_failed_replacement_and_unrelated_destination(tmp_path, catalog):
    encoder = FixtureEncoder()
    index = tmp_path / "dense.db"
    dense.build(catalog, index, encoder=encoder)
    saved = index.read_bytes()
    catalog.execute("UPDATE paper_chunks SET hash='v3'")
    def fail(*args):
        raise RuntimeError("interrupted")
    encoder.passages = fail
    with pytest.raises(RuntimeError):
        dense.build(catalog, index, encoder=encoder)
    assert index.read_bytes() == saved
    with pytest.raises(ValueError, match="bukan indeks"):
        dense.build(catalog, tmp_path / "catalog.db", encoder=encoder)
    with pytest.raises(ValueError, match="tidak tersedia"):
        dense.Index(catalog, tmp_path / "missing", encoder=encoder)
    assert not (tmp_path / "missing").exists()


def test_truncated_or_invalid_index(tmp_path, catalog):
    path = tmp_path / "dense.db"
    encoder = FixtureEncoder()
    dense.build(catalog, path, encoder=encoder)
    with closing(sqlite3.connect(path)) as db:
        db.execute("DELETE FROM vectors WHERE paper_key='b'")
        db.commit()
    with pytest.raises(ValueError, match="tidak lengkap"):
        dense.Index(catalog, path, encoder=encoder)


def test_sample_and_full_cover_different_windows():
    tokens = list(range(1000))
    sampled = dense._sections(tokens)
    assert len(sampled) == 156 and 0 in sampled and 500 in sampled and 999 in sampled
    model = dense.Encoder.__new__(dense.Encoder)
    model.passage = [123]
    model.tokens = lambda text: tokens if text else []
    inputs = []
    def encode(seqs):
        inputs.extend(seqs)
        return dense._unit(np.ones((len(seqs), dense.DIM), dtype="<f4"))
    model.encode = encode
    result = model.passages([("", "long")], "full")
    assert all(len(s) <= 510 for s in inputs)
    assert [word for seq in inputs for word in seq[1:]] == tokens
    assert np.isclose(np.linalg.norm(result[0]), 1.0)


def test_model_checksum_before_load(tmp_path, monkeypatch):
    data = b"model test"
    monkeypatch.setattr(dense, "FILES", {"test": hashlib.sha256(data).hexdigest()})
    (tmp_path / "test").write_bytes(data)
    assert dense.model_files(tmp_path) == tmp_path
    (tmp_path / "test").write_bytes(b"bad")
    with pytest.raises(ValueError, match="hash"):
        dense.model_files(tmp_path)


def test_build_repairs_damaged_vector(tmp_path, catalog):
    path = tmp_path / "dense.db"
    encoder = FixtureEncoder()
    dense.build(catalog, path, encoder=encoder)
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE vectors SET vector=zeroblob(length(vector)) WHERE paper_key='b'")
        db.commit()
    with pytest.raises(ValueError, match="rusak"):
        dense.Index(catalog, path, encoder=encoder)
    assert dense.build(catalog, path, encoder=encoder)["reused"] == 2
    with dense.Index(catalog, path, encoder=encoder) as engine:
        assert len(engine.ids) == 3
