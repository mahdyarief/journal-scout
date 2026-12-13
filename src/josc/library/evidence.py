"""Extract verbatim evidence from a versioned local catalog."""
import hashlib
import re

from . import paperlib


def text(con, key):
    row = con.execute("""
        SELECT t.teks, t.text_sha256, p.sha256
        FROM paper_teks t JOIN papers p ON t.paper_key=p.key
        WHERE p.key=? AND t.perlu_tinjau=0 AND lower(p.sha256)=lower(t.pdf_sha256)
    """, (key,)).fetchone()
    if not row or not row[0] or not re.fullmatch(r"[0-9a-fA-F]{64}", row[2]):
        return None
    if hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
        return None
    return row[0]


_HEADING = re.compile(
    r"^[ \t]*(?:[0-9IVX.]+[ \t]+)?(abstract|abstrak|introduction|pendahuluan|"
    r"(?:materials and )?methods?|metode(?: penelitian)?|results?(?: and discussion)?|"
    r"hasil(?: dan pembahasan)?|discussion|pembahasan|limitations?|keterbatasan|"
    r"conclusions?|kesimpulan|references|daftar pustaka)[ \t]*[:.]?[ \t]*$", re.I | re.M)


def source(con, key, start, end):
    """Resolve a half-open interval in the original extracted Unicode text."""
    body = text(con, key)
    if not body or not 0 <= start < end <= len(body) or not body[start:end].strip():
        raise ValueError(f"Teks atau rentang kutipan tidak valid untuk {key}")
    title, year, pdf, sha, digest = con.execute("""
        SELECT title, year, file_path, sha256, text_sha256
        FROM papers JOIN paper_teks ON paper_key=key WHERE key=?
    """, (key,)).fetchone()
    chunk = con.execute("""
        SELECT idx FROM paper_chunks WHERE paper_key=? AND mulai<=? AND selesai>=?
        ORDER BY idx LIMIT 1
    """, (key, start, end)).fetchone()
    first = last = None
    if "\f" in body:
        first = 1 + body.count("\f", 0, start)
        last = 1 + body.count("\f", 0, end - 1)
    headings = _HEADING.findall(body[:start].replace("\f", "\n"))
    return dict(paper_key=key, title=title, year=year, pdf=pdf, pdf_sha256=sha,
                text_sha256=digest, start=start, end=end, quote=body[start:end],
                page_start=first, page_end=last, section=headings[-1] if headings else None,
                idx=chunk[0] if chunk else None)


_STOP = set("a an the of and in for to is are on with yang dan pada di dari ke dalam untuk dengan".split())
_NEGATIVE = {"tidak", "bukan", "tanpa", "not", "no", "never"}
_RELATION = re.compile(r"\b(?:meningkatkan|menurunkan|memengaruhi|mempengaruhi|berpengaruh|"
                       r"menyebabkan|mengurangi|increases?|reduces?|affects?|causes?|improves?)\b")
_UNCERTAIN = re.compile(r"\b(?:mungkin|dapat|apakah|belum|could|might|may|whether|if|jika|"
                        r"however|tetapi|namun|but|meskipun|although|should|akan|would)\b")


def _tokens(s):
    return paperlib._TOKEN_RE.findall(paperlib._fold(s))


def classify(claim, quote):
    """Only assign polarity to near-verbatim, single-predicate assertions."""
    a, b = _tokens(claim), _tokens(quote)
    content = set(a) - _STOP - _NEGATIVE
    if len(content & set(b)) < min(2, len(content)) or not content:
        return "unclear"
    if (len(content) < 3 or "?" in quote + claim or _UNCERTAIN.search(" ".join(a + b))
            or len(_RELATION.findall(" ".join(a))) != 1
            or len(_RELATION.findall(" ".join(b))) != 1):
        return "context"

    def polarity(words):
        i = next(i for i, word in enumerate(words) if _RELATION.fullmatch(word))
        # English negation introduces do-support ("increases" vs "does not increase").
        stem = {"increases": "increase", "reduces": "reduce", "affects": "affect",
                "causes": "cause", "improves": "improve"}
        verb = stem.get(words[i], words[i])
        before = words[:i]
        negative = bool(set(words) & _NEGATIVE)
        if negative:
            if before[-1:] not in (["tidak"], ["not"]) or sum(w in _NEGATIVE for w in words) != 1:
                return words, None
            before = before[:-1]
            if before[-1:] in (["do"], ["does"]):
                before = before[:-1]
        return before + [verb] + words[i+1:], not negative

    left, lp = polarity(a)
    right, rp = polarity(b)
    if left != right or lp is None or rp is None:
        return "context"
    return "supports" if lp == rp else "contradicts"


