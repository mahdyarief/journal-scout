#!/usr/bin/env python3
"""Diagnosis lokal paper-lib (Worker 1): bandingkan BibTeX, PDF, dan DB per kunci.

Kontrak (disepakati tiga worker):
  inspect_library(root, db_path) -> list of findings, each a dict with keys
  code, key, severity, message. Daftar kosong = lulus.

severity: "error" untuk masalah wajib, "warning" untuk hal opsional
(node graf eksternal, metadata OpenAlex). Kode keluar CLI: 0 lulus,
1 ada error, 2 kesalahan penggunaan (argparse).

DB dibuka read-only (mode=ro); DB yang hilang menghasilkan temuan
db_missing tanpa membuat berkas apa pun. Modul ini hanya memakai
stdlib agar bisa diimpor setelah instalasi paket CLI di luar repo.
"""
import argparse
import hashlib
import re
import sqlite3
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote

REQUIRED_TABLES = ("papers", "paper_teks", "embeddings", "paper_chunks",
                   "chunks_fts", "papers_fts", "graph_nodes")
OPTIONAL_TABLES = ("paper_meta",)  # metadata OpenAlex: opsional


def _norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _parse_entries(text):
    return [e for e in re.split(r"\n(?=@)", text) if re.match(r"@\w+\s*\{", e)]


def _field(entry, name):
    m = re.search(r"\b" + re.escape(name) + r"\s*=\s*\{", entry, re.I)
    if not m:
        return ""
    i, depth = m.end(), 1
    while i < len(entry) and depth:
        if entry[i] == "{":
            depth += 1
        elif entry[i] == "}":
            depth -= 1
        i += 1
    return entry[m.end():i - 1].strip()


def _key(entry):
    m = re.match(r"@\w+\s*\{\s*([^,\s]+)", entry)
    return m.group(1) if m else ""


def _etype(entry):
    m = re.match(r"@(\w+)", entry)
    return m.group(1).lower() if m else "misc"


def _finding(findings, code, key, severity, message):
    findings.append({"code": code, "key": key or "",
                     "severity": severity, "message": message})


def _ro_connect(db_path):
    uri = "file:" + quote(str(db_path)) + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.execute("PRAGMA query_only=ON")
    return con


def _table_exists(con, name):
    return con.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?",
        (name,)).fetchone() is not None


def _scalar(con, sql, args=()):
    return con.execute(sql, args).fetchone()[0]


