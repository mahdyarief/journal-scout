"""Activity store: permissions, redaction, retention, span tracing, readers."""
import json
import sqlite3
import stat

import pytest

from josc import activity


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("JOSC_ACTIVITY_DB", raising=False)
    monkeypatch.delenv("JOSC_ACTIVITY_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("JOSC_DEBUG", raising=False)
    monkeypatch.delenv("JOSC_OFFLINE", raising=False)
    activity._last_prune.clear()


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "lib"
    path.mkdir()
    return path


def _spans(store):
    return activity.trace(store, activity.current_trace() or "")["spans"]


def test_store_permissions_and_schema(root):
    store = activity.store_for(root)
    assert store == root / ".activity" / "activity.db"
    with activity.bind(store, "a" * 32):
        with activity.span("outer"):
            pass
    assert stat.S_IMODE(store.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.stat().st_mode) == 0o600
    con = sqlite3.connect(str(store))
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(spans)")}
        assert {"span_id", "trace_id", "parent_id", "name", "status", "started",
                "ended", "duration_ms", "error_code", "message", "detail"} <= cols
        assert con.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
    finally:
        con.close()


def test_symlink_refusal(root, tmp_path):
    store = activity.store_for(root)
    store.parent.mkdir()
    real = tmp_path / "real.db"
    real.write_bytes(b"")
    store.symlink_to(real)
    with pytest.raises(ValueError, match="symlink"):
        activity.ensure_store(store)
    # Writing through bind never raises into the caller.
    with activity.bind(store, "b" * 32):
        with activity.span("x"):
            pass
    assert real.read_bytes() == b""


def test_no_op_when_unbound(root):
    store = activity.store_for(root)
    assert activity.current_trace() is None
    with activity.span("ignored") as handle:
        handle.detail["k"] = "v"
        handle.error_code = "timeout"
    activity.event("ignored", "error")
    assert not store.exists()


def test_span_success_error_nesting_and_event(root):
    store = activity.store_for(root)
    trace_id = "c" * 32
    with activity.bind(store, trace_id):
        assert activity.current_trace() == trace_id
        with activity.span("outer", x=1):
            with activity.span("inner") as handle:
                handle.detail["k"] = "v"
        activity.event("ping", "info", note="hi")
        with pytest.raises(ValueError):
            with activity.span("boom") as handle:
                handle.error_code = "timeout"
                raise ValueError("bad a@b.com")
    result = activity.trace(store, trace_id)
    spans = {s["name"]: s for s in result["spans"]}
    assert spans["outer"]["status"] == "success" and spans["outer"]["parent_id"] is None
    assert spans["inner"]["parent_id"] == spans["outer"]["span_id"]
    assert spans["inner"]["detail"] == {"k": "v"}
    assert spans["boom"]["status"] == "error" and spans["boom"]["error_code"] == "timeout"
    assert "@" not in (spans["boom"]["message"] or "")
    assert spans["ping"]["status"] == "info" and spans["ping"]["parent_id"] is None
    assert all(s["duration_ms"] is not None for s in result["spans"] if s["status"] != "info")
    tree_names = [n["name"] for n in result["tree"]]
    assert tree_names == ["outer", "ping", "boom"]
    assert result["tree"][0]["children"][0]["name"] == "inner"
    assert result["diagnosis"][0]["error_code"] == "timeout"
    assert "too long" in result["diagnosis"][0]["hint"]


def test_span_error_code_from_exception_attribute(root):
    class Coded(Exception):
        code = "http_429_custom"

    store = activity.store_for(root)
    with activity.bind(store, "d" * 32):
        with pytest.raises(Coded):
            with activity.span("call"):
                raise Coded("slow down")
    span = activity.trace(store, "d" * 32)["spans"][0]
    assert span["error_code"] == "http_429_custom"


def test_span_unknown_error_is_processing_error_not_class_name(root):
    # R10: never a Python class name (ValueError, AssertionError, ...).
    store = activity.store_for(root)
    with activity.bind(store, "d" * 32):
        with pytest.raises(ValueError):
            with activity.span("call"):
                raise ValueError("bad input")
    span = activity.trace(store, "d" * 32)["spans"][0]
    assert span["error_code"] == "processing_error"
    assert span["error_code"] not in ("ValueError", "AssertionError")


def test_inner_span_code_propagates_to_outer_span(root):
    # R10: the most specific inner code wins on enclosing spans.
    store = activity.store_for(root)
    trace_id = "e" * 32
    with activity.bind(store, trace_id):
        with pytest.raises(ValueError):
            with activity.span("outer"):
                with activity.span("extract_text") as handle:
                    handle.error_code = "extract_failed"
                    raise ValueError("poppler died")
    spans = {s["name"]: s for s in activity.trace(store, trace_id)["spans"]}
    assert spans["extract_text"]["error_code"] == "extract_failed"
    assert spans["outer"]["error_code"] == "extract_failed"


def test_diagnose_new_hints():
    for code in ("processing_error", "provider_error", "invalid_source"):
        hint = activity.diagnose(code)
        assert hint and hint != "An error occurred. Check the trace detail."


def test_redaction_cases():
    out = activity.redact({
        "url": "https://user:pw@example.com/x/y.pdf?q=1#frag",
        "email": "a@b.com",
        "bearer": "Bearer abcdef123456",
        "token": "anything",
        "nested": {"api_key": "sk-live-1234567890", "note": "see 10.0.0.5 and /private/data.pdf"},
    })
    assert out["url"] == "https://example.com/x/y.pdf"
    assert out["email"] == "[redacted]"
    assert "abcdef123456" not in out["bearer"]
    assert out["token"] == "[redacted]"
    assert out["nested"]["api_key"] == "[redacted]"
    assert "10.0.0.5" not in out["nested"]["note"]
    assert "/private/data.pdf" not in out["nested"]["note"] and "data.pdf" in out["nested"]["note"]
    assert activity.redact("mail me at x@y.org please").startswith("mail me at [redacted-email]")


def test_redaction_lengths():
    long = "word " * 200
    redacted = activity.redact(long)
    assert len(redacted) <= 300
    detail = activity._detail_json({"blob": "x" * 10000, "n": 1})
    assert len(detail.encode()) <= 4096


def test_query_digest_debug_gate(monkeypatch):
    text = "hello a@b.com world"
    plain = activity.query_digest(text)
    assert plain["length"] == len(text) and len(plain["sha"]) == 12
    assert "text" not in plain and "a@b" not in json.dumps(plain)
    monkeypatch.setenv("JOSC_DEBUG", "1")
    debug = activity.query_digest(text)
    assert "text" in debug and "@b.com" not in debug["text"]


def test_retention_clamp_and_pruning(root, monkeypatch):
    monkeypatch.setenv("JOSC_ACTIVITY_RETENTION_DAYS", "3")
    assert activity._retention_days() == 7
    monkeypatch.setenv("JOSC_ACTIVITY_RETENTION_DAYS", "99")
    assert activity._retention_days() == 30
    monkeypatch.setenv("JOSC_ACTIVITY_RETENTION_DAYS", "not-a-number")
    assert activity._retention_days() == 14
    monkeypatch.delenv("JOSC_ACTIVITY_RETENTION_DAYS")

    store = activity.store_for(root)
    with activity.bind(store, "e" * 32):
        with activity.span("old"):
            pass
        with activity.span("new"):
            pass
    con = sqlite3.connect(str(store))
    try:
        con.execute("UPDATE spans SET started = started - 20*86400 WHERE name='old'")
        con.commit()
    finally:
        con.close()
    activity._last_prune.clear()
    activity.ensure_store(store)
    names = [s["name"] for s in activity.trace(store, "e" * 32)["spans"]]
    assert names == ["new"]


def test_row_cap_pruning(root):
    store = activity.store_for(root)
    old_max = activity.MAX_ROWS
    try:
        activity.MAX_ROWS = 3
        with activity.bind(store, "f" * 32):
            for i in range(6):
                with activity.span(f"span{i}"):
                    pass
        con = sqlite3.connect(str(store))
        try:
            count = con.execute("SELECT count(*) FROM spans").fetchone()[0]
        finally:
            con.close()
        assert count <= 3
    finally:
        activity.MAX_ROWS = old_max


def test_readers_and_missing_file(root, tmp_path):
    missing = tmp_path / "nope.db"
    assert activity.recent(missing) == []
    assert activity.trace(missing, "0" * 32)["spans"] == []
    assert activity.errors(missing) == []

    store = activity.store_for(root)
    with activity.bind(store, "1" * 32):
        with activity.span("library_item", ordinal=0):
            with activity.span("download_pdf", host="example.org"):
                pass
    with activity.bind(store, "2" * 32):
        with pytest.raises(RuntimeError):
            with activity.span("download_pdf") as handle:
                handle.error_code = "http_429"
                raise RuntimeError("slow")

    recent = activity.recent(store, limit=10)
    assert [r["trace_id"] for r in recent] == ["2" * 32, "1" * 32]
    assert recent[0]["status"] == "error" and recent[0]["error_code"] == "http_429"
    assert recent[1]["status"] == "success" and recent[1]["span_count"] == 2
    assert recent[1]["root"] == "library_item" and recent[1]["name"] == "library_item"
    by_status = activity.recent(store, status="error")
    assert [r["trace_id"] for r in by_status] == ["2" * 32]
    assert activity.errors(store, hours=1) == [
        {"name": "download_pdf", "error_code": "http_429", "count": 1,
         "last_seen": pytest.approx(recent[0]["started"], abs=5)}]


def test_read_only_open_does_not_create(root):
    store = activity.store_for(root)
    with activity.bind(store, "3" * 32):
        with activity.span("x"):
            pass
    before = store.read_bytes()
    assert activity.recent(store)
    assert store.read_bytes() == before
    assert not list(store.parent.glob("*.db-wal"))


def test_readers_see_rows_written_after_first_open(root):
    # R3: mode=ro (never immutable) — a writer committed after the first
    # read must be visible to the next read.
    store = activity.store_for(root)
    with activity.bind(store, "4" * 32):
        with activity.span("first"):
            pass
    assert [r["trace_id"] for r in activity.recent(store)] == ["4" * 32]
    assert not activity.trace(store, "5" * 32)["spans"]
    with activity.bind(store, "5" * 32):
        with activity.span("second"):
            pass
    assert [r["trace_id"] for r in activity.recent(store)] == ["5" * 32, "4" * 32]
    assert [s["name"] for s in activity.trace(store, "5" * 32)["spans"]] == ["second"]


def test_recent_status_filter_before_limit(root):
    # R9: filtering happens in SQL before LIMIT. Seed many newer success
    # traces after older error traces; status=error with limit=2 must
    # still return the 2 newest error traces.
    import time as _time
    store = activity.store_for(root)
    base = _time.time() - 1000
    con = sqlite3.connect(str(store)) if store.exists() else None
    # Seed via spans so started ordering is explicit and stable.
    with activity.bind(store, "a" * 32):
        with pytest.raises(RuntimeError):
            with activity.span("download_pdf") as handle:
                handle.error_code = "http_429"
                raise RuntimeError("slow")
    with activity.bind(store, "b" * 32):
        with pytest.raises(RuntimeError):
            with activity.span("download_pdf") as handle:
                handle.error_code = "timeout"
                raise RuntimeError("slow")
    for i in range(5):
        with activity.bind(store, f"{i+3:x}" * 32):
            with activity.span("library_item"):
                pass
    con = sqlite3.connect(str(store))
    try:
        # Make the success traces newest, error traces older.
        con.execute("UPDATE spans SET started=? WHERE trace_id IN "
                    "('3' || replace(hex(zeroblob(31)),'00','3'),'4' || replace(hex(zeroblob(31)),'00','4'))", (base + 500,))
        con.execute("UPDATE spans SET started=? WHERE name='library_item'", (base + 900,))
        con.execute("UPDATE spans SET started=? WHERE error_code='http_429'", (base + 100,))
        con.execute("UPDATE spans SET started=? WHERE error_code='timeout'", (base + 200,))
        con.commit()
    finally:
        con.close()
    got = activity.recent(store, limit=2, status="error")
    assert [r["trace_id"] for r in got] == ["b" * 32, "a" * 32]
    assert all(r["status"] == "error" for r in got)


def test_recent_skips_all_http_traces_by_default(root):
    # R8c: all-http traces are access log noise; name="http" opts in.
    store = activity.store_for(root)
    with activity.bind(store, "a" * 32):
        activity.event("http", method="GET", route="api/library/stats")
    with activity.bind(store, "b" * 32):
        with activity.span("library_item"):
            pass
    ids = [r["trace_id"] for r in activity.recent(store, limit=10)]
    assert ids == ["b" * 32]
    http_ids = [r["trace_id"] for r in activity.recent(store, limit=10, name="http")]
    assert http_ids == ["a" * 32]


def test_env_override_and_validation(tmp_path, monkeypatch):
    override = tmp_path / "custom.db"
    monkeypatch.setenv("JOSC_ACTIVITY_DB", str(override))
    assert activity.store_for(tmp_path / "root") == override
    assert activity.valid_trace("0123456789abcdef0123456789abcdef")
    assert not activity.valid_trace("ABC")
    assert not activity.valid_trace(None)
    assert activity.diagnose("offline")
    assert activity.diagnose("unknown_code")
    for code in ("offline", "network_unavailable", "http_429", "http_5xx", "timeout",
                 "not_pdf", "no_open_pdf", "paper_not_found", "too_large",
                 "download_refused", "sha_mismatch", "needs_ocr", "extract_failed",
                 "index_failed"):
        assert activity.diagnose(code), code
