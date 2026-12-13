"""CLI for source-backed literature review."""
import json
import os
from contextlib import closing
from pathlib import Path

from . import paperlib

GRAPH = {"references": "daftar rujukan", "cited-by": "paper yang mengutip",
         "similar": "kemiripan berdasarkan graf", "snowball": "jelajahi sitasi dua arah"}
REVIEW = {"matrix": "matriks literatur", "evidence": "kutipan untuk memeriksa klaim",
          "gap": "keterbatasan yang dilaporkan dalam sampel lokal"}
LABELS = {"supports": "mendukung", "contradicts": "bertentangan", "context": "konteks",
          "unclear": "belum jelas"}


def register(sub):
    for name, description in {**GRAPH, **REVIEW}.items():
        p = sub.add_parser(name, help=description)
        p.add_argument("--limit", type=int, default=20 if name in GRAPH else None)
        if name != "matrix":
            p.add_argument("--json", action="store_true")
        if name in GRAPH:
            p.add_argument("key")
            if name == "snowball":
                p.add_argument("--depth", type=int, default=2)
            continue
        p.add_argument("query", nargs="?" if name == "matrix" else None)
        p.add_argument("--collection")
        p.add_argument("--mode", choices=("bm25", "dense", "hybrid"), default="bm25")
        p.add_argument("--dense-index", type=Path)
        p.add_argument("--model-dir", type=Path)
        if name == "evidence":
            p.add_argument("--all", action="store_true", help="beberapa kutipan per paper pada BM25")
        if name == "matrix":
            fmt = p.add_mutually_exclusive_group()
            fmt.add_argument("--format", choices=("json", "md", "tex", "xlsx", "bib"))
            fmt.add_argument("--json", dest="format", action="store_const", const="json")
            p.add_argument("--out", type=Path, help="berkas keluaran baru")


def _show(data, as_json, display):
    print(json.dumps(data, ensure_ascii=False, indent=2) if as_json else display(data))


def _quotes(rows):
    if not rows:
        return "Tidak ada kutipan yang cocok dengan teks terverifikasi dalam cakupan ini."
    lines = []
    for item in rows:
        lines.append(f"{item['paper_key']} ({item['year'] or '?'}) | {item['title']}")
        lines.append(f"  {item['pdf'] or '?'} | {paperlib.format_pages(item)} | "
                     f"{item['section'] or 'bagian belum diketahui'} | karakter {item['start']}–{item['end']}")
        if "relation" in item:
            lines.append(f"  {item['mode']} {item['score']:.6g} | "
                         f"{LABELS[item['relation']]} (otomatis, perlu verifikasi)")
        lines.append("  “" + " ".join(item["quote"].split()) + "”")
    return "\n".join(lines)


def _matrix(con, args, rows):
    from . import litmatrix
    path = args.out
    fmt = args.format or (path.suffix[1:].lower() if path else "md")
    if fmt == "xlsx" and not path:
        raise ValueError("Ekspor Excel memerlukan --out.")
    payload = litmatrix.render(con, rows, fmt)
    if path:
        with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
            out.write(payload)
        print(f"{len(rows)} paper disimpan di {path}")
    else:
        print(payload.decode(), end="")


def _review(con, args, keys):
    from . import evidence
    from . import litmatrix
    if args.limit is not None and args.limit < 1:
        raise ValueError("Batas hasil harus positif.")
    if args.mode == "bm25" and (args.dense_index or args.model_dir):
        raise ValueError("Lokasi model dan indeks memerlukan --mode dense atau hybrid.")
    if args.query is None:
        if keys is None or args.mode != "bm25":
            raise ValueError("Masukkan kueri atau gunakan --collection untuk matriks.")
        selected = keys[:args.limit]
    else:
        multiple = getattr(args, "all", False)
        if multiple and args.mode != "bm25":
            raise ValueError("--all hanya tersedia untuk BM25.")
        hits = evidence.search(con, args.query, keys=keys, limit=args.limit or 10,
                               mode=args.mode, all_hits=multiple,
                               index=args.dense_index, model_dir=args.model_dir)
        if args.cmd == "evidence":
            return _show(hits, args.json, _quotes)
        selected = [hit["paper_key"] for hit in hits]
    rows = litmatrix.build(con, selected)
    if args.cmd == "matrix":
        return _matrix(con, args, rows)
    limitations = [row["limitations"] for row in rows if row["limitations"]]
    note = (f"{len(limitations)} dari {len(rows)} paper sampel memiliki kutipan keterbatasan. "
            "Tinjau apakah studi lain sudah mengatasi keterbatasan ini. "
            "Cakupan lokal tidak membuktikan adanya celah penelitian.")
    report = dict(query=args.query, mode=args.mode, collection=args.collection, papers=selected,
                  limitations=limitations, notice=note)
    _show(report, args.json, lambda r: note + ("\n" + _quotes(limitations) if limitations else ""))


def run(args, store_factory):
    keys = None
    if getattr(args, "collection", None) is not None:
        with store_factory(args) as store:
            keys = store.keys(args.collection)
    with closing(paperlib.connect(args.cache, force=args.refresh)) as con:
        con.execute("BEGIN")
        if args.cmd in GRAPH:
            from . import citation_walk
            rows = citation_walk.search(con, args.cmd, args.key,
                                        depth=getattr(args, "depth", 2), limit=args.limit)
            _show(rows, args.json, citation_walk.format_text)
        else:
            _review(con, args, keys)
    return 0
