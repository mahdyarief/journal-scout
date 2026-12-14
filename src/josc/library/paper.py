#!/usr/bin/env python3
"""Cari paper, kelola proyek penelitian, dan pasang katalog lokal."""
import argparse
import json
import os
import sqlite3
import sys
from contextlib import ExitStack
from pathlib import Path

from . import paperlib


def _doctor(args):
    """Jalankan diagnosis Worker 1 lokal; tidak pernah mengunduh cache.

    Kode keluar: 0 lulus, 1 ada masalah wajib (severity=error) atau
    modul diagnosis tidak tersedia, 2 kesalahan penggunaan (argparse).
    """
    root = Path(args.root)
    if args.db is not None:
        db_path = Path(args.db)
    elif (root / "data" / "pustaka.db").exists():
        db_path = root / "data" / "pustaka.db"
    else:
        db_path = paperlib.default_cache() / "pustaka.db"
    try:
        from .doctor import inspect_library
    except ImportError as e:
        print(f"paper doctor: modul diagnosis (josc.library.doctor) tidak tersedia: {e}", file=sys.stderr)
        print("Diagnosis tidak dijalankan; ini bukan kelulusan.", file=sys.stderr)
        return 1
    try:
        findings = inspect_library(root, db_path)
    except Exception as e:  # diagnosis gagal = masalah wajib, bukan lulus
        print(f"paper doctor: gagal memeriksa {root} / {db_path}: {e}", file=sys.stderr)
        return 1
    findings = list(findings or [])
    has_error = any(str(f.get("severity", "")).lower() == "error" for f in findings)
    if args.json:
        print(json.dumps(findings, ensure_ascii=False, indent=2))
    elif not findings:
        print("OK: tidak ada temuan")
    else:
        for f in findings:
            print(f"{f.get('severity','?')} | {f.get('code','?')} | {f.get('key') or '-'} | {f.get('message','')}")
    return 1 if has_error else 0


def _research_parser(sub):
    from .research_store import DECISIONS, STATUSES

    group = sub.add_parser("collection", help="kelola koleksi proyek lokal")
    actions = group.add_subparsers(dest="action", required=True)
    for action in ("create", "list", "add", "remove", "show", "backup"):
        cmd = actions.add_parser(action)
        if action == "backup":
            cmd.add_argument("destination", type=Path)
        elif action != "list":
            cmd.add_argument("collection")
        if action in ("add", "remove"):
            cmd.add_argument("key")

    for name, help_text in {
        "mark": "ubah status baca atau keputusan seleksi",
        "read": "tandai sudah dibaca di proyek",
        "note": "tambahkan catatan untuk versi PDF saat ini",
        "notes": "lihat catatan dan perubahan versi PDF",
    }.items():
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--collection", required=True, help="nama proyek")
        cmd.add_argument("key", nargs="?" if name == "notes" else None)
        if name == "note":
            cmd.add_argument("text")
            cmd.add_argument("--page", type=int)
        if name == "mark":
            cmd.add_argument("--status", choices=STATUSES)
            cmd.add_argument("--decision", choices=DECISIONS)


def _store(args):
    from .research_store import ResearchStore
    path = args.research_db.expanduser().resolve()
    for name in ("pustaka.db", "pustaka.db.previous", "pustaka.db.bak"):
        db = args.cache / name
        if path == db.resolve() or (path.exists() and db.exists() and path.samefile(db)):
            raise ValueError("Gunakan berkas berbeda untuk data penelitian dan katalog.")
    return ResearchStore(path)


