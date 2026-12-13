// W4 browser proof (wave 9A audit cd60411): uploads use a fresh unique
// PDF per run and viewport, the Import button is required (no optional
// fallback click), upload 201 + job 202 responses are captured, the exact
// job is polled to a terminal state, and SQLite is checked read-only for
// SHA-256, chunks and alias.
import { test, expect, type Page, type Browser } from "@playwright/test";
import { spawn, execFileSync } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { existsSync, readFileSync, writeFileSync } from "node:fs";

const SCENARIO = process.env.E2E_SCENARIO ?? "write";
const ROOT = process.env.E2E_ROOT ?? "";
const PYTHON = process.env.E2E_PYTHON ?? ".venv/bin/python";
const OUT = process.env.E2E_OUT ?? "test-results";
const PROVIDER_PDF = process.env.W4_FAKE_PROVIDER_PDF ?? "";

function sql(query: string): string {
  expect(ROOT, "E2E_ROOT must be set by run_e2e.sh").not.toBe("");
  return execFileSync(PYTHON, ["-c",
    "import sqlite3,sys;print(sqlite3.connect(sys.argv[1]).execute(sys.argv[2]).fetchall())",
    `${ROOT}/pustaka.db`, query], { encoding: "utf8" }).trim();
}

// SQLite count rows print as "[(N,)]"; parse the integer out safely
// (never Number("[(2,)]") -> NaN) and assert exact strings where the
// expected count is known.
function countValue(query: string): number {
  const m = sql(query).match(/\d+/);
  expect(m, `count query returned no integer: ${query}`).not.toBeNull();
  return Number(m![0]);
}
function paperCount(): number {
  return countValue("select count(*) from papers");
}
function expectPaperCount(n: number) {
  expect(sql("select count(*) from papers")).toBe(`[(${n},)]`);
}

async function api(page: Page, path: string, data?: unknown): Promise<[number, any]> {
  return page.evaluate(async ([p, d]) => {
    const r = await fetch("/api/library/" + p, {
      method: d ? "POST" : "GET",
      headers: { "X-Library-Request": "1", "Content-Type": "application/json" },
      body: d ? JSON.stringify(d) : undefined,
    });
    return [r.status, await r.json()];
  }, [path, data] as const);
}

async function completed(page: Page, id: string, expected: string) {
  let job: any;
  for (let k = 0; k < 150; k++) {
    const [code, v] = await api(page, `jobs/${id}`);
    expect(code).toBe(200);
    job = v;
    if (!["running", "queued"].includes(job.status)) break;
    await page.waitForTimeout(400);
  }
  expect(job?.status, `job ${id} status; body=${JSON.stringify(job)}`).toBe(expected);
  return job;
}

async function makePdf(browser: Browser, token: string): Promise<Buffer> {
  const pdfPage = await browser.newPage();
  try {
    await pdfPage.setContent(
      `<p>${token} independent synthetic library evidence. The river flows ` +
      `through a valley and opens to a clear blue lake near hospital records.</p>`);
    return Buffer.from(await pdfPage.pdf());
  } finally {
    await pdfPage.close();
  }
}

type Uploaded = { jobId: string; requestData: any; uploadStatuses: number[] };

async function upload(page: Page, files: { name: string; buffer: Buffer }[]): Promise<Uploaded> {
  const statuses: number[] = [];
  const onResponse = (r: any) => { if (r.url().endsWith("/api/library/uploads")) statuses.push(r.status()); };
  page.on("response", onResponse);
  try {
    await page.goto("/library/imports");
    await expect(page.locator('input[type="file"][aria-label="Choose PDF files"]')).toBeVisible();
    await page.locator('input[type="file"][aria-label="Choose PDF files"]')
      .setInputFiles(files.map((f) => ({ name: f.name, mimeType: "application/pdf", buffer: f.buffer })));
    const importButton = page.getByRole("button", {
      name: `Import ${files.length} file${files.length > 1 ? "s" : ""}`, exact: true,
    });
    await expect(importButton).toBeVisible();
    const [response] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith("/api/library/jobs") && r.request().method() === "POST"),
      importButton.click(),
    ]);
    expect(response.status()).toBe(202);
    const body = await response.json();
    expect(body.job_id).toMatch(/^[0-9a-f]{32}$/);
    await expect.poll(() => statuses.length).toBe(files.length);
    expect(statuses).toEqual(files.map(() => 201));
    return { jobId: body.job_id, requestData: response.request().postDataJSON(), uploadStatuses: statuses };
  } finally {
    page.off("response", onResponse);
  }
}

