/**
 * Transport for the private library API (/api/library/*).
 *
 * Contract (wave 9a, extended wave 10): callers pass a path that starts
 * with /papers, /jobs, /capabilities, /stats, /uploads, /search, /projects
 * or /candidates. This module adds the /api/library prefix, sends same-origin fetch with a custom header (the CSRF/mutation
 * guard the server checks), and turns the server's structured error
 * {code, error} into a LibraryApiError. No library data is ever stored in
 * browser persistent storage by this layer.
 *
 * Origin rules (server-enforced, documented here for the UI):
 * - Production (served by Starlette on 127.0.0.1:8793): same-origin only.
 * - Dev: Vite proxy on :5173 forwards /api to 8793, so the browser still
 *   sees a same-origin request. Direct cross-origin calls to 8793 are
 *   rejected by the server with 403 {code: "forbidden_origin"}.
 * - Mutations (POST) additionally require the X-Library-Request: 1 header
 *   and, server-side, JOSC_WEB_LIBRARY_WRITE=1.
 */

export type LibraryCapabilities = {
  enabled: boolean;
  writable: boolean;
  max_pdf_bytes: number;
  max_identifiers: number;
  network?: boolean;
  activity?: boolean;
  retry?: boolean;
};

export type LibraryPaperStatus = "pending" | "verified" | "needs_ocr" | "ready" | "review";

export type LibraryPaper = {
  key: string;
  title: string;
  author: string | null;
  year: number | null;
  doi: string | null;
  pdf_present: boolean;
  metadata_pending: boolean;
  status: LibraryPaperStatus;
  chunks: number;
  snippet?: string | null;
  weak?: boolean;
  page_start?: number | null;
  page_end?: number | null;
};

export type LibraryPaperDetail = LibraryPaper & {
  aliases: string[];
  authors: string[];
  venue: string | null;
  abstract: string | null;
  bibtex_available: boolean;
};

export type LibraryStats = {
  papers: number;
  pdfs: number;
  chunks: number;
  metadata_pending: number;
  needs_ocr: number;
  dense_index: "current" | "missing" | "stale" | "invalid";
};

export type LibraryPaperList = {
  items: LibraryPaper[];
  total: number;
  page: number;
  page_size: number;
};

export type LibrarySearchResult = {
  items: LibraryPaper[];
  mode: "hybrid" | "bm25" | "dense" | "metadata";
  degraded: string | null;
};

export type LibraryUpload = {
  upload_id: string;
  alias: string;
  duplicate: boolean;
  expires_at: string;
};

export type LibraryJobStatus =
  | "queued"
  | "running"
  | "done"
  | "partial"
  | "failed"
  | "cancelled";

export type LibraryJobItem = {
  ordinal: number;
  status: LibraryJobStatus;
  attempts: number;
  result: Record<string, unknown> | null;
  error: string | null;
  error_code?: string | null;
  retryable?: boolean;
};

export type LibraryJob = {
  job_id: string;
  status: LibraryJobStatus;
  counts: Partial<Record<LibraryJobStatus, number>>;
  created: number;
  items?: LibraryJobItem[];
  dense_index?: LibraryStats["dense_index"];
};

export type LibraryJobList = {
  items: LibraryJob[];
  total: number;
  page: number;
  page_size: number;
};

export type LibraryJobCreate = {
  request_id: string;
  identifiers?: string[];
  upload_ids?: string[];
};

/** Error codes the server returns as {code, error}. */
export type LibraryErrorCode =
  | "disabled"
  | "forbidden_origin"
  | "forbidden_host"
  | "read_only"
  | "invalid_request"
  | "not_found"
  | "conflict"
  | "payload_too_large"
  | "unsupported_media_type"
  | "internal_error";

export class LibraryApiError extends Error {
  readonly code: LibraryErrorCode | string;
  readonly status: number;

  constructor(code: string, message: string, status: number) {
    super(message);
    this.name = "LibraryApiError";
    this.code = code;
    this.status = status;
  }
}

const BASE = "/api/library";

