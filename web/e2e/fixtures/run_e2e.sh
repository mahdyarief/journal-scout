#!/usr/bin/env bash
# W4 runner: fresh synthetic roots via mktemp (never deletes an existing
# root), Starlette on a private port, Playwright, stops only its own server.
# Fails fast on: stale/missing dist, port already in use, fixture seeding
# failure, or a fake DOI provider that does not verify active.
# Usage: run_e2e.sh <scenario> [playwright args...]
#   scenarios: write|readonly|disabled|other-root|offline
# Env: JOSC_W4_DIST (built web/dist), PORT (default 19554), JOSC_W4_WORK
#      (parent dir under which a fresh mktemp work dir is created)
#      JOSC_W4_PY (project python; default $REPO/.venv/bin/python) -- set
#      this when the project venv lives outside the repo, e.g.
#      JOSC_W4_PY=/path/to/venv/bin/python
set -u
HERE="$(cd "$(dirname "$0")/.." && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
SCENARIO="${1:-write}"
PORT="${PORT:-19554}"
DIST="${JOSC_W4_DIST:-$REPO/web/dist}"
PY="${JOSC_W4_PY:-$REPO/.venv/bin/python}"

fail() { echo "run_e2e: $*" >&2; exit 3; }

[ -x "$PY" ] || fail "project python not found: $PY"
[ -f "$DIST/index.html" ] || fail "dist not built (no index.html): $DIST; build a private dist and set JOSC_W4_DIST"

cd "$REPO" || fail "cannot cd to repo"

# Port must be free; never reuse or kill whoever owns it.
"$PY" -c 'import socket,sys
s=socket.socket()
try:
    s.bind(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)
s.close()' "$PORT" || fail "port $PORT already in use on 127.0.0.1"

# Fresh work dir per run. Nothing existing is ever removed.
PARENT="${JOSC_W4_WORK:-${TMPDIR:-/tmp}}"
mkdir -p "$PARENT" || fail "cannot create work parent: $PARENT"
WORK="$(mktemp -d "$PARENT/josc-w4.XXXXXX")" || fail "mktemp failed under $PARENT"
mkdir -p "$WORK/results" || fail "cannot create work dir: $WORK"
echo "run_e2e work=$WORK scenario=$SCENARIO port=$PORT dist=$DIST"

declare -A PID=()
cleanup() {
  local p
  for p in "${PID[@]:-}"; do [ -n "$p" ] && kill "$p" 2>/dev/null; done
}
trap cleanup EXIT

seed_root() { # path mode
  "$PY" "$HERE/fixtures/make_fixtures.py" "$1" "$2" || fail "fixture seeding failed for $1 (mode $2)"
}

case "$SCENARIO" in
  write|readonly)
    ROOT="$WORK/root-$SCENARIO"
    seed_root "$ROOT" seed
    [ "$SCENARIO" = write ] && MODE=write || MODE=readonly
    ;;
  disabled)
    ROOT="$WORK/root-disabled"
    seed_root "$ROOT" seed
    MODE=off
    ;;
  other-root)
    ROOT="$WORK/root-other"
    seed_root "$ROOT" seed-other
    MODE=write
    ;;
  offline)
    ROOT="$WORK/root-offline"
    seed_root "$ROOT" seed
    MODE=offline
    ;;
  *) echo "unknown scenario $SCENARIO" >&2; exit 2 ;;
esac
[ -f "$ROOT/pustaka.db" ] || fail "seeded root lacks pustaka.db: $ROOT"
[ -f "$WORK/provider-fixture.pdf" ] || fail "seed did not write provider fixture: $WORK/provider-fixture.pdf"

# --- Fake DOI provider (private venv; the spawned worker inherits it) ---
PROVIDER="$WORK/provider"
if ! uv venv "$PROVIDER" --python 3.12 >/dev/null 2>&1; then
  python3 -m venv "$PROVIDER" >/dev/null 2>&1 || fail "cannot create provider venv (uv and venv both failed)"
fi
PROVIDER_BIN="$PROVIDER/bin/python"
[ -x "$PROVIDER_BIN" ] || fail "provider python missing: $PROVIDER_BIN"
SITE="$("$PROVIDER_BIN" -c 'import site; print(site.getsitepackages()[0])')"
[ -n "$SITE" ] || fail "provider site-packages path is empty"
[ -d "$SITE" ] || fail "provider site-packages dir missing: $SITE"
VENV_SITE="$("$PY" -c 'import site; print(site.getsitepackages()[0])')"
[ -n "$VENV_SITE" ] && [ -d "$VENV_SITE" ] || fail "project venv site-packages missing: $VENV_SITE"

