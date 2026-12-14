"""Legacy paper-lib CLI engine: local cache search and PDF copy/download.

The GitHub raw fallback is explicit opt-in only. It runs only when the
caller passes ``allow_github=True`` or sets ``PAPER_LIB_GITHUB_FALLBACK=1``
(or ``true``/``yes``). Local managed PDFs need no opt-in. Without opt-in,
``download_pdf`` and ``pdf_url`` raise ``ValueError`` instead of silently
contacting GitHub or using a GitHub token.
"""
import os
import pickle
import re
import shutil
import sqlite3
import struct
import subprocess
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

# NumPy hanya dipakai pencarian semantik (TF-IDF). Import ditunda ke sana
# agar `paper doctor` dan pencarian BM25 berjalan pada instalasi CLI
# bersih tanpa NumPy (pyproject CLI tidak menyertakan NumPy).

REPO = "mahdyarief/paper-lib"
BRANCH = "main"
RAW = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}"

MANAGED_ROOT = Path(os.environ.get("JOSC_LIBRARY_ROOT") or
                    Path.home() / ".local/share/journal-scout/library").expanduser()
# The legacy paper CLI/MCP default is the downloadable cache, as before
# migration. It must never silently fall back to the managed active
# library. The managed library is used only when it is named explicitly:
# a --cache/--db/--index argument, or JOSC_LIBRARY_ROOT in the environment.
DEFAULT_CACHE = Path.home() / ".cache" / "paper-lib"


def explicit_root():
    """Bacalah JOSC_LIBRARY_ROOT hanya bila diisi eksplisit pada proses ini.

    Return None bila variabel tidak ada atau kosong. MANAGED_ROOT selalu
    punya nilai (berisi direktori aktif bawaan), jadi tidak boleh dipakai
    untuk memutuskan apakah pustaka terkelola dipilih pengguna.
    """
    raw = os.environ.get("JOSC_LIBRARY_ROOT")
    if not raw:
        return None
    return Path(raw).expanduser()


def default_cache():
    """Folder pustaka untuk launcher lama: argumen, lalu env eksplisit, lalu cache lama."""
    return explicit_root() or DEFAULT_CACHE


def default_db():
    return default_cache() / "pustaka.db"


def default_dense_index():
    root = explicit_root()
    if root is not None:
        return root / "indexes" / "dense.db"
    return DEFAULT_CACHE / "dense.db"


def github_fallback_allowed(allow_github=None):
    """True only on explicit opt-in: argument, else env PAPER_LIB_GITHUB_FALLBACK."""
    if allow_github is not None:
        return allow_github is True
    return os.environ.get("PAPER_LIB_GITHUB_FALLBACK", "").strip().lower() in {
        "1", "true", "yes", "on"}


def _github_blocked():
    return ValueError(
        "GitHub PDF fallback is off. Set PAPER_LIB_GITHUB_FALLBACK=1 "
        "(only for a repository you own and may access) or pass "
        "allow_github=True, or use a local managed library.")


def _token():
    t = os.environ.get("GITHUB_TOKEN")
    if t:
        return t
    if shutil.which("gh"):
        try:
            return subprocess.check_output(
                ["gh", "auth", "token"], text=True, stderr=subprocess.DEVNULL).strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            pass
    return ""


def _request(url):
    req = urllib.request.Request(url)
    token = _token()
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    req.add_header("User-Agent", "paper-lib-cli")
    return urllib.request.urlopen(req)


