"""Offline citation walks and explainable similarity from the local graph."""

import re
from collections import defaultdict, deque

from . import evidence


def _work_id(value):
    match = re.fullmatch(r"(?:https?://openalex\.org/)?(W[0-9]+)/?", value or "", re.I)
    return match.group(1).upper() if match else None


class _Catalog:
    def __init__(self, con):
        self.con = con
        self.papers = {}
        self.matches = defaultdict(list)
        for key, title, year, work in con.execute("""
                SELECT p.key,p.title,p.year,m.openalex_id FROM papers p
                LEFT JOIN paper_meta m ON p.key=m.paper_key ORDER BY p.key"""):
            work = _work_id(work)
            self.papers[key] = (title, year, work)
            if work:
                self.matches[work].append(key)
        self.labels = {}
        self.nodes = {}
        for node, ref, label in con.execute(
                "SELECT id,ref_key,label FROM graph_nodes WHERE kind='paper' AND ref_key IS NOT NULL"):
            key = self.resolve(ref)
            self.nodes[node] = key
            self.labels[key] = label

    def resolve(self, key):
        # The graph builder stores OpenAlex references as external even when a
        # matching PDF is present. Never choose between duplicate work IDs.
        if key in self.papers:
            return key
        work = _work_id(key)
        matches = self.matches.get(work, ())
        return matches[0] if len(matches) == 1 else work or key

    def describe(self, key):
        local = key in self.papers
        title, year, work = self.papers.get(key, (self.labels.get(key), None, _work_id(key)))
        if not local and title in (key, work):
            title = None
        return dict(key=key, paper_key=key if local else None, title=title, year=year,
                    openalex_id=work, local=local,
                    ambiguous_keys=[] if local else self.matches.get(work, []),
                    text_verified=local and bool(evidence.text(self.con, key)))

    def citations(self):
        edges = {}
        # Graph edges and the citation table usually represent the same facts.
        for citing, cited, origin, _ in self.con.execute("""
                SELECT a.ref_key,b.ref_key,e.source,0 FROM graph_edges e
                JOIN graph_nodes a ON e.src=a.id JOIN graph_nodes b ON e.dst=b.id
                WHERE e.rel='cites' AND a.kind='paper' AND b.kind='paper'
                UNION ALL SELECT citing,cited,'citations',1 FROM citations
                ORDER BY 4, 1, 2, 3"""):
            if citing and cited:
                a, b = self.resolve(citing), self.resolve(cited)
                if a != b:
                    edges.setdefault((a, b), dict(citing=a, cited=b, source=origin,
                                                  raw_citing=citing, raw_cited=cited))
        return edges

    def similar(self, seed, limit):
        features = defaultdict(set)
        reasons = defaultdict(set)
        for src, dst, rel, label in self.con.execute("""
                SELECT e.src,e.dst,e.rel,n.label FROM graph_edges e
                JOIN graph_nodes n ON n.id=CASE WHEN e.rel='authored' THEN e.src ELSE e.dst END
                WHERE e.rel IN ('authored','has_topic','has_keyword','related')"""):
            if rel == "related":
                a, b = self.nodes.get(src), self.nodes.get(dst)
                if a and b and a != b and seed in (a, b):
                    reasons[b if a == seed else a].add("related")
            else:
                key = self.nodes.get(dst if rel == "authored" else src)
                if key and label:
                    features[key].add(f"{rel}={label}")
        for key, attrs in features.items():
            if key != seed and (shared := attrs & features.get(seed, set())):
                reasons[key].update(shared)
        ranked = sorted(reasons, key=lambda k: (-len(reasons[k]), k not in self.papers, k))
        return [dict(self.describe(key), score=len(reasons[key]), reasons=sorted(reasons[key]))
                for key in ranked[:limit]]


def search(con, command, key, *, depth=2, limit=20):
    """Return shortest paths in traversal order, preserving original edge directions."""
    if command not in ("references", "cited-by", "snowball", "similar"):
        raise ValueError("Perintah graf tidak dikenal.")
    if depth < 1 or limit < 1:
        raise ValueError("Kedalaman dan batas hasil harus positif.")
    catalog = _Catalog(con)
    seed = catalog.resolve(key)
    neighbors = defaultdict(list)
    known = set(catalog.papers) | set(catalog.nodes.values())
    if command != "similar":
        for (a, b), edge in catalog.citations().items():
            known.update((a, b))
            if command != "cited-by":
                neighbors[a].append((b, edge))
            if command != "references":
                neighbors[b].append((a, edge))
    if seed not in known:
        raise ValueError(f"Kunci tidak ditemukan di katalog atau graf: {key}")
    if command == "similar":
        return catalog.similar(seed, limit)
    if command != "snowball":
        depth = 1
    queue = deque([(seed, [])])
    seen = {seed}
    rows = []
    while queue:
        current, path = queue.popleft()
        for other, edge in sorted(neighbors[current], key=lambda item: (
                item[0] not in catalog.papers, item[0], item[1]["citing"])):
            if other in seen:
                continue
            seen.add(other)
            trail = path + [edge]
            rows.append(dict(catalog.describe(other), seed=seed, depth=len(trail), path=trail))
            if len(rows) == limit:
                return rows
            if len(trail) < depth:
                queue.append((other, trail))
    return rows


