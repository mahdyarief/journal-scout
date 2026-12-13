// Wave 10 W4 browser tests for the unified research workflow:
// search -> Save (fake DOI provider) -> ingestion -> metadata validation
// -> research project -> screening -> quote verification -> included
// matrix (json/md/bib + download) -> candidates -> isolation.
// Contract: control5525/10/contract.md + ui.md (W2 labels) + candidates.md
// (W3). Labels below are the real ones in libraryProjects.tsx,
// LibraryPaperDrawer.tsx, MetadataEditor.tsx and LibraryCandidates.tsx.
// Scenarios: write (full), readonly (view + verify only), disabled (404),
// other-root (different token, no leak). Synthetic fixtures only.
import { test, expect, type Page, type Browser } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";

const SCENARIO = process.env.E2E_SCENARIO ?? "write";
const ROOT = process.env.E2E_ROOT ?? "";
const PYTHON = process.env.E2E_PYTHON ?? ".venv/bin/python";
const OUT = process.env.E2E_OUT ?? "test-results";
const PROVIDER_PDF = process.env.W4_FAKE_PROVIDER_PDF ?? "";
const TAG = `wave10${randomBytes(4).toString("hex")}`;
const STATE: { project?: string; key?: string; title?: string } = {};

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

function tokenForScenario(): string {
  return SCENARIO === "other-root" ? "w4otherrootzebra9a" : "w4quokkaFixtureToken";
}

async function findPaper(page: Page): Promise<any> {
  if (page.url() === "about:blank") await page.goto("/library");
  const [code, body] = await api(page, "search",
    { query: tokenForScenario(), mode: "bm25" });
  expect(code).toBe(200);
  expect(body.items?.length).toBeGreaterThan(0);
  return body.items[0];
}

// Basecoat Select: trigger is a combobox button; options are role=option
// divs (same interaction the controller check.cjs proved at 1350/390).
async function choose(page: Page, label: string, option: string | RegExp, scope: Page | any = page) {
  await scope.getByRole("combobox", { name: label, exact: true }).click();
  await page.getByRole("option", { name: option, exact: true }).click();
}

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
  await expect(btn, `Details button for "${title}"`).toBeVisible({ timeout: 20_000 });
  await btn.click();
  await expect(page.getByRole("dialog")).toBeVisible();
}

// Same long-page shape as library-ui.spec.ts makePdf. The old pre10
// review state came from a shared title_norm, not from a one-line PDF.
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

// The projects page defaults to the first project after (re)load; it
// does not have to reselect the newest one. Select TAG explicitly and
// keep the strict member/screening checks below.
async function selectTagProject(page: Page, count: number) {
  const label = `${TAG} (${count})`;
  const combo = page.getByRole("combobox", { name: "Project", exact: true });
  await expect(combo).toBeVisible({ timeout: 20_000 });
  if (!(await combo.innerText()).includes(label)) {
    await choose(page, "Project", label);
  }
  await expect(page.getByRole("heading", {
    name: new RegExp(`Members — ${TAG}`),
  })).toBeVisible({ timeout: 20_000 });
}

async function projectItems(page: Page, project: string): Promise<any[]> {
  const [code, body] = await api(page, `projects?project=${encodeURIComponent(project)}`);
  expect(code).toBe(200);
  return body.items;
}

test.describe.configure({ mode: "serial" });

