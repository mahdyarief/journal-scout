/**
 * Private-library import client (wave 9A, worker 3).
 *
 * Talks to the W1 `/api/library` namespace through a small injectable
 * transport. In production the default transport prefixes paths with
 * `/api/library`; tests inject a simulated provider instead. This module
 * never stores private content in browser storage: the only state it keeps
 * in memory is the file handles and upload ids of the current session.
 */
import { libraryRequest } from "./libraryTransport";

export type LibraryCapabilities = {
  enabled: boolean;
  writable: boolean;
  max_pdf_bytes: number | null;
  max_identifiers: number | null;
  network?: boolean;
  activity?: boolean;
  retry?: boolean;
};

export type LibraryDenseIndex =
  | "current"
  | "missing"
  | "stale"
  | "invalid"
  | { status: string; ready?: boolean; note?: string | null }
  | null;

export type LibraryJobCounts = {
  queued?: number;
  running?: number;
  done?: number;
  failed?: number;
  cancelled?: number;
  [key: string]: number | undefined;
};

export type LibraryJobItemResult = {
  paper_key?: string;
  status?: string;
  chunks?: number;
  duplicate?: boolean;
  metadata_pending?: boolean;
  pdf_sha256?: string;
  needs_ocr?: boolean;
  [key: string]: unknown;
} | null;

export type LibraryJobItem = {
  ordinal: number;
  status: string;
  attempts: number;
  result: LibraryJobItemResult | string | null;
  error: string | null;
  error_code?: string | null;
  retryable?: boolean;
  identifier?: string | null;
  alias?: string | null;
  duplicate?: boolean;
  needs_ocr?: boolean;
  metadata_pending?: boolean;
  paper_key?: string | null;
  title?: string | null;
};

export type LibraryJob = {
  job_id: string;
  status: string;
  counts: LibraryJobCounts;
  created: number | string | null;
  items?: LibraryJobItem[];
  dense_index?: LibraryDenseIndex;
};

export type LibraryJobList = {
  items: LibraryJob[];
  total: number;
  page: number;
  page_size: number;
};

export type UploadResult = {
  upload_id: string;
  alias: string;
  duplicate: boolean;
  expires_at: string | null;
};

export type LibraryTransport = (path: string, init?: RequestInit) => Promise<unknown>;

/**
 * Default transport: the W1 transport in libraryTransport.ts. It adds the
 * /api/library prefix and the X-Library-Request header the server requires
 * for mutations, and turns {code, error} bodies into thrown errors.
 */
export const libraryTransport: LibraryTransport = (path, init) => libraryRequest(path, init);

let transport: LibraryTransport = libraryTransport;

/** Tests and W1 integration may swap the transport. Production uses the default. */
export function setLibraryTransport(next: LibraryTransport): void {
  transport = next;
}

export async function getLibraryCapabilities(): Promise<LibraryCapabilities> {
  try {
    return (await transport("/capabilities")) as LibraryCapabilities;
  } catch (exc) {
    // Older servers answer 404 for the namespace; treat that as disabled.
    if ((exc as { status?: number })?.status === 404) {
      return { enabled: false, writable: false, max_pdf_bytes: null, max_identifiers: null };
    }
    throw exc;
  }
}

export function uploadPdf(
  file: File,
  options: { signal?: AbortSignal; onProgress?: (sentBytes: number) => void } = {},
): Promise<UploadResult> {
  // Binary upload with the original name in a header (contract: X-Filename
  // encoded with encodeURIComponent). Falls back to plain fetch when the
  // injected transport is the default one, so progress stays available.
  const init: RequestInit = {
    method: "POST",
    headers: {
      "Content-Type": "application/pdf",
      "X-Filename": encodeURIComponent(file.name),
    },
    body: file,
    credentials: "same-origin",
    cache: "no-store",
    ...(options.signal ? { signal: options.signal } : {}),
  };
  if (transport === libraryTransport && typeof XMLHttpRequest !== "undefined" && options.onProgress) {
    return uploadWithProgress(file, options.onProgress);
  }
  return transport("/uploads", init) as Promise<UploadResult>;
}

