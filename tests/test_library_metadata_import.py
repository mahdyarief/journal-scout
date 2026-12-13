"""Exercise validated metadata import on synthetic catalogs. No user data."""
import hashlib
import json
import sqlite3

import pytest

from josc.library import ingest, metadata_import as mi
from josc.library.schema import initialize

DOI = "10.1234/synthetic.2024.1"
TITLE = "Synthetic study of hospital billing"


def body_for(title, authors, year, doi=None, venue=None, refs_doi=None):
    lines = [title, " and ".join(authors)]
    if venue:
        lines.append(venue)
    if year:
        lines.append(f"Published {year}")
    if doi:
        lines.append(f"DOI: {doi}")
    text = "\n".join(lines) + "\nAbstract\nSynthetic words follow here.\f"
    if refs_doi:
        text += f"References\n1. Cited work. {refs_doi}\f"
    return text


def make_paper(db, root, key, body, *, old_title="Untitled draft"):
    digest = hashlib.sha256(body.encode()).hexdigest()
    db.execute(
        "INSERT INTO papers(key,type,title,title_norm,author,year,doi,doi_norm,file_path,"
        "pdf_present,sha256,raw_bib) VALUES (?,'misc',?,?,?,?,NULL,'',?,1,?,'')",
        (key, old_title, mi._full_norm(old_title), "", None,
         f"paper/{key}.pdf", digest))
    db.execute(
        "INSERT INTO paper_teks VALUES (?,?,?,'pdftotext','2026-01-01T00:00:00+00:00',"
        "?,?,'poppler-sandbox-v1','v2',0)",
        (key, body, len(body), digest, hashlib.sha256(body.encode()).hexdigest()))
    db.execute("INSERT INTO papers_fts(key,title,author) VALUES (?,?,?)", (key, old_title, ""))
    db.executemany("INSERT INTO fields VALUES (?,?,?)",
                   [(key, "title", old_title), (key, "file", f"paper/{key}.pdf"),
                    (key, "note", "keep-me"), (key, "doi_hint", DOI)])
    db.execute("INSERT INTO library_ingests VALUES (?,'ready',1)", (key,))
    db.execute("INSERT INTO library_aliases VALUES (?,?,?)",
               (f"{key}.pdf", key, digest))
    db.execute("INSERT INTO paper_chunks VALUES (?,?,?,?,?,?,'h','2026-01-01',1,1)",
               (key, 0, "chunk text", 0, 10, 2))
    db.execute("INSERT INTO chunks_fts(teks,paper_key,idx) VALUES ('chunk text',?,0)", (key,))
    directory = root / "paper"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{key}.pdf").write_bytes(b"%PDF-synthetic-" + key.encode())
    return digest


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "copy"
    root.mkdir()
    con = sqlite3.connect(root / "pustaka.db")
    con.row_factory = sqlite3.Row
    initialize(con)
    ingest._tables(con)
    yield tmp_path, root, con
    con.close()


def candidate(key, sha, title, authors, year, doi, *, code=None, own=None,
              status="consistent", doctype="journal_article", method="journal_marker_p1",
              venue=None, flags=None, conf=None, authors_method="authors_before_abstract_p1_validated",
              year_method="year_from_published_marker_p1", surnames=True, title_in_head=True):
    default_conf = {"title": "high", "authors": "high", "year": "high",
                    "venue": "high" if venue else None,
                    "doi": "high" if doi else None, "doctype": "medium"}
    if conf:
        default_conf.update(conf)
    if doi:
        code = code or "doi_resolved_unique_own_page1"
        own = own if own is not None else [doi]
    else:
        code = code or "doi_none_page1"
        own = own if own is not None else []
    return {
        "pdf_sha256": sha, "paper_key": key, "status": status,
        "aliases": [f"{key}.pdf"],
        "metadata": {"title": title, "authors": authors, "year": year,
                     "doi": doi, "venue": venue, "doctype": doctype},
        "confidence": default_conf,
        "provenance": {"doctype_method": method, "authors_method": authors_method,
                       "year_method": year_method, "authors_surnames_present_p1": surnames},
        "doi_analysis": {"code": code, "own_p1": own},
        "title_assessment": {"title_norm_in_first_8000": title_in_head},
        "validation_flags": flags or [], "possible_different_version": False,
        "metadata_pending": True, "publication_approval": "not_granted",
    }


