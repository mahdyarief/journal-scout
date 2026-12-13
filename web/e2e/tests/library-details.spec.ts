// 9B W4 browser tests for paper details: metadata preview/apply,
// citation graph, and the PDF reader (pages, verified evidence, notes).
// Contract: control5525/9b/contract.md (W1 backend, W2 drawer, W3 reader).
// Scenarios: write (full), readonly (403 on mutations, view only),
// disabled (404, no editor), other-root (different token, no leak).
// Fixtures are synthetic and private only. No 9A test is changed here.
import { test, expect, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";

const SCENARIO = process.env.E2E_SCENARIO ?? "write";
const ROOT = process.env.E2E_ROOT ?? "";
const PYTHON = process.env.E2E_PYTHON ?? ".venv/bin/python";
const OUT = process.env.E2E_OUT ?? "test-results";
const JOURNAL = "Journal of Synthetic Hospitals";

function sql(query: string): string {
  expect(ROOT, "E2E_ROOT must be set by run_e2e.sh").not.toBe("");
  return execFileSync(PYTHON, ["-c",
    "import sqlite3,sys;print(sqlite3.connect(sys.argv[1]).execute(sys.argv[2]).fetchall())",
    `${ROOT}/pustaka.db`, query], { encoding: "utf8" }).trim();
}

function countValue(query: string): number {
  const m = sql(query).match(/\d+/);
  expect(m, `count query returned no integer: ${query}`).not.toBeNull();
  return Number(m![0]);
}

async function api(page: Page, path: string, data?: unknown, method?: string): Promise<[number, any]> {
  return page.evaluate(async ([p, d, m]) => {
    const r = await fetch("/api/library/" + p, {
      method: m ?? (d ? "POST" : "GET"),
      headers: { "X-Library-Request": "1", "Content-Type": "application/json" },
      body: d ? JSON.stringify(d) : undefined,
    });
    return [r.status, await r.json().catch(() => ({}))];
  }, [path, data, method] as const);
}

async function findPaper(page: Page): Promise<any> {
  if (!page.url().includes("/api/") && page.url() === "about:blank") await page.goto("/library");
  const token = SCENARIO === "other-root"
    ? "w4otherrootzebra9a" : "w4quokkaFixtureToken";
  const [code, body] = await api(page, "search", { query: token, mode: "bm25" });
  expect(code).toBe(200);
  expect(body.items?.length).toBeGreaterThan(0);
  return body.items[0];
}

// Open the drawer for one exact paper, following the controller's
// passing check.cjs pattern: UI search by a token inside that paper's
// PDF text (default hybrid search does not match edited metadata
// titles), wait for the /search response, then click the exact
// "Details for <title>" button (library.tsx line 401). Never click
// the first Details button on the unfiltered list: title sort puts
// other papers (e.g. the arXiv pending one) first.
async function openDrawer(page: Page, title: string, query: string) {
  await page.goto("/library");
  const search = page.getByLabel("Search my library");
  await expect(search).toBeVisible();
  await search.fill(query);
  const [resp] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith("/api/library/search") && r.request().method() === "POST"),
    search.press("Enter"),
  ]);
  expect(resp.status()).toBe(200);
  const btn = page.getByRole("button", { name: `Details for ${title}`, exact: true });
  await expect(btn, `Details button for "${title}" after PDF-token search "${query}"`)
    .toBeVisible({ timeout: 20_000 });
  await btn.click();
  await expect(page.getByRole("dialog")).toBeVisible();
}

function tokenForScenario(): string {
  return SCENARIO === "other-root" ? "w4otherrootzebra9a" : "w4quokkaFixtureToken";
}

function paperTitle(paper: any, fallbackKey?: string): string {
  const t = paper?.title;
  if (typeof t === "string" && t.trim()) return t;
  return fallbackKey ?? "untitled paper";
}

test.describe.configure({ mode: "serial" });