function uploadWithProgress(file: File, onProgress: (sentBytes: number) => void): Promise<UploadResult> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/library/uploads");
    xhr.withCredentials = true;
    xhr.setRequestHeader("Content-Type", "application/pdf");
    xhr.setRequestHeader("X-Library-Request", "1");
    xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded);
    };
    xhr.onerror = () => reject(new Error("Upload failed. Check the connection and try again."));
    xhr.onload = () => {
      let payload: { error?: string; code?: string } | null = null;
      try {
        payload = JSON.parse(xhr.responseText) as { error?: string };
      } catch {
        payload = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(JSON.parse(xhr.responseText) as UploadResult);
      } else {
        const error = new Error(payload?.error ?? `Request failed (${xhr.status})`) as Error & {
          status?: number;
          code?: string;
        };
        error.status = xhr.status;
        error.code = payload?.code;
        reject(error);
      }
    };
    xhr.send(file);
  });
}

export function createJob(body: {
  request_id: string;
  identifiers?: string[];
  upload_ids?: string[];
}): Promise<LibraryJob> {
  // Exactly one list per contract; the caller picks which one.
  return transport("/jobs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }) as Promise<LibraryJob>;
}

export function listJobs(page = 1, pageSize = 25): Promise<LibraryJobList> {
  return transport(`/jobs?page=${page}&page_size=${pageSize}`) as Promise<LibraryJobList>;
}

export function getJob(jobId: string, signal?: AbortSignal): Promise<LibraryJob> {
  return transport(`/jobs/${encodeURIComponent(jobId)}`, { signal }) as Promise<LibraryJob>;
}

export function cancelJob(jobId: string): Promise<LibraryJob> {
  return transport(`/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  }) as Promise<LibraryJob>;
}

export function retryLibraryJob(jobId: string): Promise<LibraryJob> {
  return transport(`/jobs/${encodeURIComponent(jobId)}/retry`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  }) as Promise<LibraryJob>;
}

export const TERMINAL_JOB_STATUSES = new Set(["done", "partial", "failed", "cancelled"]);

export function isTerminalJob(status: string): boolean {
  return TERMINAL_JOB_STATUSES.has(status);
}

/** Cancellation (AbortSignal) — distinct from a polling failure. */
export class JobPollCancelledError extends Error {
  constructor() {
    super("Polling cancelled.");
    this.name = "JobPollCancelledError";
  }
}

/** Polling exhausted its bounded retry budget. ``cause`` is the last error. */
export class JobPollError extends Error {
  jobId: string;
  attempts: number;
  constructor(jobId: string, attempts: number, cause: unknown) {
    super(
      `Could not fetch job status after ${attempts} attempts: ${
        cause instanceof Error ? cause.message : String(cause)
      }`,
    );
    this.name = "JobPollError";
    this.jobId = jobId;
    this.attempts = attempts;
    this.cause = cause;
  }
}

export function isJobPollCancelled(exc: unknown): boolean {
  return exc instanceof JobPollCancelledError || (exc as { name?: string })?.name === "AbortError";
}

/** Poll a job until terminal, aborted, or the bounded retry budget runs out.
 * Transient fetch errors retry with capped exponential backoff (default
 * 3 consecutive failures); cancellation rejects JobPollCancelledError and
 * is never confused with a failure. */
export async function pollJob(
  jobId: string,
  onUpdate: (job: LibraryJob) => void,
  options: { intervalMs?: number; signal?: AbortSignal; maxPollErrors?: number } = {},
): Promise<LibraryJob> {
  const intervalMs = options.intervalMs ?? 2500;
  const maxPollErrors = Math.max(1, options.maxPollErrors ?? 3);
  let failures = 0;
  for (;;) {
    if (options.signal?.aborted) throw new JobPollCancelledError();
    let job: LibraryJob;
    try {
      job = await getJob(jobId, options.signal);
      if (options.signal?.aborted) throw new JobPollCancelledError();
    } catch (exc) {
      if (options.signal?.aborted) throw new JobPollCancelledError();
      failures += 1;
      if (failures >= maxPollErrors) throw new JobPollError(jobId, failures, exc);
      await sleepMs(Math.min(intervalMs * 2 ** (failures - 1), 15000), options.signal);
      continue;
    }
    failures = 0;
    onUpdate(job);
    if (isTerminalJob(job.status)) return job;
    await sleepMs(intervalMs, options.signal);
  }
}

function sleepMs(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) {
      reject(new JobPollCancelledError());
      return;
    }
    const onAbort = () => {
      window.clearTimeout(timer);
      cleanup();
      reject(new JobPollCancelledError());
    };
    const cleanup = () => signal?.removeEventListener("abort", onAbort);
    const timer = window.setTimeout(() => {
      cleanup();
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

export function jobTotalCount(job: Pick<LibraryJob, "counts" | "items">): number {
  const c = job.counts ?? {};
  const byStatus = ["queued", "running", "done", "failed", "cancelled"]
    .reduce<number>((sum, key) => sum + (typeof c[key] === "number" ? c[key] : 0), 0);
  if (byStatus > 0) return byStatus;
  // Backend payloads seen in the wild may carry total or no counts at all;
  // fall back to the item list before trusting any of it.
  const raw = c as Record<string, unknown>;
  if (typeof raw.total === "number") return raw.total;
  return job.items?.length ?? 0;
}

export function jobCount(job: Pick<LibraryJob, "counts">, status: string): number {
  const c = job.counts ?? {};
  return typeof c[status] === "number" ? c[status] : 0;
}

export function jobIsDuplicate(item: LibraryJobItem): boolean {
  const r = item.result;
  if (typeof r === "object" && r !== null && r.duplicate === true) return true;
  return item.duplicate === true;
}

/** Backend ingest results carry needs_ocr as result.status, not a top-level field. */
export function itemNeedsOcr(item: LibraryJobItem): boolean {
  if (item.needs_ocr === true) return true;
  const r = item.result;
  return typeof r === "object" && r !== null && (r.needs_ocr === true || r.status === "needs_ocr");
}

export function itemMetadataPending(item: LibraryJobItem): boolean {
  if (item.metadata_pending === true) return true;
  const r = item.result;
  return typeof r === "object" && r !== null && r.metadata_pending === true;
}

export function denseIndexText(dense: LibraryDenseIndex | undefined): string {
  if (dense == null) return "Search index: unknown";
  const status = typeof dense === "string" ? dense : (dense.status ?? "unknown");
  const ready = typeof dense === "string" ? status === "current" : dense.ready;
  if (ready === false || (typeof dense === "string" && status !== "current")) {
    return "Search index not ready yet; the paper is saved but may not be findable by meaning.";
  }
  const note = typeof dense === "object" ? dense.note : null;
  return note ? `Search index: ${note}` : `Search index: ${status}`;
}

export function formatJobTime(created: number | string | null | undefined): string {
  if (created == null || created === "") return "";
  if (typeof created === "number") {
    return Number.isFinite(created) ? new Date(created * 1000).toLocaleString() : "";
  }
  const numeric = Number(created);
  if (created.trim() !== "" && Number.isFinite(numeric)) {
    return new Date(numeric * 1000).toLocaleString();
  }
  const parsed = Date.parse(created);
  return Number.isFinite(parsed) ? new Date(parsed).toLocaleString() : "";
}

/* ---------------------------------------------------------- identifiers */

export type NormalizedIdentifier =
  | { kind: "doi"; value: string }
  | { kind: "arxiv"; value: string }
  | { kind: "invalid"; value: string; reason: string };

/** Normalize a DOI or arXiv id typed or pasted by the user. URLs are local text, never fetched. */
export function normalizeIdentifier(raw: string): NormalizedIdentifier {
  const value = raw
    .trim()
    .replace(/^https?:\/\/(dx\.)?doi\.org\//i, "")
    .replace(/^https?:\/\/arxiv\.org\/(abs|pdf)\//i, "")
    .replace(/^doi:\s*/i, "")
    .replace(/^arxiv:\s*/i, "")
    .replace(/[.)\]]+$/, "")
    .replace(/\.pdf$/i, "");
  if (!value) return { kind: "invalid", value: raw, reason: "Empty identifier." };
  const doi = value.match(/^10\.\d{4,9}\/\S+$/i);
  if (doi) return { kind: "doi", value: doi[0].toLowerCase() };
  // Match the server exactly (personal_library_routes._ARXIV_RE): new-style
  // arXiv ids only. Old-style ids (cs/0601001) would be rejected with 400.
  const arxiv = value.match(/^\d{4}\.\d{4,5}(v\d+)?$/);
  if (arxiv) return { kind: "arxiv", value: arxiv[0] };
  return {
    kind: "invalid",
    value: raw.trim(),
    reason: "Not a DOI or arXiv id. Only DOI and arXiv identifiers are accepted.",
  };
}

export function parseIdentifierList(text: string): {
  identifiers: string[];
  invalid: { value: string; reason: string }[];
  duplicates: string[];
} {
  const seen = new Set<string>();
  const identifiers: string[] = [];
  const invalid: { value: string; reason: string }[] = [];
  const duplicates: string[] = [];
  for (const raw of text.split(/[\s,;]+/)) {
    if (!raw.trim()) continue;
    const normalized = normalizeIdentifier(raw);
    if (normalized.kind === "invalid") {
      invalid.push({ value: normalized.value, reason: normalized.reason });
      continue;
    }
    const key = normalized.value.toLowerCase();
    if (seen.has(key)) {
      duplicates.push(normalized.value);
      continue;
    }
    seen.add(key);
    identifiers.push(normalized.value);
  }
  return { identifiers, invalid, duplicates };
}

/* --------------------------------------------------------------- files */

export async function isPdfFile(file: File): Promise<boolean> {
  // A local PDF needs no DOI. Check the header bytes, not only the name.
  const head = await file.slice(0, 5).text();
  return head.startsWith("%PDF-");
}

export type FileFingerprint = { name: string; size: number; head: string };

export async function fingerprintFile(file: File): Promise<FileFingerprint> {
  const head = await file.slice(0, 4096).text().catch(() => "");
  return { name: file.name, size: file.size, head };
}

export type StagedFile = {
  file: File;
  state: "ready" | "duplicate-name" | "duplicate-content" | "rejected";
  reason: string | null;
  size: number;
};

/**
 * Classify picked files before anything is sent. Same name + same size +
 * same head bytes is a likely duplicate; same name with different content
 * is kept and flagged so the user sees both before confirming.
 */
export async function classifyFiles(
  files: File[],
  options: { maxPdfBytes?: number | null } = {},
): Promise<StagedFile[]> {
  const byName = new Map<string, FileFingerprint>();
  const byContent = new Map<string, string>();
  const out: StagedFile[] = [];
  for (const file of files) {
    const fp = await fingerprintFile(file);
    const isPdf = fp.head.startsWith("%PDF-");
    if (!isPdf) {
      out.push({ file, state: "rejected", reason: "Not a PDF file.", size: file.size });
      continue;
    }
    if (options.maxPdfBytes != null && file.size > options.maxPdfBytes) {
      out.push({
        file,
        state: "rejected",
        reason: `Larger than the ${formatBytes(options.maxPdfBytes)} limit.`,
        size: file.size,
      });
      continue;
    }
    const nameKey = file.name.toLowerCase();
    const contentKey = `${file.size}:${fp.head}`;
    if (byContent.has(contentKey)) {
      out.push({
        file,
        state: "duplicate-content",
        reason: `Same content as “${byContent.get(contentKey)}”.`,
        size: file.size,
      });
      continue;
    }
    byContent.set(contentKey, file.name);
    if (byName.has(nameKey)) {
      out.push({
        file,
        state: "duplicate-name",
        reason: `Same name as an earlier file, different content. Both will be kept under their own names.`,
        size: file.size,
      });
      continue;
    }
    byName.set(nameKey, fp);
    out.push({ file, state: "ready", reason: null, size: file.size });
  }
  return out;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/* ------------------------------------------------------------- batches */

export function chunk<T>(items: T[], size: number): T[][] {
  const out: T[][] = [];
  for (let i = 0; i < items.length; i += size) out.push(items.slice(i, i + size));
  return out;
}

/**
 * A fresh request id for ONE user action. The audit case: two different
 * PDFs with the same file name must never collide, so the id must not be
 * derived from file names or aliases. Retrying this same action must reuse
 * the id, so the caller mints it once per action and keeps it until the
 * server confirms. The caller keeps the ids together with a fingerprint
 * of the exact batch contents (see `batchFingerprint`): retrying the same
 * contents reuses them, any edit mints fresh ids instead of colliding.
 */
export function newImportRequestId(): string {
  const uuid =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  return `w3-${uuid}`;
}

/** Stable fingerprint of one action's batches, so a retry reuses the
 * request ids only when the contents are unchanged. */
export function batchFingerprint(batches: string[][]): string {
  return JSON.stringify(batches);
}

type PendingRequestIds = { fingerprint: string; ids: string[] } | null;

/** Ids for one action: reuse while the fingerprint matches, else mint fresh. */
export function requestIdsFor(
  pending: PendingRequestIds,
  fingerprint: string,
  count: number,
): { pending: NonNullable<PendingRequestIds>; ids: string[] } {
  if (pending && pending.fingerprint === fingerprint && pending.ids.length === count) {
    return { pending, ids: pending.ids };
  }
  const fresh = { fingerprint, ids: Array.from({ length: count }, () => newImportRequestId()) };
  return { pending: fresh, ids: fresh.ids };
}

export const MAX_ITEMS_PER_JOB = 20;
export const UPLOAD_CONCURRENCY = 2;

export function libraryChanged(): void {
  window.dispatchEvent(new Event("josc:library-changed"));
}