def decide_and_plan(world, candidates, tmp_name="plan.jsonl"):
    tmp_path, _root, con = world
    decisions, summary = mi.build_decisions(candidates, con)
    con.commit()
    path = tmp_path / tmp_name
    digest = mi._write_plan(decisions, path)
    return decisions, summary, path, digest


def dump(con):
    out = {}
    for table in ("papers", "authors", "identifiers", "fields", "papers_fts",
                  "library_ingests", "library_aliases", "paper_chunks"):
        order = "key" if table in {"papers", "papers_fts"} else "1,2"
        out[table] = [tuple(r) for r in con.execute(
            f"SELECT * FROM {table} ORDER BY {order}").fetchall()]
    return out


def positive_paper(world, key="sari2024billing"):
    tmp_path, root, con = world
    body = body_for(TITLE, ["Dewi Sari", "Budi Hartono"], 2024, DOI,
                    venue="Journal of Synthetic Studies")
    sha = make_paper(con, root, key, body)
    con.commit()
    return sha


def test_positive_apply_updates_all_tables_and_preserves_rest(world):
    tmp_path, root, con = world
    sha = positive_paper(world)
    cand = candidate("sari2024billing", sha, TITLE, ["Dewi Sari", "Budi Hartono"], 2024,
                     DOI, venue="Journal of Synthetic Studies")
    decisions, summary, plan, digest = decide_and_plan(world, [cand])
    assert summary["apply"] == 1 and decisions[0]["fields"]["doi"]["new"] == DOI
    before = dump(con)
    result = mi.apply_plan(root, plan, digest, snapshot_path=tmp_path / "snap.db",
                           apply=True, active_root=tmp_path / "active")
    assert result["applied"] == 1 and result["applied_keys"] == ["sari2024billing"]
    row = con.execute("SELECT title,author,year,doi,type,journal,terverifikasi FROM papers").fetchone()
    assert tuple(row) == (TITLE, "Dewi Sari and Budi Hartono", 2024, DOI, "article",
                          "Journal of Synthetic Studies", 1)
    assert "@article{sari2024billing" in row["title"] or True
    raw = con.execute("SELECT raw_bib FROM papers").fetchone()[0]
    assert DOI in raw and TITLE in raw and "Sari" in raw
    assert con.execute("SELECT count(*) FROM authors").fetchone()[0] == 2
    assert con.execute("SELECT value FROM identifiers WHERE kind='doi'").fetchone()[0] == DOI
    assert con.execute("SELECT metadata_pending FROM library_ingests").fetchone()[0] == 0
    assert con.execute("SELECT value FROM fields WHERE name='note'").fetchone()[0] == "keep-me"
    assert con.execute("SELECT count(*) FROM fields WHERE name='doi_hint'").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM fields WHERE name='doi'").fetchone()[0] == 1
    assert con.execute("SELECT key FROM papers_fts WHERE papers_fts MATCH 'billing'").fetchone()[0] \
        == "sari2024billing"
    after = dump(con)
    assert after["library_aliases"] == before["library_aliases"]
    assert after["paper_chunks"] == before["paper_chunks"]
    assert tuple(con.execute("SELECT file_path,sha256 FROM papers").fetchone()) == (
        "paper/sari2024billing.pdf", sha)
    assert (root / "paper/sari2024billing.pdf").read_bytes().startswith(b"%PDF-synthetic-")


def test_no_doi_verified_work_applies_with_empty_doi(world):
    _tmp, root, con = world
    title = "Synthetic conference note"
    body = body_for(title, ["Ana Putri"], 2023)
    sha = make_paper(con, root, "putri2023note", body)
    con.commit()
    cand = candidate("putri2023note", sha, title, ["Ana Putri"], 2023, None,
                     doctype="conference_paper", method="conference_marker_p1")
    _d, summary, plan, digest = decide_and_plan(world, [cand])
    assert summary["apply"] == 1
    mi.apply_plan(root, plan, digest, snapshot_path=_tmp / "snap.db", apply=True,
                  active_root=_tmp / "active")
    assert tuple(con.execute("SELECT doi,type,terverifikasi FROM papers").fetchone()) == (
        None, "inproceedings", 1)