# base.pth puts the project venv (and its editable src install) on the
# provider interpreter's path, including under `python -I`.
"$PROVIDER_BIN" - "$SITE/base.pth" "$VENV_SITE" <<'PYEOF' || fail "cannot write provider base.pth"
import sys
path, venv_site = sys.argv[1], sys.argv[2]
with open(path, "w") as fh:
    fh.write("import site; site.addsitedir(%r)\n" % venv_site)
PYEOF
python3 - "$SITE/sitecustomize.py" "$HERE/fixtures/fake_provider.py" "$REPO/src" <<'PYEOF' || fail "cannot install fake provider sitecustomize"
import sys
site_file, src_file, src_dir = sys.argv[1], sys.argv[2], sys.argv[3]
with open(src_file) as fh:
    body = fh.read()
header = "import sys as _sys\n_sys.path.insert(0, %r)\n" % src_dir
with open(site_file, "w") as fh:
    fh.write(header + body)
PYEOF

# Verify the fake provider is really active before any DOI test runs:
# resolve() must be the test double and _download must copy the fixture.
W4_FAKE_PROVIDER_PDF="$WORK/provider-fixture.pdf" "$PROVIDER_BIN" -I - "$WORK/provider-fixture.pdf" <<'PYEOF' \
  || fail "fake DOI provider verification failed (resolve/_download not patched)"
import os
import sys
from pathlib import Path

from josc.library import acquisition

assert acquisition.resolve.__module__ == "sitecustomize", acquisition.resolve
resolved = acquisition.resolve({"identifier": "10.5555/w4saveprobe", "alias": "probe.pdf"})
assert resolved["url"] == "https://fixture.invalid/test.pdf", resolved
probe = Path(sys.argv[1]).parent / "provider-probe.pdf"
main = sys.modules["__main__"]
assert callable(getattr(main, "_download", None)), "resolve() must patch __main__._download"
main._download(resolved["url"], probe)
assert probe.read_bytes() == Path(sys.argv[1]).read_bytes()
print("FAKE_PROVIDER_OK", resolved["url"])
PYEOF

start() { # name root mode
  local name="$1" root="$2" mode="$3"
  local write_flag=0
  case "$mode" in
    write|offline) write_flag=1 ;;
  esac
  umask 077
  JOSC_WEB_LIBRARY_ROOT="$root" JOSC_WEB_LIBRARY_WRITE="$write_flag" JOSC_WEB_DIST="$DIST" \
    JOSC_W4_API_LOG="$WORK/results/$name-requests.log" \
    W4_FAKE_PROVIDER_PDF="$WORK/provider-fixture.pdf" \
    "$PROVIDER_BIN" "$HERE/start_server.py" "$root" "$mode" "$PORT" "$DIST" \
    >"$WORK/results/$name-server.log" 2>&1 &
  PID[$name]=$!
  local i
  for i in $(seq 1 60); do
    kill -0 "${PID[$name]}" 2>/dev/null || { echo "server died:"; cat "$WORK/results/$name-server.log"; exit 3; }
    if curl -s -o /dev/null "http://127.0.0.1:$PORT/api/health"; then return 0; fi
    sleep 0.5
  done
  echo "server $name did not start"; cat "$WORK/results/$name-server.log"; exit 3
}

case "$SCENARIO" in
  write|readonly) start "$SCENARIO" "$ROOT" "$MODE" ;;
  disabled)       start disabled "$ROOT" "$MODE" ;;
  other-root)     start other "$ROOT" "$MODE" ;;
  offline)        start offline "$ROOT" "$MODE" ;;
esac

export E2E_BASE_URL="http://127.0.0.1:$PORT"
export E2E_API_BASE="$E2E_BASE_URL"
export E2E_ROOT="$ROOT"
export E2E_PYTHON="$PY"
export E2E_SCENARIO="$SCENARIO"
export E2E_OUT="$WORK/results/$SCENARIO"
export E2E_VALID_PDF="$WORK/valid-fixture.pdf"
export E2E_CORRUPT_PDF="$WORK/corrupt-fixture.pdf"
export W4_FAKE_PROVIDER_PDF="$WORK/provider-fixture.pdf"
mkdir -p "$E2E_OUT" || fail "cannot create results dir"
: > "$WORK/results/$SCENARIO-requests.log" || fail "cannot init request log"
cd "$REPO/web" || fail "cannot cd to web"
npx playwright test --config e2e/playwright.config.ts "${@:2}"
RC=$?
echo "E2E $SCENARIO exit=$RC work=$WORK results=$E2E_OUT/results.json requests=$WORK/results/$SCENARIO-requests.log"
exit $RC
