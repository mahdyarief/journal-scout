"""W4 synthetic fixtures (private, disposable). Never points at real catalogs.

Usage: python make_fixtures.py ROOT [seed|seed-other|empty]
- seed:       searchable paper (unique token), pending paper without DOI,
              OCR-only paper, arXiv-only pending paper, 24 filler papers
              (pagination), plus valid/corrupt PDF files next to ROOT.
- seed-other: a second, different root with its own token.
- empty:      initialised empty library.
Refuses to seed into an existing root.
"""
import sys
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
MODE = sys.argv[2] if len(sys.argv) > 2 else "seed"
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from josc.library import acquisition, cli, ingest, jobs  # noqa: E402


def pdf_bytes(text: str) -> bytes:
    """Real xref offsets + multi-line text, so the real Poppler extractor reads it."""
    lines = text.split("\n") or [""]
    stream = ""
    for i, line in enumerate(lines):
        esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream += f"BT /F1 11 Tf 20 {700 - i * 14} Td ({esc}) Tj ET\n"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}endstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


if ROOT.exists() and MODE != "empty":
    raise SystemExit(f"refusing to seed existing root: {ROOT}")
cli.init(ROOT)
jobs.start = lambda root: None  # queue runs synchronously in jobs.run()
provider_body = "W4 provider fixture paper about clinics and hospitals. " + (
    "hospital records fraud detection clinic study data results analysis. " * 30)
(ROOT.parent / "valid-fixture.pdf").write_bytes(pdf_bytes(provider_body))
(ROOT.parent / "provider-fixture.pdf").write_bytes(pdf_bytes(provider_body))
(ROOT.parent / "corrupt-fixture.pdf").write_bytes(b"%PDF-1.4\nnot a real pdf")
# Self-check with the REAL extractor before any monkeypatch below: a fixture
# the sandbox extractor cannot read must fail here, loudly, at seed time.
from josc.library.ingest import _extract as _real_extract  # noqa: E402
_body, _ = _real_extract(ROOT.parent / "valid-fixture.pdf")
assert "hospital" in _body.lower(), "valid-fixture.pdf unreadable by real extractor"
print("FIXTURE_EXTRACT_OK", len(_body))
if MODE == "empty":
    print("EMPTY", ROOT)
    raise SystemExit

OTHER = MODE == "seed-other"
TOKEN = "w4otherrootzebra9a" if OTHER else "w4quokkaFixtureToken"
PREFIX = "OTHERROOT" if OTHER else "W4"


def add(alias, meta, body):
    src = ROOT.parent / f"in-{alias}.pdf"
    src.write_bytes(pdf_bytes(body.split("\f")[0]))
    ingest._extract = lambda path, b=body: (b, "")
    job = jobs.submit(ROOT, f"w4-{alias}", [dict(alias=alias, path=str(src), metadata=meta)])["job_id"]
    jobs.run(ROOT)
    return jobs.status(ROOT, job)


add("main.pdf",
    {"title": f"{PREFIX} searchable fixture paper about hospital records",
     "authors": ["W4 Author"], "year": 2026, "doi": "10.9999/w4fixture1"},
    f"{TOKEN} hospital records improved fraud detection. DOI 10.9999/w4fixture1.\fSecond page.")
add("pending.pdf",
    {"title": f"{PREFIX} pending fixture paper without DOI " + "very long title " * 8,
     "authors": ["W4 Author"], "year": 2025},
    "Pending body text about gardens.\f")
add("scan.pdf",
    {"title": f"{PREFIX} scanned fixture paper", "authors": [], "year": None},
    "   \f")

jobs._download = lambda url, path: path.write_bytes((ROOT.parent / "valid-fixture.pdf").read_bytes())


async def lookup(identifier, sources):
    return dict(doi=identifier, title=f"{PREFIX} pending arxiv fixture",
                authors=["W4 Author"], year=2024,
                pdf_url="https://example.org/x.pdf", is_open_access=True)


acquisition._lookup = lookup
job = jobs.submit(ROOT, "w4-arxiv-pending",
                  [dict(alias="arXiv:2401.99999", identifier="arXiv:2401.99999")])["job_id"]
jobs.run(ROOT)

for i in range(24):
    add(f"fill{i:02d}.pdf",
        {"title": f"{PREFIX} filler paper {i:02d}", "authors": ["W4 Author"],
         "year": 2020 + i, "doi": f"10.9999/w4fill{i:02d}"},
        f"Filler body {i} about clinics.\f")

# 9B: local citation graph fixture — main <-> pending cite each other.
import sqlite3  # noqa: E402
_con = sqlite3.connect(ROOT / "pustaka.db")
_tables = {r[0] for r in _con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
if "citations" in _tables:
    def _key_like(pattern):
        row = _con.execute("SELECT key FROM papers WHERE title LIKE ? ORDER BY key LIMIT 1",
                           (pattern,)).fetchone()
        return row[0] if row else None
    _main = _key_like("%searchable fixture%")
    _pending = _key_like("%pending fixture paper without DOI%")
    if _main and _pending:
        _con.execute("INSERT OR IGNORE INTO citations(citing,cited,external) VALUES (?,?,0)",
                     (_main, _pending))
        _con.execute("INSERT OR IGNORE INTO citations(citing,cited,external) VALUES (?,?,0)",
                     (_pending, _main))
        _con.commit()
        print("CITATIONS_SEEDED", _main, _pending)
_con.close()
print("SEEDED", ROOT, "TOKEN", TOKEN)