def _download(url, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    try:
        with _request(url) as r, tmp.open("wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            raise SystemExit(
                "Gagal mengakses repo private. Pastikan login: gh auth login "
                "atau set GITHUB_TOKEN dengan scope repo.")
        raise
    tmp.replace(target)


def ensure_db(cache=DEFAULT_CACHE, force=False, *, manifest=None):
    """Gunakan cache yang ada atau pasang artefak dari sumber tepercaya."""
    db = Path(cache).expanduser() / "pustaka.db"
    if db.is_file() and not force and manifest is None:
        return db
    if db.parent.resolve() == MANAGED_ROOT.resolve() or (db.parent / "paper").is_dir():
        raise ValueError("Use josc-library init or migrate for a managed library.")
    source = manifest or os.environ.get("PAPER_LIB_MANIFEST")
    if not source:
        raise ValueError(
            "Manifest belum dipilih. Gunakan paper cache --manifest PATH, "
            "atur PAPER_LIB_MANIFEST, atau gunakan --cache data untuk DB lokal.")
    from .artifacts import install_artifact
    token = os.environ.get("PAPER_LIB_ARTIFACT_TOKEN") if str(source).startswith("https://") else None
    return install_artifact(source, cache, token=token)


def connect(cache=DEFAULT_CACHE, force=False):
    db = ensure_db(cache, force)
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _scope(column, keys):
    """Filter sebelum LIMIT. Koleksi kosong tidak boleh membuka seluruh katalog."""
    if keys is None:
        return "1", []
    values = list(keys)
    if not values:
        return "0", []
    return column + " IN (" + ",".join("?" for _ in values) + ")", values


def search(con, *, doi=None, nama=None, kata_kunci=None, tahun=None,
           teks=None, isi_pdf=None, limit=10, keys=None):
    clause, args = _scope("p.key", keys)
    where = [clause]
    if doi:
        ascii_doi = unicodedata.normalize("NFKD", doi).encode("ascii", "ignore").decode()
        norm = re.sub("[^a-z0-9]", "", ascii_doi.lower())
        if not norm:
            return []
        where.append("p.doi_norm LIKE ?")
        args.append("%" + norm + "%")
    if nama:
        where.append("EXISTS (SELECT 1 FROM authors au WHERE au.paper_key=p.key "
                     "AND lower(au.name) LIKE ?)")
        args.append("%" + nama.lower() + "%")
    if kata_kunci:
        kw = "%" + kata_kunci.lower() + "%"
        where.append("(lower(p.title) LIKE ? OR lower(coalesce((SELECT group_concat(value,' ') "
                     "FROM fields WHERE paper_key=p.key AND name IN ('abstract','keywords')),'')) LIKE ? "
                     "OR lower(coalesce((SELECT abstract FROM paper_meta m WHERE m.paper_key=p.key),'')) LIKE ? "
                     "OR lower(coalesce((SELECT keywords FROM paper_meta m WHERE m.paper_key=p.key),'')) LIKE ? "
                     "OR lower(coalesce((SELECT topics FROM paper_meta m WHERE m.paper_key=p.key),'')) LIKE ?)")
        args.extend([kw] * 5)
    if tahun:
        where.append("p.year=?")
        args.append(tahun)
    if teks:
        where.append("p.key IN (SELECT key FROM papers_fts WHERE papers_fts MATCH ?)")
        args.append(teks)
    if isi_pdf:
        where.append("p.key IN (SELECT paper_key FROM paper_teks WHERE lower(teks) LIKE ?)")
        args.append("%" + isi_pdf.lower() + "%")

    sql = "SELECT p.key,p.title,p.author,p.year,p.doi,p.file_path FROM papers p"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY p.year DESC, p.key LIMIT ?"
    args.append(limit)
    return con.execute(sql, args).fetchall()


def stats(con):
    return {
        "entri": con.execute("SELECT COUNT(*) FROM papers").fetchone()[0],
        "pdf": con.execute("SELECT COUNT(*) FROM papers WHERE pdf_present=1").fetchone()[0],
        "metadata": con.execute("SELECT COUNT(*) FROM paper_meta").fetchone()[0],
    }


def download_pdf(key, cache=DEFAULT_CACHE, outdir=None, *, allow_github=None):
    """Copy a local PDF, or download it from GitHub only on explicit opt-in."""
    row = connect(cache).execute(
        "SELECT file_path FROM papers WHERE key=?", (key,)).fetchone()
    if not row or not row["file_path"]:
        raise SystemExit(f"Paper '{key}' tidak ditemukan atau tanpa PDF.")
    name = row["file_path"].replace("\\", "/").split("/")[-1]
    target = (Path(outdir) if outdir else Path.cwd()) / name
    if target.exists():
        print(f"Sudah ada: {target}")
        return target
    if (Path(cache) / "paper").is_dir():
        local = Path(cache) / "paper" / name
        if local.is_symlink() or not local.is_file():
            raise ValueError("Managed PDF unavailable.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with local.open("rb") as source, target.open("xb") as out:
            shutil.copyfileobj(source, out)
        print(f"Tersimpan: {target}")
        return target
    if not github_fallback_allowed(allow_github):
        raise _github_blocked()
    print(f"Mengunduh {name} ...")
    _download(f"{RAW}/paper/{name}", target)
    print(f"Tersimpan: {target}")
    return target


def pdf_url(key, cache=DEFAULT_CACHE, *, allow_github=None):
    row = connect(cache).execute(
        "SELECT file_path FROM papers WHERE key=?", (key,)).fetchone()
    if not row or not row["file_path"]:
        raise SystemExit(f"Paper '{key}' tidak ditemukan atau tanpa PDF.")
    name = row["file_path"].replace("\\", "/").split("/")[-1]
    if (Path(cache) / "paper").is_dir():
        return (Path(cache) / "paper" / name).absolute().as_uri()
    if not github_fallback_allowed(allow_github):
        raise _github_blocked()
    return f"{RAW}/paper/{name}"


def sitasi_atas(con, limit=10):
    return con.execute("""
        SELECT p.key, p.title, m.citation_count
        FROM paper_meta m
        JOIN papers p ON p.key = m.paper_key
        WHERE m.citation_count IS NOT NULL
        ORDER BY m.citation_count DESC, p.key
        LIMIT ?
    """, (limit,)).fetchall()


def sitasi_satu(con, key):
    return con.execute("""
        SELECT p.key, p.title, p.doi, m.citation_count
        FROM papers p
        LEFT JOIN paper_meta m ON m.paper_key = p.key
        WHERE p.key = ?
    """, (key,)).fetchone()


def graph_stats(con):
    return {
        "node": {r["kind"]: r["n"] for r in con.execute(
            "SELECT kind,count(*) n FROM graph_nodes GROUP BY kind")},
        "edge": {r["rel"]: r["n"] for r in con.execute(
            "SELECT rel,count(*) n FROM graph_edges GROUP BY rel")},
    }


def graph_related(con, key, limit=10):
    nid = f"paper:{key}"
    return con.execute("""
        SELECT n.id, n.kind, n.label, e.rel, e.weight
        FROM graph_edges e
        JOIN graph_nodes n ON n.id = CASE WHEN e.src=? THEN e.dst ELSE e.src END
        WHERE (e.src=? OR e.dst=?)
          AND n.id != ?
        ORDER BY e.weight DESC, n.label
        LIMIT ?
    """, (nid, nid, nid, nid, limit)).fetchall()


def graph_path(con, a, b, max_depth=6):
    rows = con.execute("""
        WITH RECURSIVE walk(node, path, depth) AS (
            SELECT ?, ?, 0
            UNION ALL
            SELECT e.dst, w.path || '>' || substr(e.dst, 7), w.depth + 1
            FROM walk w
            JOIN graph_edges e ON e.src = w.node
            WHERE w.depth < ? AND instr(w.path, '>' || substr(e.dst, 7) || '>') = 0
              AND e.dst LIKE 'paper:%'
        )
        SELECT path FROM walk WHERE node = ? ORDER BY depth LIMIT 1
    """, (f"paper:{a}", a, max_depth, f"paper:{b}")).fetchone()
    return rows[0].split(">") if rows else []


def _deserialize_sparse(blob):
    import numpy as np  # import lokal: hanya jalur semantik yang butuh NumPy
    dim = struct.unpack("<I", blob[:4])[0]
    out = np.zeros(dim, dtype="<f4")
    for off in range(4, len(blob), 8):
        idx, val = struct.unpack("<If", blob[off:off + 8])
        out[idx] = val
    return out


def semantic_search(con, query, limit=10, *, keys=None):
    import numpy as np  # import lokal: hanya jalur semantik yang butuh NumPy
    state = con.execute(
        "SELECT payload FROM tfidf_state WHERE model='tfidf-v1'").fetchone()
    if not state:
        return []
    vec = pickle.loads(state["payload"])
    q = vec.transform([query]).toarray().ravel().astype("<f4")

    clause, params = _scope("paper_key", keys)
    rows = con.execute(
        "SELECT paper_key,vector FROM embeddings WHERE model='tfidf-v1' AND " + clause,
        params).fetchall()
    if not rows:
        return []
    keys = [r["paper_key"] for r in rows]
    matrix = np.vstack([_deserialize_sparse(r["vector"]) for r in rows])
    if q.size != matrix.shape[1]:
        q = np.pad(q, (0, matrix.shape[1] - q.size))
    scores = matrix @ q / (np.linalg.norm(matrix, axis=1) * np.linalg.norm(q) + 1e-9)
    order = np.argsort(-scores)[:limit]
    return [{"key": keys[i], "score": float(scores[i])} for i in order]


def _fold(text):
    """Lipat aksen + huruf kecil seperti tokenizer bawaan FTS5 (unicode61).

    unicode61 bawaan membuang diakritik (cafe cocok dengan café) dan
    memecah token pada setiap karakter bukan huruf/angka, untuk semua
    skrip Unicode (termasuk Yunani). Fungsi ini dipakai BERSAMA oleh
    query FTS dan pencocok cuplikan agar keduanya tidak bisa berbeda
    pendapat tentang token apa yang cocok.

    Dua penyesuaian agar sama dengan unicode61:
    - NFD (bukan NFKD): unicode61 tidak melipat bentuk kompatibilitas,
      jadi α₁ (subskrip U+2081, kategori No) tetap α₁ — NFKD akan
      mengubahnya menjadi α1, token yang tidak cocok dengan indeks.
    - ς (sigma akhir) dilipat ke σ: unicode61 menyatukan ketiga bentuk
      sigma (Σ/σ/ς), sedangkan str.lower() mempertahankan ς di akhir kata.
    """
    dec = unicodedata.normalize("NFD", str(text or ""))
    folded = "".join(c for c in dec if not unicodedata.combining(c))
    return folded.lower().replace("ς", "σ").replace("ϰ", "κ")


# Satu token = runtunan karakter kata Unicode selain '_' (huruf/angka
# semua skrip, mis. α/β/κ/₁, sesuai kategori token unicode61). '_' dan
# pemisah lain ('-', apostrof, titik) memecah token.
_TOKEN_RE = re.compile(r"[^\W_]+")


def _query_tokens(query):
    """Token query dalam bentuk kanonis FTS5.

    Kembalikan list (token, prefix): prefix=True bila token asli diakhiri
    '*' (wildcard FTS5: cocokkan awal token). Tanda kutip dibuang, token
    operator FTS-FTS (AND/OR/NOT/NEAR) dibuang, pemisah apa pun termasuk
    '-' dan '_' memecah token. Token tanpa huruf/angka dibuang.
    """
    out = []
    for raw in _fold(query).replace('"', " ").split():
        prefix = raw.endswith("*")
        for tok in _TOKEN_RE.findall(raw.rstrip("*")):
            if tok.upper() in {"AND", "OR", "NOT", "NEAR"}:
                continue
            out.append((tok, prefix))
    return out


def _fts_query(query):
    """Bungkus token kanonis (_query_tokens) agar aman dari sintaks FTS5.

    Token tanpa huruf/angka dibuang, jadi query aneh menghasilkan daftar
    kosong, bukan error SQL. Wildcard '*' dipertahankan sebagai prefix.
    """
    out = []
    for tok, prefix in _query_tokens(query):
        out.append(f'"{tok}"*' if prefix else f'"{tok}"')
    return " AND ".join(out)




def _chunk_pages(con):
    """Tetap dukung katalog sebelum migrasi nomor halaman."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(paper_chunks)")}
    if {"page_start", "page_end"} <= cols:
        return "chunks.page_start, chunks.page_end"
    return "NULL AS page_start, NULL AS page_end"


def _chunk_columns(con):
    return "f.paper_key, f.idx, f.teks, chunks.mulai, chunks.selesai, " + _chunk_pages(con)


def _text_tokens(words):
    """Token FTS5 per kata tampilan: list per kata dari list token kanonis.

    Kata 'harness-engineering' menjadi ['harness', 'engineering'],
    seperti yang dilihat FTS5. Aksen dilipat (_fold).
    """
    return [_TOKEN_RE.findall(_fold(w)) for w in words]


def make_snippets(teks, query, context_words=8, max_snippets=3):
    """Cuplikan di sekitar istilah query (bukan 40 kata pertama saja).

    Semua istilah query terwakili dulu: jendela dipilih secara serakah
    per cakupan istilah yang belum terwakili, bukan urutan kemunculan.
    Jadi 'harness engineering' tidak lagi tenggelam oleh banyak
    kemunculan 'harness' di awal chunk. Token memakai aturan yang sama
    dengan FTS5 (_fold/_query_tokens): kutip dan wildcard dibuang/
    dihormati, '-' dan '_' memecah token, aksen dilipat.
    Batas penggalan boleh naik di atas max_snippets hanya bila perlu
    untuk mewakili semua istilah (maks 8 penggalan). Bagian terpotong
    ditandai '…'. Teks kosong/gagal cocok mengembalikan ''.
    """
    text = " ".join(str(teks or "").split())
    if not text:
        return ""
    words = text.split()
    qtokens = _query_tokens(query)
    if not qtokens:
        return ""
    # Istilah unik; token wildcard cocok sebagai prefix token teks.
    terms = []
    seen = set()
    for tok, prefix in qtokens:
        key = (tok, prefix)
        if key not in seen:
            seen.add(key)
            terms.append(key)
    wtokens = _text_tokens(words)
    # posisi kata -> istilah yang cocok di kata itu
    hits_at = []  # (word_idx, term_key)
    for wi, toks in enumerate(wtokens):
        for tok in toks:
            for key in terms:
                t, prefix = key
                if tok == t or (prefix and tok.startswith(t)):
                    hits_at.append((wi, key))
    if not hits_at:
        return ""
    def _window(wi):
        return (max(0, wi - context_words), min(len(words), wi + context_words + 1))
    # Kandidat jendela: satu per kemunculan, digabung bila tumpang tindih.
    cand = []
    covered_terms = {}
    for wi, key in hits_at:
        lo, hi = _window(wi)
        if cand and lo <= cand[-1][1]:
            cand[-1][1] = max(cand[-1][1], hi)
            cand[-1][2].add(key)
        else:
            cand.append([lo, hi, {key}])
        covered_terms.setdefault(key, []).append(len(cand) - 1)
    # Pilih serakah: jendela yang mencakup istilah belum terwakili terbanyak.
    limit = max(max_snippets, min(len(terms), 8))
    chosen = []
    covered = set()
    pool = list(range(len(cand)))
    while pool and len(chosen) < limit and covered != set(terms):
        best = max(pool, key=lambda i: (len(cand[i][2] - covered), -cand[i][0]))
        if not (cand[best][2] - covered):
            break
        chosen.append(best)
        covered |= cand[best][2]
        pool.remove(best)
    if not chosen:
        return ""
    # Isi sisa slot dengan jendela terawal yang belum dipilih (konteks ekstra).
    for i in pool:
        if len(chosen) >= max_snippets:
            break
        chosen.append(i)
    chosen.sort(key=lambda i: cand[i][0])
    parts = []
    for i in chosen:
        lo, hi, _ = cand[i]
        seg = " ".join(words[lo:hi])
        if lo > 0:
            seg = "…" + seg
        if hi < len(words):
            seg = seg + "…"
        parts.append(seg)
    return " … ".join(parts)


def search_chunks(con, query, limit=10, *, keys=None):
    """Cari potongan teks paper via BM25 FTS5; hasil terurut paling relevan.

    Setiap hasil membawa field lama (paper_key, idx, teks penuh, mulai,
    selesai, skor) plus 'cuplikan' di sekitar istilah dan page_start/
    page_end (None bila DB lama atau sumber tanpa batas halaman).
    """
    q = _fts_query(query)
    if not q:
        return []
    clause, params = _scope("f.paper_key", keys)
    rows = con.execute(f"""
        SELECT {_chunk_columns(con)},
               bm25(chunks_fts) AS skor
        FROM chunks_fts f
        JOIN paper_chunks chunks
          ON chunks.paper_key = f.paper_key AND chunks.idx = f.idx
        WHERE chunks_fts MATCH ? AND {clause}
        ORDER BY skor
        LIMIT ?
    """, (q, *params, limit)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["cuplikan"] = make_snippets(d.get("teks", ""), query) or chunk_ringkas(d.get("teks", ""))
        if "page_start" not in d:
            d["page_start"], d["page_end"] = None, None
        out.append(d)
    return out


def format_pages(hit):
    """Label halaman fisik PDF; 'halaman ?' bila sumber tanpa batas terpecaya."""
    ps, pe = hit.get("page_start"), hit.get("page_end")
    if ps is None or pe is None:
        return "halaman ?"
    return f"halaman {ps}" if ps == pe else f"halaman {ps}-{pe}"


def chunk_ringkas(teks, kata=40):
    bagian = str(teks or "").split()
    if len(bagian) <= kata:
        return " ".join(bagian)
    return " ".join(bagian[:kata]) + " …"
