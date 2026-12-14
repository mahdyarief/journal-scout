// Phase 3 browser tests for /library/activity: live trace list after an
// upload job, detail tree, failing-item error + retry idempotency,
// offline fallback (no job created), disabled surface, and cross-origin
// refusal. Scenarios: write (main), readonly (fail/retry-off view),
// offline (JOSC_OFFLINE=1), disabled (404). Synthetic fixtures only.
import { test, expect, type Page, type Browser } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";

const SCENARIO = process.env.E2E_SCENARIO ?? "write";
const ROOT = process.env.E2E_ROOT ?? "";
const PYTHON = process.env.E2E_PYTHON ?? ".venv/bin/python";
const OUT = process.env.E2E_OUT ?? "test-results";
const PROVIDER_PDF = process.env.W4_FAKE_PROVIDER_PDF ?? "";
const VALID_PDF = process.env.E2E_VALID_PDF ?? "";
const STATE: { jobId?: string; jobDir?: string } = {};

function sql(query: string, db = "pustaka.db"): string {
  expect(ROOT, "E2E_ROOT must be set by run_e2e.sh").not.toBe("");
  return execFileSync(PYTHON, ["-c",
    "import sqlite3,sys;print(sqlite3.connect(sys.argv[1]).execute(sys.argv[2]).fetchall())",
    `${ROOT}/${db}`, query], { encoding: "utf8" }).trim();
}

function countValue(query: string, db = "pustaka.db"): number {
  const m = sql(query, db).match(/\d+/);
  expect(m, `count query returned no integer: ${query}`).not.toBeNull();
  return Number(m![0]);
}

async function api(page: Page, path: string, data?: unknown): Promise<[number, any]> {
  return page.evaluate(async ([p, d]) => {
    const r = await fetch("/api/library/" + p, {
      method: d ? "POST" : "GET",
      headers: { "X-Library-Request": "1", "Content-Type": "application/json" },
      body: d ? JSON.stringify(d) : undefined,
    });
    return [r.status, await r.json().catch(() => ({}))];
  }, [path, data] as const);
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

test.describe.configure({ mode: "serial" });

test("write: upload job appears in live list, detail tree opens, View trace links", async ({ page, browser }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  expect(PROVIDER_PDF, "W4_FAKE_PROVIDER_PDF must be set by run_e2e.sh").not.toBe("");
  const doi = `10.5555/w4saveact${randomBytes(6).toString("hex")}`;
  const token = `ActivityWave${randomBytes(6).toString("hex")}`;
  const file = await makePdf(browser, token);
  const sha = createHash("sha256").update(file).digest("hex");
  writeFileSync(PROVIDER_PDF, file);
  expect(readFileSync(PROVIDER_PDF).equals(file)).toBe(true);

  await page.route("**/api/pdf?*", (route) =>
    route.fulfill({ contentType: "application/pdf", body: file }));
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
    const body = await res.json();
    STATE.jobId = body.job_id;
    await expect(page.locator("body")).toContainText(/Saved to library queue/);
    await expect(page.getByRole("link", { name: "View trace", exact: true })).toBeVisible();
    const job = await completed(page, STATE.jobId!, "done");
    expect(job.items[0].result.pdf_sha256).toBe(sha);
  } finally {
    await page.unroute("**/api/pdf?*").catch(() => undefined);
  }

  // Live list: the job trace appears (job_id doubles as trace id).
  await page.goto("/library/activity");
  await expect(page.getByRole("heading", { name: "Activity", exact: true })).toBeVisible({ timeout: 20_000 });
  const traceBtn = page.getByRole("button", { name: new RegExp(STATE.jobId!) });
  await expect(traceBtn).toBeVisible({ timeout: 20_000 });
  await traceBtn.click();
  await expect(page).toHaveURL(new RegExp(`/library/activity\\?trace=${STATE.jobId}`));
  await expect(page.getByRole("heading", { name: new RegExp(STATE.jobId!) })).toBeVisible({ timeout: 20_000 });
  // Span tree renders root stage with duration bars/chips.
  await expect(page.locator("body")).toContainText(/save_to_library|http|ingest/);
  await expect(page.getByRole("button", { name: /Copy trace id/i })).toBeVisible();
  await page.screenshot({ path: `${OUT}/activity-write-${test.info().project.name}.png`, fullPage: true });

  // Imports page job row carries a Trace link to the same detail.
  await page.goto("/library/imports");
  await expect(page.getByRole("link", { name: new RegExp(`Trace for job ${STATE.jobId}`) })).toBeVisible({ timeout: 20_000 });
});