test("metadata: preview changes nothing, apply updates fields/authors/pending", async ({ page }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  const paper = await findPaper(page);
  const key = paper.key;
  const [gCode, before] = await api(page, `papers/${key}/metadata`);
  expect(gCode).toBe(200);
  expect(before).toMatchObject({ title: expect.any(String), verified: expect.any(Boolean),
    revision: expect.any(String) });
  expect(before.revision).toMatch(/^[0-9a-f]{64}$/);

  const edited = {
    title: `${before.title} (edited)`,
    author: "Second Author",
    year: 2027,
    doi: `10.7777/w4edit${randomBytes(4).toString("hex")}`,
    journal: JOURNAL,
    verified: true,
    revision: before.revision,
  };
  // Preview: apply=false must not change stored data; the reply echoes
  // the normalized proposal with the current revision.
  const [pCode, preview] = await api(page, `papers/${key}/metadata`, { ...edited, apply: false });
  expect(pCode).toBe(200);
  expect(preview.title).toBe(edited.title);
  const [afterPreviewCode, afterPreview] = await api(page, `papers/${key}/metadata`);
  expect(afterPreviewCode).toBe(200);
  expect(afterPreview.title).toBe(before.title);
  expect(sql(`select title from papers where key='${key}'`)).toContain(before.title);
  expect(sql(`select count(*) from papers where doi='${edited.doi}'`)).toBe("[(0,)]");

  // Apply with the matching revision: atomic, fields+authors+pending+bib follow.
  const [aCode, applied] = await api(page, `papers/${key}/metadata`, { ...edited, apply: true });
  expect(aCode).toBe(200);
  expect(applied).toMatchObject({ title: edited.title, author: edited.author,
    year: edited.year, doi: edited.doi, journal: JOURNAL, verified: true });
  expect(applied.revision).not.toBe(before.revision);
  expect(sql(`select title from papers where key='${key}'`)).toContain("(edited)");
  expect(sql(`select name from authors where paper_key='${key}' order by pos`))
    .toContain(edited.author);
  expect(sql(`select metadata_pending from library_ingests where paper_key='${key}'`))
    .not.toContain("(1,)");

  // Stale revision must be rejected and change nothing.
  const [sCode, stale] = await api(page, `papers/${key}/metadata`,
    { ...edited, title: "Stale Title", revision: before.revision, apply: true });
  expect(sCode).toBeGreaterThanOrEqual(400);
  expect(sql(`select title from papers where key='${key}'`)).not.toContain("Stale Title");
  void stale;

  // UI: drawer shows applied values; revision is a SHA-256 hex string
  // shown truncated (8 chars + …) with the full hash only in title.
  // Search must use the PDF-text token (hybrid finds PDF text, not the
  // edited metadata title), then the button named by the new title.
  await openDrawer(page, edited.title, tokenForScenario());
  await expect(page.getByRole("dialog")).toContainText(edited.title);
  await expect(page.getByRole("dialog")).toContainText(edited.author);
  await page.getByRole("button", { name: "Edit metadata", exact: true }).click();
  const revText = await page.locator("section[aria-label='Edit metadata']").innerText();
  expect(revText).not.toContain(applied.revision);
  expect(revText).toMatch(/Revision\s/);
});

