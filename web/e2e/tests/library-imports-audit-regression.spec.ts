// Audit regression (wave 9A, cd60411): two different PDFs with the same
// file name must not collide on request_id (HTTP 409), and a queued job
// must render counts, search-index state and time from the backend DTO.
// These tests use strict requests and no optional fallback clicks.
import { expect, test } from "@playwright/test";

const CREATED = 1735689600; // 2025-01-01T00:00:00Z
let sequence = 0;

async function pdfBuffer(marker: string): Promise<Buffer> {
  const token = `${marker}-${Date.now()}-${sequence++}`;
  const content = `BT /F1 12 Tf 72 720 Td (${token}) Tj ET`;
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
    `<< /Length ${content.length} >>\nstream\n${content}\nendstream`,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  let pdf = "%PDF-1.4\n";
  const offsets: number[] = [];
  objects.forEach((body, index) => {
    offsets[index] = Buffer.byteLength(pdf);
    pdf += `${index + 1} 0 obj\n${body}\nendobj\n`;
  });
  const xref = Buffer.byteLength(pdf);
  pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const offset of offsets) pdf += `${String(offset).padStart(10, "0")} 00000 n \n`;
  pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(pdf, "utf8");
}

test.beforeEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" }).catch(() => undefined);
  await page.route("**/api/library/capabilities", async (route) => {
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ enabled: true, writable: true, max_pdf_bytes: 104857600, max_identifiers: 20 }),
    });
  });
});

test("two different PDFs with the same name get different request ids", async ({ page }) => {
  const requestIds: string[] = [];
  let uploads = 0;
  await page.route("**/api/library/uploads", async (route) => {
    uploads += 1;
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ upload_id: `upload-${uploads}`, alias: "good.pdf", duplicate: false, expires_at: "2099-01-01T00:00:00Z" }),
    });
  });
  await page.route("**/api/library/jobs**", async (route) => {
    if (route.request().method() !== "POST") {
      await route.fulfill({ contentType: "application/json", body: JSON.stringify({ items: [], total: 0, page: 1, page_size: 25 }) });
      return;
    }
    const body = route.request().postDataJSON() as { request_id?: string };
    requestIds.push(String(body.request_id ?? ""));
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({ job_id: `job-${requestIds.length}`, status: "queued", counts: { queued: 1 }, created: CREATED }),
    });
  });
  await page.route("**/api/library/jobs/*", async (route) => {
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        job_id: "job-1",
        status: "queued",
        counts: { queued: 1 },
        created: CREATED,
        items: [{ ordinal: 0, status: "queued", attempts: 0, result: null, error: null }],
        dense_index: "missing",
      }),
    });
  });

  await page.goto("/library/imports");
  await expect(page.locator('input[type="file"][aria-label="Choose PDF files"]')).toBeVisible();

  for (let run = 0; run < 2; run += 1) {
    const file = page.locator('input[type="file"][aria-label="Choose PDF files"]');
    await file.setInputFiles({ name: "good.pdf", mimeType: "application/pdf", buffer: await pdfBuffer(`audit409-${run}`) });
    await expect(page.getByRole("button", { name: /Import 1 file/ })).toBeVisible();
    await page.getByRole("button", { name: /Import 1 file/ }).click();
    await expect.poll(() => requestIds.length).toBe(run + 1);
  }

  expect(requestIds).toHaveLength(2);
  expect(requestIds[0]).not.toBe(requestIds[1]);
  expect(requestIds[0].startsWith("w3-")).toBe(true);
});

test("queued job shows status counts, search index text and formatted time", async ({ page }) => {
  await page.route("**/api/library/jobs**", async (route) => {
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        items: [{
          job_id: "audit-job",
          status: "queued",
          counts: { queued: 1 },
          created: CREATED,
        }],
        total: 1,
        page: 1,
        page_size: 25,
      }),
    });
  });
  await page.route("**/api/library/jobs/audit-job", async (route) => {
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({
        job_id: "audit-job",
        status: "queued",
        counts: { queued: 1 },
        created: CREATED,
        items: [{ ordinal: 0, status: "queued", attempts: 0, result: null, error: null }],
        dense_index: "missing",
      }),
    });
  });

  await page.goto("/library/imports");
  await expect(page.locator("body")).toContainText("1 item");
  await expect(page.locator("body")).not.toContainText("0 items");
  await expect(page.getByRole("button", { name: /Open job audit-job/ })).toBeVisible({ timeout: 15000 });
  await page.getByRole("button", { name: /Open job audit-job/ }).click();
  await expect(page.locator("body")).toContainText(/Search index not ready/);
  await expect(page.locator("body")).not.toContainText("Search index: undefined");
  await expect(page.locator("body")).toContainText(new Date(CREATED * 1000).getFullYear().toString());
  await expect(page.locator("body")).not.toContainText(String(CREATED));
});