async function noHOverflow(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow, "horizontal overflow").toBeLessThanOrEqual(1);
}

test.describe.configure({ mode: "serial" });

test("seven old routes load and survive direct navigation + refresh", async ({ page }) => {
  for (const path of ["/", "/graph", "/metrics", "/pdf", "/history", "/landscape", "/docs"]) {
    await page.goto(path);
    await expect(page.locator("body")).toBeVisible();
    await page.reload();
    await expect(page.locator("body")).toBeVisible();
    await noHOverflow(page);
  }
  await page.screenshot({ path: `${OUT}/old-routes-${test.info().project.name}.png`, fullPage: true });
});

test("library route: feature-off shows no catalog; feature-on lists papers", async ({ page }) => {
  await page.goto("/library");
  await page.waitForTimeout(800);
  if (SCENARIO === "disabled") {
    await expect(page.locator("body")).not.toContainText(/10\.9999\/w4fixture1/);
    await expect(page.locator("body")).not.toContainText(/w4quokkaFixtureToken/);
  } else {
    await expect(page.locator("body")).toContainText(/W4|filler|pending/i, { timeout: 20_000 });
    await page.reload();
    await expect(page.locator("body")).toContainText(/W4|filler|pending/i, { timeout: 20_000 });
    await noHOverflow(page);
  }
  await page.screenshot({ path: `${OUT}/library-${test.info().project.name}.png`, fullPage: true });
});

test("keyboard navigation reaches library", async ({ page }) => {
  await page.goto("/");
  if (SCENARIO === "disabled") {
    await page.waitForTimeout(800);
    await expect(page.locator('a[href="/library"]')).toHaveCount(0);
    return;
  }
  await page.keyboard.press("Tab");
  let reached = false;
  for (let i = 0; i < 30 && !reached; i++) {
    await page.keyboard.press("Tab");
    reached = (await page.evaluate(() => document.activeElement?.textContent ?? "")).includes("Library");
  }
  expect(reached, "Library link reachable by keyboard").toBe(true);
});

test("unique upload, same name again, replay, search, detail, refresh (write)", async ({ page, browser }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  const base = paperCount();
  for (let run = 0; run < 2; run++) {
    const token = `Ocean${randomBytes(7).toString("hex")}${run}`;
    const file = await makePdf(browser, token);
    const sha = createHash("sha256").update(file).digest("hex");

    // Token must be absent before upload.
    await page.goto("/library");
    const [code0, before0] = await api(page, "search", { query: token, mode: "bm25" });
    expect(code0).toBe(200);
    expect(before0.items.length).toBe(0);

    const { jobId, requestData } = await upload(page, [{ name: "good.pdf", buffer: file }]);
    const job = await completed(page, jobId, "done");
    const result = job.items[0].result;
    expect(result.pdf_sha256).toBe(sha);
    expect(result.chunks).toBeGreaterThan(0);

    // SQLite: SHA, chunk count and alias for this exact paper.
    expect(sql(`select sha256 from papers where key='${result.paper_key}'`))
      .toBe(`[('${sha}',)]`);
    expect(countValue(`select count(*) from paper_chunks where paper_key='${result.paper_key}'`))
      .toBe(result.chunks);
    expect(sql(`select alias from library_aliases where paper_key='${result.paper_key}'`))
      .toContain("good.pdf");

    // Replay of the same request returns the same job (no duplicate).
    const [replayCode, replay] = await api(page, "jobs", requestData);
    expect(replayCode).toBe(200);
    expect(replay.job_id).toBe(jobId);

    // Job row in UI: 1 item, no undefined / raw timestamp.
    await page.goto("/library/imports");
    const row = page.getByLabel(`Open job ${jobId}`);
    await expect(row).toContainText(/1 item/);
    await page.reload();
    await expect(page.getByLabel(`Open job ${jobId}`)).toContainText(/1 item/);
    await expect(page.locator("body")).not.toContainText(/undefined|started \d{10}/);

    // Search finds it, detail shows upload alias.
    await page.goto("/library");
    const search = page.getByLabel("Search my library");
    await search.fill(token);
    const [searchResp] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith("/api/library/search") && r.request().method() === "POST"),
      search.press("Enter"),
    ]);
    expect((await searchResp.json()).items[0].key).toBe(result.paper_key);
    const [detailResp] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith(`/api/library/papers/${result.paper_key}`)),
      page.getByRole("button", { name: /Details for/ }).first().click(),
    ]);
    expect((await detailResp.json()).aliases).toContain("good.pdf");
    // Native <dialog> via Modal (ui.tsx): accessible name is exactly
    // "Details for <title>" (LibraryPaperDrawer.tsx), close is "Close details".
    const dialog = page.locator("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog).toHaveAttribute("aria-label", /^Details for /);
    await expect(dialog).toContainText("good.pdf");
    await dialog.getByLabel("Close details").click();
    await page.screenshot({ path: `${OUT}/upload-${run}-${test.info().project.name}.png`, fullPage: true });
  }
  expectPaperCount(base + 2);
});

