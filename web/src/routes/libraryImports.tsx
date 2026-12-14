import { useEffect, useRef, useState } from "react";
import { Link } from "@tanstack/react-router";
import {
  Alert,
  Button,
  Card,
  Chip,
  PageHeader,
  Spinner,
  Textarea,
  cn,
} from "../components/ui";
import {
  MAX_ITEMS_PER_JOB,
  UPLOAD_CONCURRENCY,
  cancelJob,
  chunk,
  classifyFiles,
  createJob,
  denseIndexText,
  formatBytes,
  formatJobTime,
  getJob,
  getLibraryCapabilities,
  isTerminalJob,
  batchFingerprint,
  itemMetadataPending,
  itemNeedsOcr,
  jobCount,
  jobIsDuplicate,
  jobTotalCount,
  isJobPollCancelled,
  JobPollError,
  libraryChanged,
  listJobs,
  newImportRequestId,
  parseIdentifierList,
  requestIdsFor,
  pollJob,
  retryLibraryJob,
  uploadPdf,
  type LibraryCapabilities,
  type LibraryJob,
  type StagedFile,
} from "../lib/libraryJobs";

type UploadRow = {
  staged: StagedFile;
  state: "queued" | "uploading" | "uploaded" | "failed";
  progress: number;
  uploadId?: string;
  alias?: string;
  duplicate?: boolean;
  error?: string;
  jobCreated?: boolean;
  jobId?: string;
};

const folderSupported =
  typeof HTMLInputElement !== "undefined" && "webkitdirectory" in HTMLInputElement.prototype;

function countsLine(job: LibraryJob): string {
  const c = job.counts ?? {};
  const total = jobTotalCount(job);
  const parts: string[] = [`${total} item${total === 1 ? "" : "s"}`];
  const queued = jobCount(job, "queued");
  const running = jobCount(job, "running");
  const done = jobCount(job, "done");
  const failed = jobCount(job, "failed");
  const cancelled = jobCount(job, "cancelled");
  if (queued) parts.push(`${queued} queued`);
  if (running) parts.push(`${running} running`);
  if (done) parts.push(`${done} done`);
  if (failed) parts.push(`${failed} failed`);
  if (cancelled) parts.push(`${cancelled} cancelled`);
  // Older servers sent succeeded/total instead of per-status counts.
  const legacy = c as Record<string, unknown>;
  if (!queued && !running && !done && typeof legacy.succeeded === "number" && legacy.succeeded) {
    parts.push(`${legacy.succeeded} done`);
  }
  return parts.join(" · ");
}

function itemLabel(item: { title?: string | null; alias?: string | null; identifier?: string | null; paper_key?: string | null; result?: unknown }): string {
  if (item.title) return item.title;
  const r = item.result;
  if (typeof r === "object" && r !== null) {
    const key = (r as Record<string, unknown>).paper_key;
    if (typeof key === "string" && key) return key;
  }
  return item.alias || item.identifier || item.paper_key || "";
}

function resultLine(item: { result?: unknown; error?: string | null }): string {
  const r = item.result;
  if (typeof r === "string" && r) return r;
  if (!r || typeof r !== "object") return "";
  const rec = r as Record<string, unknown>;
  const bits: string[] = [];
  if (typeof rec.paper_key === "string") bits.push(String(rec.paper_key));
  if (typeof rec.chunks === "number") bits.push(`${rec.chunks} chunks`);
  if (typeof rec.status === "string") bits.push(String(rec.status));
  return bits.join(" · ");
}