def _research(args):
    action = args.action if args.cmd == "collection" else args.cmd
    name = getattr(args, "collection", None)
    with ExitStack() as stack:
        if action in ("add", "show", "note", "notes"):
            catalog = paperlib.connect(args.cache, force=args.refresh)
            stack.callback(catalog.close)
        store = stack.enter_context(_store(args))
        if action == "list":
            result = store.collections()
        elif action == "backup":
            result = {"backup": str(store.backup(args.destination))}
        elif action == "show":
            result = store.items(name, catalog)
        elif action == "notes":
            result = store.notes(name, catalog, key=args.key)
        elif action == "note":
            result = {"id": store.note(name, args.key, args.text, catalog, page=args.page)}
        else:
            if action == "create":
                store.create(name)
            elif action == "add":
                store.add(name, args.key, catalog)
            elif action == "remove":
                store.remove(name, args.key)
            elif action == "read":
                store.mark(name, args.key, status="read")
            elif action == "mark":
                if not args.status and not args.decision:
                    raise ValueError("Pilih --status atau --decision.")
                store.mark(name, args.key, status=args.status, decision=args.decision)
            result = {"collection": name, "action": action, "key": getattr(args, "key", None)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main():
    try:
        return _run()
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"paper: {exc}", file=sys.stderr)
        return 1
    except ModuleNotFoundError as exc:
        if exc.name not in ("numpy", "sklearn", "scipy"):
            raise
        print("Pencarian TF-IDF memerlukan Python 3.11+ dan ekstra library. "
              "Jalankan uv sync --extra library (atau pip install '.[library]') dari akar repo.", file=sys.stderr)
        return 1