def _prov_rows(con, keys, direction):
    """Rows from citation_provenance, if present. Old catalogs return []."""
    try:
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    except Exception:
        return []
    if "citation_provenance" not in tables:
        return []
    try:
        cur = con.execute(
            "SELECT * FROM citation_provenance WHERE direction=?", (direction,))
        cols = [d[0] for d in cur.description]
        rows = []
        for r in cur:
            d = dict(r) if hasattr(r, "keys") else dict(zip(cols, tuple(r)))
            if d.get("paper_key") in keys:
                rows.append(d)
        return rows
    except Exception:
        return []


def coverage(con, command, key, rows=None, catalog=None):
    """Explain what an empty/partial graph answer proves. See report P1-3.

    Statuses: unchecked (no edge, no check record), partial (edges exist,
    not proven complete), confirmed_zero (checked source returned none in
    this direction), failed (a check record holds an error). Old catalogs
    without citation_provenance simply yield unchecked/partial.
    """
    if command not in ("references", "cited-by"):
        return None
    direction = "references" if command == "references" else "cited_by"
    if catalog is None:
        try:
            catalog = _Catalog(con)
        except Exception:
            catalog = None
    seed = key
    work = None
    if catalog is not None:
        try:
            seed = catalog.resolve(key)
        except Exception:
            pass
        if seed in getattr(catalog, "papers", {}):
            work = catalog.papers[seed][2]
    edges, sources = [], set()
    if catalog is not None:
        try:
            all_edges = catalog.citations()
        except Exception:
            all_edges = {}
        for (a, b), edge in all_edges.items():
            hit = (direction == "references" and a == seed) or \
                  (direction == "cited_by" and b == seed)
            if hit:
                edges.append(b)
                sources.add(str(edge.get("source") or "graph"))
    keys = {seed, key} | ({work} if work else set())
    prov = _prov_rows(con, keys, direction)
    checked = [r for r in prov if r.get("status") in ("checked", "ok", "success")]
    failed = [r for r in prov if r.get("status") in ("failed", "error") or r.get("error")]
    count = len(rows) if rows is not None else len(edges)
    errors, checked_at = [], None
    if failed and not checked and count == 0:
        status = "failed"
        checked_at = failed[-1].get("checked_at")
        sources.update(str(r["source"]) for r in failed if r.get("source"))
        errors = [str(r["error"]) for r in failed if r.get("error")]
    elif count == 0 and checked:
        status = "confirmed_zero"
        checked_at = checked[-1].get("checked_at")
        sources.update(str(r["source"]) for r in checked if r.get("source"))
    elif count > 0:
        status = "partial"
        if checked:
            checked_at = checked[-1].get("checked_at")
            sources.update(str(r["source"]) for r in checked if r.get("source"))
    else:
        status = "unchecked"
    arah = ("paper ini mengutip karya lain (outgoing)" if direction == "references"
            else "paper lain mengutip paper ini (incoming)")
    parts = [f"Arah: {arah}."]
    parts.append("Sumber: " + (", ".join(sorted(sources)) if sources
                               else "graf lokal (graph_edges/citations)") + ".")
    parts.append(f"Waktu pemeriksaan: {checked_at or 'tidak tercatat'}.")
    if status == "unchecked":
        parts.append("Hasil kosong BUKAN bukti tidak pernah disitasi/mengutip; "
                     "graf mungkin belum dibangun untuk paper ini.")
    elif status == "confirmed_zero":
        parts.append("Nol terkonfirmasi hanya untuk sumber yang diperiksa.")
    elif status == "partial":
        parts.append("Relasi lokal ditemukan; graf lokal belum tentu lengkap.")
    elif status == "failed":
        parts.append("Pemeriksaan terakhir gagal; jangan tafsir kosong sebagai nol.")
    return dict(status=status, direction=direction,
                checked_sources=sorted(sources), checked_at=checked_at,
                result_count=count, errors=errors,
                empty_is_not_proof=status == "unchecked", note=" ".join(parts))


def format_text(rows):
    if not rows:
        return "Tidak ada relasi yang cocok dalam graf lokal."
    lines = []
    for row in rows:
        status = "teks terverifikasi" if row["text_verified"] else "teks belum terverifikasi"
        if not row["local"]:
            status = "metadata eksternal"
            if row["ambiguous_keys"]:
                status += " (ID ambigu, " + ", ".join(row["ambiguous_keys"]) + ")"
        lines.append(f"{row['key']} | {status} | {row['title'] or 'judul belum tersedia'}")
        if "path" in row:
            route = current = row["seed"]
            for edge in row["path"]:
                forward = edge["citing"] == current
                current = edge["cited" if forward else "citing"]
                route += (" → " if forward else " ← ") + current
            lines.append(f"  {route}")
        else:
            lines.append(f"  Skor {row['score']} | " + ", ".join(row["reasons"]))
    return "\n".join(lines)