test("corrupt PDF is really sent, job fails, nothing registered (write)", async ({ page }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  const base = paperCount();
  const corrupt = Buffer.from("%PDF-1.7\ncorrupt\n%%EOF");
  const { jobId } = await upload(page, [{ name: "corrupt.pdf", buffer: corrupt }]);
  const job = await completed(page, jobId, "failed");
  expect(job.items[0].error).toBeTruthy();
  expectPaperCount(base);
  expect(sql(`select count(*) from papers where sha256='${createHash("sha256").update(corrupt).digest("hex")}'`))
    .toBe("[(0,)]");
});

test("partial job: one good and one corrupt file (write)", async ({ page, browser }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  const base = paperCount();
  const token = `Partial${randomBytes(7).toString("hex")}`;
  const good = await makePdf(browser, token);
  const bad = Buffer.from("%PDF-1.7\ncorrupt\n%%EOF");
  const { jobId } = await upload(page, [
    { name: "good.pdf", buffer: good },
    { name: "bad.pdf", buffer: bad },
  ]);
  await completed(page, jobId, "partial");
  expectPaperCount(base + 1);
  const sha = createHash("sha256").update(good).digest("hex");
  expect(sql(`select count(*) from papers where sha256='${sha}'`)).toBe("[(1,)]");
});

