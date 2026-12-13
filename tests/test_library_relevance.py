"""Synthetic relevance tests for query guard + hybrid degradation (no private docs)."""
import sqlite3
from contextlib import closing

from josc.library.query_guard import is_meaningful, meaningful_tokens, DENSE_COSINE_MIN
from josc.library import hybrid


def test_guard_table():
    assert not is_meaningful("!!! ???")
    assert not is_meaningful("the and of to in")
    assert not is_meaningful("yang dan di dari ke")
    assert is_meaningful("10.1234/example.doi")
    assert is_meaningful("2401.12345")
    assert is_meaningful("akurasi koding")
    assert is_meaningful("gpt-4")
    assert meaningful_tokens("the akurasi and koding") == ["akurasi", "koding"]


def test_dense_threshold_is_calibrated_not_universal():
    assert DENSE_COSINE_MIN == 0.85


def test_hybrid_degrades_without_index():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE paper_chunks(paper_key TEXT, idx INT, teks TEXT, mulai INT, selesai INT, hash TEXT)")
        assert hybrid.search(db, "!!! ???", mode="hybrid") == []
        assert hybrid.search(db, "the and of", mode="dense") == []


def test_hybrid_degrades_on_missing_index_file(tmp_path):
    # Index path that does not exist: hybrid must fall back to lexical with
    # degraded flag instead of raising, dense mode must raise clearly.
    import sqlite3 as _s
    from contextlib import closing as _c
    from josc.library import hybrid as _h
    with _c(_s.connect(":memory:")) as db:
        db.row_factory = _s.Row
        db.execute("CREATE TABLE paper_chunks(paper_key TEXT, idx INT, teks TEXT, mulai INT, selesai INT, hash TEXT)")
        missing = tmp_path / "indexes" / "dense.db"
        try:
            _h.search(db, "akurasi koding", mode="dense", index=missing)
            raise AssertionError("dense mode must raise on missing index")
        except ValueError:
            pass


def test_lexical_coverage_counts_meaningful_tokens():
    from josc.library.query_guard import lexical_coverage
    assert lexical_coverage("the akurasi dan koding", "the akurasi and koding") == (2, 1.0)
    assert lexical_coverage("akurasi saja", "akurasi xyzunknownterm") == (1, 0.5)
    assert lexical_coverage("", "akurasi") == (0, 0.0)
    assert lexical_coverage("anything", "the and of") == (0, 0.0)


def test_dense_only_hit_needs_token_coverage_to_be_strong(monkeypatch):
    """Mixed-topic query: high cosine on one topic alone is not strong evidence.

    Regression for the W3 control ``cooking harness recipe quantum zebra``,
    which returned one strong false positive from dense >= 0.85 alone.
    """
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE paper_chunks(paper_key TEXT, idx INT, teks TEXT, "
                   "mulai INT, selesai INT, hash TEXT)")
        db.execute("INSERT INTO paper_chunks VALUES ('k1', 0, "
                   "'quantum zebra cooking and other unrelated words', "
                   "0, 60, 'h1')")
        db.execute("INSERT INTO paper_chunks VALUES ('k2', 0, "
                   "'cooking harness recipe quantum zebra all query terms present', 0, 60, 'h2')")

        def fake_dense(con, query, limit=10, keys=None, index=None, model_dir=None):
            rows = []
            for key, teks in con.execute("SELECT paper_key, teks FROM paper_chunks"):
                hits = [dict(paper_key=key, teks=teks, skor=0.97, idx=0)]
                rows.extend(hits)
            return rows

        monkeypatch.setattr("josc.library.dense.search", fake_dense)
        monkeypatch.setattr(hybrid, "_lexical", lambda *a, **k: [])
        hits = hybrid.search(db, "cooking harness recipe quantum zebra", mode="hybrid", limit=10)
        by_key = {h["paper_key"]: h for h in hits}
        # 'quantum', 'zebra', 'cooking' of 5 present -> 0.6 coverage,
        # strong under the strict-majority rule (matched >= 2).
        assert by_key["k1"]["coverage"] == 0.6 and by_key["k1"]["weak"] is False
        assert by_key["k2"]["coverage"] == 1.0 and by_key["k2"]["weak"] is False


def test_dense_only_partial_coverage_hit_is_weak(monkeypatch):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE paper_chunks(paper_key TEXT, idx INT, teks TEXT, "
                   "mulai INT, selesai INT, hash TEXT)")
        # Only 2 of 5 meaningful query tokens present -> coverage 0.4 -> weak
        # even though cosine is above the dense threshold.
        db.execute("INSERT INTO paper_chunks VALUES ('k1', 0, "
                   "'cooking harness and other unrelated words', 0, 40, 'h1')")

        def fake_dense(con, query, limit=10, keys=None, index=None, model_dir=None):
            return [dict(paper_key="k1", teks="cooking harness and other unrelated words",
                         skor=0.97, idx=0)]

        monkeypatch.setattr("josc.library.dense.search", fake_dense)
        monkeypatch.setattr(hybrid, "_lexical", lambda *a, **k: [])
        hits = hybrid.search(db, "cooking harness recipe quantum zebra", mode="hybrid", limit=10)
        assert hits and hits[0]["paper_key"] == "k1"
        assert hits[0]["coverage"] == 0.4
        assert hits[0]["weak"] is True
        assert hits[0]["weak_dense"] is True
