"""Wave 10 W3 candidates: candidate-first store, dedup, approval gate, job states."""

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from josc.api import library_candidates, personal_library_routes as plr
from josc.library import candidates, cli, ingest, jobs, migrate

MUT = {"X-Library-Request": "1"}


def _pdf_bytes(text="Body text for indexing."):
    stream = f"BT /F1 11 Tf 20 700 Td ({text}) Tj ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    data = "%PDF-1.4\n"
    xref = "xref\n0 6\n0000000000 65535 f \n"
    for obj in objs:
        xref += f"{len(data):010d} 00000 n \n"
        data += f"{obj}\nendobj\n"
    return (data + xref + "trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n0\n%%EOF\n").encode()


@pytest.fixture
def root(tmp_path, monkeypatch):
    base = tmp_path / "lib"
    cli.init(base)
    monkeypatch.setenv("JOSC_WEB_LIBRARY_ROOT", str(base))
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "1")
    monkeypatch.setattr(ingest, "_extract", lambda p: ("Demo paper text.", "Demo"))
    return base


def _client(monkeypatch, writable=True, watches=None):
    app = Starlette(routes=plr.routes() + library_candidates.routes())
    if watches is not None:
        app.state.watches = watches
    monkeypatch.setenv("JOSC_WEB_LIBRARY_WRITE", "1" if writable else "0")
    return TestClient(app, base_url="http://127.0.0.1:8793", raise_server_exceptions=False)


# --- fix remaining _client(monkeypatch) call sites to the monkeypatch signature ---
def _mk(monkeypatch, watches=None):
    return _client(monkeypatch, watches=watches)


def _add(client, item, **kw):
    body = {"action": "add", "items": [item]}
    body.update(kw)
    return client.post("/api/library/candidates", json=body, headers=MUT)


def test_candidate_first_then_project_and_backup(root, tmp_path, monkeypatch):
    assert not (root / "research.db").exists()
    client = _client(monkeypatch)
    resp = _add(client, {"doi": "10.5555/sample", "title": "Demo"})
    assert resp.status_code == 201, resp.text
    assert (root / "research.db").is_file()
    cid = resp.json()["items"][0]["id"]
    src = tmp_path / "s.pdf"
    src.write_bytes(_pdf_bytes())
    key = ingest.ingest(root, src, alias="demo.pdf",
                        metadata={"title": "Demo", "authors": ["A U"], "year": 2026,
                                  "doi": "10.5555/sample"})["paper_key"]
    from josc.library.paper_mcp import open_catalog
    from josc.library.research_store import ResearchStore
    with open_catalog(root / "pustaka.db") as catalog, ResearchStore(root / "research.db") as store:
        store.create("proj10")
        store.add("proj10", key, catalog)
    assert ResearchStore(root / "research.db", read_only=True).collections()[0]["count"] == 1
    dest = tmp_path / "backup"
    migrate.backup(root, dest)
    restored = tmp_path / "restored"
    migrate.restore(dest, restored)
    listed = candidates.list_candidates(restored)["items"]
    assert [i["id"] for i in listed] == [cid]
    assert listed[0]["ownership"]["state"] == "owned"


def test_duplicate_candidate_merges_source_without_resetting_decision(root, monkeypatch):
    client = _client(monkeypatch)
    first = _add(client, {"doi": "10.5555/dup", "title": "Dup"}, source_kind="manual")
    cid = first.json()["items"][0]["id"]
    assert client.post("/api/library/candidates",
                       json={"action": "decide", "id": cid, "decision": "approved"},
                       headers=MUT).status_code == 200
    second = _add(client, {"doi": "https://doi.org/10.5555/dup", "title": "Dup again"},
                  source_kind="search", source_ref="/home/user/secret.pdf")
    assert second.status_code == 201
    assert second.json()["created"] == 0
    item = second.json()["items"][0]
    assert item["id"] == cid and item["decision"] == "approved"
    # path-like source_ref is never recorded or shown
    assert all(s["ref"] != "/home/user/secret.pdf" for s in item["sources"])
    listed = candidates.list_candidates(root)["items"]
    assert [i["id"] for i in listed] == [cid]
    assert len(listed[0]["sources"]) == 2


def _fail_resolve(item):
    raise ValueError("Paper not found")


