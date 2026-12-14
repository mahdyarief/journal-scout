"""Import one local PDF into an initialized, private library (Linux)."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import tempfile
import time
import unicodedata

from .. import activity
from ..utils import normalize_doi, parse_year
from .build_chunks import build_one

MAX_BYTES = 100 * 1024 * 1024
MAX_TEXT = 16 * 1024 * 1024
MAX_PAGES = 3000
MAX_WORDS = 500_000


def _copy_pdf(source, output):
    """Hash exactly what Poppler will read, even if the import source changes."""
    digest = hashlib.sha256()
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(source, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES:
            raise ValueError("Expected a regular PDF of at most 100 MiB")
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            if not output.tell() and b"%PDF-" not in chunk[:1024]:
                raise ValueError("Missing PDF signature")
            if output.tell() + len(chunk) > MAX_BYTES:
                raise ValueError("PDF exceeds 100 MiB")
            output.write(chunk)
            digest.update(chunk)
        if output.tell() != info.st_size:
            raise ValueError("PDF size changed while reading")
    output.flush()
    os.fsync(output.fileno())
    return digest.hexdigest()


def _poppler(path, executable, args, cap):
    """Only pass stdin (PDF) and a bounded output descriptor into a fresh namespace."""
    binary = "/usr/bin/" + executable
    cmd = [
        "/usr/bin/prlimit", "--cpu=30", "--as=536870912", f"--fsize={cap}",
        "--nofile=64", "--core=0", "--", "/usr/bin/bwrap", "--unshare-all",
        "--die-with-parent", "--new-session", "--cap-drop", "ALL", "--clearenv",
        "--setenv", "LANG", "C.UTF-8", "--ro-bind", binary, binary,
        "--ro-bind", "/usr/lib", "/usr/lib", "--symlink", "usr/lib", "/lib",
        "--ro-bind-try", "/usr/lib64", "/usr/lib64", "--symlink", "usr/lib64", "/lib64",
        "--ro-bind-try", "/usr/share/poppler", "/usr/share/poppler",
        "--", binary, *args,
    ]
    with path.open("rb") as source, tempfile.TemporaryFile(dir=path.parent) as output:
        try:
            run = subprocess.run(cmd, stdin=source, stdout=output, stderr=subprocess.DEVNULL,
                                 timeout=40, env={"LANG": "C.UTF-8"})
        except subprocess.TimeoutExpired as exc:
            raise ValueError("PDF extraction timed out") from exc
        except FileNotFoundError as exc:
            raise RuntimeError("Missing prlimit, bubblewrap or Poppler utilities") from exc
        if run.returncode != 0 or output.tell() >= cap:
            raise ValueError("PDF processing failed or exceeded sandbox limits")
        output.seek(0)
        return output.read(cap).decode("utf-8", "replace")


def _extract(path):
    info = _poppler(path, "pdfinfo", ["-"], 1024 * 1024)
    pages = re.findall(r"^Pages:\s*(\d+)\s*$", info, re.M)
    if len(pages) != 1 or not 1 <= int(pages[0]) <= MAX_PAGES:
        raise ValueError("Invalid or excessive PDF page count")
    text = _poppler(path, "pdftotext", ["-enc", "UTF-8", "-", "-"], MAX_TEXT)
    count = int(pages[0])
    if text.count("\f") != count or not text.endswith("\f"):
        # A font can map a glyph to form feed. Recover physical page offsets
        # from explicit page ranges instead of guessing where to split.
        deadline = time.monotonic() + 40
        remaining = MAX_TEXT
        parts = []
        for page in range(1, count + 1):
            if count > 64 or time.monotonic() > deadline or remaining < 2:
                raise ValueError("PDF page recovery exceeds limits")
            args = ["-f", str(page), "-l", str(page), "-enc", "UTF-8", "-", "-"]
            part = _poppler(path, "pdftotext", args, remaining)
            if not part.endswith("\f"):
                raise ValueError("PDF page boundaries invalid")
            remaining -= len(part.encode())
            parts.append(part[:-1].replace("\f", " ") + "\f")
        text = "".join(parts)
    # SQLite text functions stop at NUL. Preserve character offsets.
    text = text.replace("\x00", " ")
    # The chunker constructs one pair of offsets per word in the parent process.
    for i, _ in enumerate(re.finditer(r"\S+", text)):
        if i >= MAX_WORDS:
            raise ValueError("Extracted text exceeds the word limit")
    title = re.search(r"^Title:[ \t]*(.+)$", info, re.M)
    return text, title[1].strip()[:512] if title else ""


def _norm(value):
    # Same normal form as the migrated catalog's title_norm and doi_norm.
    ascii_text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub("[^a-z0-9]", "", ascii_text.lower())


def _title_hint(body, hint):
    """Metadata candidates must resemble publication titles, never editor defaults."""
    first_page = body[:5000].partition("\f")[0]
    generic = re.compile(
        r"^(?:microsoft\b|untitled\b|document\b|adobe\b|abstract\b|"
        r"preprint\b|arxiv\b|doi\b|issn\b|https?://|www\.|copyright\b|"
        r"open access\b|journal of\b|proceedings of\b|manuscript\b|"
        r"available online\b|research article$)", re.I)
    if not _norm(hint) or _norm(hint) not in _norm(first_page):
        hint = ""
    for line in [hint, *first_page.splitlines()[:12]]:
        candidate = " ".join(line.split())
        if (12 <= len(candidate) <= 220 and sum(c.isalpha() for c in candidate) >= 10
                and not generic.search(candidate)
                and not candidate.lower().endswith((".doc", ".docx", ".tex", ".pdf"))):
            return candidate
    return ""


def _doi_hint(body):
    # Avoid building a list of matches from an unbounded first page.
    if body.find("\f", 0, 131072) < 0 and len(body) >= 131072:
        return None
    first = body[:131072].partition("\f")[0]
    matches = list(re.finditer(r"\b10\.\d{4,9}/[-._;()/:a-z0-9]+", first, re.I))
    references = re.search(r"(?im)^\s*(?:references|bibliography|daftar pustaka)\b", first)
    if references and any(m.start() >= references.start() for m in matches):
        return None
    values = {m[0].lower().rstrip(".,;:") for m in matches}
    if len(values) != 1:
        return None
    value = values.pop()
    if value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1]
    return value if 0 < len(value.partition("/")[2]) <= 240 else None


@dataclass(frozen=True)
class _Metadata:
    title: str
    authors: list[str]
    year: int | None
    doi: str | None
    doi_hint: str | None
    eprint: str | None
    venue: str
    surname: str
    confirmed: bool
    provided_title: bool


def _metadata(meta, body, hint):
    def clean(value):
        return " ".join(str(value or "").split())[:512]

    title = clean(meta.get("title"))
    authors = meta.get("authors") or meta.get("author") or []
    if isinstance(authors, str):
        authors = authors.split(" and ")
    if not isinstance(authors, list) or len(authors) > 500:
        raise ValueError("Invalid authors")
    authors = [value for value in map(clean, authors) if value]
    year = parse_year(meta.get("year"))
    year = year if year and 1000 <= year <= 9999 else None
    doi = normalize_doi(clean(meta.get("doi")))
    if doi and not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        raise ValueError("Invalid DOI")
    eprint = clean(meta.get("eprint")).lower() or None
    if eprint and not re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", eprint):
        raise ValueError("Invalid arXiv ID")
    candidate = _doi_hint(body)
    # Only provided bibliographic metadata corroborated by the opening pages
    # is eligible for an automatic citation. PDF properties alone are hints.
    opening = _norm(body[:12000])
    surname = ""
    if authors:
        first = authors[0]
        surname = _norm(first.split(",")[0] if "," in first else first.split()[-1])
    confirmed = bool(_norm(title) and _norm(title) in opening and surname and surname in opening
                     and year and str(year) in opening and (not doi or doi == candidate))
    return _Metadata(title or _title_hint(body, hint), authors, year, doi, candidate, eprint,
                     clean(meta.get("venue")), surname, confirmed, bool(title))


def _key(con, base):
    candidate, i = base, 2
    while con.execute("SELECT 1 FROM papers WHERE key=?", (candidate,)).fetchone():
        candidate = base + str(i)
        i += 1
    return candidate


def _bibtex(key, fields):
    # Quote untrusted input as plain text, never pass through LaTeX commands.
    def escape(value):
        special = {"\\": r"\textbackslash{}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
        return re.sub(r"[\\{}%_&$#~^]", lambda m: special.get(m[0], "\\" + m[0]), value)
    lines = [f"  {name} = {{{escape(value)}}}" for name, value in fields.items()]
    return "@misc{" + key + ",\n" + ",\n".join(lines) + "\n}"


def _tables(con):
    con.execute("""CREATE TABLE IF NOT EXISTS library_aliases(
        alias TEXT NOT NULL, paper_key TEXT NOT NULL REFERENCES papers(key),
        pdf_sha256 TEXT NOT NULL, PRIMARY KEY(alias,pdf_sha256))""")
    con.execute("""CREATE TABLE IF NOT EXISTS library_ingests(
        paper_key TEXT PRIMARY KEY REFERENCES papers(key),
        status TEXT NOT NULL, metadata_pending INTEGER NOT NULL)""")
    con.execute("CREATE INDEX IF NOT EXISTS library_by_sha ON papers(sha256)")


def _alias(con, alias, key, digest):
    added = con.execute("INSERT OR IGNORE INTO library_aliases VALUES (?,?,?)", (alias, key, digest))
    if added.rowcount:
        con.execute("UPDATE papers_fts SET note=trim(coalesce(note,'') || ' ' || ?) WHERE key=?",
                    (Path(alias).name, key))


def _existing(con, root, alias, digest):
    row = con.execute("""
        SELECT p.key, i.status, i.metadata_pending,
               (SELECT count(*) FROM paper_chunks WHERE paper_key=p.key) AS chunks
        FROM papers p LEFT JOIN library_ingests i ON i.paper_key=p.key
        WHERE p.sha256=? ORDER BY p.key LIMIT 1""", (digest,)).fetchone()
    if not row:
        return None
    key, status, pending, chunks = row
    if Path(key).name != key:
        raise ValueError("Invalid catalog key")
    path = root / "paper" / (key + ".pdf")
    if not _same(path, digest):
        raise ValueError("Managed PDF missing or modified")
    _alias(con, alias, key, digest)
    return dict(paper_key=key, status=status or ("ready" if chunks else "needs_ocr"),
                metadata_pending=bool(pending), duplicate=True, chunks=chunks, pdf_sha256=digest)


def _same(path, digest):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        return False
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest() == digest


def _register(con, temporary, alias, digest, body, metadata):
    title, authors, year, doi = metadata.title, metadata.authors, metadata.year, metadata.doi
    eprint = metadata.eprint
    base_id = eprint.partition("v")[0] if eprint else None
    candidate = doi or metadata.doi_hint
    title_norm = _norm(title)
    # A first-page title guess alone is too weak to suppress a new document.
    conflict = con.execute("""SELECT 1 FROM papers WHERE
            lower(doi)=? OR (? AND title_norm=?) OR
            (eprint=? OR lower(eprint) GLOB ? || 'v[0-9]*') LIMIT 1""",
                           (candidate, metadata.provided_title and bool(title_norm),
                            title_norm, base_id, base_id)).fetchone()
    if doi and metadata.doi_hint and doi != metadata.doi_hint:
        conflict = True
    has_text = any(c.isalnum() for c in body)
    status = "review" if conflict else ("ready" if has_text else "needs_ocr")
    pending = not metadata.confirmed or status != "ready"
    if pending:
        base = "doc" + digest[:16]
    else:
        words = [_norm(w) for w in title.split()]
        keyword = next((w for w in words if len(w) >= 4 and w not in {"this", "that", "with"}), "paper")
        base = f"{metadata.surname[:12]}{year}{keyword[:12]}"
    key = _key(con, base)
    relative = f"paper/{key}.pdf"
    author = " and ".join(authors)
    values = dict(title=title, author=author, year=year, doi=doi, eprint=eprint,
                  howpublished=metadata.venue, file=relative)
    fields = {k: str(v) for k, v in values.items() if v}
    bib = "" if pending else _bibtex(key, fields)
    if metadata.doi_hint and metadata.doi_hint != doi:
        fields["doi_hint"] = metadata.doi_hint
    con.execute("""INSERT INTO papers(key,type,title,title_norm,author,year,doi,doi_norm,
        eprint,howpublished,pdf_present,file_path,sha256,raw_bib)
        VALUES (?,'misc',?,?,?,?,?,?,?,?,1,?,?,?)""",
                (key, title, title_norm, author, year, doi, _norm(doi or ""), eprint,
                 metadata.venue, relative, digest, bib))
    con.execute("INSERT INTO files VALUES (?,?,?,?,1)", (relative, key, digest, temporary.stat().st_size))
    con.executemany("INSERT INTO fields VALUES (?,?,?)", [(key, k, v) for k, v in fields.items()])
    con.executemany("INSERT INTO authors VALUES (?,?,?)", [(key, i, a) for i, a in enumerate(authors)])
    if doi:
        con.execute("INSERT INTO identifiers VALUES (?,'doi',?,?)", (key, doi, _norm(doi)))
    if eprint:
        con.execute("INSERT INTO identifiers VALUES (?,'arxiv',?,?)", (key, eprint, _norm(eprint)))
    con.execute("INSERT INTO papers_fts(key,title,author) VALUES (?,?,?)", (key, title, author))
    _alias(con, alias, key, digest)
    con.execute("INSERT INTO library_ingests VALUES (?,?,?)", (key, status, int(pending)))
    chunks = 0
    if has_text:
        con.execute("""INSERT INTO paper_teks(paper_key,teks,panjang,sumber,diekstrak,pdf_sha256,
            text_sha256,extractor_version,index_version,perlu_tinjau)
            VALUES (?,?,?,'pdftotext',?,?,?,'poppler-sandbox-v1','v2',?)""",
                    (key, body, len(body), datetime.now(timezone.utc).isoformat(),
                     digest, hashlib.sha256(body.encode()).hexdigest(), int(status == "review")))
        if status == "ready":
            chunks = build_one(con, key)
            if not chunks:
                raise ValueError("Extracted text could not be indexed")
    return dict(paper_key=key, status=status, metadata_pending=pending, duplicate=False,
                chunks=chunks, pdf_sha256=digest)


def ingest(root: Path, pdf: Path, *, alias: str, metadata: dict | None = None) -> dict:
    """Process a local PDF, committing the active row only after publishing immutable bytes."""
    if not isinstance(alias, str) or not alias.strip() or len(alias) > 2048 or "\x00" in alias:
        raise ValueError("Invalid source alias")
    root = root.resolve()
    directory = root / "paper"
    if directory.is_symlink():
        raise ValueError("Managed PDF directory may not be a symlink")
    uri = (root / "pustaka.db").as_uri() + "?mode=rw"
    if (root / "pustaka.db").is_symlink():
        raise ValueError("Unexpected catalog symlink")
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        directory.mkdir(exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".import-") as staged:
            with activity.span("validate_pdf") as _val:
                try:
                    digest = _copy_pdf(pdf, staged)
                except Exception as exc:
                    if "Missing PDF signature" in str(exc):
                        _val.error_code = "not_pdf"
                    raise
                expected = (metadata or {}).get("_expected_sha256")
                if expected is not None and expected != digest:
                    _val.error_code = "sha_mismatch"
                    raise ValueError("PDF SHA-256 differs from the submitted version")
            with con:
                con.execute("BEGIN IMMEDIATE")
                _tables(con)
                result = _existing(con, root, alias, digest)
                if result:
                    return result
            path = Path(staged.name)
            with activity.span("extract_text") as _ext:
                try:
                    body, hint = _extract(path)
                except Exception:
                    _ext.error_code = "extract_failed"
                    raise
                _ext.detail["chars"] = len(body)
                _ext.detail["needs_ocr"] = not any(c.isalnum() for c in body)
            parsed = _metadata(metadata or {}, body, hint)
            with con:
                con.execute("BEGIN IMMEDIATE")
                result = _existing(con, root, alias, digest)
                if result:
                    return result
                with activity.span("save_metadata_fts"):
                    result = _register(con, path, alias, digest, body, parsed)
                    target = directory / (result["paper_key"] + ".pdf")
                    try:
                        os.link(path, target)
                    except FileExistsError:
                        # A previous process could have stopped just before its DB commit.
                        if not _same(target, digest):
                            raise ValueError("Managed PDF path already exists with different contents")
                    fd = os.open(directory, os.O_RDONLY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    return result