test("metadata: DOI conflict and invalid DOI are rejected without change", async ({ page }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  const paper = await findPaper(page);
  const key = paper.key;
  const [code, meta] = await api(page, `papers/${key}/metadata`);
  expect(code).toBe(200);
  const beforeTitle = sql(`select title from papers where key='${key}'`);

  // DOI already used by another paper (the seeded pending paper's neighbour:
  // reuse this paper's own current DOI on a filler is not needed; use a
  // seeded filler DOI that must exist).
  const clash = sql("select doi from papers where doi like '10.9999/w4fill%' limit 1");
  const m = clash.match(/10\.9999[^']+/);
  if (m) {
    const [cCode] = await api(page, `papers/${key}/metadata`,
      { ...meta, doi: m[0], revision: meta.revision, apply: true });
    expect(cCode).toBeGreaterThanOrEqual(400);
    expect(sql(`select title from papers where key='${key}'`)).toBe(beforeTitle);
  }
  const [iCode] = await api(page, `papers/${key}/metadata`,
    { ...meta, doi: "not a doi", revision: meta.revision, apply: true });
  expect(iCode).toBeGreaterThanOrEqual(400);
  expect(sql(`select title from papers where key='${key}'`)).toBe(beforeTitle);
});

test("citations: two-way local graph for the fixture pair", async ({ page }) => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  const paper = await findPaper(page);
  const key = paper.key;
  const [code, body] = await api(page, `papers/${key}/citations`);
  expect(code).toBe(200);
  expect(Array.isArray(body.incoming)).toBe(true);
  expect(Array.isArray(body.outgoing)).toBe(true);
  expect(body.incoming.length + body.outgoing.length).toBeGreaterThan(0);
  for (const item of [...body.incoming, ...body.outgoing]) {
    expect(item).toMatchObject({ key: expect.any(String), title: expect.any(String) });
    expect(typeof item.external).toBe("boolean");
    // Local graph only: every key resolves in this root.
    expect(sql(`select count(*) from papers where key='${item.key}'`)).not.toBe("[(0,)]");
  }

  // UI: Citations button opens the two-way view with both sides
  // (also in readonly: viewing the local graph is not a mutation).
  {
    const token = SCENARIO === "other-root" ? "w4otherrootzebra9a" : "w4quokkaFixtureToken";
    await openDrawer(page, paperTitle(paper, key), tokenForScenario());
    const btn = page.getByRole("button", { name: "Citations", exact: true });
    await expect(btn).toBeVisible();
    await btn.click();
    await expect(page.locator("body")).toContainText(/Cites this paper \(1\)/);
    await expect(page.locator("body")).toContainText(/This paper cites \(1\)/);
  }
});

test("reader: multi-page PDF, verified page text, persistent notes", async ({ page, browser }) => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  const paper = await findPaper(page);
  const key = paper.key;

  // Readonly: never upload (Import is disabled there and waiting for a
  // 202 would hang). Use the seeded main paper for pages/pdf/notes-403
  // and the view-only reader UI instead.
  if (SCENARIO === "readonly") {
    const [pCode, p1] = await api(page, `papers/${key}/pages?page=1`);
    expect(pCode).toBe(200);
    expect(p1.pages).toBeGreaterThanOrEqual(1);
    expect(p1.filename).not.toMatch(/\//);
    const pdf = await page.evaluate(async (k) => {
      const r = await fetch(`/api/library/papers/${k}/pdf`,
        { headers: { "X-Library-Request": "1" } });
      const b = new Uint8Array(await r.arrayBuffer());
      return [r.status, r.headers.get("content-type"), Array.from(b.slice(0, 4))];
    }, key);
    expect(pdf[0]).toBe(200);
    expect(pdf[1]).toContain("pdf");
    expect(Buffer.from(pdf[2]).toString()).toBe("%PDF");
    const [nCode] = await api(page, `papers/${key}/notes`,
      { page: 1, text: "readonly probe", project: "proj9b" });
    expect(nCode).toBe(403);
    const token = "w4quokkaFixtureToken";
    await openDrawer(page, paperTitle(paper, key), tokenForScenario());
    await page.getByRole("button", { name: "Read PDF", exact: true }).click();
    const reader = page.getByLabel("PDF reader");
    await expect(reader).toBeVisible();
    await expect(reader).toContainText(/Read-only: notes cannot be added/);
    await expect(reader.getByLabel("Project")).toHaveCount(0);
    await expect(reader.getByLabel("Note")).toHaveCount(0);
    return;
  }

  // Create a unique multi-page PDF and upload it so the reader serves its
  // own pages (never only the seeded single-page file).
  const tag = randomBytes(4).toString("hex");
  const pdfPage = await browser.newPage();
  let pdf: Buffer;
  try {
    await pdfPage.setContent(
      `<p>Pageone${tag} alpha evidence hospital records clinic study.</p>` +
      `<p style="page-break-after: always;"></p>` +
      `<p>Pagetwo${tag} beta evidence hospital records clinic study.</p>`);
    pdf = Buffer.from(await pdfPage.pdf());
  } finally { await pdfPage.close(); }
  void pdf; // upload path below reuses the library-ui upload flow shape

  // Upload through the imports UI (required button, 201 + 202).
  const statuses: number[] = [];
  page.on("response", (r) => { if (r.url().endsWith("/api/library/uploads")) statuses.push(r.status()); });
  await page.goto("/library/imports");
  await page.locator('input[type="file"][aria-label="Choose PDF files"]')
    .setInputFiles({ name: "reader.pdf", mimeType: "application/pdf", buffer: pdf });
  const [jobResp] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith("/api/library/jobs") && r.request().method() === "POST"),
    page.getByRole("button", { name: "Import 1 file", exact: true }).click(),
  ]);
  expect(jobResp.status()).toBe(202);
  if (SCENARIO === "write") {
    expect(statuses).toContain(201);
  }
  const jobId = (await jobResp.json()).job_id;
  let job: any;
  for (let k = 0; k < 150; k++) {
    const [, v] = await api(page, `jobs/${jobId}`);
    job = v;
    if (!["running", "queued"].includes(job.status)) break;
    await page.waitForTimeout(400);
  }
  expect(job?.status).toBe("done");
  const readerKey = job.items[0].result.paper_key;
  expect(readerKey).toBeTruthy();

  // Pages API: at least 2 pages, page 2 carries page-two evidence.
  const [p1Code, p1] = await api(page, `papers/${readerKey}/pages?page=1`);
  expect(p1Code).toBe(200);
  expect(p1.pages).toBeGreaterThanOrEqual(2);
  expect(p1.text).toContain(`Pageone${tag}`);
  expect(p1.filename).not.toMatch(/\//);
  const [p2Code, p2] = await api(page, `papers/${readerKey}/pages?page=2`);
  expect(p2Code).toBe(200);
  expect(p2.page).toBe(2);
  expect(p2.text).toContain(`Pagetwo${tag}`);
  const [badCode] = await api(page, `papers/${readerKey}/pages?page=9999`);
  expect(badCode).toBeGreaterThanOrEqual(400);

  // PDF bytes endpoint serves a real %PDF (validated hash server-side).
  await page.goto("/library");
  const pdfStatus = await page.evaluate(async (k) => {
    const r = await fetch(`/api/library/papers/${k}/pdf`, { headers: { "X-Library-Request": "1" } });
    const bytes = new Uint8Array(await r.arrayBuffer());
    return [r.status, r.headers.get("content-type"), Array.from(bytes.slice(0, 4))];
  }, readerKey);
  expect(pdfStatus[0]).toBe(200);
  expect(pdfStatus[1]).toContain("pdf");
  expect(Buffer.from(pdfStatus[2]).toString()).toBe("%PDF");

  test.skip(SCENARIO !== "write", "write scenario upload/persist flow only");
  // Note: create, list, survive reload, bad page rejected.
  const [nCode, note] = await api(page, `papers/${readerKey}/notes`,
    { page: 2, text: `Evidence note ${tag}`, project: "proj9b" });
  expect([200, 201]).toContain(nCode);
  expect(note).toMatchObject({ page: 2, project: "proj9b" });
  const [lCode, list] = await api(page, `papers/${readerKey}/notes`);
  expect(lCode).toBe(200);
  expect(list.items.some((i: any) => i.text === `Evidence note ${tag}`)).toBe(true);
  const [badNote] = await api(page, `papers/${readerKey}/notes`,
    { page: 9999, text: "bad page", project: "proj9b" });
  expect(badNote).toBeGreaterThanOrEqual(400);
  await page.reload();
  const [, list2] = await api(page, `papers/${readerKey}/notes`);
  expect(list2.items.some((i: any) => i.text === `Evidence note ${tag}`)).toBe(true);

  // UI (write): Read PDF opens the real W3 reader; page 2 via Next page,
  // note written through Project/Note/Save note survives drawer reopen.
  // The uploaded paper has no metadata title yet, so search by its
  // unique page-one token and open its exact Details button.
  const [detailCode, detail] = await api(page, `papers/${readerKey}`);
  expect(detailCode).toBe(200);
  const uploadedTitle = paperTitle(detail, readerKey);
  await openDrawer(page, uploadedTitle, `Pageone${tag}`);
  await page.getByRole("button", { name: "Read PDF", exact: true }).click();
  const reader = page.getByLabel("PDF reader");
  await expect(reader).toBeVisible();
  await expect(reader).toContainText(`Pageone${tag}`);
  await reader.getByRole("button", { name: "Next page" }).click();
  await expect(reader).toContainText(`Pagetwo${tag}`);
  const noteTag = `UiNote${tag}`;
  await reader.getByLabel("Project").fill("proj9b");
  await reader.getByLabel("Note").fill(noteTag);
  await reader.getByRole("button", { name: "Save note", exact: true }).click();
  await expect(reader).toContainText(noteTag);
  await page.keyboard.press("Escape");
  await openDrawer(page, uploadedTitle, `Pageone${tag}`);
  await page.getByRole("button", { name: "Read PDF", exact: true }).click();
  const reader2 = page.getByLabel("PDF reader");
  await expect(reader2).toContainText(`Pageone${tag}`);
  await reader2.getByRole("button", { name: "Next page" }).click();
  await expect(reader2).toContainText(noteTag);
  expect(countValue(`select count(*) from papers where key='${readerKey}'`)).toBe(1);
});

