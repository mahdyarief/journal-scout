"""Chunk original text and update FTS in the caller's transaction."""
import bisect
import hashlib
import re
from datetime import datetime, timezone

TARGET_WORDS = 500
OVERLAP_WORDS = 75


def _word_spans(text):
    return [(m.start(), m.end()) for m in re.finditer(r"\S+", text)]


def page_map(text):
    """Peta offset karakter -> nomor halaman fisik PDF (mulai 1).

    Dihitung dari teks asli (sebelum normalisasi/pemecahan kata) memakai
    pemisah halaman form-feed dari pdftotext. Pemisah terakhir yang tidak
    diikuti kata apa pun tidak membuat halaman fiktif. Bila teks tidak
    memuat pemisah sama sekali (mis. OCR tanpa batas halaman), kembalikan
    None: pemanggil wajib menyimpan NULL, bukan menebak halaman 1.
    """
    if "\f" not in text:
        return None
    starts = [0]
    pos = text.find("\f")
    while pos != -1:
        starts.append(pos + 1)
        pos = text.find("\f", pos + 1)
    # Pemisah di ujung teks (teks sesudahnya kosong) tidak membuat halaman baru.
    while len(starts) > 1 and not text[starts[-1]:].strip():
        starts.pop()
    return starts


def page_range(page_starts, mulai, selesai):
    """(page_start, page_end) fisik untuk rentang offset [mulai, selesai).

    page_starts None -> (None, None). Offset pada posisi pemisah dihitung
    milik halaman berikutnya (mulai == start halaman baru). Chunk kosong
    tidak pernah dipanggil di sini.
    """
    if page_starts is None:
        return (None, None)
    first = bisect.bisect_right(page_starts, mulai)  # halaman mulai ada di
    last_pos = max(mulai, selesai - 1)
    last = bisect.bisect_right(page_starts, last_pos)
    return (first, last)


def _prefer_break(text, words, lo, hi):
    """Pilih akhir chunk di batas paragraf/kalimat bila ada di 20% terakhir."""
    if hi - lo < 2:
        return hi
    floor = lo + max(1, int((hi - lo) * 0.8))
    for i in range(hi - 1, floor - 1, -1):
        end = words[i][1]
        nxt = text[end:end + 2]
        prev = text[end - 1:end]
        if nxt.startswith("\n"):
            return i + 1
        if prev in ".!?" and (not nxt or nxt[0].isspace()):
            return i + 1
    return hi


def chunk_text(text, target_words=TARGET_WORDS, overlap_words=OVERLAP_WORDS):
    """Kembalikan list chunk dengan offset karakter asli ke `text`.

    Setiap chunk juga membawa page_start/page_end (nomor halaman fisik
    PDF mulai 1, atau None bila sumber tidak punya batas halaman yang
    dapat dipercaya). Rentang dihitung dari `text` asli sebelum
    pemecahan, sehingga chunk lintas halaman menunjukkan dua nomor.
    """
    words = _word_spans(text)
    n = len(words)
    if not n:
        return []
    if overlap_words >= target_words:
        raise ValueError("overlap_words harus lebih kecil dari target_words")
    pages = page_map(text)
    out = []
    start = 0
    while start < n:
        raw_end = min(start + target_words, n)
        end = _prefer_break(text, words, start, raw_end)
        mulai = words[start][0]
        selesai = words[end - 1][1]
        ps, pe = page_range(pages, mulai, selesai)
        out.append({
            "teks": text[mulai:selesai],
            "mulai": mulai,
            "selesai": selesai,
            "kata": end - start,
            "page_start": ps,
            "page_end": pe,
        })
        if end >= n:
            break
        start = max(end - overlap_words, start + 1)
    return out


def _version_hash(text, target_words, overlap_words):
    # v2: perubahan skema (page_start/page_end dicabut dari peta halaman).
    # Hash lama (v1) tidak cocok sehingga semua paper dibangun ulang sekali
    # pada migrasi pertama; sesudah itu inkremental seperti biasa.
    h = hashlib.sha256()
    h.update(text.encode("utf-8"))
    h.update(f"|v2|{target_words}|{overlap_words}".encode())
    return h.hexdigest()


def build_one(con, paper_key, force=False,
              target_words=TARGET_WORDS, overlap_words=OVERLAP_WORDS):
    """Bangun ulang chunk satu paper. Return jumlah chunk, 0 bila dilewati."""
    row = con.execute(
        "SELECT teks FROM paper_teks WHERE paper_key=?", (paper_key,)).fetchone()
    if not row or not (row["teks"] or "").strip():
        return 0
    teks = row["teks"]
    h = _version_hash(teks, target_words, overlap_words)
    state = con.execute(
        "SELECT hash FROM chunks_state WHERE paper_key=?", (paper_key,)).fetchone()
    if state and state["hash"] == h and not force:
        return 0

    chunks = chunk_text(teks, target_words, overlap_words)
    if not chunks:
        return 0
    now = datetime.now(timezone.utc).isoformat()
    con.execute("DELETE FROM chunks_fts WHERE paper_key=?", (paper_key,))
    con.execute("DELETE FROM paper_chunks WHERE paper_key=?", (paper_key,))
    for i, c in enumerate(chunks):
        con.execute(
            "INSERT INTO paper_chunks(paper_key,idx,teks,mulai,selesai,kata,hash,dibuat,page_start,page_end) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (paper_key, i, c["teks"], c["mulai"], c["selesai"], c["kata"], h, now,
             c.get("page_start"), c.get("page_end")),
        )
        con.execute(
            "INSERT INTO chunks_fts(teks,paper_key,idx) VALUES(?,?,?)",
            (c["teks"], paper_key, i),
        )
    con.execute(
        "INSERT INTO chunks_state(paper_key,hash,n_chunk,dibuat) VALUES(?,?,?,?) "
        "ON CONFLICT(paper_key) DO UPDATE SET hash=excluded.hash, "
        "n_chunk=excluded.n_chunk, dibuat=excluded.dibuat",
        (paper_key, h, len(chunks), now),
    )
    return len(chunks)
