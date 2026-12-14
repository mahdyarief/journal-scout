"""Manage a private on-disk library independently from public provider caches."""
import argparse
from collections import defaultdict
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from urllib.parse import urlparse

import httpx

from .. import activity
from . import acquisition, indexing, jobs, migrate, schema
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


def _transfer_base(server):
    parts = urlparse(server or "")
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("server must be an https URL or a loopback http URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("server URL must not contain credentials, query or fragment")
    if parts.path not in ("", "/"):
        raise ValueError("server URL must have no path")
    if parts.scheme == "http" and parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("refusing non-loopback http server; use https or a loopback URL")
    return (parts.scheme + "://" + parts.netloc).rstrip("/")


def _read_password(path):
    target = Path(path)
    if target.is_symlink():
        raise ValueError("password file must not be a symlink")
    mode = target.stat().st_mode
    if mode & 0o077:
        raise ValueError("password file is group/world readable; refusing to use it")
    password = target.read_text(encoding="utf-8").rstrip("\r\n")
    if not password:
        raise ValueError("password file is empty")
    return password


def _safe_filename(name):
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "paper")).strip("-._")
    cleaned = cleaned[:120].strip("-._") or "paper"
    if not cleaned.lower().endswith(".pdf"):
        cleaned += ".pdf"
    return cleaned


def _check_transfer_status(response):
    code = response.status_code
    if code < 400:
        return
    if code == 401:
        raise RuntimeError("server returned 401 (authentication failed)")
    if code == 403:
        raise RuntimeError("server returned 403 (forbidden)")
    if code == 413:
        raise RuntimeError("server returned 413 (file too large)")
    if code == 415:
        raise RuntimeError("server returned 415 (not a valid PDF)")
    raise RuntimeError(f"server returned {code}")


def transfer(identifier=None, *, file=None, server=None, password_file=None,
             user="owner", transport=None):
    if bool(identifier) == bool(file):
        raise ValueError("give either an identifier or --file, not both or neither")
    base = _transfer_base(server)
    password = _read_password(password_file)
    trace_id = activity.new_trace()
    if identifier:
        safe_name = _safe_filename(identifier)
        try:
            resolved = acquisition.resolve({"identifier": identifier, "alias": safe_name})
        except ValueError as exc:
            message = str(exc)
            if "No open PDF" in message:
                raise ValueError("no open-access PDF available for this identifier") from None
            if "HTML" in message:
                raise ValueError("provider returned an HTML page, not a PDF") from None
            if "Paper not found" in message:
                raise ValueError("paper not found") from None
            raise ValueError("could not resolve this identifier to an open PDF") from None
        except RuntimeError:
            raise RuntimeError("provider lookup failed") from None
        url = resolved.get("url") if isinstance(resolved, dict) else None
        if not url:
            raise ValueError("no open-access PDF available for this identifier")
        try:
            with tempfile.TemporaryDirectory(prefix="josc-transfer-") as tmp:
                dest = Path(tmp) / "paper.pdf"
                jobs._download(url, dest)
                data = dest.read_bytes()
        except ValueError as exc:
            if "large" in str(exc).lower():
                raise ValueError("file too large") from None
            raise ValueError("download failed") from None
        except (RuntimeError, TimeoutError, OSError):
            raise RuntimeError("download failed") from None
        filename = safe_name
    else:
        data = Path(file).read_bytes()
        filename = _safe_filename(Path(file).name)
    if len(data) > jobs.MAX_BYTES:
        raise ValueError("file too large")
    if not data.startswith(b"%PDF-"):
        raise ValueError("not a valid PDF (HTML landing page or corrupt file)")
    sha = hashlib.sha256(data).hexdigest()
    headers = {"X-Library-Request": "1", "X-Trace-Id": trace_id}
    with httpx.Client(trust_env=False, transport=transport, timeout=30.0) as client:
        try:
            upload = client.post(
                base + "/api/library/uploads", content=data,
                headers={**headers, "Content-Type": "application/pdf",
                         "X-Filename": filename},
                auth=(user, password))
        except httpx.HTTPError:
            raise RuntimeError("server unreachable") from None
        _check_transfer_status(upload)
        try:
            upload_id = upload.json()["upload_id"]
        except Exception:
            raise RuntimeError("server returned an unexpected response") from None
        try:
            job = client.post(
                base + "/api/library/jobs",
                json={"request_id": "transfer-" + sha[:32],
                      "upload_ids": [upload_id]},
                headers=headers, auth=(user, password))
        except httpx.HTTPError:
            raise RuntimeError("server unreachable") from None
        # R11: this request_id (the file hash) already created a job, but
        # with a different upload_id, so the server answers 409 conflict.
        # The transfer already happened: report success, exit 0.
        if job.status_code == 409:
            return {"job_id": None, "status": "already_transferred",
                    "trace_id": trace_id,
                    "note": "Already transferred. Check the Activity page or retry there."}
        _check_transfer_status(job)
        try:
            payload = job.json()
        except Exception:
            raise RuntimeError("server returned an unexpected response") from None
    return {"job_id": payload.get("job_id"), "trace_id": trace_id,
            "status": payload.get("status")}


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
    tr = commands.add_parser("transfer", help="Send an open PDF to the trusted web library server")
    tr.add_argument("identifier", nargs="?")
    tr.add_argument("--file", type=Path)
    tr.add_argument("--server", required=True)
    tr.add_argument("--password-file", type=Path, required=True)
    tr.add_argument("--user", default="owner")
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
        "transfer": lambda: transfer(args.identifier, file=args.file, server=args.server,
                                     password_file=args.password_file, user=args.user),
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
