#!/usr/bin/env python3
"""Opt-in live provider check for the download-to-search chain (Wave 8B W2).

This script is NOT part of the offline test suite. It only runs when both
--live and JOSC_W2_LIVE=1 are given. It creates a fresh private fixture
library, spawns the real journal-scout MCP stdio launcher against that root
only, submits public identifiers through get_pdf, polls library_job_status,
and verifies: stored PDF hash, text/pages, chunks==FTS, BM25 search, evidence,
verbatim quote verification (true and false), metadata_pending/BibTeX state,
and duplicate-free re-import. E5 (dense_index) is reported separately and
never gates the result. The summary JSON contains no URLs and no PDF bytes.
"""
import argparse
import asyncio
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

ARXIV_ID = "1706.03762"
DOI_CANDIDATES = ["10.1038/nature12373", "10.1371/journal.pone.0190056",
                  "10.48550/arXiv.1706.03762", "10.18637/jss.v067.i01",
                  "10.48550/arXiv.2005.11401"]


def counts(root):
    uri = (root / "pustaka.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        return {t: (db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                    if t in tables else 0)
                for t in ("papers", "paper_chunks", "chunks_fts", "paper_teks",
                          "files", "library_aliases")}


def pick_quote(text):
    first_page = text.split("\f")[0]
    lines = [ln.strip() for ln in first_page.splitlines()
             if 30 <= len(ln.strip()) <= 120]
    if not lines:
        flat = re.sub(r"\s+", " ", first_page).strip()
        return flat[:120]
    return max(lines, key=len)


def slug(value):
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:40]


async def poll(session, job_id, timeout):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        result = await session.call_tool("library_job_status", {"job_id": job_id})
        if result.isError:
            raise RuntimeError("job_status returned an error")
        last = result.structuredContent
        states = set(last["counts"])
        if states <= {"done", "failed", "cancelled"}:
            return last
        await asyncio.sleep(5)
    raise TimeoutError(f"job {job_id} not terminal within {timeout}s: {last}")