def _run():
    ap = argparse.ArgumentParser(prog="paper", description="Pustaka paper dan koleksi penelitian lokal")
    ap.add_argument("--cache", type=Path, default=None,
                    help="folder pustaka atau cache DB (default: JOSC_LIBRARY_ROOT bila env terisi, selain itu ~/.cache/paper-lib)")
    ap.add_argument("--refresh", action="store_true", help="pasang ulang DB dari PAPER_LIB_MANIFEST")
    default_data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    ap.add_argument("--research-db", type=Path, help="lokasi data penelitian pribadi",
                    default=os.environ.get("PAPER_LIB_RESEARCH_DB") or default_data / "paper-lib/research.db")
    sub = ap.add_subparsers(dest="cmd")
    _research_parser(sub)
    from . import review_cli
    review_cli.register(sub)

    sub.add_parser("stats", help="ringkasan isi katalog")
    cache = sub.add_parser("cache", help="pasang artefak DB atau pulihkan versi sebelumnya")
    choice = cache.add_mutually_exclusive_group()
    choice.add_argument("--manifest", help="manifest lokal atau URL HTTPS tepercaya")
    choice.add_argument("--rollback", action="store_true")
    artifact = sub.add_parser("artifact", help="buat paket privat tanpa mengunggah")
    create = artifact.add_subparsers(dest="action", required=True).add_parser("create")
    create.add_argument("--db", type=Path, required=True)
    create.add_argument("--out", type=Path, required=True)
    create.add_argument("--version", required=True)

    d = sub.add_parser("doctor", help="diagnosis lokal katalog dan DB (tanpa unduhan)")
    d.add_argument("--root", type=Path, default=None,
                   help="akar paper-lib (default: JOSC_LIBRARY_ROOT bila env terisi, selain itu folder saat ini)")
    d.add_argument("--db", type=Path, default=None,
                   help="path DB SQLite; default: ROOT/data/pustaka.db bila ada, selain itu cache lokal tanpa mengunduh")
    d.add_argument("--json", action="store_true", help="output JSON")

    s = sub.add_parser("search", help="cari paper")
    s.add_argument("query", nargs="?", help="pencarian cuplikan BM25")
    s.add_argument("--collection", help="batasi hasil pada proyek")
    s.add_argument("--doi")
    s.add_argument("--nama", "--author", dest="nama", help="nama penulis")
    s.add_argument("--kata-kunci", "--keyword", dest="kata_kunci",
                   help="kata kunci judul/abstract")
    s.add_argument("--tahun", type=int)
    s.add_argument("--teks", help="cari metadata via FTS5")
    s.add_argument("--isi-pdf", help="cari isi PDF yang terekstrak")
    s.add_argument("--semantik", help="cari paper mirip secara semantik (TF-IDF)")
    s.add_argument("--kutipan", help="cari potongan teks paper (BM25 FTS5)")
    s.add_argument("--dense", metavar="QUERY", help="embedding multibahasa per chunk")
    s.add_argument("--hybrid", metavar="QUERY", help="gabungkan peringkat BM25 dan dense")
    s.add_argument("--dense-index", type=Path, help="lokasi indeks embedding lokal")
    s.add_argument("--model-dir", type=Path, help="direktori model embedding lokal")
    s.add_argument("--ringkas", action="store_true",
                   help="tampilkan kunci dan judul saja (metadata biasa; JSON tidak berubah)")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--json", action="store_true", help="output JSON")

    g = sub.add_parser("get", help="unduh PDF satu paper")
    g.add_argument("kunci")
    g.add_argument("-o", "--outdir", type=Path, help="folder tujuan (default: cwd)")
    g.add_argument("--github", action="store_true",
                   help="izinkan unduhan GitHub (opt-in; default juga bisa PAPER_LIB_GITHUB_FALLBACK=1)")

    u = sub.add_parser("url", help="tampilkan URL PDF tanpa mengunduh")
    u.add_argument("kunci")
    u.add_argument("--github", action="store_true",
                   help="izinkan URL GitHub (opt-in; default juga bisa PAPER_LIB_GITHUB_FALLBACK=1)")

    gr = sub.add_parser("graph", help="query knowledge graph")
    gsub = gr.add_subparsers(dest="gcmd")
    gsub.add_parser("stats", help="jumlah node dan edge")
    gs = gsub.add_parser("related", help="tetangga sebuah paper")
    gs.add_argument("kunci")
    gs.add_argument("--limit", type=int, default=10)
    gp = gsub.add_parser("path", help="jalur terpendek antar paper")
    gp.add_argument("dari")
    gp.add_argument("ke")

    c = sub.add_parser("sitasi", help="lihat jumlah sitasi (cited_by_count)")
    c.add_argument("kunci", nargs="?", help="citation key; kosong = daftar teratas")
    c.add_argument("--limit", type=int, default=10)

    a = ap.parse_args()
    if a.cache is None:
        a.cache = paperlib.default_cache()
    if not a.cmd:
        ap.print_help()
        return 0

    if (a.cache / "paper").is_dir() and (a.cache / "pustaka.db").is_file():
        if a.cmd == "cache" or a.refresh:
            ap.error("Cannot replace an active library with a cache artifact.")
        if not os.getenv("PAPER_LIB_RESEARCH_DB") and a.research_db == default_data / "paper-lib/research.db":
            a.research_db = a.cache / "research.db"
        if hasattr(a, "dense_index") and not a.dense_index and (
            getattr(a, "dense", None) or getattr(a, "hybrid", None) or
            getattr(a, "mode", "bm25") != "bm25"
        ):
            a.dense_index = a.cache / "indexes" / "dense.db"
    if a.cmd in review_cli.GRAPH or a.cmd in review_cli.REVIEW:
        return review_cli.run(a, _store)
    if a.cmd == "doctor":
        if a.root is None:
            a.root = paperlib.explicit_root() or Path.cwd()
        return _doctor(a)

    if a.cmd in ("collection", "mark", "read", "note", "notes"):
        return _research(a)
    if a.cmd == "artifact":
        from .artifacts import create_artifact
        print(create_artifact(a.db, a.out, a.version))
        return 0
    if a.cmd == "cache":
        if a.rollback:
            from .artifacts import rollback_cache
            print(rollback_cache(a.cache))
        else:
            print(paperlib.ensure_db(a.cache, force=a.refresh, manifest=a.manifest))
        return 0
    keys = None
    if a.cmd == "search":
        modes = (a.query, a.kutipan, a.semantik, a.dense, a.hybrid)
        if sum(q is not None for q in modes) > 1:
            ap.error("Pilih satu query, --kutipan, --semantik, --dense, atau --hybrid.")
        neural = a.dense is not None or a.hybrid is not None
        if neural and (not (a.dense or a.hybrid or "").strip() or a.limit <= 0):
            ap.error("Masukkan query dan --limit positif untuk --dense atau --hybrid.")
        if not neural and (a.dense_index or a.model_dir):
            ap.error("--dense-index dan --model-dir memerlukan --dense atau --hybrid.")
        a.kutipan = a.kutipan or a.query
        if a.collection is not None:
            with _store(a) as store:
                keys = store.keys(a.collection)
    if a.cmd == "get":
        paperlib.download_pdf(a.kunci, a.cache, a.outdir, allow_github=a.github or None)
        return
    if a.cmd == "url":
        print(paperlib.pdf_url(a.kunci, a.cache, allow_github=a.github or None))
        return

    if a.cmd == "sitasi":
        con = paperlib.connect(a.cache, force=a.refresh)
        if a.kunci:
            r = paperlib.sitasi_satu(con, a.kunci)
            if not r:
                print("(paper tidak ditemukan)")
            else:
                print(f"{r['key']} | sitasi: {r['citation_count'] if r['citation_count'] is not None else '-'}")
                print(f"  doi: {r['doi'] or '-'}")
                print(f"  {r['title']}")
        else:
            for r in paperlib.sitasi_atas(con, a.limit):
                print(f"{r['citation_count']:>6} | {r['key']} | {r['title']}")
        con.close()
        return

    if a.cmd == "graph":
        con = paperlib.connect(a.cache, force=a.refresh)
        if a.gcmd == "stats":
            print(json.dumps(paperlib.graph_stats(con), ensure_ascii=False, indent=2))
        elif a.gcmd == "related":
            rows = paperlib.graph_related(con, a.kunci, a.limit)
            for r in rows:
                print(f"{r['rel']:12} | {r['kind']:11} | {r['label']}")
        elif a.gcmd == "path":
            path = paperlib.graph_path(con, a.dari, a.ke)
            print(" -> ".join(path) if path else "(tidak ada jalur)")
        else:
            gr.print_help()
        con.close()
        return

    con = paperlib.connect(a.cache, force=a.refresh)
    if a.cmd == "stats":
        print(json.dumps(paperlib.stats(con), ensure_ascii=False, indent=2))
    elif a.cmd == "search":
        filters = dict(doi=a.doi, nama=a.nama, kata_kunci=a.kata_kunci, tahun=a.tahun,
                       teks=a.teks, isi_pdf=a.isi_pdf)
        if (a.kutipan or a.semantik or neural) and any(filters.values()):
            keys = [r["key"] for r in paperlib.search(con, keys=keys, limit=-1, **filters)]
        if a.kutipan or neural:
            if neural:
                from . import hybrid
                hits = hybrid.search(con, a.dense or a.hybrid, limit=a.limit,
                                     keys=keys, index=a.dense_index, model_dir=a.model_dir,
                                     mode="dense" if a.dense else "hybrid")
            else:
                hits = paperlib.search_chunks(con, a.kutipan, a.limit, keys=keys)
            if a.json:
                data = []
                for h in hits:
                    row = con.execute(
                        "SELECT title FROM papers WHERE key=?", (h["paper_key"],)).fetchone()
                    d = dict(h)
                    d["title"] = row["title"] if row else None
                    data.append(d)
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                for h in hits:
                    row = con.execute(
                        "SELECT title FROM papers WHERE key=?", (h["paper_key"],)).fetchone()
                    pages = paperlib.format_pages(h)
                    score = f"{h['skor']:.3f}"
                    if a.hybrid:
                        score = f"RRF {h['skor']:.6f} | bukti {h['evidence']}"
                    elif a.dense:
                        score = f"kosinus {h['skor']:.6f}"
                    print(f"{h['paper_key']} | #{h['idx']} | {score} | {pages}")
                    print(f"  {row['title'] if row else '-'}")
                    print(f"  {h.get('cuplikan') or paperlib.chunk_ringkas(h['teks'])}")
            con.close()
            return
        if a.semantik:
            hits = paperlib.semantic_search(con, a.semantik, a.limit, keys=keys)
            if a.json:
                print(json.dumps(hits, ensure_ascii=False, indent=2))
                con.close()
                return 0
            for h in hits:
                row = con.execute(
                    "SELECT title,year FROM papers WHERE key=?", (h["key"],)).fetchone()
                print(f"{h['key']} | {h['score']:.3f} | {row['title'] if row else '-'}")
            con.close()
            return
        rows = paperlib.search(con, **filters, limit=a.limit, keys=keys)
        if a.json:
            print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
        elif a.ringkas:
            for r in rows:
                print(f"{r['key']} | {str(r['title'] or '')[:75]}")
        else:
            for r in rows:
                print(f"{r['key']} | {r['year'] or '-'} | {r['title']}")
                print(f"  doi: {r['doi'] or '-'}")
    con.close()


if __name__ == "__main__":
    sys.exit(main())