test("Save DOI via fake provider ingests automatically and is searchable (write)", async ({ page, browser }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  const base = countValue("select count(*) from papers");
  // Unique per run and viewport, distinct from the library-ui Save DOI.
  const doi = `10.5555/w4savewave10${randomBytes(6).toString("hex")}`;
  const token = `SaveWave10${TAG}${randomBytes(4).toString("hex")}`;
  const file = await makePdf(browser, token);
  const sha = createHash("sha256").update(file).digest("hex");
  expect(PROVIDER_PDF, "W4_FAKE_PROVIDER_PDF must be set by run_e2e.sh").not.toBe("");
  writeFileSync(PROVIDER_PDF, file);
  expect(readFileSync(PROVIDER_PDF).equals(file)).toBe(true);

  let pdfFetches = 0;
  await page.route("**/api/pdf?*", (route) => {
    pdfFetches += 1;
    return route.fulfill({ contentType: "application/pdf", body: file });
  });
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
    await expect(page.locator("body")).toContainText(/Saved to library queue/);
    const job = await completed(page, (await res.json()).job_id, "done");
    expect(job.items[0].result.pdf_sha256).toBe(sha);
    // Must be ready (indexed). A title_norm conflict would leave the paper
    // in review with no chunks, and the unique token could not be found.
    expect(job.items[0].result.status).toBe("ready");
    expect(pdfFetches).toBe(1);
  } finally {
    await page.unroute("**/api/pdf?*").catch(() => undefined);
  }
  expect(sql("select count(*) from papers")).toBe(`[(${base + 1},)]`);
  const [code, hits] = await api(page, "search", { query: token, mode: "bm25" });
  expect(code).toBe(200);
  expect(hits.items.some((i: any) => i.doi === doi)).toBe(true);
});

test("projects UI: create, drawer add, screening persists across reload (write)", async ({ page }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  const paper = await findPaper(page);
  STATE.key = paper.key;
  STATE.title = typeof paper.title === "string" && paper.title.trim()
    ? paper.title : paper.key;
  STATE.project = TAG;

  // 1) From My Library, the Research projects link opens the projects page.
  await page.goto("/library");
  await page.getByRole("link", { name: "Research projects", exact: true }).click();
  await expect(page).toHaveURL(/\/library\/projects$/);
  await expect(page.getByRole("heading", { name: "Research projects", exact: true })).toBeVisible();

  // Create the project. W2 makes the new project auto-selected, so
  // keep the strict (0) check here, right after create. Only after
  // navigation/reload (below) must TAG be reselected explicitly,
  // because the page then defaults to the first project.
  await page.getByLabel("New project name", { exact: true }).fill(STATE.project);
  await page.getByRole("button", { name: "Create project", exact: true }).click();
  await expect(page.locator("body")).toContainText(`Project “${STATE.project}” created.`);
  await expect(page.getByRole("combobox", { name: "Project", exact: true }))
    .toContainText(`${STATE.project} (0)`);

  // 3) Add the seeded paper from its drawer panel.
  await openDrawer(page, STATE.title, tokenForScenario());
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Add to project", exact: true }).click();
  await expect(dialog).toContainText("Add to a research project");
  await choose(page, "Project to add this paper to",
    new RegExp(`^${STATE.project} \\(0\\)$`), dialog);
  await dialog.getByRole("button", { name: "Add paper", exact: true }).click();
  await expect(dialog).toContainText(`Added to project “${STATE.project}”.`);
  await dialog.getByLabel("Close details").click();

  // Member shows on the projects page with default screening values.
  await page.goto("/library/projects");
  await selectTagProject(page, 1);
  await expect(page.locator("body")).toContainText("Reading: unread · Decision: pending");

  // 4) Change reading status + screening decision; survives reload.
  await choose(page, `Reading status for ${STATE.title}`, "Read");
  await expect(page.locator("body")).toContainText("Reading: read · Decision: pending",
    { timeout: 20_000 });
  await choose(page, `Screening decision for ${STATE.title}`, "Included");
  await expect(page.locator("body")).toContainText("Reading: read · Decision: included",
    { timeout: 20_000 });
  await page.reload();
  await selectTagProject(page, 1);
  await expect(page.locator("body")).toContainText("Reading: read · Decision: included",
    { timeout: 20_000 });
  const items = await projectItems(page, STATE.project);
  expect(items.map((i) => i.key)).toEqual([STATE.key]);
  expect(items[0]).toMatchObject({ status: "read", decision: "included" });
});

