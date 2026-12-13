"""Validated metadata import onto a library copy.

Decisions are built read-only from final candidates plus the catalog text
(``paper_teks``).  Application is dry-run by default, bound to a plan hash,
snapshot-backed, revalidated inside one transaction, and refuses the active
library root (including through symlinks).  Held rows are never written.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from ..utils import normalize_doi, parse_year
from .ingest import _norm as _full_norm

DB_NAME = "pustaka.db"
DEFAULT_ACTIVE_ROOT = Path.home() / ".local/share/journal-scout" / "library"

_DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:a-z0-9]+", re.I)
_REFS_RE = re.compile(r"(?im)^\s*(?:references|bibliography|daftar pustaka)\b")
_JUNK_AUTHOR_RE = re.compile(
    r"^(?:type|open access|research article|original research|review|"
    r"brief research|case report|perspective|editorial|article)\b", re.I)
_APPLY_DOI_CODES = {
    "doi_resolved_unique_own_page1",
    "doi_resolved_after_filtering_related_or_truncated",
    "doi_resolved_top_own_score_page1",
}
_MARKER_DOCTYPE_METHODS = {
    "journal_marker_p1", "conference_marker_p1", "preprint_marker_p1", "thesis_marker_p1",
}
_TYPE_MAP = {
    "journal_article": "article",
    "conference_paper": "inproceedings",
    "preprint": "misc",
    "thesis": "mastersthesis",
}
_HARD_FLAGS = {
    "companion_txt_conflict_within_hash": "companion_txt_conflict",
    "title_not_present_page1_head": "title_not_on_page1",
    "year_not_on_page1": "year_not_on_page1",
}
_STATUS_HOLDS = {"needs_review", "conflict", "duplicate_alias", "missing_pdf_text"}


class PlanConflict(ValueError):
    """Raised when the catalog changed since the plan was previewed, or a plan is invalid."""


def _clean(value, limit=512):
    return " ".join(str(value or "").split())[:limit]


def _clean_doi_match(raw):
    value = raw.lower().rstrip(".,;:")
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1]
    return value


def _segment_dois(p1_text):
    refs = _REFS_RE.search(p1_text)
    segment = p1_text[:refs.start()] if refs else p1_text
    return {_clean_doi_match(m.group(0)) for m in _DOI_RE.finditer(segment)}, segment


def _surname(author):
    name = _clean(author)
    if "," in name:
        return _full_norm(name.split(",", 1)[0])
    return _full_norm(name.split()[-1]) if name.split() else ""


def _bibtex(key, entry_type, fields):
    special = {"\\": r"\textbackslash{}", "~": r"\textasciicircum{}",
               "^": r"\textasciicircum{}", "_": r"\_", "&": r"\&", "%": r"\%",
               "$": r"\$", "#": r"\#", "{": r"\{", "}": r"\}"}

    def escape(value):
        return re.sub(r"[\\{}%_&$#~^]",
                      lambda m: special.get(m.group(0), "\\" + m.group(0)), str(value))

    lines = [f"  {name} = {{{escape(value)}}}" for name, value in fields.items() if value]
    return "@" + entry_type + "{" + key + ",\n" + ",\n".join(lines) + "\n}"


def _canonical_line(decision):
    return json.dumps(decision, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def plan_hash(decisions):
    lines = [_canonical_line(d) for d in sorted(decisions, key=lambda d: d["decision_id"])]
    return hashlib.sha256(("\n".join(lines) + "\n").encode()).hexdigest()


def load_plan(plan_path, expected_hash=None):
    decisions = []
    with open(plan_path, encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                decisions.append(json.loads(line))
    actual = plan_hash(decisions)
    if expected_hash is not None and expected_hash.lower() != actual:
        raise PlanConflict(f"plan hash mismatch: expected {expected_hash}, plan is {actual}")
    return decisions, actual


def _db_path(root):
    root = Path(root)
    if root.is_file() and root.suffix in {".db", ".sqlite", ".sqlite3"}:
        return root
    return root / DB_NAME


def _check_target(root_path, active_root):
    target = Path(root_path).resolve()
    active = Path(active_root).resolve()
    if target == active or active in target.parents or target in active.parents:
        raise ValueError("refusing the active library root (including via symlink)")


def _connect_ro(db_path):
    con = sqlite3.connect(Path(db_path).as_uri() + "?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    return con


def _verify_snapshot_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_decisions(candidates, con):
    """Return (decisions, summary). ``con`` is only read (paper_teks + papers)."""
    candidates = list(candidates)
    # Precompute DOI sharing across distinct PDF hashes (fail-closed groups).
    doi_hashes = {}
    for row in candidates:
        meta = row.get("metadata") or {}
        doi = normalize_doi(meta.get("doi"))
        sha = row.get("pdf_sha256")
        if doi and sha:
            doi_hashes.setdefault(doi, set()).add(sha)
    shared_dois = {doi for doi, hashes in doi_hashes.items() if len(hashes) > 1}
    sha_counts = {}
    for row in candidates:
        sha = row.get("pdf_sha256") or row.get("txt_sha256")
        if sha:
            sha_counts[sha] = sha_counts.get(sha, 0) + 1

    decisions = []
    for row in candidates:
        status = row.get("status") or ""
        key = row.get("paper_key")
        meta = row.get("metadata") or {}
        conf = row.get("confidence") or {}
        prov = row.get("provenance") or {}
        doi_analysis = row.get("doi_analysis") or {}
        assessment = row.get("title_assessment") or {}
        flags = set(row.get("validation_flags") or [])
        pdf_sha = row.get("pdf_sha256")
        is_orphan = status == "missing_pdf_text" or not pdf_sha
        decision_id = pdf_sha or row.get("txt_sha256") or f"orphan-{key}"
        reasons = []

        if is_orphan:
            decisions.append({
                "decision_id": decision_id, "paper_key": key, "apply": False,
                "candidate_status": status, "reasons": ["txt_orphan_no_pdf"],
                "notes": sorted(flags), "fields": {},
            })
            continue

        if status in _STATUS_HOLDS:
            reasons.append(f"status_{status}")
        if row.get("possible_different_version"):
            reasons.append("possible_different_version")
        for flag, reason in _HARD_FLAGS.items():
            if flag in flags:
                reasons.append(reason)
        if sha_counts.get(pdf_sha, 0) > 1:
            reasons.append("duplicate_candidate_hash")

        paper = None
        teks = ""
        if key:
            paper = con.execute(
                "SELECT key,type,author,year,title,doi,journal,booktitle,howpublished,"
                "terverifikasi,file_path,pdf_present,sha256,raw_bib FROM papers WHERE key=?",
                (key,)).fetchone()
        if paper is None:
            reasons.append("paper_not_in_catalog")
        else:
            if paper["sha256"] != pdf_sha:
                reasons.append("paper_key_sha_mismatch")
            text_row = con.execute(
                "SELECT teks FROM paper_teks WHERE paper_key=?", (key,)).fetchone()
            teks = text_row["teks"] if text_row else ""
            if not teks:
                reasons.append("no_catalog_text")
        head = teks[:12000]
        head_norm = _full_norm(head)
        p1_text = teks.partition("\f")[0]
        _, p1_segment = _segment_dois(p1_text)

        title = _clean(meta.get("title"))
        authors = meta.get("authors")
        if isinstance(authors, str):
            authors = [a.strip() for a in authors.split(" and ") if a.strip()]
        authors = [_clean(a) for a in authors if _clean(a)] if isinstance(authors, list) else []
        year = parse_year(meta.get("year"))
        doi = normalize_doi(meta.get("doi"))
        venue = _clean(meta.get("venue"))
        doctype = _clean(meta.get("doctype")).lower()

        # Title: proven on the first page of this document's own text.
        if not title:
            reasons.append("title_missing")
        elif conf.get("title") != "high":
            reasons.append("title_confidence_not_high")
        elif assessment.get("title_norm_in_first_8000") is False:
            reasons.append("title_not_in_first_8000")
        elif _full_norm(title) not in head_norm:
            reasons.append("title_not_in_head")

        # Authors: first author must not be header junk; surname in head text.
        if not authors:
            reasons.append("authors_missing")
        elif _JUNK_AUTHOR_RE.search(authors[0]):
            reasons.append("authors_junk_first_entry")
        elif conf.get("authors") not in {"high", "medium"}:
            reasons.append("authors_confidence_insufficient")
        elif prov.get("authors_surnames_present_p1") is False:
            reasons.append("authors_not_on_page1")
        elif not _surname(authors[0]) or _surname(authors[0]) not in head_norm:
            reasons.append("first_author_surname_not_in_head")

        # Year.
        if year is None or not 1900 <= year <= 2100:
            reasons.append("year_missing_or_invalid")
        elif conf.get("year") not in {"high", "medium"}:
            reasons.append("year_confidence_insufficient")
        elif prov.get("year_method") == "year_kept_old_present_p1_v2_ambiguous":
            reasons.append("year_method_ambiguous")
        elif str(year) not in head:
            reasons.append("year_not_in_head")

        # DOI: document DOI only (before the references heading on page 1).
        doi_code = doi_analysis.get("code")
        if doi:
            if doi in shared_dois:
                reasons.append("doi_shared_across_hashes")
            if doi_code not in _APPLY_DOI_CODES:
                reasons.append("doi_not_resolved_own_page1")
            own = {normalize_doi(d) for d in (doi_analysis.get("own_p1") or [])}
            if own and doi not in own:
                reasons.append("doi_not_in_own_page1_set")
            if conf.get("doi") not in {"high", "medium"}:
                reasons.append("doi_confidence_insufficient")
            if "doi_candidates_only_in_references_or_absent" in flags:
                reasons.append("doi_only_in_references_or_absent")
            if _full_norm(doi) not in _full_norm(p1_segment):
                reasons.append("doi_not_before_refs_on_page1")
        elif doi_code != "doi_none_page1":
            reasons.append("doi_absent_but_unresolved")

        # Source type: only marker-classified doctypes carry a proven type.
        if doctype not in _TYPE_MAP or prov.get("doctype_method") not in _MARKER_DOCTYPE_METHODS:
            reasons.append("source_type_unproven")

        apply_ok = not reasons
        venue_field = None
        if doctype == "journal_article":
            venue_field = "journal"
        elif doctype == "conference_paper":
            venue_field = "booktitle"
        elif doctype in {"preprint", "thesis"}:
            venue_field = "howpublished"
        venue_verified = bool(venue) and _full_norm(venue) in head_norm and len(_full_norm(venue)) >= 3

        def old(col):
            return paper[col] if paper else None

        old_authors = []
        if paper:
            old_authors = [r[0] for r in con.execute(
                "SELECT name FROM authors WHERE paper_key=? ORDER BY pos", (key,))]
        bib_fields = {"author": " and ".join(authors), "title": title}
        if year:
            bib_fields["year"] = str(year)
        if doi:
            bib_fields["doi"] = doi
        if venue_field and venue_verified:
            bib_fields[venue_field] = venue
        new_raw_bib = _bibtex(key or "?", _TYPE_MAP.get(doctype, "misc"), bib_fields) if apply_ok else ""

        def field(old_value, new_value, source, evidence):
            return {"old": old_value, "new": new_value, "source": source, "evidence": evidence}

        fields = {
            "title": field(old("title"), title, "paper_teks_catalog:p1+above_abstract",
                           "title_norm_in_head12000"),
            "authors": field(old_authors, authors, "paper_teks_catalog:p1_before_abstract",
                             "first_surname_in_head12000"),
            "year": field(old("year"), year, f"candidate_provenance:{prov.get('year_method')}",
                          "year_string_in_head12000"),
            "doi": field(normalize_doi(old("doi")), doi, f"candidate_provenance:{doi_code}",
                         "doi_before_refs_on_page1" if doi else "doi_none_on_page1"),
            "type": field(old("type"), _TYPE_MAP.get(doctype, "misc"),
                          f"candidate_provenance:{prov.get('doctype_method')}",
                          "doctype_marker_on_page1"),
            "journal": field(old("journal"), venue if venue_field == "journal" and venue_verified else old("journal"),
                             "candidate_venue+paper_teks_head" if venue_verified else "unchanged_old",
                             "venue_norm_in_head" if venue_verified else "venue_unverified_keep_old"),
            "booktitle": field(old("booktitle"),
                               venue if venue_field == "booktitle" and venue_verified else old("booktitle"),
                               "candidate_venue+paper_teks_head" if venue_verified else "unchanged_old",
                               "venue_norm_in_head" if venue_verified else "venue_unverified_keep_old"),
            "howpublished": field(old("howpublished"),
                                  venue if venue_field == "howpublished" and venue_verified else old("howpublished"),
                                  "candidate_venue+paper_teks_head" if venue_verified else "unchanged_old",
                                  "venue_norm_in_head" if venue_verified else "venue_unverified_keep_old"),
            "terverifikasi": field(old("terverifikasi") or 0, 1 if apply_ok else (old("terverifikasi") or 0),
                                    "metadata_import:validated_apply" if apply_ok else "unchanged_old",
                                    "all_mandatory_fields_proven" if apply_ok else "held"),
            "raw_bib": field(old("raw_bib") or "", new_raw_bib,
                             "metadata_import:generated" if apply_ok else "unchanged_old",
                             "generated_from_proven_fields" if apply_ok else "not_generated_hold"),
        }
        decisions.append({
            "decision_id": decision_id, "paper_key": key, "apply": apply_ok,
            "candidate_status": status,
            "reasons": reasons if not apply_ok else [],
            "notes": sorted(flags),
            "fields": fields if paper is not None else {},
        })

    primary = {}
    all_reasons = {}
    for d in decisions:
        if not d["apply"] and d["reasons"]:
            primary[d["reasons"][0]] = primary.get(d["reasons"][0], 0) + 1
            for r in d["reasons"]:
                all_reasons[r] = all_reasons.get(r, 0) + 1
    summary = {
        "total": len(decisions),
        "apply": sum(1 for d in decisions if d["apply"]),
        "hold": sum(1 for d in decisions if not d["apply"]),
        "hold_primary": primary,
        "hold_all_reasons": all_reasons,
    }
    return decisions, summary


def _current(con, key):
    row = con.execute(
        "SELECT key,type,author,year,title,doi,journal,booktitle,howpublished,"
        "terverifikasi,file_path,sha256,raw_bib FROM papers WHERE key=?", (key,)).fetchone()
    if row is None:
        raise PlanConflict(f"paper vanished from catalog: {key}")
    authors = [r[0] for r in con.execute(
        "SELECT name FROM authors WHERE paper_key=? ORDER BY pos", (key,))]
    pending_row = con.execute(
        "SELECT metadata_pending FROM library_ingests WHERE paper_key=?", (key,)).fetchone()
    return row, authors, (pending_row[0] if pending_row else None)


def _norm_str(value):
    return value or ""


def _matches(row, authors, fields, which):
    def new(name):
        return fields[name]["new"]

    def old(name):
        return fields[name]["old"]

    pick = new if which == "new" else old
    if _norm_str(row["title"]) != _norm_str(pick("title")):
        return False
    if _norm_str(row["author"]) != _norm_str(" and ".join(pick("authors") or [])):
        return False
    if row["year"] != pick("year"):
        return False
    if normalize_doi(row["doi"]) != normalize_doi(pick("doi")):
        return False
    if row["type"] != pick("type"):
        return False
    if _norm_str(row["journal"]) != _norm_str(pick("journal")):
        return False
    if _norm_str(row["booktitle"]) != _norm_str(pick("booktitle")):
        return False
    if _norm_str(row["howpublished"]) != _norm_str(pick("howpublished")):
        return False
    if (row["terverifikasi"] or 0) != (pick("terverifikasi") or 0):
        return False
    if _norm_str(row["raw_bib"]) != _norm_str(pick("raw_bib")):
        return False
    return list(authors) == list(pick("authors") or [])


def _make_snapshot(db_path, snapshot_path):
    snapshot_path = Path(snapshot_path)
    if snapshot_path.is_symlink() or snapshot_path.exists():
        raise ValueError("snapshot path already exists; refusing to overwrite")
    snapshot_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(_connect_ro(db_path)) as source, closing(
            sqlite3.connect(snapshot_path)) as dest:
        source.backup(dest)
        dest.commit()
    with open(snapshot_path, "ab") as stream:
        os.fsync(stream.fileno())
    return _verify_snapshot_file(snapshot_path)


def _upsert_field(con, key, name, value):
    con.execute(
        "INSERT INTO fields(paper_key,name,value) VALUES (?,?,?) "
        "ON CONFLICT(paper_key,name) DO UPDATE SET value=excluded.value",
        (key, name, str(value)))


def apply_plan(root, plan_path, plan_hash_expected, *, snapshot_path=None,
               apply=False, active_root=DEFAULT_ACTIVE_ROOT, _fail_after=None):
    """Dry-run by default. With apply=True, snapshot first, then one transaction."""
    db_path = _db_path(root)
    _check_target(Path(root), active_root)
    if db_path.is_symlink() or not db_path.is_file():
        raise ValueError("catalog database missing or a symlink at target root")
    decisions, actual_hash = load_plan(plan_path, plan_hash_expected)
    todo = [d for d in decisions if d["apply"]]
    seen_doi = {}
    for d in todo:
        doi = normalize_doi((d["fields"].get("doi") or {}).get("new"))
        if doi:
            if doi in seen_doi and seen_doi[doi] != d["paper_key"]:
                raise PlanConflict(f"plan assigns DOI {doi} to two papers")
            seen_doi[doi] = d["paper_key"]

    def classify(con):
        would, already, conflicts = [], [], []
        for d in todo:
            row, authors, pending = _current(con, d["paper_key"])
            if _matches(row, authors, d["fields"], "new") and pending in (0, None):
                already.append(d["paper_key"])
            elif _matches(row, authors, d["fields"], "old"):
                would.append(d)
            else:
                conflicts.append(d["paper_key"])
        return would, already, conflicts

    if not apply:
        with closing(_connect_ro(db_path)) as con:
            would, already, conflicts = classify(con)
        return {"mode": "dry-run", "plan_hash": actual_hash, "would_apply": len(would),
                "already_applied": len(already), "conflicts": conflicts,
                "would_keys": [d["paper_key"] for d in would]}

    if snapshot_path is None:
        raise ValueError("apply requires --snapshot")
    with closing(_connect_ro(db_path)) as con:
        _, _, conflicts = classify(con)
    if conflicts:
        raise PlanConflict(f"catalog changed since preview; conflicts for: {conflicts[:5]}")
    # Idempotent replay: every planned row already holds the new values.
    with closing(_connect_ro(db_path)) as con:
        _, already, _ = classify(con)
    if len(already) == len(todo):
        return {"mode": "applied", "plan_hash": actual_hash, "applied": 0,
                "applied_keys": [], "snapshot": None, "snapshot_sha256": None}
    snapshot_sha = _make_snapshot(db_path, snapshot_path)

    changed = []
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=rw", uri=True, timeout=30)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.isolation_level = None
        con.execute("BEGIN IMMEDIATE")
        try:
            for index, d in enumerate(todo):
                if _fail_after is not None and index >= _fail_after:
                    raise RuntimeError("injected failure during apply (test hook)")
                key = d["paper_key"]
                row, authors, pending = _current(con, key)
                if _matches(row, authors, d["fields"], "new") and pending in (0, None):
                    continue
                if not _matches(row, authors, d["fields"], "old"):
                    raise PlanConflict(f"catalog changed since preview for {key}")
                f = d["fields"]
                doi = normalize_doi(f["doi"]["new"])
                if doi:
                    clash = con.execute(
                        "SELECT key FROM papers WHERE doi_norm=? AND key<>?",
                        (_full_norm(doi), key)).fetchone()
                    if clash:
                        raise PlanConflict(f"DOI {doi} already belongs to {clash[0]}")
                con.execute(
                    "UPDATE papers SET title=?,title_norm=?,author=?,year=?,doi=?,doi_norm=?,"
                    "type=?,journal=?,booktitle=?,howpublished=?,terverifikasi=1,raw_bib=? "
                    "WHERE key=?",
                    (f["title"]["new"], _full_norm(f["title"]["new"]),
                     " and ".join(f["authors"]["new"]), f["year"]["new"], doi,
                     _full_norm(doi or ""), f["type"]["new"],
                     _norm_str(f["journal"]["new"]) or None,
                     _norm_str(f["booktitle"]["new"]) or None,
                     _norm_str(f["howpublished"]["new"]) or None,
                     f["raw_bib"]["new"], key))
                con.execute("DELETE FROM authors WHERE paper_key=?", (key,))
                con.executemany("INSERT INTO authors VALUES (?,?,?)",
                                [(key, i, a) for i, a in enumerate(f["authors"]["new"])])
                con.execute("DELETE FROM identifiers WHERE paper_key=? AND kind='doi'", (key,))
                if doi:
                    con.execute("INSERT INTO identifiers VALUES (?,'doi',?,?)",
                                (key, doi, _full_norm(doi)))
                _upsert_field(con, key, "title", f["title"]["new"])
                _upsert_field(con, key, "author", " and ".join(f["authors"]["new"]))
                if f["year"]["new"] is not None:
                    _upsert_field(con, key, "year", f["year"]["new"])
                if doi:
                    _upsert_field(con, key, "doi", doi)
                else:
                    con.execute("DELETE FROM fields WHERE paper_key=? AND name='doi'", (key,))
                for venue_name in ("journal", "booktitle", "howpublished"):
                    value = f[venue_name]["new"]
                    if _norm_str(value):
                        _upsert_field(con, key, venue_name, value)
                con.execute("DELETE FROM fields WHERE paper_key=? AND name='doi_hint'", (key,))
                con.execute(
                    "UPDATE papers_fts SET title=?,author=? WHERE key=?",
                    (f["title"]["new"], " and ".join(f["authors"]["new"]), key))
                updated = con.execute(
                    "UPDATE library_ingests SET metadata_pending=0 WHERE paper_key=?",
                    (key,))
                if not updated.rowcount:
                    raise PlanConflict(f"missing library_ingests row for {key}")
                changed.append(key)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    return {"mode": "applied", "plan_hash": actual_hash, "applied": len(changed),
            "applied_keys": changed, "snapshot": str(Path(snapshot_path).resolve()),
            "snapshot_sha256": snapshot_sha}


def rollback(root, snapshot_path, *, active_root=DEFAULT_ACTIVE_ROOT):
    _check_target(Path(root), active_root)
    snapshot_path = Path(snapshot_path)
    if snapshot_path.is_symlink() or not snapshot_path.is_file():
        raise ValueError("snapshot missing or a symlink")
    db_path = _db_path(root)
    temporary = db_path.parent / (".pustaka.db.restore-tmp")
    with open(snapshot_path, "rb") as source, open(temporary, "wb") as dest:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            dest.write(chunk)
        dest.flush()
        os.fsync(dest.fileno())
    os.replace(temporary, db_path)
    fd = os.open(db_path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return {"restored": str(db_path), "snapshot_sha256": _verify_snapshot_file(db_path)}


def _write_plan(decisions, out_path):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lines = [_canonical_line(d) for d in sorted(decisions, key=lambda d: d["decision_id"])]
    temporary = out_path.with_suffix(out_path.suffix + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, out_path)
    return plan_hash(decisions)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="josc.library.metadata_import")
    sub = parser.add_subparsers(dest="command", required=True)
    p_decide = sub.add_parser("decide", help="build one decision per hash (read-only)")
    p_decide.add_argument("--root", required=True)
    p_decide.add_argument("--candidates", required=True)
    p_decide.add_argument("--out", required=True)
    p_decide.add_argument("--active-root", default=str(DEFAULT_ACTIVE_ROOT))
    p_apply = sub.add_parser("apply", help="dry-run by default; --apply writes one transaction")
    p_apply.add_argument("--root", required=True)
    p_apply.add_argument("--plan", required=True)
    p_apply.add_argument("--plan-hash", required=True)
    p_apply.add_argument("--snapshot")
    p_apply.add_argument("--apply", action="store_true")
    p_apply.add_argument("--active-root", default=str(DEFAULT_ACTIVE_ROOT))
    p_back = sub.add_parser("rollback", help="restore a snapshot onto a copy root")
    p_back.add_argument("--root", required=True)
    p_back.add_argument("--snapshot", required=True)
    p_back.add_argument("--active-root", default=str(DEFAULT_ACTIVE_ROOT))
    args = parser.parse_args(argv)
    try:
        if args.command == "decide":
            with open(args.candidates, encoding="utf-8") as stream:
                candidates = [json.loads(line) for line in stream if line.strip()]
            db_path = _db_path(Path(args.root))
            with closing(_connect_ro(db_path)) as con:
                decisions, summary = build_decisions(candidates, con)
            digest = _write_plan(decisions, Path(args.out))
            print(json.dumps({**summary, "plan_hash": digest, "out": str(Path(args.out).resolve())},
                             indent=2, sort_keys=True))
            return 0
        if args.command == "apply":
            result = apply_plan(args.root, args.plan, args.plan_hash,
                                snapshot_path=args.snapshot, apply=args.apply,
                                active_root=Path(args.active_root))
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0
        result = rollback(args.root, args.snapshot, active_root=Path(args.active_root))
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