async def run_identifier(session, root, identifier, stamp, timeout, check_chain):
    request_id = f"w2live-{stamp}-{slug(identifier)}"
    submitted = await session.call_tool(
        "get_pdf", {"identifier": identifier, "request_id": request_id})
    if submitted.isError:
        return {"identifier_kind": "arxiv" if re.fullmatch(r"\d{4}\.\d{4,5}", identifier) else "doi",
                "submitted": False, "error": "get_pdf returned an error"}
    job_id = submitted.structuredContent["job_id"]
    status = await poll(session, job_id, timeout)
    proof = {"job_id": job_id, "job_status": status["status"],
             "counts_by_state": status["counts"],
             "dense_index": status.get("dense_index")}
    items = status["items"]
    record = items[0].get("result") if items else None
    proof["item_error"] = items[0].get("error") if items else None
    if status["status"] != "done" or not record:
        return proof
    proof.update({k: record.get(k) for k in
                  ("paper_key", "status", "chunks", "duplicate",
                   "metadata_pending", "pdf_sha256")})
    chain = await check_chain(session, root, record["paper_key"],
                              record["pdf_sha256"])
    proof["chain"] = chain
    return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="required opt-in flag")
    parser.add_argument("--root", type=Path, required=True,
                        help="new empty private fixture root (must not exist with a catalog)")
    parser.add_argument("--timeout", type=int, default=520,
                        help="per-job polling timeout in seconds")
    args = parser.parse_args()
    if not args.live or os.environ.get("JOSC_W2_LIVE") != "1":
        parser.error("Refusing: pass --live and set JOSC_W2_LIVE=1 (opt-in only).")
    root = args.root.expanduser().resolve()
    home = Path.home()
    forbidden = {home / ".local/share/journal-scout/library"}
    release = home / ".local/share/journal-scout/reports/library-release/candidate-path.txt"
    if release.exists():
        forbidden.add(Path(release.read_text().strip()).resolve())
    if any(root == p or root.is_relative_to(p) for p in forbidden):
        parser.error(f"Refusing protected root: {root}")
    if root.is_symlink() or (root / "pustaka.db").exists():
        parser.error(f"Refusing non-empty or symlink root: {root}")

    from josc.library import cli, dense, indexing

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    cli.init(root)
    try:
        dense.model_files(download=False)
        auto_embed = "1"
        model_note = "local E5 model files verified by hash"
    except Exception as exc:  # noqa: BLE001 - report, do not download
        auto_embed = "0"
        model_note = f"E5 model unavailable ({type(exc).__name__}); AUTO_EMBED off"

    async def check_chain(session, root, key, pdf_sha256):
        uri = (root / "pustaka.db").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT file_path, raw_bib, doi FROM papers WHERE key=?",
                (key,)).fetchone()
            text_row = db.execute(
                "SELECT teks FROM paper_teks WHERE paper_key=?", (key,)).fetchone()
        file_path, raw_bib, doi = row
        stored = root / file_path
        digest = hashlib.sha256(stored.read_bytes()).hexdigest()
        text = text_row[0] if text_row else ""
        quote = pick_quote(text)
        query_word = max(re.findall(r"[A-Za-z]{5,}", quote),
                         key=len) if quote else "attention"
        before = counts(root)
        search = await session.call_tool(
            "library_search_papers",
            {"query": query_word, "mode": "bm25", "limit": 5})
        evidence = await session.call_tool(
            "library_get_evidence",
            {"query": query_word, "mode": "bm25", "limit": 5})
        truth = await session.call_tool(
            "library_verify_quote", {"key": key, "quote": quote})
        falsehood = await session.call_tool(
            "library_verify_quote",
            {"key": key, "quote": "a fabricated sentence that appears nowhere in this document zzz"})
        paper = await session.call_tool("library_get_paper", {"key": key})
        fulltext = await session.call_tool(
            "library_get_fulltext", {"key": key, "page": 1})
        after = counts(root)
        search_keys = [r["paper_key"] for r in
                       (search.structuredContent or {}).get("results", [])]
        evidence_keys = [r["paper_key"] for r in
                         (evidence.structuredContent or {}).get("results", [])]
        paper_data = paper.structuredContent or {}
        totals = counts(root)
        chain = {
            "pdf_sha_matches_result_and_db": digest == pdf_sha256,
            "pdf_sha256": digest,
            "text_present": bool(text.strip()),
            "page_count": (fulltext.structuredContent or {}).get("page_count"),
            "papers": totals["papers"],
            "chunks": totals["paper_chunks"],
            "chunks_fts": totals["chunks_fts"],
            "chunks_equal_fts_and_positive": totals["paper_chunks"] == totals["chunks_fts"] > 0,
            "search_query_word_length": len(query_word),
            "search_found_key": key in search_keys,
            "evidence_found_key": key in evidence_keys,
            "verify_true": bool((truth.structuredContent or {}).get("verified")),
            "verify_false_correctly_rejected": (falsehood.structuredContent or {}).get("verified") is False,
            "search_wrote_nothing": before == after,
            "metadata_pending": paper_data.get("metadata_pending"),
            "paper_status": paper_data.get("status"),
            "has_bibtex": bool(raw_bib.strip()) if raw_bib else False,
            "has_doi": bool(doi),
            "dense_after_chain": indexing.state(root),
        }
        chain["ok"] = all(chain[k] for k in (
            "pdf_sha_matches_result_and_db", "text_present",
            "chunks_equal_fts_and_positive", "search_found_key",
            "evidence_found_key", "verify_true",
            "verify_false_correctly_rejected", "search_wrote_nothing"))
        return chain

    async def run_all():
        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        launcher = REPO / ".venv/bin/journal-scout"
        if not launcher.exists():
            raise RuntimeError("journal-scout launcher missing in .venv")
        env = {k: v for k, v in os.environ.items()
               if k not in ("JOSC_LIBRARY_ROOT", "JOSC_LIBRARY_RESEARCH_DB",
                            "JOSC_TRANSPORT", "JOSC_W2_LIVE")}
        env.update({
            "JOSC_LIBRARY_ROOT": str(root),
            "JOSC_LIBRARY_WRITE": "1",
            "JOSC_LIBRARY_AUTO_REGISTER": "1",
            "JOSC_LIBRARY_AUTO_EMBED": auto_embed,
            "XDG_CACHE_HOME": str(root.parent / "cache-live"),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        })
        params = StdioServerParameters(command=str(launcher), args=[],
                                       env=env, cwd=str(REPO))
        results = {}
        async with asyncio.timeout(args.timeout + 120):
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    arxiv = await run_identifier(
                        session, root, ARXIV_ID, stamp, args.timeout, check_chain)
                    results["arxiv"] = arxiv
                    reimport = None
                    if arxiv.get("chain", {}).get("ok"):
                        before = counts(root)
                        again = await run_identifier(
                            session, root, ARXIV_ID, stamp + "-reimport",
                            args.timeout, check_chain)
                        after = counts(root)
                        reimport = {
                            "duplicate": (again.get("duplicate") is True),
                            "same_paper_key": again.get("paper_key") == arxiv.get("paper_key"),
                            "papers_unchanged": after["papers"] == before["papers"],
                            "chunks_unchanged": after["paper_chunks"] == before["paper_chunks"],
                            "aliases_unchanged": after["library_aliases"] == before["library_aliases"],
                        }
                        reimport["ok"] = all(reimport.values())
                    results["arxiv_reimport"] = reimport
                    for candidate in DOI_CANDIDATES:
                        attempt = await run_identifier(
                            session, root, candidate, stamp,
                            min(args.timeout, 180), check_chain)
                        results.setdefault("doi_attempts", []).append(
                            {"candidate": candidate,
                             "job_status": attempt.get("job_status"),
                             "chain_ok": bool(attempt.get("chain", {}).get("ok")),
                             "error": attempt.get("item_error") or attempt.get("error")})
                        if attempt.get("chain", {}).get("ok"):
                            results["doi"] = attempt
                            break
        return results

    try:
        results = asyncio.run(run_all())
        outcome = "PASS" if (results.get("arxiv", {}).get("chain", {}).get("ok")
                             and (results.get("arxiv_reimport") or {}).get("ok")) else (
            "CHAIN_BROKEN" if results.get("arxiv", {}).get("job_status") == "done" else "BLOCKED")
    except Exception as exc:  # noqa: BLE001 - persist redacted reason
        results, outcome = {"error_type": type(exc).__name__}, "BLOCKED"

    try:
        socket.getaddrinfo("arxiv.org", 443, type=socket.SOCK_STREAM)
        dns_note = "arxiv.org resolves"
    except OSError:
        dns_note = "arxiv.org does not resolve from this host"
    payload = {
        "wave": "8b", "worker": 2, "utc": stamp, "outcome": outcome,
        "root": str(root), "auto_embed": auto_embed, "model_note": model_note,
        "dns_note": dns_note, "results": results,
    }
    out_path = root.parent / f"live-result-{stamp}.json"
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    tmp.chmod(0o600)
    os.replace(tmp, out_path)
    print(json.dumps({"outcome": outcome, "result_file": str(out_path),
                      "arxiv_job_status": results.get("arxiv", {}).get("job_status"),
                      "arxiv_chain_ok": bool(results.get("arxiv", {}).get("chain", {}).get("ok")),
                      "doi_chain_ok": bool(results.get("doi", {}).get("chain", {}).get("ok")),
                      "dense_index": results.get("arxiv", {}).get("dense_index")},
                     ensure_ascii=False))
    return 0 if outcome == "PASS" else (1 if outcome == "CHAIN_BROKEN" else 2)


if __name__ == "__main__":
    raise SystemExit(main())
