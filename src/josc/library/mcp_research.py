"""Read-only research tools for the paper-lib MCP server."""
from typing import Annotated, Any, Optional

from pydantic import AfterValidator, Field

from . import citation_walk
from . import evidence
from . import litmatrix


def _nonblank(value):
    if not value.strip() or "\0" in value:
        raise ValueError("Isi teks tanpa karakter NUL.")
    return value


Key = Annotated[str, Field(min_length=1, max_length=256), AfterValidator(_nonblank)]
Query = Annotated[str, Field(min_length=1, max_length=500), AfterValidator(_nonblank)]
Collection = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_nonblank)]
GraphLimit = Annotated[int, Field(strict=True, ge=1, le=20)]
ReviewLimit = Annotated[int, Field(strict=True, ge=1, le=10)]
Depth = Annotated[int, Field(strict=True, ge=1, le=3)]


def register(tool, catalog, collection_keys, options):
    """Register bounded MCP tools against the configured local catalog."""
    def graph(command, key, limit, depth=1):
        if not 1 <= limit <= 20 or not 1 <= depth <= 3:
            raise ValueError("Gunakan limit 1–20 dan depth 1–3.")
        with catalog() as con:
            rows = citation_walk.search(con, command, key, limit=limit, depth=depth)
            out = dict(key=key, results=rows)
            if command in ("references", "cited-by"):
                cov = citation_walk.coverage(con, command, key, rows=rows)
                if cov is not None:
                    out["coverage"] = cov
            return out

    @tool()
    def get_references(key: Key, limit: GraphLimit = 10) -> dict[str, Any]:
        """List outgoing references in the local graph. External works may have metadata only."""
        return graph("references", key, limit)

    @tool()
    def get_cited_by(key: Key, limit: GraphLimit = 10) -> dict[str, Any]:
        """List incoming citations recorded locally. Coverage may be incomplete."""
        return graph("cited-by", key, limit)

    @tool()
    def find_similar(key: Key, limit: GraphLimit = 10) -> dict[str, Any]:
        """Rank graph neighbors by shared authors, keywords, topics and direct related links."""
        return graph("similar", key, limit)

    @tool()
    def snowball(key: Key, depth: Depth = 2, limit: GraphLimit = 10) -> dict[str, Any]:
        """Traverse citations in both directions. Paths preserve the original citing and cited keys."""
        return graph("snowball", key, limit, depth)

    def selected_keys(query, collection, limit):
        """Keys from evidence.search, excluding weak (partial-coverage) hits."""
        keys = collection_keys(collection)
        with catalog() as con:
            hits = evidence.search(con, query, keys=keys, limit=limit)
            return [h["paper_key"] for h in hits if not h.get("weak")]

    def review(query, collection, limit):
        if not 1 <= limit <= 10:
            raise ValueError("Gunakan limit 1–10 untuk tinjauan literatur.")
        if query is None and collection is None:
            raise ValueError("Masukkan query atau collection untuk matriks.")
        keys = collection_keys(collection)
        with catalog() as con:
            if query is None:
                selected = keys[:limit]
            else:
                hits = evidence.search(con, query, keys=keys, limit=limit)
                # Weak partial-coverage hits are not evidence for a matrix/gap.
                selected = [hit["paper_key"] for hit in hits if not hit.get("weak")]
            return litmatrix.build(con, selected)

    @tool()
    def literature_matrix(query: Optional[Query] = None, collection: Optional[Collection] = None,
                          limit: ReviewLimit = 5) -> dict[str, Any]:
        """Extract provisional methods, data, findings and limitations. Supply a BM25 query or a
        collection, or both. Null cells have no usable excerpt. Check quotes against the source.
        """
        rows = review(query, collection, limit)
        return dict(query=query, collection=collection, rows=rows, provisional=True)

    @tool()
    def research_gap(query: Query, collection: Optional[Collection] = None,
                     limit: ReviewLimit = 5) -> dict[str, Any]:
        """Return author-reported limitations from a local BM25 sample for further review."""
        rows = review(query, collection, limit)
        return dict(query=query, collection=collection,
                    papers=[row["paper_key"] for row in rows],
                    limitations=[row["limitations"] for row in rows if row["limitations"]],
                    notice="Keterbatasan dipilih otomatis. Sampel lokal tidak membuktikan kebaruan.")

    @tool()
    def get_bibtex(key: Key) -> dict[str, Any]:
        """Return the catalog's original BibTeX entry for one local paper key."""
        with catalog() as con:
            entry = litmatrix.render(con, [{"paper_key": key}], "bib")
        return dict(paper_key=key, bibtex=entry.decode("utf-8").strip())
