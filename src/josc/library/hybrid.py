"""Gabungkan peringkat BM25 dan embedding per paper, simpan lokasi buktinya."""

from . import paperlib
from .query_guard import BM25_COVERAGE_MIN, BM25_MIN_MATCHED, DENSE_COSINE_MIN, is_meaningful, lexical_coverage


RRF_K = 60
POOL = 50


def _distinct(hits, limit):
    """Pertahankan chunk pertama tiap paper dari hasil terurut."""
    seen = set()
    for hit in hits:
        key = hit["paper_key"]
        if key in seen:
            continue
        seen.add(key)
        yield hit
        if len(seen) == limit:
            break


def _annotate_lexical(hit, query, *, full_and=False):
    # A fallback hit that matches only common tokens is spurious even at
    # high coverage of a short query; coverage alone is not evidence.
    """Attach coverage and the strong/weak flag to one lexical hit.

    full_and=True means the hit came from the AND query (every _query_tokens
    token present, including stopwords that meaningful_tokens drops); such a
    hit is strong. Fallback-OR hits are strong only under the calibrated
    BM25_COVERAGE_MIN / BM25_MIN_MATCHED rule.
    """
    matched, cov = lexical_coverage(hit.get("teks"), query)
    hit["coverage"] = cov
    hit["matched_terms_n"] = matched
    if matched == 0:
        # No meaningful token matched (e.g. stopword-only query reached a
        # lexical path directly): never strong, regardless of BM25 score.
        hit["weak"] = True
    elif full_and:
        hit["weak"] = False
    else:
        hit["weak"] = not (cov > BM25_COVERAGE_MIN and matched >= BM25_MIN_MATCHED)
    return hit


def _lexical(con, query, limit, keys):
    """Baca sampai cukup paper unik tanpa membuat cuplikan untuk semua chunk."""
    q = paperlib._fts_query(query)
    if not q:
        return []
    clause, params = paperlib._scope("f.paper_key", keys)
    cursor = con.execute(f"""
        SELECT {paperlib._chunk_columns(con)}, bm25(chunks_fts) AS skor
        FROM chunks_fts AS f
        JOIN paper_chunks AS chunks
          ON chunks.paper_key = f.paper_key AND chunks.idx = f.idx
        WHERE chunks_fts MATCH ? AND {clause}
        ORDER BY skor, f.rowid
    """, (q, *params))
    try:
        return [_annotate_lexical(dict(row), query, full_and=True) for row in _distinct(cursor, limit)]
    finally:
        cursor.close()


def _lexical_or(con, query, limit, keys, *, extra_terms=()):
    """Fallback leksikal terbatas: OR atas token bermakna + istilah ekstra.

    Hanya dipakai bila AND kosong/pelengkap. Urutan bm25 tetap; filter
    koleksi (_scope) dan batas limit dipertahankan.
    """
    from .query_guard import meaningful_tokens
    toks = list(dict.fromkeys([*meaningful_tokens(query), *extra_terms]))
    if not toks:
        return []
    clause, params = paperlib._scope("f.paper_key", keys)
    qq = " OR ".join(f'"{t}"' for t in toks)
    cursor = con.execute(f"""
        SELECT {paperlib._chunk_columns(con)}, bm25(chunks_fts) AS skor
        FROM chunks_fts AS f
        JOIN paper_chunks AS chunks
          ON chunks.paper_key = f.paper_key AND chunks.idx = f.idx
        WHERE chunks_fts MATCH ? AND {clause}
        ORDER BY skor, f.rowid
    """, (qq, *params))
    try:
        return [_annotate_lexical(dict(row), query) for row in _distinct(cursor, limit)]
    finally:
        cursor.close()


def _fuse(lexical, semantic, limit):
    # Setiap metode hanya memberi satu suara per paper. Ambil bukti literal
    # jika ada, walaupun embedding memilih halaman lain.
    results = {}
    for method, hits in (("bm25", lexical), ("dense", semantic)):
        for rank, hit in enumerate(hits, 1):
            key = hit["paper_key"]
            if key not in results:
                results[key] = dict(hit, skor=0.0, evidence=method,
                                    bm25_rank=None, dense_rank=None,
                                    bm25_score=None, dense_score=None)
            item = results[key]
            item[method + "_rank"] = rank
            item[method + "_score"] = float(hit["skor"])
            item["skor"] += 1.0 / (RRF_K + rank)
    return sorted(results.values(), key=lambda h: (-h["skor"], h["paper_key"]))[:limit]


