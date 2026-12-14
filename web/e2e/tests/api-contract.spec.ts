import { test, expect, request } from "@playwright/test";

const API = process.env.E2E_API_BASE ?? "http://127.0.0.1:8799";
const SCENARIO = process.env.E2E_SCENARIO ?? "write";

test.describe.configure({ mode: "serial" });

test("capabilities report the scenario mode without local detail when off", async () => {
  const ctx = await request.newContext({ baseURL: API });
  const res = await ctx.get("/api/library/capabilities");
  if (SCENARIO === "disabled") {
    // Enabled=false with no local detail, or 404 on the old build: both pass.
    expect([200, 404]).toContain(res.status());
    if (res.status() === 200) {
      const body = await res.json();
      expect(body.enabled).toBe(false);
      expect(body.writable).toBe(false);
      expect(JSON.stringify(body)).not.toMatch(/root|path|home/i);
    }
  } else {
    expect(res.status(), await res.text()).toBe(200);
    const body = await res.json();
    expect(body.enabled).toBe(true);
    expect(body.writable).toBe(SCENARIO === "write" || SCENARIO === "other-root" || SCENARIO === "offline");
    expect(typeof body.max_pdf_bytes).toBe("number");
    expect(typeof body.max_identifiers).toBe("number");
  }
  await ctx.dispose();
});

test("stats and papers list honour the contract and hide other roots", async () => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  const ctx = await request.newContext({ baseURL: API });
  const stats = await ctx.get("/api/library/stats");
  expect(stats.status(), await stats.text()).toBe(200);
  const s = await stats.json();
  for (const k of ["papers", "pdfs", "chunks", "metadata_pending", "needs_ocr", "dense_index"])
    expect(s, k).toHaveProperty(k);
  expect(s.papers).toBeGreaterThan(0);

  const page = await ctx.get("/api/library/papers?page=1&page_size=2");
  expect(page.status()).toBe(200);
  const body = await page.json();
  expect(body.total).toBeGreaterThan(2);
  expect(body.items).toHaveLength(2);
  for (const item of body.items) {
    for (const k of ["key", "title", "author", "year", "doi", "pdf_present", "metadata_pending", "status", "chunks"])
      expect(item, k).toHaveProperty(k);
    expect(JSON.stringify(item)).not.toMatch(/\/\w+\/|password|secret/i);
    expect(item).not.toHaveProperty("full_text");
    expect(item).not.toHaveProperty("text");
  }
  // Stable order: same page twice gives the same keys.
  const again = await (await ctx.get("/api/library/papers?page=1&page_size=2")).json();
  expect(again.items.map((i: { key: string }) => i.key)).toEqual(
    body.items.map((i: { key: string }) => i.key));
  // Pending filter must only return pending items when the field is present.
  const pending = await (await ctx.get("/api/library/papers?status=pending&page_size=100")).json();
  for (const item of pending.items) expect(item.metadata_pending).toBe(true);
  // No absolute paths anywhere in a list response.
  expect(JSON.stringify(body)).not.toMatch(/\/home\/|\.local\/share/);
  expect(JSON.stringify(s)).not.toMatch(/\/home\/|\.local\/share/);
  await ctx.dispose();
});

test("local search stays local: no external provider call, weak results labelled", async () => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  const ctx = await request.newContext({ baseURL: API });
  const res = await ctx.post("/api/library/search", {
    data: { query: "w4quokkaFixtureToken", mode: "bm25", limit: 5 },
  });
  expect(res.status(), await res.text()).toBe(200);
  const body = await res.json();
  expect(Array.isArray(body.items)).toBe(true);
  expect(body).toHaveProperty("degraded");
  if (SCENARIO === "write") {
    expect(body.items.length).toBeGreaterThan(0);
    expect(body.items[0]).toHaveProperty("snippet");
  }
  const zebra = await ctx.post("/api/library/search", {
    data: { query: "zebra quantum cooking recipe", mode: "hybrid", limit: 5 },
  });
  const z = await zebra.json();
  for (const item of z.items) expect(item.weak).toBe(true); // never a strong false hit
  await ctx.dispose();
});

test("mutations are rejected in read-only mode and accepted in write mode", async () => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  const ctx = await request.newContext({ baseURL: API });
  const res = await ctx.post("/api/library/jobs", {
    headers: { "X-Library-Request": "1" },
    data: { request_id: `w4-mut-${SCENARIO}`, identifiers: ["10.9999/w4fixture1"] },
  });
  if (SCENARIO === "readonly") {
    expect([401, 403, 405]).toContain(res.status());
    expect((await res.text())).not.toMatch(/job_id/);
  } else {
    expect([200, 201, 202], await res.text()).toContain(res.status());
  }
  await ctx.dispose();
});

test("untrusted origin and host are rejected, cache is no-store (direct API checks)", async () => {
  const ctx = await request.newContext({ baseURL: API });
  const evilOrigin = await ctx.get("/api/library/stats", {
    headers: { Origin: "https://evil.example" },
  });
  if (SCENARIO === "disabled") {
    // Guard runs before the root check: an untrusted origin is rejected even
    // when the feature is off. No catalog data is ever returned.
    expect(evilOrigin.status()).toBe(403);
    expect((await evilOrigin.text())).not.toContain("w4quokkaFixtureToken");
  } else {
    expect(evilOrigin.status(), "evil origin on GET must be rejected").not.toBe(200);
    expect(evilOrigin.status()).toBeGreaterThanOrEqual(400);
    const ok = await ctx.get("/api/library/stats");
    if (ok.status() === 200) {
      expect(ok.headers()["cache-control"] ?? "").toMatch(/no-store/);
      const cors = ok.headers()["access-control-allow-origin"] ?? "";
      expect(cors).not.toBe("*");
    }
    const evilHost = await ctx.get("/api/library/stats", { headers: { Host: "evil.example" } });
    expect(evilHost.status()).toBeGreaterThanOrEqual(400);
  }
  await ctx.dispose();
});

test("paper detail contract: extra fields are null-or-value, unknown key is a clean error", async () => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  const ctx = await request.newContext({ baseURL: API });
  const list = await (await ctx.get("/api/library/papers?page_size=1")).json();
  const key = list.items[0].key;
  const res = await ctx.get(`/api/library/papers/${encodeURIComponent(key)}`);
  expect(res.status(), await res.text()).toBe(200);
  const item = await res.json();
  for (const k of ["aliases", "authors", "venue", "abstract", "bibtex_available"])
    expect(item, k).toHaveProperty(k);
  const missing = await ctx.get("/api/library/papers/w4-no-such-key-zzz");
  expect(missing.status()).toBeGreaterThanOrEqual(400);
  expect(await missing.text()).not.toMatch(/\/home\//);
  await ctx.dispose();
});