def test_acquire_requires_approval_and_retry_after_failure(root, monkeypatch):
    # No network: never spawn the worker, never reach a real provider.
    monkeypatch.setattr(jobs, "start", lambda root: None)
    from josc.library import acquisition
    monkeypatch.setattr(acquisition, "resolve", _fail_resolve)
    client = _client(monkeypatch)
    cid = _add(client, {"doi": "10.5555/needs-approval", "title": "Nope"}).json()["items"][0]["id"]
    denied = client.post("/api/library/candidates",
                         json={"action": "acquire", "id": cid}, headers=MUT)
    assert denied.status_code == 409
    assert denied.json()["code"] == "conflict"
    assert client.post("/api/library/candidates",
                       json={"action": "decide", "id": cid, "decision": "approved"},
                       headers=MUT).status_code == 200
    ok = client.post("/api/library/candidates",
                     json={"action": "acquire", "id": cid, "request_id": "cand-test-1"},
                     headers=MUT)
    assert ok.status_code == 200, ok.text
    assert ok.json()["item"]["decision"] == "queued"
    jobs.run(root)  # mocked resolve fails deterministically
    view = client.get("/api/library/candidates").json()["items"][0]
    assert view["decision"] == "failed", view
    assert view["job_state"] == "failed"
    # retry after failure: approved again, fresh job, fails again, still failed
    retry = client.post("/api/library/candidates",
                        json={"action": "acquire", "id": cid, "request_id": "cand-test-2"},
                        headers=MUT)
    assert retry.status_code == 200, retry.text
    assert retry.json()["item"]["decision"] == "queued"
    assert retry.json()["item"]["job_id"] != view["job_id"]
    jobs.run(root)
    view = client.get("/api/library/candidates").json()["items"][0]
    assert view["decision"] == "failed", view


def test_get_is_pure_read_without_store_and_without_init(root, monkeypatch):
    client = _client(monkeypatch)
    # remove any store: GET must not create it
    assert client.get("/api/library/candidates").status_code == 200
    assert not (root / "research.db").exists()
    # after data exists, repeated GET is stable and does not change mtime content
    _add(client, {"doi": "10.5555/pure", "title": "Pure"})
    before = (root / "research.db").read_bytes()
    assert client.get("/api/library/candidates").status_code == 200
    assert (root / "research.db").read_bytes() == before


def test_mutation_requires_header_and_writable(root, monkeypatch):
    client = _client(monkeypatch, writable=False)
    resp = _add(client, {"doi": "10.5555/ro", "title": "RO"})
    assert resp.status_code == 403 and resp.json()["code"] == "read_only"


def test_from_watch_imports_last_results(root, monkeypatch):
    watches = [{"id": "w1", "last_results": [
        {"doi": "10.7777/watch-one", "title": "Watch One"},
        {"arxiv": "2501.00001v2", "title": "Watch Two"},
    ]}]
    client = _client(monkeypatch, watches=watches)
    resp = client.post("/api/library/candidates",
                       json={"action": "from_watch", "watch_id": "w1"}, headers=MUT)
    assert resp.status_code == 201, resp.text
    dois = {i["doi"] for i in resp.json()["items"]}
    assert "10.7777/watch-one" in dois
    assert {i["arxiv"] for i in resp.json()["items"]} >= {"2501.00001v2"}


def test_watches_get_serializes_seen_set(root, monkeypatch):
    """Real WatchStore: nonempty GET /api/watches must not raise TypeError."""
    import asyncio as _asyncio
    import sqlite3 as _sqlite3
    from josc.watches import WatchStore, check_watch
    from josc.api.watch_routes import watches_list_create

    db_path = root.parent / (root.name + "-watch.db")

    class Local:
        async def execute(self, sql, params):
            with _sqlite3.connect(db_path) as conn:
                cur = conn.execute(sql, params)
                return cur.rowcount, cur.fetchall()

    async def scenario():
        store = WatchStore(Local())
        await store.setup()
        wid = await store.create("valley")
        async def events(_q):
            return [dict(title="Valley seedlings", doi="10.5555/test5525", year=2025)]
        await check_watch(await store.get(wid), events, store)
        watch = await store.get(wid)
        assert watch["seen"]  # nonempty set in the store
        req = type("R", (), {"app": type("A", (), {"state": type("S", (), {"watches": store})()})(), "method": "GET"})()
        resp = await watches_list_create(req)
        assert resp.status_code == 200
        body = __import__("json").loads(resp.body)
        seen = body["watches"][0]["seen"]
        assert isinstance(seen, list) and seen == sorted(seen)
        assert "doi:10.5555/test5525" in seen

    _asyncio.run(scenario())


