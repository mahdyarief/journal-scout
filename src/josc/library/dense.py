"""Local multilingual E5 index, stored separately from the catalog and notes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import urllib.request
from contextlib import closing

from . import paperlib

MODEL = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
ONNX = "model_qint8_avx512_vnni.onnx"
FILES = {ONNX: "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88",
         "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"}
DEFAULT_MODEL = Path.home() / ".local/share/paper-lib/models/e5-small"
# Default dinamis: JOSC_LIBRARY_ROOT eksplisit -> indexes/dense.db di sana;
# tanpa env -> cache lama ~/.cache/paper-lib/dense.db (perilaku paper-lib lama).
def _default_index():
    return paperlib.default_dense_index()


DEFAULT_INDEX = _default_index()
DIM = 384
FORMAT = "pl-e5-v1"
APP = int.from_bytes(b"PLDE", "big")
_SCHEMA = f"""
PRAGMA application_id={APP};
CREATE TABLE metadata (format TEXT, revision TEXT, mode TEXT, fingerprint TEXT);
CREATE TABLE vectors (paper_key TEXT, idx INTEGER, signature TEXT, vector BLOB NOT NULL,
                      PRIMARY KEY(paper_key,idx));
"""


def _path(value, variable, default):
    return Path(value or os.environ.get(variable) or default).expanduser().absolute()


def _sha(path):
    h = hashlib.sha256()
    with path.open("rb") as reader:
        for block in iter(lambda: reader.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def model_files(model_dir=None, download=False):
    directory = _path(model_dir, "PAPER_LIB_MODEL_DIR", DEFAULT_MODEL)
    for name, expected in FILES.items():
        path = directory / name
        if path.is_file() and _sha(path) == expected:
            continue
        if not download:
            raise ValueError(f"Model hilang atau hash salah di {path}. Jalankan paper-index fetch.")
        if path.exists() or path.is_symlink():
            raise ValueError(f"Berkas berbeda di {path}. Pilih direktori model kosong.")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/onnx/{name}"
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            candidate = Path(tmp) / name
            with urllib.request.urlopen(url, timeout=120) as source, candidate.open("wb") as out:
                for block in iter(lambda: source.read(1 << 20), b""):
                    out.write(block)
            if _sha(candidate) != expected:
                raise ValueError(f"SHA-256 tidak sesuai untuk {name}.")
            os.link(candidate, path)
    return directory


def _numpy():
    try:
        import numpy
    except ImportError as exc:
        raise ValueError("Gunakan Python 3.11+ untuk E5. Pasang dependensi library: uv sync --extra library --extra pdf (atau pip install '.[library]').") from exc
    return numpy


def _unit(x):
    np = _numpy()
    norm = np.linalg.norm(x, axis=-1, keepdims=True)
    if not np.isfinite(norm).all() or (norm == 0).any():
        raise ValueError("Vektor tidak valid.")
    return x / norm


def _sections(tokens, size=156):
    """Take three non-overlapping excerpts for long documents."""
    if len(tokens) <= size:
        return tokens
    width = size // 3
    middle = (len(tokens) - width) // 2
    return tokens[:width] + tokens[middle:middle + width] + tokens[-width:]


class Encoder:
    def __init__(self, model_dir=None, threads=6):
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise ValueError("Gunakan Python 3.11+ untuk E5. Pasang dependensi library: uv sync --extra library --extra pdf (atau pip install '.[library]').") from exc
        directory = model_files(model_dir)
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()
        cfg = ort.SessionOptions()
        cfg.intra_op_num_threads = threads
        cfg.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(str(directory / ONNX), cfg, providers=["CPUExecutionProvider"])
        self.passage = self.tokens("passage: ")
        self.query_prefix = self.tokens("query: ")

    def tokens(self, text):
        return self.tokenizer.encode(text, add_special_tokens=False).ids

    def encode(self, rows):
        np = _numpy()
        width = max(map(len, rows)) + 2
        ids = np.ones((len(rows), width), dtype=np.int64)
        mask = np.zeros_like(ids)
        # XLM-R special tokens: <s> 0, <pad> 1, </s> 2.
        for i, seq in enumerate(rows):
            ids[i, :len(seq)+2] = [0, *seq, 2]
            mask[i, :len(seq)+2] = 1
        states = self.session.run(None, {"input_ids": ids, "attention_mask": mask,
                                         "token_type_ids": np.zeros_like(ids)})[0]
        pooled = (states * mask[:, :, None].astype("float32")).sum(axis=1)
        return _unit(pooled)

    def query(self, text):
        return self.encode([(self.query_prefix + self.tokens(text))[:510]])[0]

    def passages(self, items, mode):
        np = _numpy()
        sequences, owners = [], []
        for i, (title, text) in enumerate(items):
            prefix = self.passage + self.tokens(title or "")[:30]
            body = self.tokens(text)
            if mode == "sample":
                sequences.append(prefix + _sections(body))
                owners.append(i)
            else:
                width = 510 - len(prefix)
                for start in range(0, max(1, len(body)), width):
                    sequences.append(prefix + body[start:start + width])
                    owners.append(i)
        sums = np.zeros((len(items), DIM), dtype="<f4")
        for start in range(0, len(sequences), 16):
            np.add.at(sums, owners[start:start+16], self.encode(sequences[start:start+16]))
        return _unit(sums)


def _catalog(con):
    rows = []
    fingerprint = hashlib.sha256()
    for key, idx, version, title in con.execute(
            "SELECT c.paper_key,c.idx,c.hash,p.title FROM paper_chunks c "
            "JOIN papers p ON p.key=c.paper_key ORDER BY c.paper_key,c.idx"):
        payload = json.dumps([key, idx, version, title], ensure_ascii=False).encode()
        signature = hashlib.sha256(payload).hexdigest()
        fingerprint.update(signature.encode())
        rows.append((key, idx, signature, title))
    if not rows:
        raise ValueError("Katalog belum memiliki chunk. Jalankan ingest/sync terlebih dahulu (josc-library scan/worker).")
    return rows, fingerprint.hexdigest()


def _open_index(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Indeks tidak tersedia di {path}. Jalankan paper-index build.")
    con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    if con.execute("PRAGMA application_id").fetchone()[0] != APP:
        con.close()
        raise ValueError(f"{path} bukan indeks dense paper-lib.")
    return con


def _cached(path, mode):
    if not path.exists() and not path.is_symlink():
        return {}
    with closing(_open_index(path)) as old:
        meta = old.execute("SELECT format,revision,mode FROM metadata").fetchone()
        if meta != (FORMAT, REVISION, mode):
            return {}
        np = _numpy()
        cached = {}
        for sig, blob in old.execute("SELECT signature,vector FROM vectors WHERE length(vector)=?", (4*DIM,)):
            if isinstance(blob, bytes) and abs(np.linalg.norm(np.frombuffer(blob, dtype="<f4")) - 1) <= 1e-4:
                cached[sig] = blob
        return cached


def build(con, index=None, model_dir=None, *, mode="sample", threads=6, encoder=None):
    """Read one catalog snapshot and atomically replace only a dense index."""
    if mode not in ("sample", "full") or threads < 1:
        raise ValueError("Mode atau jumlah thread tidak valid.")
    path = _path(index, "PAPER_LIB_DENSE_INDEX", _default_index())
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    cached = _cached(path, mode)
    rows, fingerprint = _catalog(con)
    encoder = encoder or Encoder(model_dir, threads)
    reused = 0
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        tmp = Path(folder) / "new.db"
        with closing(sqlite3.connect(tmp)) as out:
            out.executescript(_SCHEMA)
            out.execute("INSERT INTO metadata VALUES(?,?,?,?)", (FORMAT, REVISION, mode, fingerprint))
            for step in range(0, len(rows), 16):
                records, pending, inputs = [], [], []
                for key, idx, sig, title in rows[step:step+16]:
                    if sig in cached:
                        records.append((key, idx, sig, cached[sig]))
                        reused += 1
                    else:
                        body = con.execute("SELECT teks FROM paper_chunks WHERE paper_key=? AND idx=?",
                                           (key, idx)).fetchone()[0]
                        pending.append((key, idx, sig))
                        inputs.append((title, body))
                if pending:
                    vectors = encoder.passages(inputs, mode)
                    if vectors.shape != (len(inputs), DIM):
                        raise ValueError("Dimensi embedding tidak sesuai.")
                    records.extend((*row, vec.astype("<f4").tobytes()) for row, vec in zip(pending, vectors))
                out.executemany("INSERT INTO vectors VALUES (?,?,?,?)", records)
                if step % 800 == 0:
                    print(f"{step + len(records)}/{len(rows)} chunk", file=sys.stderr, flush=True)
            out.commit()
            if out.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Indeks gagal pemeriksaan SQLite.")
        tmp.chmod(0o600)
        os.replace(tmp, path)
    return dict(index=str(path), chunks=len(rows), reused=reused, mode=mode, bytes=path.stat().st_size)


class Index:
    """Reuse one encoder and matrix for multiple queries on the same catalog."""

    def __init__(self, con, index=None, model_dir=None, *, encoder=None):
        np = _numpy()
        self.con = con
        path = _path(index, "PAPER_LIB_DENSE_INDEX", _default_index())
        with closing(_open_index(path)) as source:
            meta = source.execute("SELECT format,revision,mode,fingerprint FROM metadata").fetchone()
            rows, fingerprint = _catalog(con)
            if not meta or meta[:2] != (FORMAT, REVISION) or meta[3] != fingerprint:
                raise ValueError("Indeks berbeda dari katalog atau model. Jalankan paper-index build.")
            self.mode = meta[2]
            self.ids = []
            self.matrix = np.empty((len(rows), DIM), dtype="<f4")
            entries = source.execute("SELECT paper_key,idx,signature,vector FROM vectors ORDER BY paper_key,idx")
            for i, (key, idx, sig, blob) in enumerate(entries):
                if i >= len(rows) or rows[i][:3] != (key, idx, sig) or len(blob) != 4 * DIM:
                    raise ValueError("Baris indeks tidak cocok dengan katalog.")
                self.ids.append((key, idx))
                self.matrix[i] = np.frombuffer(blob, dtype="<f4")
            if len(self.ids) != len(rows) or not np.allclose(
                    np.linalg.norm(self.matrix, axis=1), 1.0, atol=1e-4):
                raise ValueError("Indeks tidak lengkap atau vektor rusak.")
        self.encoder = encoder or Encoder(model_dir)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.encoder = self.matrix = None

    def search(self, query, limit, keys):
        np = _numpy()
        allowed = set(keys) if keys is not None else None
        if not query.strip() or limit < 1 or (allowed is not None and not allowed):
            return []
        vector = self.encoder.query(query)
        scores = np.einsum("ij,j->i", self.matrix, vector)
        # Stable ordering by key and chunk number for equal cosine scores.
        ordered = np.argsort(-scores, kind="stable")
        seen, results = set(), []
        pages = paperlib._chunk_pages(self.con)
        for i in ordered:
            key, idx = self.ids[i]
            if key in seen or (allowed is not None and key not in allowed):
                continue
            row = self.con.execute(
                "SELECT chunks.teks, chunks.mulai, chunks.selesai, " + pages +
                " FROM paper_chunks AS chunks WHERE paper_key=? AND idx=?", (key, idx)).fetchone()
            if row is None:
                raise ValueError("Katalog berubah saat pencarian. Buka kembali indeks.")
            text, start, end, first, last = row
            snippet = paperlib.make_snippets(text, query) or paperlib.chunk_ringkas(text)
            results.append(dict(paper_key=key, idx=idx, teks=text, mulai=start, selesai=end,
                                page_start=first, page_end=last, skor=float(scores[i]),
                                cuplikan=snippet, evidence="dense"))
            seen.add(key)
            if len(results) == limit:
                break
        return results


def search(con, query, limit=50, *, keys=None, index=None, model_dir=None):
    if isinstance(index, Index):
        if index.con is not con:
            raise ValueError("Gunakan koneksi katalog yang sama dengan indeks.")
        return index.search(query, limit, keys)
    with Index(con, index, model_dir) as engine:
        return engine.search(query, limit, keys)


def main():
    parser = argparse.ArgumentParser(prog="paper-index", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("fetch", help="unduh dan verifikasi model ONNX")
    fetch.add_argument("--model-dir", type=Path)
    create = commands.add_parser("build", help="indeks katalog lokal, tanpa jaringan")
    create.add_argument("--db", required=True, type=Path)
    create.add_argument("--index", type=Path)
    create.add_argument("--model-dir", type=Path)
    create.add_argument("--threads", type=int, default=6)
    create.add_argument("--mode", choices=["sample", "full"], default="sample")
    args = parser.parse_args()
    try:
        if args.command == "fetch":
            print(model_files(args.model_dir, download=True))
        else:
            with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
                con.execute("BEGIN")
                print(json.dumps(build(con, args.index, args.model_dir,
                                       mode=args.mode, threads=args.threads)))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