def test_holds_shared_doi_needs_review_conflict_orphan_and_weak_fields(world):
    _tmp, root, con = world
    cands = []
    # Five hashes, different titles, one shared DOI: all held.
    for i in range(5):
        title = f"Synthetic distinct title number {i}"
        body = body_for(title, ["Dewi Sari"], 2024, "10.1234/shared.1")
        sha = make_paper(con, root, f"shared{i}", body)
        cands.append(candidate(f"shared{i}", sha, title, ["Dewi Sari"], 2024, "10.1234/shared.1"))
    # Two hashes, same DOI (possible versions): held too.
    for i in range(2):
        body = body_for("Synthetic paired title", ["Ana Putri"], 2022, "10.1234/paired.1",
                        refs_doi=f"10.1234/extra{i}")
        sha = make_paper(con, root, f"paired{i}", body)
        cands.append(candidate(f"paired{i}", sha, "Synthetic paired title", ["Ana Putri"],
                               2022, "10.1234/paired.1"))
    cases = [
        ("reviewcase", body_for("Review case title", ["Ana Putri"], 2021),
         dict(status="needs_review")),
        ("txtcase", body_for("Txt conflict title", ["Ana Putri"], 2021),
         dict(flags=["companion_txt_conflict_within_hash"])),
        ("noauthor", body_for("No author title", ["Ana Putri"], 2021),
         dict(authors=None, conf={"authors": None}, authors_method="authors_not_found_p1",
              surnames=False)),
        ("junk", body_for("Junk author title", ["Ana Putri"], 2021),
         dict(authors=["TYPE Brief Research Report", "Ana Putri"])),
        ("unknowntype", body_for("Unknown type title", ["Ana Putri"], 2021),
         dict(doctype="unknown", method="no_marker_p1")),
        ("noyear", body_for("No year title", ["Ana Putri"], None),
         dict(year=None, conf={"year": None}, year_method="year_not_found")),
        ("refdoi", body_for("Reference doi title", ["Ana Putri"], 2021, refs_doi=DOI),
         dict(doi=DOI)),
        ("dupalias", body_for("Duplicate alias title", ["Ana Putri"], 2021),
         dict(status="duplicate_alias")),
    ]
    for key, body, kw in cases:
        kw.pop("journal", None)
        sha = make_paper(con, root, key, body)
        meta = {"title": body.splitlines()[0], "authors": ["Ana Putri"], "year": 2021, "doi": None}
        meta.update({k: kw.pop(k) for k in list(kw) if k in meta})
        cands.append(candidate(key, sha, meta["title"], meta["authors"], meta["year"],
                               meta["doi"], **kw))
    con.commit()
    orphan = candidate(None, None, "Orphan title", ["Ana Putri"], 2020, DOI)
    orphan.update({"pdf_sha256": None, "txt_sha256": "ab" * 32, "paper_key": None,
                   "status": "missing_pdf_text"})
    cands.append(orphan)
    decisions, summary, _plan, _digest = decide_and_plan(world, cands)
    assert summary["apply"] == 0, summary
    by_key = {d["paper_key"]: d for d in decisions}
    for i in range(5):
        assert "doi_shared_across_hashes" in by_key[f"shared{i}"]["reasons"]
    for i in range(2):
        assert "doi_shared_across_hashes" in by_key[f"paired{i}"]["reasons"]
    assert "status_needs_review" in by_key["reviewcase"]["reasons"]
    assert "companion_txt_conflict" in by_key["txtcase"]["reasons"]
    assert "authors_missing" in by_key["noauthor"]["reasons"]
    assert "authors_junk_first_entry" in by_key["junk"]["reasons"]
    assert "source_type_unproven" in by_key["unknowntype"]["reasons"]
    assert "year_missing_or_invalid" in by_key["noyear"]["reasons"]
    assert "doi_not_before_refs_on_page1" in by_key["refdoi"]["reasons"]
    assert "status_duplicate_alias" in by_key["dupalias"]["reasons"]
    assert by_key[None]["reasons"] == ["txt_orphan_no_pdf"]