/**
 * Generic transport exported for W2/W3. `path` must start with one of
 * /papers, /jobs, /capabilities, /stats, /uploads, /search, /projects or
 * /candidates (no /api/library prefix).
 */
export async function libraryRequest<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  if (!/^(\/(papers|jobs|capabilities|stats|uploads|search|projects|candidates|activity))(\/|$|\?)/.test(path)) {
    throw new LibraryApiError(
      "invalid_request",
      "Library path must start with /papers, /jobs, /capabilities, /stats, /uploads, /search, /projects, /candidates or /activity.",
      0,
    );
  }
  const headers = new Headers(init.headers);
  headers.set("X-Library-Request", "1");
  if (init.body !== undefined && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`${BASE}${path}`, {
    credentials: "same-origin",
    cache: "no-store",
    ...init,
    headers,
  });
  const text = await response.text();
  let payload: unknown = null;
  try {
    payload = text ? (JSON.parse(text) as unknown) : null;
  } catch {
    payload = null;
  }
  if (!response.ok) {
    const body = (payload ?? {}) as { code?: string; error?: string };
    throw new LibraryApiError(
      body.code ?? "internal_error",
      body.error ?? `Request failed (${response.status})`,
      response.status,
    );
  }
  return payload as T;
}

export function getLibraryCapabilities(): Promise<LibraryCapabilities> {
  // Older servers answer 404 for /capabilities; treat that as "disabled".
  return libraryRequest<LibraryCapabilities>("/capabilities").catch((err: unknown) => {
    if (err instanceof LibraryApiError && err.status === 404) {
      return { enabled: false, writable: false, max_pdf_bytes: 0, max_identifiers: 0 };
    }
    throw err;
  });
}

export function getLibraryStats(): Promise<LibraryStats> {
  return libraryRequest<LibraryStats>("/stats");
}

export function listLibraryPapers(params: {
  page?: number;
  pageSize?: number;
  status?: "all" | "pending" | "verified" | "needs_ocr";
  sort?: "title" | "year_desc" | "key";
} = {}): Promise<LibraryPaperList> {
  const q = new URLSearchParams();
  if (params.page !== undefined) q.set("page", String(params.page));
  if (params.pageSize !== undefined) q.set("page_size", String(params.pageSize));
  if (params.status !== undefined) q.set("status", params.status);
  if (params.sort !== undefined) q.set("sort", params.sort);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return libraryRequest<LibraryPaperList>(`/papers${suffix}`);
}

export function getLibraryPaper(key: string): Promise<LibraryPaperDetail> {
  return libraryRequest<LibraryPaperDetail>(`/papers/${encodeURIComponent(key)}`);
}

export function searchLibrary(params: {
  query: string;
  mode?: LibrarySearchResult["mode"];
  limit?: number;
}): Promise<LibrarySearchResult> {
  return libraryRequest<LibrarySearchResult>("/search", {
    method: "POST",
    body: JSON.stringify({
      query: params.query,
      mode: params.mode ?? "hybrid",
      limit: params.limit ?? 10,
    }),
  });
}

export function uploadLibraryPdf(file: Blob, filename: string): Promise<LibraryUpload> {
  return libraryRequest<LibraryUpload>("/uploads", {
    method: "POST",
    headers: { "Content-Type": "application/pdf", "X-Filename": encodeURIComponent(filename) },
    body: file,
  });
}

export function createLibraryJob(body: LibraryJobCreate): Promise<LibraryJob> {
  return libraryRequest<LibraryJob>("/jobs", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function listLibraryJobs(params: { page?: number; pageSize?: number } = {}): Promise<LibraryJobList> {
  const q = new URLSearchParams();
  if (params.page !== undefined) q.set("page", String(params.page));
  if (params.pageSize !== undefined) q.set("page_size", String(params.pageSize));
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return libraryRequest<LibraryJobList>(`/jobs${suffix}`);
}

export function getLibraryJob(jobId: string): Promise<LibraryJob> {
  return libraryRequest<LibraryJob>(`/jobs/${encodeURIComponent(jobId)}`);
}

export function cancelLibraryJob(jobId: string): Promise<LibraryJob> {
  return libraryRequest<LibraryJob>(`/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}