def inspect_library(root, db_path=None):
    """Periksa koleksi di root secara dua arah per citation key.

    root: folder paper-lib (berisi data/pustaka.bib dan paper/*.pdf).
    db_path: path SQLite eksplisit; default root/data/pustaka.db.
    Tidak pernah menulis/membuat berkas.
    """
    root = Path(root)
    db_path = Path(db_path) if db_path is not None else root / "data" / "pustaka.db"
    findings = []

    # --- BibTeX ---
    bib_path = root / "data" / "pustaka.bib"
    entries = {}
    bib_dup = []
    if not bib_path.is_file():
        _finding(findings, "bib_missing", "", "error",
                 f"Berkas BibTeX tidak ada: {bib_path}")
    else:
        for e in _parse_entries(bib_path.read_text(encoding="utf-8")):
            k = _key(e)
            if not k:
                continue
            if k in entries:
                bib_dup.append(k)
            else:
                entries[k] = e
    bib_keys = set(entries)
    for k in sorted(set(bib_dup)):
        _finding(findings, "duplicate_key", k, "error",
                 f"Citation key ganda di BibTeX: {k}")

    def bib_field(k, name):
        return _field(entries[k], name) if k in entries else ""

    for k in sorted(bib_keys):
        e = entries[k]
        for name in ("title", "year"):
            if not _field(e, name):
                _finding(findings, "bib_missing_field", k, "error",
                         f"[{k}] tidak punya field {name}")
        if not (_field(e, "author") or _field(e, "editor") or _etype(e) == "misc"):
            _finding(findings, "bib_missing_field", k, "error",
                     f"[{k}] tidak punya author/editor")
        if not _field(e, "note"):
            _finding(findings, "bib_missing_field", k, "error",
                     f"[{k}] tidak punya note")
        f = _field(e, "file")
        if not f:
            _finding(findings, "missing_link", k, "error",
                     f"[{k}] tidak punya field file (tautan ke PDF hilang)")
        else:
            base = Path(f.replace("\\", "/")).name
            if base != f"{k}.pdf":
                _finding(findings, "name_mismatch", k, "error",
                         f"[{k}] nama file beda dari kunci: {base} "
                         f"(harap {k}.pdf); verifikasi identitas sebelum rename")

    for label, code, getter in (
            ("DOI", "duplicate_doi", lambda e: _field(e, "doi").lower()),
            ("judul", "duplicate_title", lambda e: _norm(_field(e, "title")))):
        groups = defaultdict(list)
        for k in sorted(bib_keys):
            v = getter(entries[k])
            if v and (label == "DOI" or len(v) > 20):
                groups[v].append(k)
        for v, ks in groups.items():
            if len(ks) > 1:
                for k in ks[1:]:
                    _finding(findings, code, k, "error",
                             f"{label} ganda: {v} -> {', '.join(ks)}")

    # --- PDF di disk ---
    pdf_dir = root / "paper"
    pdfs = sorted(pdf_dir.glob("*.pdf")) if pdf_dir.is_dir() else []
    linked_names = set()
    for k in sorted(bib_keys):
        f = bib_field(k, "file")
        if f:
            linked_names.add(Path(f.replace("\\", "/")).name)
    for p in pdfs:
        if p.name not in linked_names and p.stem not in bib_keys:
            _finding(findings, "pdf_orphan", p.stem, "error",
                     f"PDF tanpa entri BibTeX: {p.name}")
    for k in sorted(bib_keys):
        f = bib_field(k, "file")
        if f:
            base = Path(f.replace("\\", "/")).name
            if not (pdf_dir / base).is_file():
                _finding(findings, "missing_target", k, "error",
                         f"[{k}] target file tidak ada di paper/: {base}")

    # --- DB (read-only) ---
    if not db_path.is_file():
        _finding(findings, "db_missing", "", "error",
                 f"Database tidak ada: {db_path} (diagnosis dibuat tanpa membuat berkas)")
        return findings

    try:
        con = _ro_connect(db_path)
    except sqlite3.Error as exc:
        _finding(findings, "db_error", "", "error", f"Database tidak bisa dibuka: {exc}")
        return findings
    try:
        return _inspect_db(con, findings, entries, bib_keys, pdf_dir)
    finally:
        con.close()


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _inspect_db(con, findings, entries, bib_keys, pdf_dir=None):
    have = {t: _table_exists(con, t) for t in REQUIRED_TABLES + OPTIONAL_TABLES}
    for t in REQUIRED_TABLES:
        if not have[t]:
            _finding(findings, "db_missing_table", "", "error",
                     f"Tabel wajib hilang dari DB: {t}")
    for t in OPTIONAL_TABLES:
        if not have[t]:
            _finding(findings, "db_optional_table_missing", "", "warning",
                     f"Tabel opsional (metadata OpenAlex) tidak ada: {t}")
    if not have["papers"]:
        return findings

    def bib_field(k, name):
        return _field(entries[k], name) if k in entries else ""

    db_keys = {r[0] for r in con.execute("SELECT key FROM papers")}
    for k in sorted(bib_keys - db_keys):
        _finding(findings, "db_missing_paper", k, "error",
                 f"[{k}] ada di BibTeX tapi tidak di DB (belum dibangun ulang?)")
    for k in sorted(db_keys - bib_keys):
        _finding(findings, "db_extra_paper", k, "error",
                 f"[{k}] ada di DB tapi tidak di BibTeX")

    # Nama file di DB vs BibTeX (<key>.pdf): turunan usang bila beda.
    for k, fp in con.execute("SELECT key, file_path FROM papers"):
        if not fp:
            continue
        base = Path(fp.replace("\\", "/")).name
        bib_base = Path(bib_field(k, "file").replace("\\", "/")).name if bib_field(k, "file") else ""
        if base != f"{k}.pdf" or (bib_base and base != bib_base):
            _finding(findings, "name_mismatch", k, "error",
                     f"[{k}] papers.file_path beda nama: {base} "
                     f"(BibTeX: {bib_base or '-'}, harap {k}.pdf)")

    # Duplikasi di DB (DOI/title/sha256 ternormalisasi bila kolomnya ada).
    cols = {r[1] for r in con.execute("PRAGMA table_info(papers)")}

    # SHA-256 PDF aktual di disk vs papers.sha256 di DB (kolom sha256 bila ada).
    # PDF yang nama file DB-nya usang sudah dilaporkan name_mismatch di atas;
    # di sini bandingkan isi berkas dengan hash tersimpan per kunci.
    if "sha256" in cols and pdf_dir is not None:
        for k, fp, sha_db in con.execute(
                "SELECT key, file_path, sha256 FROM papers"):
            if not sha_db:
                _finding(findings, "sha_missing", k, "error",
                         f"[{k}] papers.sha256 kosong di DB")
                continue
            bib_f = bib_field(k, "file")
            name = (Path(bib_f.replace("\\", "/")).name if bib_f
                    else (Path(fp.replace("\\", "/")).name if fp else ""))
            target = pdf_dir / name if name else None
            if target is None or not target.is_file():
                continue  # sudah dilaporkan missing_target/name_mismatch
            if _sha256_file(target) != sha_db.lower():
                _finding(findings, "sha_mismatch", k, "error",
                         f"[{k}] SHA-256 PDF aktual beda dengan DB untuk {name}")

    for col, code in (("doi_norm", "duplicate_doi"), ("title_norm", "duplicate_title"),
                      ("sha256", "duplicate_sha256")):
        if col not in cols:
            continue
        for v, ks in _dup_groups(con, col):
            for k in ks[1:]:
                _finding(findings, code, k, "error", f"Duplikat {col} {v}: {', '.join(ks)}")

    if have["paper_teks"]:
        for k in sorted(db_keys):
            row = con.execute("SELECT teks FROM paper_teks WHERE paper_key=?",
                              (k,)).fetchone()
            if row is None:
                _finding(findings, "text_missing", k, "error",
                         f"[{k}] belum ada teks hasil ekstraksi")
            elif not (row[0] or "").strip():
                _finding(findings, "text_empty", k, "error",
                         f"[{k}] teks hasil ekstraksi kosong")
        for (k,) in con.execute(
                "SELECT paper_key FROM paper_teks WHERE paper_key NOT IN "
                "(SELECT key FROM papers)"):
            _finding(findings, "stale_derived", k, "error",
                     f"[{k}] teks ada untuk paper yang tidak ada di DB")

    if have["embeddings"]:
        cols_e = {r[1] for r in con.execute("PRAGMA table_info(embeddings)")}
        model_filter = " AND model='tfidf-v1'" if "model" in cols_e else ""
        for k in sorted(db_keys):
            n = _scalar(con, f"SELECT count(*) FROM embeddings WHERE paper_key=?{model_filter}", (k,))
            if not n:
                _finding(findings, "vector_missing", k, "error",
                         f"[{k}] belum ada vektor TF-IDF")
        for (k,) in con.execute(
                f"SELECT DISTINCT paper_key FROM embeddings WHERE paper_key NOT IN "
                f"(SELECT key FROM papers){model_filter}"):
            _finding(findings, "stale_derived", k, "error",
                     f"[{k}] vektor ada untuk paper yang tidak ada di DB")

    if have["paper_chunks"]:
        counts = dict(con.execute(
            "SELECT paper_key, count(*) FROM paper_chunks GROUP BY paper_key"))
        for k in sorted(db_keys):
            if not counts.get(k):
                _finding(findings, "chunk_missing", k, "error",
                         f"[{k}] belum ada chunk")
        for k in sorted(set(counts) - db_keys):
            _finding(findings, "stale_derived", k, "error",
                     f"[{k}] chunk ada untuk paper yang tidak ada di DB")
        if have["chunks_fts"]:
            # Bandingkan isi per baris (paper_key, idx, teks), bukan hanya jumlah.
            # FTS5 menyimpan teks apa adanya; mismatch idx/teks = turunan usang.
            try:
                src_rows = [(r[0], r[1], r[2]) for r in con.execute(
                    "SELECT paper_key, idx, teks FROM paper_chunks")]
                fts_rows = [(r[0], r[1], r[2]) for r in con.execute(
                    "SELECT paper_key, idx, teks FROM chunks_fts")]
            except sqlite3.Error as exc:
                # Jangan sembunyikan: kegagalan kueri FTS adalah temuan wajib.
                _finding(findings, "chunk_fts_query_error", "", "error",
                         f"Gagal memeriksa chunks_fts: {exc}")
                src_rows = fts_rows = []
            # Counter, bukan set: baris identik yang terduplikasi di salah satu
            # sisi harus ketahuan sebagai multiplicity beda, bukan lenyap.
            src = Counter(src_rows)
            fts = Counter(fts_rows)
            for row in sorted((src - fts).elements()):
                _finding(findings, "chunk_fts_mismatch", row[0], "error",
                         f"[{row[0]}] chunk idx={row[1]} ada di paper_chunks "
                         f"sebanyak {src[row]}x tapi di chunks_fts {fts[row]}x")
            for row in sorted((fts - src).elements()):
                _finding(findings, "chunk_fts_mismatch", row[0], "error",
                         f"[{row[0]}] chunk idx={row[1]} ada di chunks_fts "
                         f"sebanyak {fts[row]}x tapi di paper_chunks {src[row]}x")

    if have["papers_fts"]:
        fts_keys = {r[0] for r in con.execute("SELECT key FROM papers_fts")}
        for k in sorted(db_keys - fts_keys):
            _finding(findings, "stale_derived", k, "error",
                     f"[{k}] tidak ada di papers_fts (turunan usang)")
        for k in sorted(fts_keys - db_keys):
            _finding(findings, "stale_derived", k, "error",
                     f"[{k}] ada di papers_fts tapi tidak di papers (turunan usang)")

    if have["graph_nodes"]:
        cols_g = {r[1] for r in con.execute("PRAGMA table_info(graph_nodes)")}
        if "kind" in cols_g and "ref_key" in cols_g:
            local_keys = set()
            for kind, ref in con.execute("SELECT kind, ref_key FROM graph_nodes"):
                if kind == "paper" and ref:
                    local_keys.add(ref)
            for k in sorted(db_keys - local_keys):
                _finding(findings, "graph_node_missing", k, "error",
                         f"[{k}] tidak punya node paper lokal di graph_nodes")
            # Node paper yang ref_key-nya bukan paper lokal = node eksternal
            # (mis. OpenAlex W-id): hanya warning, bukan kegagalan wajib.
            for ref in sorted(local_keys - db_keys - bib_keys):
                _finding(findings, "external_graph_node", ref, "warning",
                         f"Node graf eksternal tanpa paper lokal: {ref} (opsional)")

    if have["paper_meta"]:
        # paper_meta/global OpenAlex bersifat opsional: tidak ada temuan per kunci.
        pass
    return findings


def _dup_groups(con, col):
    groups = defaultdict(list)
    for v, k in con.execute(f"SELECT {col}, key FROM papers"):
        if v:
            groups[v].append(k)
    return [(v, sorted(ks)) for v, ks in sorted(groups.items()) if len(ks) > 1]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="paper doctor",
                                 description="Diagnosis lokal katalog paper-lib (tanpa unduhan)")
    ap.add_argument("--root", default=".", help="folder paper-lib (default: .)")
    ap.add_argument("--db", default=None, help="path SQLite (default: <root>/data/pustaka.db)")
    a = ap.parse_args(argv)
    findings = inspect_library(a.root, a.db)
    for f in findings:
        key = f" {f['key']}" if f["key"] else ""
        print(f"{f['severity'].upper()} {f['code']}{key}: {f['message']}")
    errors = sum(1 for f in findings if f["severity"] == "error")
    warnings = sum(1 for f in findings if f["severity"] == "warning")
    print(f"masalah wajib: {errors} | peringatan: {warnings}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
