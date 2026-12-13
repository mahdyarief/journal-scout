"""Optional incremental indexing. BM25 remains available without E5."""
from contextlib import closing
import sqlite3

from . import dense
from .paper_mcp import open_catalog


def refresh(root, encoder=None):
    with open_catalog(root / "pustaka.db") as db:
        path = root / "indexes" / "dense.db"
        mode = "sample"
        if path.is_file():
            with closing(dense._open_index(path)) as previous:
                mode = previous.execute("SELECT mode FROM metadata").fetchone()[0]
        return dense.build(db, path, mode=mode, encoder=encoder)


def state(root):
    path = root / "indexes" / "dense.db"
    if not path.is_file():
        return "missing"
    try:
        with open_catalog(root / "pustaka.db") as db, closing(dense._open_index(path)) as index:
            row = index.execute("SELECT format,revision,fingerprint FROM metadata").fetchone()
            if row == (dense.FORMAT, dense.REVISION, dense._catalog(db)[1]):
                return "current"
            return "stale"
    except (ValueError, sqlite3.Error, OSError):
        return "invalid"