export function LibraryImportsPage() {
  const [capabilities, setCapabilities] = useState<LibraryCapabilities | null>(null);
  const [capError, setCapError] = useState<string | null>(null);
  const [staged, setStaged] = useState<StagedFile[]>([]);
  const [idText, setIdText] = useState("");
  const [uploadRows, setUploadRows] = useState<UploadRow[]>([]);
  const [jobs, setJobs] = useState<LibraryJob[]>([]);
  const [selectedJob, setSelectedJob] = useState<LibraryJob | null>(null);
  const [busy, setBusy] = useState(false);
  const [pollErrors, setPollErrors] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const pollControllersRef = useRef<Map<string, AbortController>>(new Map());
  const submittingRef = useRef(false);
  const identifierPendingRef = useRef<{ fingerprint: string; ids: string[] } | null>(null);
  const uploadPendingRef = useRef<Map<string, string>>(new Map());

  const parsed = parseIdentifierList(idText);
  const acceptedFiles = staged.filter((f) => f.state === "ready" || f.state === "duplicate-name");
  const rejectedFiles = staged.filter((f) => f.state === "rejected");
  const duplicateContent = staged.filter((f) => f.state === "duplicate-content");
  const writable = Boolean(capabilities?.enabled && capabilities.writable);

  useEffect(() => {
    let alive = true;
    getLibraryCapabilities()
      .then((caps) => {
        if (alive) setCapabilities(caps);
      })
      .catch((exc) => {
        if (alive) setCapError(exc instanceof Error ? exc.message : "Library status unavailable.");
      });
    return () => {
      alive = false;
    };
  }, []);

  async function refreshJobs() {
    try {
      const list = await listJobs(1, 25);
      setJobs(list.items);
    } catch {
      // A failed refresh keeps the last known list; the job detail poll reports errors.
    }
  }

  useEffect(() => {
    if (capabilities?.enabled) void refreshJobs();
  }, [capabilities?.enabled]);

  // Stop all polling when the page goes away.
  useEffect(() => () => {
    abortRef.current?.abort();
    for (const controller of pollControllersRef.current.values()) controller.abort();
    pollControllersRef.current.clear();
  }, []);

  async function pickFiles(list: FileList | null) {
    if (!list || list.length === 0) return;
    setError(null);
    const files = Array.from(list).filter((f) => f.name.toLowerCase().endsWith(".pdf") || f.type === "application/pdf");
    const classified = await classifyFiles(files, { maxPdfBytes: capabilities?.max_pdf_bytes });
    setStaged(classified);
    setUploadRows([]);
    uploadPendingRef.current.clear();
  }

  function startPolling(jobId: string) {
    setPollErrors((current) => {
      if (!current[jobId]) return current;
      const next = { ...current };
      delete next[jobId];
      return next;
    });
    pollControllersRef.current.get(jobId)?.abort();
    const controller = new AbortController();
    pollControllersRef.current.set(jobId, controller);
    pollJob(jobId, (job) => {
      setSelectedJob((current) => (current?.job_id === job.job_id ? job : current));
      setJobs((current) => {
        const rest = current.filter((j) => j.job_id !== job.job_id);
        return [job, ...rest];
      });
      if (isTerminalJob(job.status)) {
        pollControllersRef.current.delete(job.job_id);
        libraryChanged();
        void refreshJobs();
      }
    }, { signal: controller.signal }).catch((exc) => {
      if (isJobPollCancelled(exc) || controller.signal.aborted) return;
      pollControllersRef.current.delete(jobId);
      const message = exc instanceof JobPollError
        ? `Status updates stopped for job ${jobId}: ${exc.message}`
        : `Status updates stopped for job ${jobId}: ${exc instanceof Error ? exc.message : "polling failed"}`;
      setPollErrors((current) => ({ ...current, [jobId]: message }));
    });
  }

  function startPollingAll(jobIds: string[]) {
    for (const jobId of jobIds) startPolling(jobId);
  }

  async function submitIdentifiers() {
    if (submittingRef.current || parsed.identifiers.length === 0) return;
    submittingRef.current = true;
    setBusy(true);
    setError(null);
    setNotice(null);
    const batches = chunk(parsed.identifiers, MAX_ITEMS_PER_JOB);
    const minted = requestIdsFor(identifierPendingRef.current, batchFingerprint(batches), batches.length);
    identifierPendingRef.current = minted.pending;
    const created: LibraryJob[] = [];
    try {
      for (const [index, batch] of batches.entries()) {
        created.push(await createJob({ request_id: minted.ids[index], identifiers: batch }));
      }
      setNotice(
        created.length > 1
          ? `${created.length} jobs queued (${parsed.identifiers.length} identifiers).`
          : "Identifiers queued. Watch progress below; saved papers appear in My Library.",
      );
      libraryChanged();
      await refreshJobs();
      startPollingAll(created.map((j) => j.job_id));
      if (created[0]) setSelectedJob(created[created.length - 1]);
      identifierPendingRef.current = null;
    } catch (exc) {
      // Poll every batch that was created before the failure. Keep the
      // pending ids: retrying unchanged contents replays, never duplicates.
      if (created.length) {
        startPollingAll(created.map((j) => j.job_id));
        setSelectedJob(created[created.length - 1]);
        void refreshJobs();
      }
      setError(
        (exc instanceof Error ? exc.message : "Could not queue identifiers.") +
          (created.length ? ` ${created.length} of ${batches.length} batches were queued; press import again to retry only the rest.` : ""),
      );
    } finally {
      submittingRef.current = false;
      setBusy(false);
    }
  }

  async function submitFiles() {
    if (submittingRef.current || acceptedFiles.length === 0) return;
    submittingRef.current = true;
    setBusy(true);
    setError(null);
    setNotice(null);
    // Preserve every successful upload identity across retries. A row whose
    // job was already created is never re-uploaded or re-queued, so a
    // partial failure (e.g. one parallel upload fails on the server) can
    // be retried without losing the files that did upload.
    const previous = new Map(uploadRows.map((r) => [r.staged, r] as const));
    const rows: UploadRow[] = acceptedFiles.map((stagedFile) => {
      const prev = previous.get(stagedFile);
      if (prev?.jobCreated) return { ...prev, staged: stagedFile };
      if (prev?.uploadId && prev.state === "uploaded") return { ...prev, staged: stagedFile };
      return { staged: stagedFile, state: "queued" as const, progress: 0 };
    });
    setUploadRows([...rows]);

    async function uploadOne(index: number): Promise<void> {
      const row = rows[index];
      if (row.jobCreated || (row.state === "uploaded" && row.uploadId)) return;
      setUploadRows((c) => c.map((r, i) => (i === index ? { ...r, state: "uploading" as const, error: undefined } : r)));
      try {
        const result = await uploadPdf(row.staged.file, {
          onProgress: (sent) => {
            const pct = row.staged.file.size > 0 ? Math.min(100, Math.round((sent / row.staged.file.size) * 100)) : 100;
            setUploadRows((c) => c.map((r, i) => (i === index ? { ...r, progress: pct } : r)));
          },
        });
        rows[index] = { ...row, state: "uploaded", progress: 100, uploadId: result.upload_id, alias: result.alias, duplicate: result.duplicate, error: undefined };
      } catch (exc) {
        rows[index] = { ...row, state: "failed", error: exc instanceof Error ? exc.message : "Upload failed." };
      }
      setUploadRows([...rows]);
    }

    async function uploadPending(): Promise<void> {
      let n = 0;
      async function w() {
        while (n < rows.length) { const i = n++; await uploadOne(i); }
      }
      await Promise.all(Array.from({ length: UPLOAD_CONCURRENCY }, w));
    }

    const created: LibraryJob[] = [];
    try {
      await uploadPending();
      const pendingIndexes = rows.flatMap((r, i) => (!r.jobCreated ? [i] : []));
      const failedCount = pendingIndexes.filter((i) => rows[i].state === "failed").length;
      const uploadedIndexes = pendingIndexes.filter((i) => rows[i].state === "uploaded" && rows[i].uploadId);
      if (uploadedIndexes.length === 0) {
        setError(failedCount ? "No file uploaded. See the reasons above. Press import again to retry." : "No file uploaded.");
        return;
      }
      const batchIndexes = chunk(uploadedIndexes, MAX_ITEMS_PER_JOB);
      const batchIds = batchIndexes.map((idxs) => idxs.map((i) => rows[i].uploadId!));
      for (const [index, idxs] of batchIndexes.entries()) {
        // Pending request_id keyed by this batch's exact upload_ids list.
        // Retry replays the same batch with the same id (server returns the
        // original job); batches already created are jobCreated and never
        // resent, even when a later batch fails.
        const key = JSON.stringify(batchIds[index]);
        let requestId = uploadPendingRef.current.get(key);
        if (!requestId) {
          requestId = newImportRequestId();
          uploadPendingRef.current.set(key, requestId);
        }
        const job = await createJob({ request_id: requestId, upload_ids: batchIds[index] });
        uploadPendingRef.current.delete(key);
        created.push(job);
        for (const i of idxs) rows[i] = { ...rows[i], jobCreated: true, jobId: job.job_id };
        setUploadRows([...rows]);
      }
      setNotice(
        `Uploaded ${uploadedIndexes.length} file${uploadedIndexes.length === 1 ? "" : "s"}` +
          (failedCount ? `; ${failedCount} failed and are listed above — press import again to retry only those.` : ".") +
          " Processing runs in the queue below.",
      );
      libraryChanged();
      await refreshJobs();
      startPollingAll(created.map((j) => j.job_id));
      if (created[0]) setSelectedJob(created[created.length - 1]);
    } catch (exc) {
      if (created.length) {
        startPollingAll(created.map((j) => j.job_id));
        setSelectedJob(created[created.length - 1]);
        void refreshJobs();
        libraryChanged();
      }
      setUploadRows([...rows]);
      setError(
        (exc instanceof Error ? exc.message : "Import failed.") +
          (created.length
            ? " Batches already queued are being watched above; press import again to retry only what is missing."
            : " Uploaded files keep their ids; press import again to retry without re-uploading them."),
      );
    } finally {
      submittingRef.current = false;
      setBusy(false);
    }
  }

  async function openJob(jobId: string) {
    setError(null);
    try {
      const job = await getJob(jobId);
      setSelectedJob(job);
      if (!isTerminalJob(job.status)) startPolling(jobId);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Could not load job.");
    }
  }

  async function cancelSelected() {
    if (!selectedJob) return;
    try {
      const job = await cancelJob(selectedJob.job_id);
      setSelectedJob(job);
      await refreshJobs();
      setNotice("Remaining queued items cancelled. Documents already saved stay in the library.");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "Could not cancel job.");
    }
  }

  if (capabilities && !capabilities.enabled) {
    return (
      <div className="w-full space-y-5">
        <PageHeader title="Library imports" description="Private library import queue." />
        <Alert tone="warn">
          The private library is not enabled on this server. Imports are unavailable. Public search and PDF
          download still work.
        </Alert>
      </div>
    );
  }

  return (
    <div className="w-full space-y-5">
      <PageHeader
        title="Library imports"
        description="Add PDFs from this computer or save papers by DOI or arXiv id. Files stay on this server's private library; nothing is sent anywhere else."
      />

      {capError && <Alert tone="error">{capError}</Alert>}
      {!writable && capabilities?.enabled && (
        <Alert tone="warn">
          This library is read-only. You can view jobs and papers, but saving is turned off.
        </Alert>
      )}
      {error && (
        <Alert tone="error" role="alert">
          {error}
        </Alert>
      )}
      {notice && <Alert tone="ok">{notice}</Alert>}
      {Object.entries(pollErrors).map(([jobId, message]) => (
        <Alert key={jobId} tone="error" role="alert">
          <span className="flex flex-wrap items-center gap-2">
            <span className="flex-1">{message}</span>
            <Button variant="outline" size="sm" onClick={() => startPolling(jobId)}>
              Try again
            </Button>
          </span>
        </Alert>
      ))}

      <Card className="space-y-3 p-4">
        <h2 className="m-0 text-sm font-semibold text-foreground">PDF files</h2>
        <p className="m-0 text-xs leading-relaxed text-muted-foreground">
          A local PDF needs no DOI. Pick one file, several files, or a folder when the browser allows it.
          Server paths and web links are not accepted.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" onClick={() => fileInputRef.current?.click()} disabled={!writable || busy}>
            Choose PDF files
          </Button>
          {folderSupported && (
            <Button variant="outline" onClick={() => folderInputRef.current?.click()} disabled={!writable || busy}>
              Choose folder
            </Button>
          )}
          <input
            ref={fileInputRef}
            type="file"
            accept="application/pdf,.pdf"
            multiple
            className="sr-only"
            aria-label="Choose PDF files"
            onChange={(event) => {
              void pickFiles(event.target.files);
              event.target.value = "";
            }}
          />
          {folderSupported && (
            <input
              ref={folderInputRef}
              type="file"
              accept="application/pdf,.pdf"
              multiple
              {...{ webkitdirectory: "" }}
              className="sr-only"
              aria-label="Choose a folder of PDFs"
              onChange={(event) => {
                void pickFiles(event.target.files);
                event.target.value = "";
              }}
            />
          )}
          <span className="text-xs tabular-nums text-muted-foreground" role="status">
            {staged.length > 0
              ? `${acceptedFiles.length} accepted · ${duplicateContent.length} duplicate · ${rejectedFiles.length} rejected`
              : "No files chosen yet"}
          </span>
        </div>

        {staged.length > 0 && (
          <ul className="m-0 list-none space-y-1">
            {staged.map((item, index) => (
              <li key={`${item.file.name}-${index}`} className="flex flex-wrap items-baseline gap-x-2 text-xs">
                <span className="min-w-0 flex-1 truncate font-mono text-foreground">{item.file.name}</span>
                <span className="tabular-nums text-muted-foreground">{formatBytes(item.size)}</span>
                {item.state === "ready" && <Chip>ready</Chip>}
                {item.state === "duplicate-name" && <Chip variant="outline">same name, different content</Chip>}
                {item.state === "duplicate-content" && <Chip variant="outline">duplicate content</Chip>}
                {item.state === "rejected" && <Chip className="border-red-500/40 bg-red-500/10 text-red-800">rejected</Chip>}
                {item.reason && <span className="text-muted-foreground">{item.reason}</span>}
              </li>
            ))}
          </ul>
        )}
        {duplicateContent.length > 0 && (
          <p className="m-0 text-xs text-muted-foreground">
            Duplicate-content files are skipped. Same-name files with different content are both kept.
          </p>
        )}

        {uploadRows.length > 0 && (
          <div className="space-y-1 border-t border-border pt-2">
            <p className="m-0 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Upload progress (separate from processing)
            </p>
            <ul className="m-0 list-none space-y-1">
              {uploadRows.map((row, index) => (
                <li key={`${row.staged.file.name}-${index}`} className="flex flex-wrap items-baseline gap-x-2 text-xs">
                  <span className="min-w-0 flex-1 truncate font-mono text-foreground">{row.staged.file.name}</span>
                  {row.state === "queued" && <span className="text-muted-foreground">queued</span>}
                  {row.state === "uploading" && (
                    <span className="flex items-center gap-1 text-muted-foreground">
                      <Spinner size="xs" /> uploading {row.progress}%
                    </span>
                  )}
                  {row.state === "uploaded" && (
                    <span className="text-emerald-800">
                      uploaded{row.duplicate ? " (already in library)" : ""}{row.jobCreated ? " — queued" : " — ready to queue"}
                    </span>
                  )}
                  {row.state === "failed" && <span className="text-red-800">{row.error ?? "upload failed"}</span>}
                </li>
              ))}
            </ul>
          </div>
        )}

        <div className="flex items-center gap-2 border-t border-border pt-3">
          <Button onClick={submitFiles} disabled={!writable || busy || acceptedFiles.length === 0}>
            {busy ? (
              <>
                <Spinner size="xs" /> Working…
              </>
            ) : (
              `Import ${acceptedFiles.length} file${acceptedFiles.length === 1 ? "" : "s"}`
            )}
          </Button>
          <span className="text-xs text-muted-foreground">Nothing is sent until you press import.</span>
        </div>
      </Card>

      <Card className="space-y-3 p-4">
        <h2 className="m-0 text-sm font-semibold text-foreground">DOI or arXiv ids</h2>
        <p className="m-0 text-xs leading-relaxed text-muted-foreground">
          One per line, or separated by spaces or commas. doi.org links are accepted. Titles, web links and
          server paths are not.
        </p>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void submitIdentifiers();
          }}
          className="space-y-2"
        >
          <Textarea
            value={idText}
            onChange={(event) => setIdText(event.target.value)}
            rows={4}
            spellCheck={false}
            placeholder={"10.1016/j.cosrev.2026.101054\n2401.12345"}
            aria-label="DOIs or arXiv ids, one per line"
            className="w-full resize-y font-mono text-sm"
            disabled={!writable}
          />
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="tabular-nums text-muted-foreground" role="status">
              {parsed.identifiers.length} to import
              {parsed.duplicates.length ? ` · ${parsed.duplicates.length} duplicate in list` : ""}
              {parsed.invalid.length ? ` · ${parsed.invalid.length} invalid` : ""}
            </span>
            <Button type="submit" disabled={!writable || busy || parsed.identifiers.length === 0}>
              Queue identifiers
            </Button>
          </div>
          {parsed.invalid.length > 0 && (
            <ul className="m-0 list-none space-y-0.5">
              {parsed.invalid.map((item, index) => (
                <li key={index} className="text-xs text-red-800">
                  <span className="font-mono">{item.value}</span> — {item.reason}
                </li>
              ))}
            </ul>
          )}
          {parsed.duplicates.length > 0 && (
            <p className="m-0 text-xs text-muted-foreground">
              Repeated in your list and sent once: {parsed.duplicates.join(", ")}
            </p>
          )}
        </form>
      </Card>

      <section className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="m-0 text-sm font-semibold text-foreground">Import jobs</h2>
          <Button variant="ghost" size="sm" onClick={() => void refreshJobs()} disabled={!capabilities?.enabled}>
            Refresh
          </Button>
          <Link to="/library" className="btn text-primary" data-variant="outline" data-size="sm">
            Back to My Library
          </Link>
        </div>
        {jobs.length === 0 ? (
          <p className="m-0 text-xs text-muted-foreground">No import jobs yet.</p>
        ) : (
          <Card className="divide-y divide-border">
            {jobs.map((job) => (
              <div key={job.job_id} className="flex flex-wrap items-center gap-2 px-3 py-2.5">
                <button
                  type="button"
                  className={cn("btn min-w-0 flex-1 text-left")}
                  data-variant="ghost"
                  onClick={() => void openJob(job.job_id)}
                  aria-label={`Open job ${job.job_id}`}
                >
                  <span className="block truncate font-mono text-xs text-foreground">{job.job_id}</span>
                  <span className="block text-xs text-muted-foreground">
                    {job.status} · {countsLine(job)}
                    {formatJobTime(job.created) ? ` · ${formatJobTime(job.created)}` : ""}
                  </span>
                </button>
                <Chip>{job.status}</Chip>
                <Link
                  to="/library/activity"
                  search={{ trace: job.job_id }}
                  className="text-xs text-primary hover:underline"
                  aria-label={`Trace for job ${job.job_id}`}
                >
                  Trace
                </Link>
              </div>
            ))}
          </Card>
        )}
      </section>

      {selectedJob && (
        <section className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="m-0 text-sm font-semibold text-foreground">
              Job <span className="font-mono">{selectedJob.job_id}</span>
            </h2>
            <Chip>{selectedJob.status}</Chip>
            {!isTerminalJob(selectedJob.status) && (
              <Button variant="outline" size="sm" onClick={() => void cancelSelected()} disabled={!writable}>
                Cancel remaining queued items
              </Button>
            )}
            <Link
              to="/library/activity"
              search={{ trace: selectedJob.job_id }}
              className="btn text-primary"
              data-variant="outline"
              data-size="sm"
            >
              Trace
            </Link>
            {capabilities?.retry === true &&
              (selectedJob.items ?? []).some((item) => item.retryable === true && item.status === "failed") && (
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => {
                    setBusy(true);
                    setError(null);
                    void retryLibraryJob(selectedJob.job_id)
                      .then(async (job) => {
                        setSelectedJob(job);
                        setNotice("Retry queued. Failed items are running again.");
                        await refreshJobs();
                        startPolling(job.job_id);
                      })
                      .catch((exc: unknown) => setError(exc instanceof Error ? exc.message : "Retry failed."))
                      .finally(() => setBusy(false));
                  }}
                >
                  {busy ? "Retrying…" : "Retry failed items"}
                </Button>
              )}
          </div>
          <p className="m-0 text-xs text-muted-foreground">
            {countsLine(selectedJob)}
            {formatJobTime(selectedJob.created) ? ` · started ${formatJobTime(selectedJob.created)}` : ""}
          </p>
          {isTerminalJob(selectedJob.status) ? (
            <p className="m-0 text-xs text-muted-foreground" role="status">
              Job finished. This is not the same as search readiness — check the search index line below.
            </p>
          ) : pollErrors[selectedJob.job_id] ? (
            <p role="status">Status updates paused.</p>
          ) : (
            <p className="m-0 flex items-center gap-1.5 text-xs text-muted-foreground" role="status">
              <Spinner size="xs" /> Processing… this page polls until the job ends or you leave.
            </p>
          )}
          <Alert tone="warn">{denseIndexText(selectedJob.dense_index)}</Alert>
          <Card className="divide-y divide-border">
            {(selectedJob.items ?? []).map((item) => (
              <div key={item.ordinal} className="flex flex-wrap items-baseline gap-x-2 px-3 py-2 text-xs">
                <span className="font-mono text-muted-foreground">#{item.ordinal + 1}</span>
                <span className="min-w-0 flex-1 truncate text-foreground">
                  {itemLabel(item) || item.paper_key || `Item ${item.ordinal + 1}`}
                </span>
                <Chip>{item.status}</Chip>
                <span className="text-muted-foreground">attempts {item.attempts}</span>
                {jobIsDuplicate(item) && <Chip variant="outline">duplicate</Chip>}
                {itemNeedsOcr(item) && <Chip variant="outline">needs OCR</Chip>}
                {itemMetadataPending(item) && <Chip variant="outline">metadata pending</Chip>}
                {resultLine(item) && <span className="text-muted-foreground">{resultLine(item)}</span>}
                {item.error_code && <span className="font-mono text-red-800">{item.error_code}</span>}
                {item.error && <span className="text-red-800">{item.error}</span>}
              </div>
            ))}
            {(selectedJob.items ?? []).length === 0 && (
              <p className="m-0 px-3 py-2 text-xs text-muted-foreground">No item detail reported yet.</p>
            )}
          </Card>
          <p className="m-0 text-xs text-muted-foreground">
            Papers still waiting for metadata or OCR are saved, but they are not final citations yet.
          </p>
        </section>
      )}
    </div>
  );
}
