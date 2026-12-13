"""Guard kueri dan ambang relevansi terkalibrasi untuk pencarian pustaka."""

import re

from . import paperlib

# Stopword EN/ID umum (di luar evidence._STOP yang kecil). Kueri yang
# seluruh tokennya stopword dianggap tanpa makna (P2-6).
STOPWORDS = frozenset(
    "a an the of and or in for to is are was were be been being on with at by from as it its "
    "this that these those i you he she we they my your his her our their me him them us "
    "do does did have has had will would can could should may might must shall "
    "how what when where which who whom why all any both each few more most other some such no nor not only own same so than too very just "
    "yang dan atau di dari ke pada untuk dengan adalah ialah merupakan ini itu tersebut "
    "pada dalam oleh sebagai agar supaya karena sehingga namun tetapi tapi meskipun walaupun "
    "tidak bukan tanpa belum sudah akan sedang telah dapat bisa harus perlu ingin "
    "saya kamu dia beliau kami kita mereka anda "
    "apa siapa kapan di mana mana mengapa bagaimana berapa "
    "dan/ vs etc via per".split()
)

_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"<>]+", re.I)
_ARXIV_RE = re.compile(r"\b\d{4}\.\d{4,5}(?:v\d+)?\b")
_HAS_DIGIT_LETTER = re.compile(r"(?=.*\d)(?=.*[a-z])", re.I | re.S)


def meaningful_tokens(query):
    """Token kanonis FTS5 yang bermakna, pertahankan pengenal valid.

    DOI dan ID arXiv selalu valid meski pendek. Token dengan huruf dan
    angka (mis. ``e5`` tidak, ``gpt4`` ya sebagai campuran) dipertahankan.
    Token stopword dibuang. Token tanpa huruf/angka (tanda baca) dibuang
    oleh _query_tokens.
    """
    raw = str(query or "")
    out = []
    doi = _DOI_RE.search(raw)
    if doi:
        out.extend(dict.fromkeys(paperlib._TOKEN_RE.findall(paperlib._fold(doi.group(0)))))
    arxiv = _ARXIV_RE.search(raw)
    if arxiv:
        out.extend(dict.fromkeys(paperlib._TOKEN_RE.findall(paperlib._fold(arxiv.group(0)))))
    for tok, _prefix in paperlib._query_tokens(raw):
        if tok in STOPWORDS or tok in out:
            continue
        out.append(tok)
    return out


def is_meaningful(query):
    return bool(meaningful_tokens(query))


def is_identifier_query(query):
    raw = str(query or "")
    return bool(_DOI_RE.search(raw) or _ARXIV_RE.search(raw))


# Batas cosine dense khusus katalog & mode E5 "sample" tetap ini —
# BUKAN batas universal. Kalibrasi W3 hardening (parafrase lama vs
# negatif topikal, lihat laporan): skor target positif minimum 0,8557;
# skor teratas kueri negatif topikal maksimum 0,8468. 0,85 dipilih di
# celah itu. Katalog/mode lain harus kalibrasi ulang sebelum memakai.
DENSE_COSINE_MIN = 0.85


def dense_hit_weak(score):
    return score is None or float(score) < DENSE_COSINE_MIN


# BM25 strong/weak rule (Wave 8B W3): thresholds calibrated on the fixed
# 9-query calibration split, then verified unchanged on the 17-query
# evaluation split and on fresh controls never used for calibration.
# Coverage of the top lexical hit for no-answer negatives reaches 0.5 and
# paraphrase targets in BM25 fallback can be as low as 0.2, so no single
# coverage cut separates them. The rule below is therefore two-part and
# honest: an AND hit (all meaningful tokens present) is strong; a
# fallback-OR hit is strong only when a strict majority (>50%) of the
# meaningful tokens occur in the chunk AND at least two do. Exactly-half
# coverage is partial evidence, not strong evidence. Everything else is
# returned but flagged weak=True and must not be treated as evidence.
BM25_COVERAGE_MIN = 0.5
BM25_MIN_MATCHED = 2


def lexical_coverage(text, query):
    """(matched_count, coverage_fraction) of meaningful tokens in text."""
    from . import paperlib
    terms = set(meaningful_tokens(query))
    if not terms:
        return 0, 0.0
    present = set(paperlib._TOKEN_RE.findall(paperlib._fold(text or "")))
    matched = len(terms & present)
    return matched, matched / len(terms)
