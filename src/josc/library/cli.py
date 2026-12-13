"""Manage a private on-disk library independently from public provider caches."""
import argparse
from collections import defaultdict
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

from . import indexing, jobs, migrate, schema
from .paper_mcp import open_catalog


def init(root):
    root.mkdir(parents=True, mode=0o700)
    (root / "paper").mkdir(mode=0o700)
    with closing(sqlite3.connect(root / "pustaka.db")) as con:
        schema.initialize(con)
    return {"created": str(root)}


def preview(root, folder):
    """Fingerprint local inputs without following symlinks or resolving identifiers online."""
    folder = folder.expanduser().resolve(strict=True)
    if not folder.is_dir() or folder.is_relative_to(root) or root.is_relative_to(folder):
        raise ValueError("Use a separate input directory outside the library")
    with open_catalog(root / "pustaka.db") as con:
        existing = {sha: key for key, sha in con.execute("SELECT key,sha256 FROM papers")}
    groups = defaultdict(list)
    texts = defaultdict(list)
    pdfs = []
    for file in sorted(folder.rglob("*")):
        if file.is_symlink() or not file.is_file():
            continue
        suffix = file.suffix.lower()
        if suffix == ".txt":
            texts[file.stem].append(file)
        elif suffix == ".pdf":
            pdfs.append(file)
    items = []
    for pdf in pdfs:
        sha = migrate._sha(pdf)
        alias = str(pdf.relative_to(folder))
        groups[sha].append(alias)
        items.append(dict(path=str(pdf), alias=alias, expected_sha256=sha))
    names = {file.stem for file in pdfs}
    conflicts = []
    for aliases in groups.values():
        if len(aliases) > 1:
            hashes = {migrate._sha(f) for alias in aliases for f in texts.get(Path(alias).stem, [])}
            if len(hashes) > 1:
                conflicts.append(aliases)
    request_id = hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()
    report = dict(request_id=request_id, pdf_files=len(items), unique_pdfs=len(groups),
                  already_stored=sum(k in existing for k in groups),
                  duplicates=[v for v in groups.values() if len(v) > 1],
                  text_files=sum(map(len, texts.values())), conflicting_text=conflicts,
                  missing_pdf=[str(f.relative_to(folder)) for k in texts.keys()-names for f in texts[k]],
                  missing_text=[str(f.relative_to(folder)) for f in pdfs if f.stem not in texts])
    report["missing_pdf"].sort()
    return report, items


def register(root, args):
    report, items = preview(root, args.folder)
    if not args.apply:
        return report
    if args.apply != report["request_id"]:
        raise ValueError("Input changed or preview ID incorrect. Run scan again.")
    result = jobs.submit(root, args.apply, items)
    if args.wait:
        jobs.run(root)
        return jobs.status(root, result["job_id"])
    jobs.start(root)
    return {k: result[k] for k in ("job_id", "status", "counts")}


def export(root, dest):
    with open_catalog(root / "pustaka.db") as db:
        rows = db.execute("SELECT key,raw_bib FROM papers ORDER BY key").fetchall()
    entries = [row[1].strip() for row in rows if (row[1] or "").strip()]
    with dest.open("x", encoding="utf-8") as output:
        output.write("\n\n".join(entries)+"\n")
    return dict(exported=len(entries), pending=len(rows)-len(entries))


def main():
    default = os.environ.get("JOSC_LIBRARY_ROOT") or Path.home()/".local/share/journal-scout/library"
    parser = argparse.ArgumentParser(prog="josc-library", description=__doc__)
    parser.add_argument("--root", type=Path, default=default)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create a new empty library")
    move = commands.add_parser("migrate", help="Copy and verify a paper-lib checkout into a new directory")
    move.add_argument("source", type=Path)
    move.add_argument("--research-db", type=Path)
    move.add_argument("--index", type=Path)
    for name in ("backup", "restore", "export"):
        commands.add_parser(name).add_argument("path", type=Path)
    commands.add_parser("verify")
    scan = commands.add_parser("scan", help="Preview PDF files. Supply --apply PREVIEW_ID to register them")
    scan.add_argument("folder", type=Path)
    scan.add_argument("--apply", metavar="PREVIEW_ID")
    scan.add_argument("--wait", action="store_true")
    commands.add_parser("worker", help="Resume unfinished jobs")
    commands.add_parser("index", help="Refresh the optional E5 index")
    for name in ("status", "cancel"):
        commands.add_parser(name).add_argument("job_id")
    args = parser.parse_args()
    root = args.root.expanduser().absolute()
    actions = {
        "init": lambda: init(root),
        "migrate": lambda: migrate.migrate(args.source, root, research_db=args.research_db, index=args.index),
        "verify": lambda: migrate.verify(root),
        "backup": lambda: migrate.backup(root, args.path),
        "restore": lambda: migrate.restore(args.path, root),
        "scan": lambda: register(root, args),
        "worker": lambda: jobs.run(root),
        "index": lambda: indexing.refresh(root),
        "status": lambda: jobs.status(root, args.job_id),
        "cancel": lambda: jobs.cancel(root, args.job_id),
        "export": lambda: export(root, args.path),
    }
    os.umask(0o077)
    try:
        result = actions[args.command]()
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"josc-library: {exc}", file=sys.stderr)
        return 1
    if result is not None:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        if result.get("status") in ("failed", "partial", "cancelled"):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