test("metadata validation, quote verify, matrix json/md/bib + download, remove (write)", async ({ page }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  expect(STATE.project && STATE.key && STATE.title, "project test must run first").toBeTruthy();
  const project = STATE.project!;
  const key = STATE.key!;
  const title = STATE.title!;

  // Full write runs after 9B in the same root, so the seeded paper may
  // already be verified=true. Set it explicitly to verified=false with
  // the current revision (fixture only), then the UI preview/apply
  // checks below measure the real false -> true transition.
  if (page.url() === "about:blank") await page.goto("/library");
  const [gCode, current] = await api(page, `papers/${key}/metadata`);
  expect(gCode).toBe(200);
  expect(current.revision).toMatch(/^[0-9a-f]{64}$/);
  // Explicit managed fields only, as in library-details.spec.ts; do not
  // spread other GET properties into the POST body.
  const [sCode] = await api(page, `papers/${key}/metadata`, {
    title: current.title,
    author: current.author,
    year: current.year,
    doi: current.doi,
    journal: current.journal,
    verified: false,
    revision: current.revision,
    apply: true,
  });
  expect(sCode).toBe(200);
  const [setupCode, setup] = await api(page, `papers/${key}/metadata`);
  expect(setupCode).toBe(200);
  expect(setup.verified).toBe(false);

  // Metadata validation in the drawer: preview writes nothing, apply verifies.
  await openDrawer(page, title, tokenForScenario());
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Edit metadata", exact: true }).click();
  const editor = dialog.locator("section[aria-label='Edit metadata']");
  await expect(editor).toBeVisible();
  await editor.getByLabel("Verified", { exact: true }).check();
  await editor.getByRole("button", { name: "Preview changes", exact: true }).click();
  await expect(editor).toContainText("Preview (not saved)");
  const [beforeCode, beforeApply] = await api(page, `papers/${key}/metadata`);
  expect(beforeCode).toBe(200);
  expect(beforeApply.verified).toBe(false);
  await editor.getByRole("button", { name: "Apply metadata", exact: true }).click();
  await expect(editor).toContainText(/Metadata applied\./);
  const [afterCode, afterApply] = await api(page, `papers/${key}/metadata`);
  expect(afterCode).toBe(200);
  expect(afterApply.verified).toBe(true);
  await dialog.getByLabel("Close details").click();

  // Projects page: quote verification (correct page-bound, then wrong).
  await page.goto("/library/projects");
  await selectTagProject(page, 1);
  await page.getByRole("button", { name: `Use ${title} for quote check`, exact: true }).click();
  await page.getByLabel("Quote to verify", { exact: true })
    .fill("hospital records improved fraud detection");
  await page.getByLabel("Page number (optional)", { exact: true }).fill("1");
  await page.getByRole("button", { name: "Verify quote", exact: true }).click();
  await expect(page.locator("body")).toContainText("Quote found on page 1.", { timeout: 20_000 });
  await page.getByLabel("Quote to verify", { exact: true }).fill("a quote that never appears");
  await page.getByRole("button", { name: "Verify quote", exact: true }).click();
  await expect(page.locator("body"))
    .toContainText("Quote not found on the verified pages. Nothing was changed.");

  // Matrix JSON: rows + content, download identical, no local path leak.
  await choose(page, "Matrix format", "JSON");
  await page.getByRole("button", { name: "Build matrix", exact: true }).click();
  const matrixPre = page.getByLabel("Matrix content", { exact: true });
  await expect(matrixPre).toBeVisible({ timeout: 20_000 });
  const jsonText = await matrixPre.innerText();
  const rows = JSON.parse(jsonText);
  expect(rows[0].paper_key).toBe(key);
  expect(jsonText).not.toContain(ROOT);
  expect(jsonText).not.toContain("paper/doc");
  const [dlJson] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download", exact: true }).click(),
  ]);
  expect(readFileSync(await dlJson.path(), "utf8")).toContain(key);

  // Matrix Markdown: litmatrix notice is present.
  await choose(page, "Matrix format", "Markdown");
  await page.getByRole("button", { name: "Build matrix", exact: true }).click();
  await expect(matrixPre).toContainText("Kutipan dipilih otomatis", { timeout: 20_000 });

  // Matrix BibTeX now works because the paper was verified above.
  await choose(page, "Matrix format", "BibTeX");
  await page.getByRole("button", { name: "Build matrix", exact: true }).click();
  await expect(matrixPre).toContainText("@", { timeout: 20_000 });
  expect(await matrixPre.innerText()).toContain(key);
  const [dlBib] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download", exact: true }).click(),
  ]);
  const bibText = readFileSync(await dlBib.path(), "utf8");
  expect(bibText).toContain("@");
  expect(bibText).not.toContain(ROOT);

  // 5) Remove empties the project; the paper stays in the library.
  await page.getByRole("button", { name: `Remove ${title} from project`, exact: true }).click();
  await expect(page.locator("body"))
    .toContainText("The paper stays in your library.", { timeout: 20_000 });
  await expect(page.locator("body")).toContainText("This project has no papers yet.");
  expect(await projectItems(page, project)).toEqual([]);
  const [code, hits] = await api(page, "search", { query: tokenForScenario(), mode: "bm25" });
  expect(code).toBe(200);
  expect(hits.items.some((i: any) => i.key === key)).toBe(true);

  // 10) No horizontal overflow at this viewport (390px project included).
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await page.screenshot({ path: `${OUT}/workflow-${test.info().project.name}.png`, fullPage: true });
});

