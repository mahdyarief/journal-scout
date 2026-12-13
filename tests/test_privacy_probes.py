"""Check Git's actual ignore decisions in a fresh synthetic repository."""
from pathlib import Path
import shutil
import subprocess


def test_ignore_private_outputs(tmp_path):
    shutil.copyfile(Path(__file__).parents[1] / ".gitignore", tmp_path / ".gitignore")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    probes = [".env", ".env.local", "backup/manifest.json", "cache.sqlite3",
              "sample.PDF", "export.bib", "report.jsonl", "snapshot.zip",
              "pustaka.db-wal", ".freebuff/state.json", "library-data/catalog"]
    paths = [prefix + path for path in probes for prefix in ("", "nested/")]
    result = subprocess.run(["git", "check-ignore", "--stdin"], cwd=tmp_path,
                            input="\n".join(paths + ["src/josc/example.py"]) + "\n",
                            text=True, capture_output=True, check=True)
    assert set(result.stdout.splitlines()) == set(paths)