def _excerpts(body, terms):
    # Keep the original characters and never concatenate separated passages.
    candidates = []
    for sentence in re.finditer(r"[^\f]+", body):
        for part in re.finditer(r".+?(?:[.!?](?=\s|$)|\Z)", sentence.group(), re.S):
            raw = part.group()
            start = sentence.start() + part.start() + len(raw) - len(raw.lstrip())
            raw = raw.strip()
            heading = _HEADING.match(raw)
            if heading:
                raw = raw[heading.end():].lstrip()
                start = sentence.start() + part.start() + len(part.group().rstrip()) - len(raw)
            if not raw:
                continue
            matches = [m.start() for m in paperlib._TOKEN_RE.finditer(raw)
                       if paperlib._fold(m.group()) in terms]
            # Cap the displayed extract even for PDFs with missing punctuation.
            offsets = {0} if len(raw) <= 650 else {max(0, min(i-120, len(raw)-650))
                                                   for i in matches or [0]}
            for offset in sorted(offsets):
                piece = raw[offset:offset+650].rstrip()
                count = len(terms.intersection(_tokens(piece)))
                score = (count, len(piece) >= 40, -start-offset)
                candidates.append((score, start + offset, start + offset + len(piece), len(raw) > 650))
    return sorted(candidates, reverse=True)


def _lexical(con, terms, keys):
    clause, params = paperlib._scope("f.paper_key", keys)
    query = " OR ".join(f'"{term}"' for term in sorted(terms))
    cursor = con.execute(f"""
        SELECT {paperlib._chunk_columns(con)}, bm25(chunks_fts) AS skor
        FROM chunks_fts f JOIN paper_chunks chunks
        ON chunks.paper_key=f.paper_key AND chunks.idx=f.idx
        WHERE chunks_fts MATCH ? AND {clause}
        ORDER BY skor, f.rowid
    """, (query, *params))
    try:
        # Normalize sqlite3.Row to dict: callers use .get() for weak/degraded
        # (same as hybrid._lexical). Row has no .get -> AttributeError.
        return [dict(row) for row in cursor]
    finally:
        cursor.close()


def search(con, claim, *, keys=None, limit=10, mode="bm25", all_hits=False,
           index=None, model_dir=None):
    from .query_guard import is_meaningful
    if not is_meaningful(claim):
        return []
    terms = set(_tokens(claim)) - _STOP - _NEGATIVE
    if not terms or len(terms) > 100 or limit < 1:
        raise ValueError("Masukkan 1–100 istilah pencarian dan batas positif.")
    if mode == "bm25":
        hits = _lexical(con, terms, keys)
        from .query_guard import BM25_COVERAGE_MIN, BM25_MIN_MATCHED
        for hit in hits:
            present = set(_tokens(hit["teks"]))
            matched = len(terms & present)
            hit["coverage"] = matched / len(terms) if terms else 0.0
            hit["weak"] = not (hit["coverage"] > BM25_COVERAGE_MIN and matched >= BM25_MIN_MATCHED)
    else:
        from . import hybrid
        hits = hybrid.search(con, claim, limit=max(50, limit), keys=keys, mode=mode,
                             index=index, model_dir=model_dir)
    results, spans, rejected = [], {}, set()
    for hit in hits:
        key = hit["paper_key"]
        if key in rejected or (key in spans and not all_hits):
            continue
        segment = hit["teks"]
        candidates = _excerpts(segment, terms)
        for score, lo, hi, shortened in candidates:
            if mode == "bm25" and score[0] < min(len(terms), 2):
                break
            start, end = hit["mulai"] + lo, hit["mulai"] + hi
            if any(start < b and end > a for a, b in spans.get(key, ())):
                continue
            original = text(con, key)
            if not original:
                rejected.add(key)
                break
            if original[hit["mulai"]:hit["selesai"]] != segment:
                raise ValueError(f"Chunk usang untuk {key}. Bangun ulang indeks.")
            row = source(con, key, start, end)
            relation = classify(claim, row["quote"])
            clipped = ((lo == 0 and start and original[:start].rstrip()[-1:] not in (".", "!", "?"))
                       or (hi == len(segment) and end < len(original) and segment[-1] not in ".!?"))
            if (shortened or clipped) and relation in ("supports", "contradicts"):
                relation = "context"
            if hit.get("weak") and relation in ("supports", "contradicts"):
                # Weak (partial-coverage) evidence never asserts polarity.
                relation = "context"
            row.update(idx=hit["idx"], score=hit["skor"], mode=mode, relation=relation,
                       provisional=True, matched_terms=sorted(terms.intersection(_tokens(row["quote"]))),
                       claim=claim, weak=bool(hit.get("weak")), coverage=hit.get("coverage"),
                       degraded=hit.get("degraded"))
            spans.setdefault(key, []).append((start, end))
            results.append(row)
            if len(results) >= limit:
                return results
            if not all_hits:
                break
    return results
