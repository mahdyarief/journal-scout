import { libraryRequest } from "./libraryTransport";

/**
 * Wave 10 W1 workflow API client. Paths go through libraryRequest, which
 * adds /api/library, the X-Library-Request header, and no-store fetch.
 * Projects live server-side (ResearchStore); this module keeps no state.
 */

export type ProjectSummary = { name: string; count: number };

export type ScreeningStatus = "unread" | "skimmed" | "read" | "reviewed" | "cited";
export type ScreeningDecision = "pending" | "included" | "excluded";

export type ProjectItem = {
  key: string;
  title: string | null;
  status: ScreeningStatus | string;
  decision: ScreeningDecision | string;
  pdf_state?: string | null;
  current_pdf_sha256?: string;
  recorded_pdf_sha256?: string;
};

export type ProjectList = { items: ProjectSummary[] };
export type ProjectItems = { items: ProjectItem[] };

export type MatrixRow = {
  paper_key: string;
  title?: string | null;
  author?: string | null;
  year?: number | null;
  [key: string]: unknown;
};

export type MatrixResponse = { rows: MatrixRow[]; content: string };

export type VerifyResponse = {
  matched: boolean;
  page: number | null;
  quote: string;
};

function json(value: unknown): string {
  return JSON.stringify(value);
}

export function listProjects(): Promise<ProjectList> {
  return libraryRequest<ProjectList>("/projects");
}

export function createProject(name: string): Promise<{ ok: true }> {
  return libraryRequest<{ ok: true }>("/projects", {
    method: "POST",
    body: json({ action: "create", project: name }),
  });
}

export function getProjectItems(project: string): Promise<ProjectItems> {
  const q = new URLSearchParams({ project });
  return libraryRequest<ProjectItems>(`/projects?${q.toString()}`);
}

export function addPaper(project: string, key: string): Promise<{ ok: true }> {
  return libraryRequest<{ ok: true }>("/projects", {
    method: "POST",
    body: json({ action: "add", project, key }),
  });
}

export function removePaper(project: string, key: string): Promise<{ ok: true }> {
  return libraryRequest<{ ok: true }>("/projects", {
    method: "POST",
    body: json({ action: "remove", project, key }),
  });
}

export function markPaper(
  project: string,
  key: string,
  patch: { status?: ScreeningStatus; decision?: ScreeningDecision },
): Promise<{ ok: true }> {
  return libraryRequest<{ ok: true }>("/projects", {
    method: "POST",
    body: json({ action: "mark", project, key, ...patch }),
  });
}

export function confirmPaperVersion(project: string, key: string, expectedPdfSha256: string): Promise<{ ok: true }> {
  return libraryRequest<{ ok: true }>("/projects", {
    method: "POST",
    body: json({ action: "confirm_version", project, key, expected_pdf_sha256: expectedPdfSha256 }),
  });
}

export function getProjectMatrix(
  project: string,
  format: "json" | "md" | "bib",
): Promise<MatrixResponse> {
  const q = new URLSearchParams({ project, format });
  return libraryRequest<MatrixResponse>(`/projects/matrix?${q.toString()}`);
}

export function verifyQuote(
  key: string,
  quote: string,
  page?: number,
): Promise<VerifyResponse> {
  return libraryRequest<VerifyResponse>("/projects/verify", {
    method: "POST",
    body: json({ key, quote, ...(page !== undefined ? { page } : {}) }),
  });
}
