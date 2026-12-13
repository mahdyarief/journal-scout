"""Idempotent, evidence-backed citation graph import (dry-run by default).

Sources, in order of trust for this offline pass:
  1. ``oa_raw`` provider cache already in the catalog (OpenAlex payloads with
     ``referenced_works``). No network is used by this module.
  2. DOIs found in the verified local full text, references section only.

A relation is planned only when both endpoints resolve exactly:
  * citing paper: unique local key (by DOI or OpenAlex ID);
  * cited work: unique local key by normalized DOI / OpenAlex ID, or an
    explicitly external identifier (DOI / W-ID) kept as external.

Never merged: ambiguous DOI (several local keys), title similarity alone,
self-loops, exact duplicates, and reversed duplicates of an existing edge.
Existing relations are preserved (INSERT OR IGNORE inside one transaction).
"""
import argparse
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ..utils import normalize_doi
from . import evidence

PROVENANCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS citation_provenance (
    paper_key  TEXT NOT NULL,
    direction  TEXT NOT NULL,
    source     TEXT NOT NULL,
    status     TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    error      TEXT,
    PRIMARY KEY (paper_key, direction, source)
);
"""

SOURCE_OA_CACHE = "openalex-cache"
SOURCE_LOCAL_DOI = "local-text-doi"

_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>\[\]{}|\\^`]+", re.I)
_REF_HEADING = re.compile(
    r"(?im)^[\s\f]*(?:\d+(?:\.\d+)*[ \t]+)?"
    r"(?:references|bibliography|daftar pustaka|daftar referensi)[ \t]*:?[ \t]*$")
_WORK_RE = re.compile(r"(?:https?://openalex\.org/)?(W[0-9]+)/?", re.I)


def _work_id(value):
    m = _WORK_RE.fullmatch(str(value or "").strip())
    return m.group(1).upper() if m else None


def _clean_doi(raw):
    value = (raw or "").strip().rstrip(".,;:!?")
    # Drop a trailing ")" only when it is not balanced inside the DOI.
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1].rstrip(".,;:!?")
    return normalize_doi(value)


def extract_reference_dois(text):
    """DOIs in the references section (last References heading), else []."""
    if not text:
        return []
    headings = list(_REF_HEADING.finditer(text))
    section = text[headings[-1].start():] if headings else ""
    out, seen = [], set()
    for m in _DOI_RE.finditer(section):
        doi = _clean_doi(m.group(0))
        if doi and doi not in seen:
            seen.add(doi)
            out.append(doi)
    return out


def _tables(con):
    return {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _doi_index(con):
    """doi_norm -> [paper_key]; empty-string DOI never indexes."""
    idx = {}
    for key, doi in con.execute("SELECT key,doi_norm FROM papers"):
        norm = normalize_doi(doi or "")
        if norm:
            idx.setdefault(norm, []).append(key)
    return idx


def _oa_index(con):
    idx = {}
    if "paper_meta" in _tables(con):
        for key, work in con.execute(
                "SELECT paper_key,openalex_id FROM paper_meta"):
            wid = _work_id(work)
            if wid:
                idx.setdefault(wid, []).append(key)
    return idx


def _existing(con):
    out = set()
    tables = _tables(con)
    if "citations" in tables:
        out.update((a, b) for a, b in
                   con.execute("SELECT citing,cited FROM citations"))
    if "graph_edges" in tables and "graph_nodes" in tables:
        for a, b in con.execute("""
                SELECT na.ref_key, nb.ref_key FROM graph_edges e
                JOIN graph_nodes na ON e.src=na.id
                JOIN graph_nodes nb ON e.dst=nb.id
                WHERE e.rel='cites' AND na.kind='paper' AND nb.kind='paper'"""):
            if a and b:
                out.add((a, b))
    return out


def plan_import(con, *, include_text=True, provider_payloads=None,
                provider_errors=None):
    """Build (but do not apply) a validated relation plan. Read-only."""
    doi_idx, oa_idx = _doi_index(con), _oa_index(con)
    own_doi = {}
    for key, doi in con.execute("SELECT key,doi FROM papers"):
        own_doi[key] = normalize_doi(doi or "")
    existing = _existing(con)
    relations, seen, checked, failed = [], set(), [], []

    def add(citing, cited_key, cited_raw, external, source, evidence_detail):
        if not citing or citing not in own_doi:
            return "skip_unknown_citing"
        resolved = cited_key or cited_raw
        if not resolved or resolved == citing:
            return "skip_self_loop"
        if (citing, resolved) in seen or (citing, resolved) in existing:
            return "skip_duplicate"
        if (resolved, citing) in existing:
            return "skip_reverse_of_existing"
        if (resolved, citing) in seen:
            return "skip_reverse_in_plan"
        seen.add((citing, resolved))
        relations.append(dict(
            citing=citing, cited=cited_key, cited_raw=cited_raw,
            external=bool(external and not cited_key), source=source,
            evidence=evidence_detail))
        return "apply"

    def resolve_doi(doi):
        hits = doi_idx.get(doi, [])
        if len(hits) == 1:
            return hits[0], False, ""
        if len(hits) > 1:
            return None, False, "ambiguous_doi"
        return None, True, ""

    # 1) Provider cache (oa_raw) unless caller supplied payloads explicitly.
    payloads = provider_payloads
    if payloads is None:
        payloads = []
        if "oa_raw" in _tables(con):
            for key_, payload, status in con.execute(
                    "SELECT key,payload,status FROM oa_raw"):
                if status != "ok" or not payload:
                    failed.append(dict(paper_key=key_, source=SOURCE_OA_CACHE,
                                       error=f"oa_raw status={status}"))
                    continue
                try:
                    payloads.append((key_, json.loads(payload)))
                except Exception as exc:  # provider error: record, never invent
                    failed.append(dict(paper_key=key_, source=SOURCE_OA_CACHE,
                                       error=f"payload parse: {exc}"))
    for key_, payload in payloads or []:
        if isinstance(payload, dict) and payload.get("__error__"):
            failed.append(dict(paper_key=key_, source=SOURCE_OA_CACHE,
                               error=str(payload["__error__"])))
            continue
        citing = None
        pdoi = _clean_doi(payload.get("doi") or key_ or "")
        hits = doi_idx.get(pdoi, []) if pdoi else []
        if len(hits) == 1:
            citing = hits[0]
        else:
            wid = _work_id(payload.get("id"))
            whits = oa_idx.get(wid, []) if wid else []
            if len(whits) == 1:
                citing = whits[0]
        if not citing:
            failed.append(dict(paper_key=key_, source=SOURCE_OA_CACHE,
                               error="citing paper not uniquely mapped"))
            continue
        checked.append((citing, "references", SOURCE_OA_CACHE))
        for ref in payload.get("referenced_works") or []:
            wid = _work_id(ref)
            if not wid:
                continue
            whits = oa_idx.get(wid, [])
            if len(whits) > 1:
                continue  # ambiguous OpenAlex ID: never choose
            add(citing, whits[0] if len(whits) == 1 else None, wid,
                len(whits) == 0, SOURCE_OA_CACHE,
                dict(kind="provider_cache", referenced_work=wid,
                     provider_id=str(payload.get("id") or "")))
    for err in provider_errors or []:
        failed.append(dict(paper_key=str(err.get("paper_key") or ""),
                           source=str(err.get("source") or SOURCE_OA_CACHE),
                           error=str(err.get("error") or "provider error")))

    # 2) Local verified text DOIs (references section only).
    skipped = []
    if include_text and "paper_teks" in _tables(con):
        for (key_,) in con.execute("SELECT key FROM papers ORDER BY key"):
            body = None
            try:
                body = evidence.text(con, key_)
            except Exception:
                body = None
            if not body:
                continue  # unverified text: not evidence, not "checked"
            checked.append((key_, "references", SOURCE_LOCAL_DOI))
            for doi in extract_reference_dois(body):
                if doi == own_doi.get(key_):
                    skipped.append(dict(citing=key_, doi=doi,
                                        reason="skip_self_loop"))
                    continue
                cited_key, external, why = resolve_doi(doi)
                if why:
                    skipped.append(dict(citing=key_, doi=doi, reason=why))
                    continue
                res = add(key_, cited_key, doi, external, SOURCE_LOCAL_DOI,
                          dict(kind="local_text_doi", doi=doi,
                               section="references"))
                if res.startswith("skip_"):
                    skipped.append(dict(citing=key_, doi=doi, reason=res))
    relations.sort(key=lambda r: (r["citing"], str(r["cited"] or r["cited_raw"])))
    plan = dict(relations=relations, checked=sorted(set(checked)),
                failed=failed, skipped=skipped,
                existing_count=len(existing))
    plan["plan_hash"] = hashlib.sha256(json.dumps(
        plan, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return plan


def _node_id(ref):
    return "paper:" + ref.lower() if _work_id(ref) else f"paper:doi:{ref}"


def _ensure_node(con, ref, label):
    nid = _node_id(ref)
    row = con.execute("SELECT id FROM graph_nodes WHERE id=?", (nid,)).fetchone()
    if not row:
        con.execute("INSERT INTO graph_nodes(id,kind,label,ref_key)"
                    " VALUES (?,'paper',?,?)", (nid, label, ref))
    return nid


def apply_import(con, plan, *, expected_hash=None):
    """Apply a plan in ONE transaction. Returns counts; re-apply is a no-op
    for relations (provenance checked_at may refresh)."""
    if expected_hash and expected_hash != plan.get("plan_hash"):
        raise ValueError("Plan hash mismatch; rebuild the dry-run plan.")
    now = datetime.now(timezone.utc).isoformat()
    inserted = 0
    with con:  # single transaction; rollback on any error
        con.execute("BEGIN IMMEDIATE")
        con.execute("PRAGMA foreign_keys=ON")
        con.executescript(PROVENANCE_SCHEMA)
        for rel in plan["relations"]:
            citing = rel["citing"]
            cited_ref = rel["cited"] or rel["cited_raw"]
            external = 1 if rel["external"] else 0
            cur = con.execute(
                "INSERT OR IGNORE INTO citations(citing,cited,external)"
                " VALUES (?,?,?)", (citing, cited_ref, external))
            inserted += int(cur.rowcount > 0)
            src_id = _ensure_node(con, citing, citing)
            dst_id = _ensure_node(con, cited_ref, cited_ref)
            if src_id != dst_id:
                con.execute(
                    "INSERT OR IGNORE INTO graph_edges(src,dst,rel,weight,source)"
                    " VALUES (? ,?,'cites',1.0,?)",
                    (src_id, dst_id, rel["source"]))
        for paper_key, direction, source in plan["checked"]:
            con.execute(
                "INSERT INTO citation_provenance"
                "(paper_key,direction,source,status,checked_at,error)"
                " VALUES (?,?,?,?,?,NULL)"
                " ON CONFLICT(paper_key,direction,source) DO UPDATE SET"
                " status=excluded.status,checked_at=excluded.checked_at,"
                "error=NULL",
                (paper_key, direction, source, "checked", now))
        for f in plan["failed"]:
            if not f.get("paper_key"):
                continue
            con.execute(
                "INSERT INTO citation_provenance"
                "(paper_key,direction,source,status,checked_at,error)"
                " VALUES (?,'references',?,'failed',?,?)"
                " ON CONFLICT(paper_key,direction,source) DO UPDATE SET"
                " status=excluded.status,checked_at=excluded.checked_at,"
                "error=excluded.error",
                (f["paper_key"], f["source"], now, f["error"]))
    return dict(inserted=inserted, planned=len(plan["relations"]),
                checked=len(plan["checked"]), failed=len(plan["failed"]))


def guarded_db_path(root, active_root, allow_active=False):
    """Resolve the catalog path for a write, refusing unsafe targets.

    Refuses (SystemExit) when the resolved root is the active root or a
    subpath of it, when the resolved catalog file is the active catalog,
    or when ``pustaka.db`` itself is a symlink. ``allow_active`` is the
    explicit operator override for the managed active root only; a
    symlink catalog file is refused even then.
    """
    root = Path(root).expanduser().resolve()
    active = Path(active_root).expanduser().resolve()
    db = root / "pustaka.db"
    if db.is_symlink():
        raise SystemExit("Refusing to write through a symlink catalog file.")
    if not allow_active and (root == active or active in root.parents
                             or db.resolve() == active / "pustaka.db"):
        raise SystemExit("Refusing to write the active library; "
                         "use an integration copy (see README).")
    return db


def main(argv=None):
    ap = argparse.ArgumentParser(prog="graph_import")
    ap.add_argument("--root", required=True)
    ap.add_argument("--apply", action="store_true",
                    help="apply (default is dry-run plan only)")
    ap.add_argument("--plan-hash", default=None,
                    help="required with --apply; must match the dry-run hash")
    ap.add_argument("--allow-active", action="store_true",
                    help="allow writing the managed active library root")
    ap.add_argument("--no-text", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    active = (Path.home() / ".local/share/journal-scout/library").resolve()
    if args.apply:
        db = guarded_db_path(root, active, allow_active=args.allow_active)
        con = sqlite3.connect(str(db))
    else:
        # Dry-run is read-only: never open the catalog for writing.
        db = root / "pustaka.db"
        con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        plan = plan_import(con, include_text=not args.no_text)
        summary = dict(plan_hash=plan["plan_hash"],
                       relations=len(plan["relations"]),
                       external=sum(1 for r in plan["relations"] if r["external"]),
                       checked=len(plan["checked"]), failed=len(plan["failed"]),
                       skipped=len(plan["skipped"]),
                       existing=plan["existing_count"])
        if args.apply:
            if args.plan_hash != plan["plan_hash"]:
                raise SystemExit("Dry-run first and pass --plan-hash exactly.")
            summary["apply"] = apply_import(
                con, plan, expected_hash=args.plan_hash)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary
    finally:
        con.close()


if __name__ == "__main__":
    main()