test("candidates UI: owned vs not-owned, approval gate, no silent acquire (write)", async ({ page }) => {
  test.skip(SCENARIO !== "write", "write scenario only");
  await page.goto("/library/projects");
  await expect(page.getByRole("heading", { name: "Candidates", exact: true }))
    .toBeVisible({ timeout: 20_000 });

  // Owned DOI from the paper found at runtime. 9B already changed the
  // seeded main paper DOI, so never hard-code 10.9999/w4fixture1 here.
  // Titles/DOIs are unique per run and viewport; locators stay unique.
  const ownedPaper = await findPaper(page);
  const [ownedMetaCode, ownedMeta] = await api(page, `papers/${ownedPaper.key}/metadata`);
  expect(ownedMetaCode).toBe(200);
  const ownedDoi: string = typeof ownedMeta.doi === "string" && ownedMeta.doi.trim()
    ? ownedMeta.doi : ownedPaper.doi;
  expect(ownedDoi, "owned paper must have a DOI").toBeTruthy();
  // Unique per viewport and run: TAG is module-scope and shared by all
  // three viewport workers in one process, so the candidate titles must
  // not repeat the old shared width text.
  const viewportTag = `${test.info().project.name}-${randomBytes(4).toString("hex")}`;
  const ownedTitle = `Owned seeded study ${viewportTag}`;
  await page.getByLabel("Title", { exact: true }).fill(ownedTitle);
  await page.getByLabel("DOI", { exact: true }).fill(ownedDoi);
  await page.getByRole("button", { name: "Add candidate", exact: true }).click();
  const ownedLi = page.locator("li", { hasText: ownedTitle });
  await expect(ownedLi).toContainText("Owned", { timeout: 20_000 });
  await expect(ownedLi.getByRole("button", { name: "Acquire", exact: true })).toHaveCount(0);

  // New candidate: Not owned, pending, Acquire hidden until approval.
  const newTitle = `Wave10 new candidate ${TAG} ${viewportTag}`;
  await page.getByLabel("Title", { exact: true }).fill(newTitle);
  await page.getByLabel("DOI", { exact: true }).fill(`10.9999/${TAG}cand`);
  await page.getByRole("button", { name: "Add candidate", exact: true }).click();
  const newLi = page.locator("li", { hasText: newTitle });
  await expect(newLi).toContainText("Not owned", { timeout: 20_000 });
  await expect(newLi).toContainText("decision: pending");
  await expect(newLi.getByRole("button", { name: "Acquire", exact: true })).toHaveCount(0);

  // API gate: acquire before approval is 409 and downloads nothing.
  const [listCode, list] = await api(page, "candidates");
  expect(listCode).toBe(200);
  const pending = list.items.find((i: any) => i.title === newTitle);
  expect(pending).toBeTruthy();
  const pdfsBefore = countValue("select count(*) from papers");
  const [acqCode] = await api(page, "candidates", { action: "acquire", id: pending.id });
  expect(acqCode).toBe(409);
  expect(countValue("select count(*) from papers")).toBe(pdfsBefore);

  // Approve through the UI; decision persists in the real W3 tables.
  await newLi.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(newLi).toContainText("decision: approved", { timeout: 20_000 });
  expect(sql(`select decision from candidates where id='${pending.id}'`, "research.db"))
    .toContain("approved");
  expect(sql("select count(*) from candidate_sources where candidate_id="
    + `'${pending.id}'`, "research.db")).not.toBe("[(0,)]");
});