def search(con, query, limit=10, *, keys=None, index=None, model_dir=None, mode="hybrid"):
    """Kembalikan satu bukti per paper. Skor dense adalah kosinus, hybrid adalah RRF.

    Kontrak baru (Worker 3 hardening):
    - Kueri tanpa token bermakna (punct/stopword) -> [] di semua mode.
    - mode="dense" eksplisit: filter cosine < DENSE_COSINE_MIN (terkalibrasi
      katalog ini); hasil ditandai weak=False bila lolos. Bila hasil kosong
      karena ambang, kembalikan [] (bukan hasil meyakinkan palsu).
    - mode="hybrid": coba dense; bila model/indeks hilang atau stale
      (ValueError dari dense), degradasi ke leksikal dan tandai
      degraded="lexical_only" pada tiap hasil. Bila dense kosong karena
      ambang, hasil hybrid hanya dari BM25 (+fallback OR terbatas) dan
      ditandai weak_dense=True. Skor RRF tidak dibandingkan ke ambang
      cosine; komponen dense_score yang dibandingkan.
    - Bila BM25 AND kosong pada mode bergaya hybrid/bm25 jalur:
      pemanggil memakai _lexical_fallback untuk melengkapi.
    """
    if mode not in ("hybrid", "dense"):
        raise ValueError("Mode pencarian harus hybrid atau dense.")
    if limit <= 0:
        raise ValueError("Batas hasil harus positif.")
    if keys is not None:
        keys = tuple(keys)
    if not query.strip() or keys == () or not is_meaningful(query):
        return []

    from . import dense

    pool = max(limit, POOL) if mode == "hybrid" else limit
    degraded = None
    try:
        candidates = dense.search(con, query, limit=pool, keys=keys,
                                  index=index, model_dir=model_dir)
        semantic_all = list(_distinct(candidates, pool))
    except (ValueError, OSError) as exc:
        if mode == "dense":
            raise ValueError(f"Pencarian dense tidak tersedia: {exc}") from exc
        degraded = "lexical_only"
        semantic_all = []
    semantic = [h for h in semantic_all if float(h["skor"]) >= DENSE_COSINE_MIN]
    for h in semantic:
        # A dense-only hit is strong only if its chunk also covers a strict
        # majority of the meaningful query tokens (same two-part rule as
        # BM25 fallback). Mixed-topic queries ("cooking harness recipe
        # quantum zebra") can score high cosine on one topic alone; cosine
        # alone must not mark them strong. Such hits stay visible, weak=True.
        matched, cov = lexical_coverage(h.get("teks"), query)
        h["coverage"] = cov
        h["matched_terms_n"] = matched
        h["weak"] = not (cov > BM25_COVERAGE_MIN and matched >= BM25_MIN_MATCHED)
    if mode == "dense":
        return semantic[:limit]
    # Hybrid normal: leksikal AND saja (fallback OR terbukti menggeser
    # target parafrase keluar top-10 saat diuji). Fallback OR hanya bila
    # degradasi lexical_only (model/indeks hilang) — lihat _lexical_fallback
    # yang dipakai mode bm25 eksplisit di mcp_retrieval.
    if degraded:
        lexical = _lexical_fallback(con, query, pool, keys)
    else:
        lexical = _lexical(con, query, pool, keys)
    hits = _fuse(lexical, semantic, limit)
    for hit in hits:
        if hit["evidence"] == "bm25":
            text = hit["teks"]
            hit["cuplikan"] = paperlib.make_snippets(text, query) or paperlib.chunk_ringkas(text)
        ds = hit.get("dense_score")
        if ds is not None and float(ds) >= DENSE_COSINE_MIN:
            # Keep the per-hit coverage verdict from the semantic pass;
            # lexical hits fused with a dense hit get their own coverage.
            if "weak" not in hit or hit.get("evidence") == "bm25":
                matched, cov = lexical_coverage(hit.get("teks"), query)
                hit["coverage"] = cov
                hit["matched_terms_n"] = matched
                hit["weak"] = not (cov > BM25_COVERAGE_MIN and matched >= BM25_MIN_MATCHED)
            # dense-only hits already carry coverage/weak from above.
        elif hit.get("evidence") == "bm25":
            hit["weak"] = bool(hit.get("weak"))  # coverage-based flag from _lexical*
        else:
            hit["weak"] = True
        hit["weak_dense"] = hit["weak"]
        if degraded:
            hit["degraded"] = degraded
    return hits


def _lexical_fallback(con, query, limit, keys):
    """AND dulu; bila kosong, OR terbatas atas token bermakna."""
    hits = _lexical(con, query, limit, keys)
    if hits:
        return hits
    return _lexical_or(con, query, limit, keys)
