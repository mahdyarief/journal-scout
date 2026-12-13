"""Read-only retrieval tools for the local paper-lib MCP server."""
import re
from typing import Annotated, Any, Literal, Optional

from pydantic import Field

from . import evidence
from . import hybrid
from . import paperlib
from .query_guard import is_meaningful

Key = Annotated[str, Field(min_length=1, max_length=256)]
Query = Annotated[str, Field(min_length=1, max_length=500)]
Quote = Annotated[str, Field(min_length=1, max_length=2000)]
Limit = Annotated[int, Field(strict=True, ge=1, le=20)]
Page = Annotated[int, Field(strict=True, ge=1)]
Offset = Annotated[int, Field(strict=True, ge=0)]
_PAGE_WINDOW = 8000


def _required(value, maximum, name):
    if not value.strip() or "\0" in value or len(value) > maximum:
        raise ValueError(f"{name} harus berisi 1–{maximum} karakter.")


def _validate(query, limit, collection):
    _required(query, 500, "Query")
    if not 1 <= limit <= 20:
        raise ValueError("Limit harus antara 1 dan 20.")
    if collection is not None:
        _required(collection, 256, "Koleksi")


def _page(body, page):
    """Return physical page bounds and count, excluding pdftotext's last separator."""
    if page < 1:
        raise ValueError("Nomor halaman dimulai dari 1.")
    if "\f" not in body:
        if page != 1:
            raise ValueError("Teks tidak memiliki batas halaman.")
        return 0, len(body), None
    starts = [0] + [m.end() for m in re.finditer("\f", body)]
    if not body[starts[-1]:].strip():
        starts.pop()
    if page > len(starts):
        raise ValueError("Halaman di luar dokumen.")
    start = starts[page - 1]
    end = body.find("\f", start)
    return start, len(body) if end == -1 else end, len(starts)


def _body(con, key):
    _required(key, 256, "Kunci")
    body = evidence.text(con, key)
    if body is None:
        raise ValueError("Teks tidak tersedia atau versi sumber belum terverifikasi.")
    return body


def _summary(con, key):
    row = con.execute("SELECT key AS paper_key,title,author,year,doi FROM papers WHERE key=?",
                      (key,)).fetchone()
    if row is None:
        raise ValueError("Kunci paper tidak ditemukan.")
    return dict(row)


def _ranked(con, query, mode, limit, keys, options):
    if not is_meaningful(query):
        return []
    if mode == "metadata":
        fts = paperlib._fts_query(query)
        if not fts:
            return []
        rows = paperlib.search(con, teks=fts, keys=keys, limit=limit)
        return [dict(paper_key=r["key"], title=r["title"], author=r["author"],
                     year=r["year"], doi=r["doi"]) for r in rows]
    if mode == "bm25":
        # Weak flag comes from hybrid coverage rules (Wave 8B W3); never
        # force False here. Partial-OR hits stay visible but weak=True.
        hits = hybrid._lexical_fallback(con, query, limit, keys)
    else:
        hits = hybrid.search(con, query, limit, keys=keys, mode=mode,
                             index=options.index, model_dir=options.model_dir)
    results = []
    for hit in hits:
        key = hit["paper_key"]
        body = evidence.text(con, key)
        if not body or body[hit["mulai"]:hit["selesai"]] != hit["teks"]:
            continue
        snippet = (hit.get("cuplikan") or paperlib.make_snippets(hit["teks"], query)
                   or paperlib.chunk_ringkas(hit["teks"]))
        results.append(dict(_summary(con, key), score=hit["skor"], idx=hit["idx"],
                            page_start=hit["page_start"], page_end=hit["page_end"],
                            snippet=snippet[:650], weak=bool(hit.get("weak")),
                            coverage=hit.get("coverage"),
                            degraded=hit.get("degraded")))
    return results