def test_parallel_acquire_creates_one_job(root, monkeypatch):
    """P0 race: five parallel acquires for one approved candidate -> one job."""
    import concurrent.futures as cf
    import sqlite3 as _s
    import threading
    from josc.library import acquisition
    monkeypatch.setattr(jobs, "start", lambda r: None)
    monkeypatch.setattr(acquisition, "resolve", _fail_resolve)
    cid = candidates.add_candidates(root, [{"doi": "10.5555/race", "title": "Race"}])["items"][0]["id"]
    candidates.decide(root, cid, "approved")
    barrier = threading.Barrier(5)

    def run(_i):
        barrier.wait()
        return candidates.acquire(root, cid)["item"]["job_id"]

    with cf.ThreadPoolExecutor(5) as pool:
        ids = list(pool.map(run, range(5)))
    assert len(set(ids)) == 1, ids
    with _s.connect(root / "pustaka.db") as con:
        assert con.execute("SELECT count(*) FROM library_jobs").fetchone()[0] == 1
    # retry after failure without request_id: fresh job, token names prior job
    jobs.run(root)
    first = candidates.list_candidates(root)["items"][0]
    assert first["decision"] == "failed" and first["job_id"] == ids[0]
    retry = candidates.acquire(root, cid)
    assert retry["item"]["decision"] == "queued"
    assert retry["item"]["job_id"] != ids[0]
    with _s.connect(root / "pustaka.db") as con:
        assert con.execute("SELECT count(*) FROM library_jobs").fetchone()[0] == 2
        req = con.execute("SELECT request_id FROM library_jobs WHERE job_id=?",
                          (retry["item"]["job_id"],)).fetchone()[0]
    assert req == f"cand-{cid}-{ids[0]}"
    # parallel retries also collapse to the same job
    with cf.ThreadPoolExecutor(5) as pool:
        ids2 = list(pool.map(lambda _i: candidates.acquire(root, cid)["item"]["job_id"], range(5)))
    assert len(set(ids2)) == 1 and ids2[0] == retry["item"]["job_id"]


def test_decide_locks_before_reading_and_does_not_overwrite_acquire(root, monkeypatch):
    """No second writer can submit between checking state and recording a decision."""
    import sqlite3
    from contextlib import closing

    monkeypatch.setattr(jobs, "start", lambda r: None)
    key = candidates.add_candidates(root, [{"doi": "10.5555/decision-race"}])["items"][0]["id"]
    candidates.decide(root, key, "approved")
    original = candidates._fetch
    checked = []

    def check_lock(conn, cid):
        if not checked:
            with closing(sqlite3.connect(root / "research.db", timeout=0)) as competing:
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    competing.execute("BEGIN IMMEDIATE")
            checked.append(cid)
        return original(conn, cid)

    with monkeypatch.context() as patch:
        patch.setattr(candidates, "_fetch", check_lock)
        assert candidates.decide(root, key, "rejected")["item"]["decision"] == "rejected"
    assert checked == [key]
    with pytest.raises(ValueError):
        candidates.acquire(root, key)
    candidates.decide(root, key, "approved")
    queued = candidates.acquire(root, key)["item"]
    with pytest.raises(ValueError):
        candidates.decide(root, key, "pending")
    current = candidates.list_candidates(root)["items"][0]
    assert current["decision"] == "queued" and current["job_id"] == queued["job_id"]


@pytest.mark.parametrize("decision", ["rejected", "pending", "approved"])
def test_failed_job_respects_decision_and_retry_identity(root, monkeypatch, decision):
    from josc.library import acquisition
    monkeypatch.setattr(jobs, "start", lambda r: None)
    monkeypatch.setattr(acquisition, "resolve", _fail_resolve)
    key = candidates.add_candidates(root, [{"doi": "10.5555/retry"}])["items"][0]["id"]
    candidates.decide(root, key, "approved")
    prior = candidates.acquire(root, key)["item"]["job_id"]
    jobs.run(root)
    assert candidates.list_candidates(root)["items"][0]["decision"] == "failed"
    result = candidates.decide(root, key, decision)["item"]
    assert result["decision"] == decision and result["job_id"] == prior
    if decision != "approved":
        with pytest.raises(ValueError):
            candidates.acquire(root, key)
        candidates.decide(root, key, "approved")
    second = candidates.acquire(root, key)["item"]["job_id"]
    assert second != prior
    jobs.run(root)
    replay = candidates.acquire(root, key, request_id=f"cand-{key}-{prior}")["item"]
    assert replay["job_id"] == second and replay["decision"] == "failed"