test("write: failing item shows error_code + hint; retry re-queues and is idempotent", async ({ page }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  expect(STATE.jobId, "first activity test must run first").toBeTruthy();
  if (page.url() === "about:blank") await page.goto("/library");
  // The fake provider asserts DOIs start with 10.5555/w4save, so a
  // w4fail DOI fails in the worker with a recorded error_code.
  const [code, job] = await api(page, "jobs", {
    request_id: `actfail-${randomBytes(4).toString("hex")}`,
    identifiers: ["10.5555/w4failactivity"],
  });
  expect(code).toBe(202);
  const failed = await completed(page, job.job_id, "failed");
  expect(failed.items[0].status).toBe("failed");
  expect(failed.items[0].error_code).toBeTruthy();
  expect(failed.items[0].retryable).toBe(true);

  await page.goto(`/library/activity?trace=${job.job_id}`);
  await expect(page.locator("body")).toContainText(failed.items[0].error_code, { timeout: 20_000 });
  // Diagnosis hint block (error_code + human hint).
  const hint = page.locator("[aria-label='Diagnosis']");
  await expect(hint).toBeVisible({ timeout: 20_000 });
  // Retry button exists for this job trace.
  const retryBtn = page.getByRole("button", { name: /Retry failed items/i });
  await expect(retryBtn).toBeVisible({ timeout: 20_000 });
  await retryBtn.click();
  await expect(page.locator("body")).toContainText(/Retry queued/i, { timeout: 20_000 });
  // It re-queues (running/queued) and then fails again (provider still fails).
  await completed(page, job.job_id, "failed");
  // Idempotent: a second retry click does not error.
  const again = page.getByRole("button", { name: /Retry failed items/i });
  await expect(again).toBeVisible({ timeout: 20_000 });
  await again.click();
  await expect(page.locator("body")).toContainText(/Retry queued/i, { timeout: 20_000 });
  await page.screenshot({ path: `${OUT}/activity-retry-${test.info().project.name}.png`, fullPage: true });
});

test("offline: Save fallback shows transfer command and creates no job", async ({ page, browser }) => {
  test.skip(SCENARIO !== "offline", "offline scenario only");
  const doi = "10.5555/w4offlineprobe";
  const jobsBefore = countValue("select count(*) from library_jobs");
  // The fallback renders on a ready PDF row; intercept the browser-side
  // download so the row becomes ready without network access.
  const file = await makePdf(browser, `OfflineWave${randomBytes(6).toString("hex")}`);
  await page.route("**/api/pdf?*", (route) =>
    route.fulfill({ contentType: "application/pdf", body: file }));
  try {
    await page.goto(`/pdf?doi=${encodeURIComponent(doi)}`);
    await page.getByRole("button", { name: "Get PDF", exact: true }).click();
    await expect(page.locator("body")).toContainText(/This private library is offline/, { timeout: 20_000 });
  } finally {
    await page.unroute("**/api/pdf?*").catch(() => undefined);
  }
  await expect(page.locator("body")).toContainText(/josc-library transfer/);
  await expect(page.locator("body")).toContainText(doi);
  await expect(page.getByRole("link", { name: /Go to imports/i })).toBeVisible();
  // No Save button job creation path: no POST /jobs happened, count unchanged.
  expect(countValue("select count(*) from library_jobs")).toBe(jobsBefore);
  await page.goto("/library/activity");
  await expect(page.getByRole("heading", { name: "Activity", exact: true })).toBeVisible({ timeout: 20_000 });
  await page.screenshot({ path: `${OUT}/activity-offline-${test.info().project.name}.png`, fullPage: true });
});

test("disabled: activity unavailable in UI and API not served", async ({ page }) => {
  test.skip(SCENARIO !== "disabled", "disabled scenario only");
  await page.goto("/library/activity");
  await expect(page.locator("body")).toContainText(/not available|turned off|unavailable/i, { timeout: 20_000 });
  await page.waitForTimeout(800);
  await expect(page.locator('a[href="/library/activity"]')).toHaveCount(0);
  const [code] = await api(page, "activity");
  expect(code).toBe(404);
});

test("readonly: activity list loads, retry is off", async ({ page }) => {
  test.skip(SCENARIO !== "readonly", "readonly scenario only");
  if (page.url() === "about:blank") await page.goto("/library");
  const [code, list] = await api(page, "activity?limit=5");
  expect(code).toBe(200);
  expect(Array.isArray(list.traces)).toBe(true);
  const [capCode, caps] = await api(page, "capabilities");
  expect(capCode).toBe(200);
  expect(caps.retry).toBe(false);
  await page.goto("/library/activity");
  await expect(page.getByRole("heading", { name: "Activity", exact: true })).toBeVisible({ timeout: 20_000 });
  await expect(page.locator("body")).toContainText(/read-only/i);
  await expect(page.getByRole("button", { name: /Retry failed items/i })).toHaveCount(0);
});

test("cross-origin: activity API refused with 403 from a foreign origin", async ({ page }) => {
  // Runs in every scenario: the guard answers before any data read.
  // A browser page cannot forge Origin, so use the API request context
  // with an explicit foreign Origin header.
  const base = process.env.E2E_BASE_URL ?? "http://127.0.0.1:19554";
  const resp = await page.context().request.get(`${base}/api/library/activity`, {
    headers: { Origin: "https://evil.example" },
  });
  expect(resp.status()).toBe(403);
});