test("Save to library from PDF page completes; cancelled under flock stays queued (write)", async ({ page, browser }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  const base = paperCount();
  const tag = randomBytes(4).toString("hex");
  const doi = `10.5555/w4save${tag}`;
  const token = `Save${tag}`;
  const file = await makePdf(browser, token);
  const sha = createHash("sha256").update(file).digest("hex");
  // The fake provider copies this exact unique PDF for the DOI below; it
  // must be on disk before the Save click (never the seeded default).
  expect(PROVIDER_PDF, "W4_FAKE_PROVIDER_PDF must be set by run_e2e.sh").not.toBe("");
  writeFileSync(PROVIDER_PDF, file);
  expect(readFileSync(PROVIDER_PDF).equals(file)).toBe(true);

  // Mock the preview fetch /api/pdf once, from before the flock, for both
  // Get PDF clicks: it must never fall through to the real backend or any
  // external provider. A request counter proves zero real calls.
  let pdfFetches = 0;
  await page.route("**/api/pdf?*", (route) => {
    pdfFetches += 1;
    return route.fulfill({ contentType: "application/pdf", body: file });
  });

  // Hold the worker flock so the job stays queued; cancel must work.
  const lock = spawn("flock", [`${ROOT}/.worker.lock`, "sh", "-c", "echo locked; cat"]);
  let jobId = "";
  try {
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("flock not acquired")), 15_000);
      lock.stdout.once("data", () => { clearTimeout(timer); resolve(); });
      lock.once("error", reject);
    });
    await page.goto(`/pdf?doi=${encodeURIComponent(doi)}`);
    await page.getByRole("button", { name: "Get PDF", exact: true }).click();
    const saveButton = page.getByRole("button", { name: "Save to library", exact: true });
    await expect(saveButton).toBeVisible();
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith("/api/library/jobs") && r.request().method() === "POST"),
      saveButton.click(),
    ]);
    expect(res.status()).toBe(202);
    jobId = (await res.json()).job_id;
    await expect(page.locator("body")).toContainText(/Saved to library queue/);
    expectPaperCount(base);

    await page.goto("/library/imports");
    await page.getByLabel(`Open job ${jobId}`).click();
    const [cancelResp] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith(`/api/library/jobs/${jobId}/cancel`)),
      page.getByRole("button", { name: "Cancel remaining queued items", exact: true }).click(),
    ]);
    expect(cancelResp.status()).toBe(200);
    await completed(page, jobId, "cancelled");
    expectPaperCount(base);
  } finally {
    lock.stdin.end();
    await new Promise((r) => lock.once("exit", r)).catch(() => undefined);
  }
  // Same Save action after release completes and registers the same
  // unique synthetic DOI file written above. The single /api/pdf mock
  // installed above still serves this click; unroute only at the end.
  try {
    await page.goto(`/pdf?doi=${encodeURIComponent(doi)}`);
    await page.getByRole("button", { name: "Get PDF", exact: true }).click();
    const saveButton = page.getByRole("button", { name: "Save to library", exact: true });
    await expect(saveButton).toBeVisible();
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith("/api/library/jobs") && r.request().method() === "POST"),
      saveButton.click(),
    ]);
    expect(res.status()).toBe(202);
    const done = await completed(page, (await res.json()).job_id, "done");
    expect(done.items[0].result.pdf_sha256).toBe(sha);
    expectPaperCount(base + 1);
    expect(pdfFetches).toBe(2);
  } finally {
    await page.unroute("**/api/pdf?*").catch(() => undefined);
  }
});

test("slow and failing API responses produce readable loading/error states", async ({ page }) => {
  await page.route("**/api/library/papers**", async (route) => {
    await new Promise((r) => setTimeout(r, 2500));
    await route.continue();
  });
  await page.goto("/library");
  await page.waitForTimeout(600);
  await expect(page.locator("body")).toContainText(/loading|searching|please wait/i, { timeout: 5_000 }).catch(async () => {
    const busy = await page.locator('[aria-busy="true"], [role="status"]').count();
    expect(busy).toBeGreaterThan(0);
  });
  await page.unrouteAll({ behavior: "wait" }).catch(() => undefined);
  await page.route("**/api/library/**", (route) =>
    route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ code: "boom", error: "fixture failure" }) }));
  await page.goto("/library");
  await expect(page.locator("body")).toContainText(/error|failed|try again/i, { timeout: 15_000 });
});

test("no private query reaches provider, archive or telemetry endpoints", async ({ page }) => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  const seen: string[] = [];
  page.on("request", (r) => seen.push(r.url()));
  await page.goto("/library");
  await page.waitForTimeout(1500);
  const search = page.getByLabel("Search my library");
  if (await search.count()) {
    await search.fill("w4quokkaFixtureToken");
    await search.press("Enter");
    await page.waitForTimeout(2000);
  }
  const external = seen.filter(
    (u) => !u.startsWith(process.env.E2E_BASE_URL ?? "") && /^https?:\/\//.test(u) &&
      !u.includes("127.0.0.1") && !u.includes("localhost"));
  expect(external, `external requests: ${external.join(",")}`).toEqual([]);
  const logPath = `${OUT}-requests.log`;
  if (existsSync(logPath)) {
    const log = readFileSync(logPath, "utf8");
    expect(log).not.toMatch(/telemetry|archive\.org|api\.openalex|api\.crossref/i);
  }
});