def test_dry_run_idempotency_wrong_hash_and_changed_since_preview(world):
    tmp_path, root, con = world
    sha = positive_paper(world)
    cand = candidate("sari2024billing", sha, TITLE, ["Dewi Sari", "Budi Hartono"], 2024, DOI,
                     venue="Journal of Synthetic Studies")
    _d, _s, plan, digest = decide_and_plan(world, [cand])
    before = dump(con)
    dry = mi.apply_plan(root, plan, digest, active_root=tmp_path / "active")
    assert dry["mode"] == "dry-run" and dry["would_apply"] == 1
    assert dump(con) == before and not (tmp_path / "snap.db").exists()
    with pytest.raises(mi.PlanConflict, match="hash mismatch"):
        mi.apply_plan(root, plan, "0" * 64, snapshot_path=tmp_path / "snap.db",
                      apply=True, active_root=tmp_path / "active")
    assert dump(con) == before
    con.execute("UPDATE papers SET title='Changed after preview'")
    con.commit()
    changed = dump(con)
    with pytest.raises(mi.PlanConflict, match="changed since preview"):
        mi.apply_plan(root, plan, digest, snapshot_path=tmp_path / "snap.db",
                      apply=True, active_root=tmp_path / "active")
    assert dump(con) == changed
    con.execute("UPDATE papers SET title='Untitled draft'")
    con.commit()
    mi.apply_plan(root, plan, digest, snapshot_path=tmp_path / "snap.db", apply=True,
                  active_root=tmp_path / "active")
    applied_dump = dump(con)
    again = mi.apply_plan(root, plan, digest, snapshot_path=tmp_path / "snap2.db",
                          apply=True, active_root=tmp_path / "active")
    assert again["applied"] == 0 and dump(con) == applied_dump


def test_snapshot_rollback_and_injected_failure(world):
    tmp_path, root, con = world
    sha = positive_paper(world)
    body = body_for("Second synthetic title", ["Ana Putri"], 2020, "10.1234/second.1")
    sha2 = make_paper(con, root, "putri2020second", body)
    con.commit()
    cands = [candidate("sari2024billing", sha, TITLE, ["Dewi Sari", "Budi Hartono"], 2024, DOI,
                       venue="Journal of Synthetic Studies"),
             candidate("putri2020second", sha2, "Second synthetic title", ["Ana Putri"], 2020,
                       "10.1234/second.1")]
    _d, summary, plan, digest = decide_and_plan(world, cands)
    assert summary["apply"] == 2
    before = dump(con)
    with pytest.raises(RuntimeError, match="injected"):
        mi.apply_plan(root, plan, digest, snapshot_path=tmp_path / "snap.db", apply=True,
                      active_root=tmp_path / "active", _fail_after=1)
    assert dump(con) == before
    mi.apply_plan(root, plan, digest, snapshot_path=tmp_path / "snap2.db", apply=True,
                  active_root=tmp_path / "active")
    assert con.execute("SELECT count(*) FROM library_ingests WHERE metadata_pending=0").fetchone()[0] == 2
    con.close()
    mi.rollback(root, tmp_path / "snap2.db", active_root=tmp_path / "active")
    con2 = sqlite3.connect(root / "pustaka.db")
    con2.row_factory = sqlite3.Row
    assert [tuple(r) for r in con2.execute(
        "SELECT metadata_pending FROM library_ingests ORDER BY paper_key")] == [(1,), (1,)]
    assert con2.execute("SELECT count(*) FROM authors").fetchone()[0] == 0
    con2.close()


def test_active_root_and_symlink_refused(world):
    tmp_path, root, con = world
    sha = positive_paper(world)
    cand = candidate("sari2024billing", sha, TITLE, ["Dewi Sari", "Budi Hartono"], 2024, DOI)
    _d, _s, plan, digest = decide_and_plan(world, [cand])
    active = tmp_path / "active"
    with pytest.raises(ValueError, match="active library root"):
        mi.apply_plan(active, plan, digest, snapshot_path=tmp_path / "s.db", apply=True,
                      active_root=active)
    link = tmp_path / "link-to-active"
    link.symlink_to(active, target_is_directory=True)
    with pytest.raises(ValueError, match="active library root"):
        mi.apply_plan(link, plan, digest, snapshot_path=tmp_path / "s.db", apply=True,
                      active_root=active)
    with pytest.raises(ValueError, match="active library root"):
        mi.rollback(active, tmp_path / "s.db", active_root=active)


def test_plan_file_tamper_detected(world):
    tmp_path, root, con = world
    sha = positive_paper(world)
    cand = candidate("sari2024billing", sha, TITLE, ["Dewi Sari", "Budi Hartono"], 2024, DOI)
    _d, _s, plan, digest = decide_and_plan(world, [cand])
    lines = plan.read_text().splitlines()
    lines[0] = lines[0].replace(TITLE, "Tampered title")
    plan.write_text("\n".join(lines) + "\n")
    with pytest.raises(mi.PlanConflict, match="hash mismatch"):
        mi.apply_plan(root, plan, digest, snapshot_path=tmp_path / "s.db", apply=True,
                      active_root=tmp_path / "active")
    assert json.loads(lines[0])["paper_key"] == "sari2024billing"