test("projects API error shows readable text and other pages still work", async ({ page }) => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  await page.route("**/api/library/projects*", (route) =>
    route.fulfill({ status: 500, contentType: "application/json",
      body: JSON.stringify({ code: "boom", error: "fixture failure" }) }));
  try {
    await page.goto("/library/projects");
    await expect(page.locator("body")).toContainText(/Could not load projects/i,
      { timeout: 20_000 });
  } finally {
    await page.unrouteAll({ behavior: "wait" }).catch(() => undefined);
  }
  await page.goto("/library");
  await expect(page.getByLabel("Search my library")).toBeVisible({ timeout: 20_000 });
});

test("readonly: create/add/mark/remove off, verify allowed, candidates view-only", async ({ page }) => {
  test.skip(SCENARIO !== "readonly", "readonly scenario only");
  await page.goto("/library/projects");
  await expect(page.getByRole("heading", { name: "Research projects", exact: true }))
    .toBeVisible({ timeout: 20_000 });
  await expect(page.locator("body")).toContainText(/Read only/i);
  await expect(page.getByLabel("New project name", { exact: true })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Create project", exact: true })).toBeDisabled();
  // Candidate mutation form is hidden in readonly; the list still loads.
  await expect(page.getByRole("heading", { name: "Candidates", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Add candidate", exact: true })).toHaveCount(0);
  await expect(page.locator("body")).toContainText("Read-only: decisions are disabled.");

  const paper = await findPaper(page);
  const [vCode, verified] = await api(page, "projects/verify",
    { key: paper.key, quote: "hospital records improved fraud detection", page: 1 });
  // The seeded body text may be stored verbatim; verify must never 403.
  expect(vCode).toBe(200);
  expect(typeof verified.matched).toBe("boolean");
  const [cCode] = await api(page, "projects", { action: "create", project: "readonlynope" });
  expect(cCode).toBe(403);
  const [candCode] = await api(page, "candidates",
    { action: "add", source_kind: "manual", items: [{ doi: "10.9999/readonlynope1" }] });
  expect(candCode).toBe(403);
});

test("disabled: projects page is unavailable and APIs are 404", async ({ page }) => {
  test.skip(SCENARIO !== "disabled", "disabled scenario only");
  await page.goto("/library");
  await page.waitForTimeout(800);
  await expect(page.locator('a[href="/library/projects"]')).toHaveCount(0);
  await page.goto("/library/projects");
  await expect(page.locator("body")).toContainText(/turned off|unavailable/i, { timeout: 20_000 });
  await expect(page.getByLabel("New project name", { exact: true })).toHaveCount(0);
  const [lCode] = await api(page, "projects");
  expect(lCode).toBe(404);
});

test("other-root: this root shows its own projects state, never the seed root", async ({ page }) => {
  test.skip(SCENARIO !== "other-root", "other-root scenario only");
  const paper = await findPaper(page);
  expect(paper.key).toBeTruthy();
  await page.goto("/library/projects");
  await expect(page.getByRole("heading", { name: "Research projects", exact: true }))
    .toBeVisible({ timeout: 20_000 });
  await expect(page.locator("body")).not.toContainText("w4quokkaFixtureToken");
  const [code, body] = await api(page, "projects");
  expect(code).toBe(200);
  expect(JSON.stringify(body)).not.toContain("w4quokkaFixtureToken");
});

test("privacy: workflow calls never leave the private API", async ({ page }) => {
  test.skip(SCENARIO === "disabled", "library disabled in this scenario");
  const seen: string[] = [];
  page.on("request", (r) => seen.push(r.url()));
  await page.goto("/library/projects");
  await page.waitForTimeout(1200);
  const external = seen.filter((u) => /^https?:\/\//.test(u) &&
    !u.includes("127.0.0.1") && !u.includes("localhost"));
  expect(external, `external requests: ${external.join(",")}`).toEqual([]);
});