test("failed job create replays same request_id and upload_ids without re-uploading", async ({ page }) => {
  let uploads = 0;
  const jobCreates: Array<{ request_id?: string; upload_ids?: string[] }> = [];
  let failFirstCreate = true;
  const jobBody = (id: string) => ({
    job_id: id, status: "queued", counts: { queued: 1 }, created: CREATED,
    items: [{ ordinal: 0, status: "queued", attempts: 0, result: null, error: null }],
    dense_index: "missing",
  });
  await page.route("**/api/library/uploads", async (route) => {
    uploads += 1;
    await route.fulfill({ contentType: "application/json", body: JSON.stringify({ upload_id: `upload-replay`, alias: "good.pdf", duplicate: false, expires_at: "2099-01-01T00:00:00Z" }) });
  });
  await page.route("**/api/library/jobs**", async (route) => {
    if (route.request().method() !== "POST") {
      await route.fulfill({ contentType: "application/json", body: JSON.stringify({ items: [], total: 0, page: 1, page_size: 25 }) });
      return;
    }
    const body = route.request().postDataJSON() as { request_id?: string; upload_ids?: string[] };
    jobCreates.push(body);
    if (failFirstCreate) {
      failFirstCreate = false;
      await route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ code: "boom", error: "boom" }) });
      return;
    }
    await route.fulfill({ status: 202, contentType: "application/json", body: JSON.stringify(jobBody("job-replay")) });
  });
  await page.route("**/api/library/jobs/*", async (route) => {
    await route.fulfill({ contentType: "application/json", body: JSON.stringify(jobBody("job-replay")) });
  });

  await page.goto("/library/imports");
  await page.locator('input[type="file"][aria-label="Choose PDF files"]').setInputFiles({ name: "good.pdf", mimeType: "application/pdf", buffer: await pdfBuffer("replay") });
  await page.getByRole("button", { name: /Import 1 file/ }).click();
  await expect.poll(() => jobCreates.length).toBe(1);
  await expect(page.locator("body")).toContainText(/without re-uploading/);
  await page.getByRole("button", { name: /Import 1 file/ }).click();
  await expect.poll(() => jobCreates.length).toBe(2);
  expect(uploads).toBe(1);
  expect(jobCreates[0].request_id).toBe(jobCreates[1].request_id);
  expect(jobCreates[0].request_id).toMatch(/^w3-/);
  expect(jobCreates[1].upload_ids).toEqual(jobCreates[0].upload_ids);
  expect(jobCreates[1].upload_ids).toEqual(["upload-replay"]);
});

test("job polling recovers after a temporary failure without creating another job", async ({ page }) => {
  const job = { job_id: "retry-probe", status: "queued", counts: { queued: 1 }, created: CREATED };
  let reads = 0;
  let writes = 0;
  await page.route("**/api/library/jobs**", async (route) => {
    if (route.request().method() !== "GET") writes++;
    if (route.request().url().endsWith("/retry-probe")) {
      reads++;
      if (reads === 2) {
        await route.fulfill({ status: 503, json: { error: "Temporary outage" } });
        return;
      }
      const result = reads > 2 ? { ...job, status: "done", counts: { done: 1 } } : job;
      await route.fulfill({ json: { ...result, items: [], dense_index: "missing" } });
      return;
    }
    await route.fulfill({ json: { items: [job], page: 1, page_size: 25, total: 1 } });
  });
  await page.goto("/library/imports");
  await page.getByRole("button", { name: "Open job retry-probe" }).click();
  await expect.poll(() => reads).toBe(3);
  await expect(page.getByText("Processing…", { exact: false })).toHaveCount(0);
  expect(writes).toBe(0);
});

test("polling stops after three failures and can be resumed explicitly", async ({ page }) => {
  const job = { job_id: "paused", status: "queued", counts: { queued: 1 }, created: CREATED };
  let reads = 0;
  await page.route("**/api/library/jobs**", async (route) => {
    if (!route.request().url().endsWith("/paused")) {
      await route.fulfill({ json: { items: [job], page: 1, page_size: 25, total: 1 } });
      return;
    }
    reads++;
    if (reads >= 2 && reads <= 4) {
      await route.fulfill({ status: 503, json: { error: "Temporarily offline" } });
      return;
    }
    await route.fulfill({ json: { ...job, items: [], status: reads === 1 ? "queued" : "done" } });
  });
  await page.goto("/library/imports");
  await page.getByRole("button", { name: "Open job paused" }).click();
  await expect(page.getByText("Status updates paused.")).toBeVisible({ timeout: 30000 });
  expect(reads).toBe(4);
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.getByText(/Job finished\./)).toBeVisible();
  expect(reads).toBe(5);
  await expect(page.getByText(/Status updates stopped for job/)).toHaveCount(0);
});