test("readonly: metadata apply and note save are 403, drawer stays view-only", async ({ page }) => {
  test.skip(SCENARIO !== "readonly", "readonly scenario only");
  const paper = await findPaper(page);
  const key = paper.key;
  const [code, meta] = await api(page, `papers/${key}/metadata`);
  expect(code).toBe(200);
  const [aCode] = await api(page, `papers/${key}/metadata`,
    { ...meta, title: "Nope", revision: meta.revision, apply: true });
  expect(aCode).toBe(403);
  await openDrawer(page, paperTitle(paper, key), tokenForScenario());
  // W2 drawer keeps Edit metadata visible in readonly; the form is
  // disabled and Apply is off (preview still works server-side via API
  // preview=403 check above is for apply=true only as _guard_mutation).
  const editBtn = page.getByRole("button", { name: "Edit metadata", exact: true });
  await expect(editBtn).toBeVisible();
  await editBtn.click();
  await expect(page.getByLabel("Title")).toBeDisabled();
  await expect(page.getByRole("button", { name: "Apply metadata", exact: true })).toBeDisabled();
  await expect(page.locator("body")).toContainText(/Read only/);
  // Reader in readonly: PDF+evidence visible, no note form.
  await page.getByRole("button", { name: "Read PDF", exact: true }).click();
  const reader = page.getByLabel("PDF reader");
  await expect(reader).toBeVisible();
  await expect(reader).toContainText(/Read-only: notes cannot be added/);
  await expect(reader.getByLabel("Project")).toHaveCount(0);
});

