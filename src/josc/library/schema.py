"""Compatible SQLite schema for a new, empty library."""

SCHEMA = """
PRAGMA foreign_keys = ON;
PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS papers (
    key          TEXT PRIMARY KEY,
    type         TEXT NOT NULL,
    author       TEXT,
    year         INTEGER,
    title        TEXT NOT NULL,
    doi          TEXT,
    doi_norm     TEXT,
    eprint       TEXT,
    journal      TEXT,
    volume       TEXT,
    number       TEXT,
    pages        TEXT,
    publisher    TEXT,
    howpublished TEXT,
    booktitle    TEXT,
    institution  TEXT,
    note         TEXT,
    terverifikasi INTEGER NOT NULL DEFAULT 0,
    file_path    TEXT,
    pdf_present  INTEGER NOT NULL DEFAULT 0,
    title_norm   TEXT,
    sha256       TEXT,
    keywords     TEXT,
    raw_bib      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_papers_doi ON papers(doi_norm);
CREATE INDEX IF NOT EXISTS idx_papers_title ON papers(title_norm);
CREATE INDEX IF NOT EXISTS idx_papers_year ON papers(year);
CREATE INDEX IF NOT EXISTS idx_papers_verified ON papers(terverifikasi);
CREATE INDEX IF NOT EXISTS idx_papers_author ON papers(author);

CREATE TABLE IF NOT EXISTS fields (
    paper_key TEXT NOT NULL REFERENCES papers(key) ON DELETE CASCADE,
    name      TEXT NOT NULL,
    value     TEXT NOT NULL,
    PRIMARY KEY (paper_key, name)
);

CREATE TABLE IF NOT EXISTS identifiers (
    paper_key  TEXT NOT NULL REFERENCES papers(key) ON DELETE CASCADE,
    kind       TEXT NOT NULL,
    value      TEXT NOT NULL,
    value_norm TEXT NOT NULL,
    PRIMARY KEY (paper_key, kind, value_norm)
);
CREATE INDEX IF NOT EXISTS idx_ids_value ON identifiers(value_norm);

CREATE TABLE IF NOT EXISTS authors (
    paper_key TEXT NOT NULL REFERENCES papers(key) ON DELETE CASCADE,
    pos       INTEGER NOT NULL,
    name      TEXT NOT NULL,
    PRIMARY KEY (paper_key, pos)
);
CREATE INDEX IF NOT EXISTS idx_authors_name ON authors(name);

CREATE TABLE IF NOT EXISTS files (
    path       TEXT PRIMARY KEY,
    paper_key  TEXT NOT NULL REFERENCES papers(key) ON DELETE CASCADE,
    sha256     TEXT,
    size_bytes INTEGER,
    present    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS oa_status (
    paper_key TEXT PRIMARY KEY REFERENCES papers(key) ON DELETE CASCADE,
    kategori  TEXT NOT NULL,
    is_oa     INTEGER,
    oa_status TEXT,
    oa_url    TEXT,
    journal   TEXT,
    type      TEXT
);

CREATE TABLE IF NOT EXISTS paper_meta (
    paper_key      TEXT PRIMARY KEY REFERENCES papers(key) ON DELETE CASCADE,
    openalex_id    TEXT,
    issn           TEXT,
    abstract       TEXT,
    keywords       TEXT,
    topics         TEXT,
    institutions   TEXT,
    funders        TEXT,
    citation_count INTEGER,
    type           TEXT,
    language       TEXT,
    license        TEXT,
    is_retracted   INTEGER,
    meta_json      TEXT
);

CREATE TABLE IF NOT EXISTS paper_teks (
    paper_key   TEXT PRIMARY KEY REFERENCES papers(key) ON DELETE CASCADE,
    teks        TEXT NOT NULL,
    panjang     INTEGER NOT NULL,
    sumber      TEXT NOT NULL,
    diekstrak   TEXT NOT NULL,
    pdf_sha256  TEXT,
    text_sha256 TEXT,
    extractor_version TEXT,
    index_version TEXT,
    perlu_tinjau INTEGER NOT NULL DEFAULT 0
);

CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(
    key, title, author, note,
    tokenize='unicode61 remove_diacritics 2'
);
"""

GRAPH_SCHEMA = """
CREATE TABLE IF NOT EXISTS graph_nodes (
    id      TEXT PRIMARY KEY,
    kind    TEXT NOT NULL,
    label   TEXT NOT NULL,
    ref_key TEXT
);
CREATE INDEX IF NOT EXISTS idx_graph_nodes_kind ON graph_nodes(kind);
CREATE INDEX IF NOT EXISTS idx_graph_nodes_ref ON graph_nodes(ref_key);

CREATE TABLE IF NOT EXISTS graph_edges (
    src     TEXT NOT NULL REFERENCES graph_nodes(id) ON DELETE CASCADE,
    dst     TEXT NOT NULL REFERENCES graph_nodes(id) ON DELETE CASCADE,
    rel     TEXT NOT NULL,
    weight  REAL NOT NULL DEFAULT 1.0,
    source  TEXT NOT NULL,
    PRIMARY KEY (src, dst, rel)
);
CREATE INDEX IF NOT EXISTS idx_graph_edges_src ON graph_edges(src);
CREATE INDEX IF NOT EXISTS idx_graph_edges_dst ON graph_edges(dst);
CREATE INDEX IF NOT EXISTS idx_graph_edges_rel ON graph_edges(rel);

CREATE TABLE IF NOT EXISTS citations (
    citing   TEXT NOT NULL,
    cited    TEXT NOT NULL,
    external INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (citing, cited)
);
CREATE INDEX IF NOT EXISTS idx_citations_cited ON citations(cited);

CREATE TABLE IF NOT EXISTS embeddings (
    paper_key TEXT NOT NULL REFERENCES papers(key) ON DELETE CASCADE,
    model     TEXT NOT NULL,
    dim       INTEGER NOT NULL,
    vector    BLOB NOT NULL,
    PRIMARY KEY (paper_key, model)
);

CREATE TABLE IF NOT EXISTS tfidf_state (
    model   TEXT PRIMARY KEY,
    payload BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS oa_raw (
    key        TEXT PRIMARY KEY,
    payload    TEXT,
    status     TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_chunks (
    paper_key TEXT NOT NULL,
    idx       INTEGER NOT NULL,
    teks      TEXT NOT NULL,
    mulai     INTEGER NOT NULL,
    selesai   INTEGER NOT NULL,
    kata      INTEGER NOT NULL,
    hash      TEXT NOT NULL,
    dibuat    TEXT NOT NULL,
    page_start INTEGER,
    page_end   INTEGER,
    PRIMARY KEY (paper_key, idx)
);
CREATE INDEX IF NOT EXISTS idx_paper_chunks_key ON paper_chunks(paper_key);

CREATE TABLE IF NOT EXISTS chunks_state (
    paper_key TEXT PRIMARY KEY,
    hash      TEXT NOT NULL,
    n_chunk   INTEGER NOT NULL,
    dibuat    TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    teks, paper_key UNINDEXED, idx UNINDEXED
);
"""


def initialize(con):
    con.executescript(SCHEMA + GRAPH_SCHEMA)