def register(tool, catalog, collection_keys, options):
    @tool()
    def search_papers(query: Query, mode: Literal["metadata", "bm25", "dense", "hybrid"] = "hybrid",
                      limit: Limit = 5, collection: Optional[Key] = None) -> dict[str, Any]:
        """Cari paper unik menurut metadata (kunci, judul, penulis, catatan) atau teks.
        Limit 1–20. Cuplikan untuk penelusuran. Gunakan get_evidence sebelum mengutip.
        """
        _validate(query, limit, collection)
        keys = collection_keys(collection)
        with catalog() as con:
            return dict(mode=mode, results=_ranked(con, query, mode, limit, keys, options))

    @tool()
    def get_paper(key: Key) -> dict[str, Any]:
        """Ambil metadata bibliografi, metadata OpenAlex dan status teks berdasarkan kunci."""
        _required(key, 256, "Kunci")
        with catalog() as con:
            result = _summary(con, key)
            row = con.execute("""
                SELECT type, journal, volume, number, pages, publisher, booktitle,
                       eprint, howpublished, institution, keywords, note, pdf_present,
                       sha256 AS pdf_sha256 FROM papers WHERE key=?
            """, (key,)).fetchone()
            result.update(row)
            meta = con.execute("""
                SELECT openalex_id, issn, abstract, keywords, topics, institutions, funders,
                       citation_count, type, language, license, is_retracted
                FROM paper_meta WHERE paper_key=?
            """, (key,)).fetchone()
            result["openalex"] = dict(meta) if meta else None
            if con.execute("SELECT 1 FROM sqlite_master WHERE name='library_ingests'").fetchone():
                state = con.execute("SELECT status,metadata_pending FROM library_ingests WHERE paper_key=?",
                                    (key,)).fetchone()
                if state:
                    result["status"] = state[0]
                    result["metadata_pending"] = bool(state[1])
                    result["aliases"] = [row[0] for row in con.execute(
                        "SELECT alias FROM library_aliases WHERE paper_key=? ORDER BY alias LIMIT 20", (key,))]
                    hint = con.execute("SELECT value FROM fields WHERE paper_key=? AND name='doi_hint'",
                                       (key,)).fetchone()
                    result["unverified_doi_hint"] = hint[0] if hint else None
            result["text_verified"] = evidence.text(con, key) is not None
            return result

    @tool()
    def get_fulltext(key: Key, page: Page = 1, offset: Offset = 0) -> dict[str, Any]:
        """Baca hingga 8000 karakter halaman fisik mulai 1. Offset relatif terhadap halaman.
        Lanjutkan dengan next_offset di halaman sama, lalu next_page dengan offset 0.
        Jika batas halaman tidak tersedia, gunakan page=1 dan ikuti next_offset.
        """
        with catalog() as con:
            body = _body(con, key)
            first, last, count = _page(body, page)
            if offset < 0 or (offset and offset >= last - first):
                raise ValueError("Offset di luar halaman.")
            start = first + offset
            end = min(last, start + _PAGE_WINDOW)
            hashes = con.execute("SELECT pdf_sha256,text_sha256 FROM paper_teks WHERE paper_key=?",
                                 (key,)).fetchone()
            return dict(paper_key=key, page=page if count else None, page_count=count,
                        start=start, end=end, text=body[start:end], offset=offset,
                        next_offset=end-first if end < last else None,
                        next_page=page+1 if end == last and count and page < count else None,
                        **dict(hashes))

    @tool()
    def get_evidence(query: Query, mode: Literal["bm25", "dense", "hybrid"] = "hybrid",
                     limit: Limit = 5, collection: Optional[Key] = None) -> dict[str, Any]:
        """Ambil kutipan asli, halaman dan hash. Klasifikasi otomatis perlu ditinjau. Limit 1–20."""
        _validate(query, limit, collection)
        keys = collection_keys(collection)
        with catalog() as con:
            results = evidence.search(con, query, mode=mode, limit=limit, keys=keys,
                                      index=options.index, model_dir=options.model_dir)
            return dict(mode=mode, results=results)

    @tool()
    def verify_quote(key: Key, quote: Quote, page: Optional[Page] = None) -> dict[str, Any]:
        """Cari kutipan 1–2000 karakter dalam teks terverifikasi, opsional pada satu halaman.
        Huruf besar dan tanda baca harus cocok. Kecocokan teks tidak membuktikan klaim.
        """
        _required(quote, 2000, "Kutipan")
        with catalog() as con:
            body = _body(con, key)
            first, last = 0, len(body)
            if page is not None:
                first, last, count = _page(body, page)
                if not count:
                    raise ValueError("Teks tidak memiliki batas halaman.")
            lo = body.find(quote, first, last)
            if lo >= 0:
                kind, hi = "exact", lo + len(quote)
            else:
                pattern = re.compile(r"\s+".join(re.escape(term) for term in quote.split()))
                match = pattern.search(body, first, last)
                if not match:
                    return dict(verified=False, match=None, source=None)
                kind = "whitespace"
                lo, hi = match.span()
                if hi - lo > _PAGE_WINDOW:
                    raise ValueError("Rentang sumber terlalu panjang. Gunakan kutipan lebih pendek.")
            return dict(verified=True, match=kind, source=evidence.source(con, key, lo, hi))