test("disabled: detail endpoints 404 and no editor or library link", async ({ page }) => {
  test.skip(SCENARIO !== "disabled", "disabled scenario only");
  await page.goto("/library");
  await page.waitForTimeout(800);
  await expect(page.locator('a[href="/library"]')).toHaveCount(0);
  await page.goto("/");
  const [mCode] = await api(page, "papers/whatever/metadata");
  expect(mCode).toBe(404);
});

test("other-root: this root shows its own token only, never the seed root token", async ({ page }) => {
  test.skip(SCENARIO !== "other-root", "other-root scenario only");
  const paper = await findPaper(page);
  expect(paper.key).toBeTruthy();
  await openDrawer(page, paperTitle(paper, paper.key), tokenForScenario());
  await expect(page.locator("body")).toContainText(/OTHERROOT|w4otherrootzebra9a/);
  await expect(page.locator("body")).not.toContainText("w4quokkaFixtureToken");
  const [code, meta] = await api(page, `papers/${paper.key}/metadata`);
  expect(code).toBe(200);
  expect(JSON.stringify(meta)).not.toContain("w4quokkaFixtureToken");
});

test("drawer buttons are keyboard reachable and there is no horizontal overflow", async ({ page }) => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  const paper = await findPaper(page);
  await openDrawer(page, paperTitle(paper, paper.key), tokenForScenario());
  for (const name of ["Edit metadata", "Citations", "Read PDF"]) {
    const btn = page.getByRole("button", { name, exact: true });
    await expect(btn).toBeVisible();
    await btn.focus();
    await expect(btn).toBeFocused();
  }
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await page.screenshot({ path: `${OUT}/details-${test.info().project.name}.png`, fullPage: true });
});

test("privacy: detail, pages and notes calls never leave the private API", async ({ page }) => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  const seen: string[] = [];
  page.on("request", (r) => seen.push(r.url()));
  const paper = await findPaper(page);
  await api(page, `papers/${paper.key}/metadata`);
  await api(page, `papers/${paper.key}/citations`);
  await api(page, `papers/${paper.key}/pages?page=1`);
  await api(page, `papers/${paper.key}/notes`);
  const external = seen.filter((u) => /^https?:\/\//.test(u) &&
    !u.includes("127.0.0.1") && !u.includes("localhost"));
  expect(external, `external requests: ${external.join(",")}`).toEqual([]);
});
