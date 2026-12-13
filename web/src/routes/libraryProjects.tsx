import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Field,
  Input,
  LoadingLine,
  PageHeader,
  Select,
} from "../components/ui";
import { useLibraryCapabilities } from "../components/library/useLibraryCapabilities";
import { LibraryUnavailable } from "../components/library/LibraryUnavailable";
import {
  confirmPaperVersion,
  createProject,
  getProjectItems,
  getProjectMatrix,
  listProjects,
  markPaper,
  removePaper,
  verifyQuote,
  type MatrixRow,
  type ProjectItem,
  type ProjectSummary,
  type ScreeningDecision,
  type ScreeningStatus,
} from "../lib/libraryProjects";
import { LibraryCandidates } from "../components/library/LibraryCandidates";

const STATUS_OPTIONS: readonly [ScreeningStatus, string][] = [
  ["unread", "Unread"],
  ["skimmed", "Skimmed"],
  ["read", "Read"],
  ["reviewed", "Reviewed"],
  ["cited", "Cited"],
];

const DECISION_OPTIONS: readonly [ScreeningDecision, string][] = [
  ["pending", "Pending"],
  ["included", "Included"],
  ["excluded", "Excluded"],
];

type MatrixFormat = "json" | "md" | "bib";

type MatrixResult = {
  project: string;
  format: MatrixFormat;
  rows: MatrixRow[];
  content: string;
};

const MATRIX_OPTIONS: readonly [MatrixFormat, string][] = [
  ["json", "JSON"],
  ["md", "Markdown"],
  ["bib", "BibTeX"],
];

function download(content: string, filename: string, mime: string) {
  const blob = new Blob([content], { type: `${mime};charset=utf-8` });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function shortKey(key: string): string {
  return key.length > 14 ? `${key.slice(0, 12)}…` : key;
}

function errorText(exc: unknown): string {
  return exc instanceof Error ? exc.message : String(exc);
}

export function LibraryProjectsPage() {
  const { state, retry } = useLibraryCapabilities();
  const enabled = state.phase === "ready" && state.capabilities.enabled;
  const writable = state.phase === "ready" && state.capabilities.writable;

  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [selected, setSelected] = useState<string>("");
  const [items, setItems] = useState<ProjectItem[]>([]);
  const [loadingList, setLoadingList] = useState(false);
  const [loadingItems, setLoadingItems] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [itemsError, setItemsError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);

  const [matrixFormat, setMatrixFormat] = useState<MatrixFormat>("json");
  const [matrixBusy, setMatrixBusy] = useState(false);
  const [matrixResult, setMatrixResult] = useState<MatrixResult | null>(null);
  const matrixRequestId = useRef(0);
  // Selection intent wins over any list response. `explicitProject` is set
  // synchronously on create/manual select. The project name is never saved
  // to localStorage, sessionStorage, or the URL.
  const explicitProject = useRef("");
  const listRequestId = useRef(0);

  const [verifyKey, setVerifyKey] = useState<string>("");
  const [verifyText, setVerifyText] = useState("");
  const [verifyPage, setVerifyPage] = useState("");
  const [verifyBusy, setVerifyBusy] = useState(false);
  const [verifyResult, setVerifyResult] = useState<string | null>(null);

  // A built matrix belongs to one project and one format. Any change to
  // either, or to membership/screening, drops it and cancels an in-flight
  // build so a late response cannot restore stale or wrong-format content.
  const invalidateMatrix = useCallback(() => {
    matrixRequestId.current += 1;
    setMatrixResult(null);
    setMatrixBusy(false);
  }, []);

  const selectProject = (name: string) => {
    explicitProject.current = name;
    invalidateMatrix();
    setSelected(name);
  };

  const selectMatrixFormat = (format: MatrixFormat) => {
    invalidateMatrix();
    setMatrixFormat(format);
  };

  const loadProjects = useCallback(async () => {
    const requestId = ++listRequestId.current;
    setLoadingList(true);
    setListError(null);
    try {
      const data = await listProjects();
      if (listRequestId.current !== requestId) return; // a newer load owns the list
      const rows = data.items ?? [];
      const explicit = explicitProject.current;
      const chosen = explicit || (rows[0]?.name ?? "");
      explicitProject.current = chosen;
      setProjects(rows);
      setSelected(chosen);
    } catch (exc) {
      if (listRequestId.current === requestId) setListError(errorText(exc));
    } finally {
      if (listRequestId.current === requestId) setLoadingList(false);
    }
  }, []);

  useEffect(() => {
    if (enabled) void loadProjects();
  }, [enabled, loadProjects, refreshKey]);

  useEffect(() => {
    if (!enabled || !selected) {
      setItems([]);
      return;
    }
    let alive = true;
    setLoadingItems(true);
    setItemsError(null);
    getProjectItems(selected)
      .then((data) => {
        if (!alive) return;
        setItems(data.items ?? []);
      })
      .catch((exc: unknown) => {
        if (alive) setItemsError(errorText(exc));
      })
      .finally(() => {
        if (alive) setLoadingItems(false);
      });
    return () => {
      alive = false;
    };
  }, [enabled, selected, refreshKey]);

  const projectOptions = useMemo(
    () => projects.map((p) => [p.name, `${p.name} (${p.count})`] as [string, string]),
    [projects],
  );

  const runMutation = async (work: () => Promise<{ ok: true }>, done: string) => {
    setActionError(null);
    setNotice(null);
    try {
      await work();
      setNotice(done);
      setRefreshKey((v) => v + 1);
    } catch (exc) {
      setActionError(errorText(exc));
    }
  };

  const onCreate = async () => {
    const name = newName.trim();
    if (!name || creating) return;
    setCreating(true);
    setActionError(null);
    setNotice(null);
    try {
      await createProject(name);
      setNewName("");
      selectProject(name);
      setNotice(`Project “${name}” created.`);
      setRefreshKey((v) => v + 1);
    } catch (exc) {
      setActionError(errorText(exc));
    } finally {
      setCreating(false);
    }
  };

  const onMark = (item: ProjectItem, patch: { status?: ScreeningStatus; decision?: ScreeningDecision }) => {
    if (!writable || !selected) return;
    invalidateMatrix();
    void runMutation(
      () => markPaper(selected, item.key, patch),
      `Saved changes for “${item.title ?? shortKey(item.key)}”.`,
    );
  };

  const onConfirmVersion = (item: ProjectItem) => {
    if (!writable || !selected || !item.current_pdf_sha256) return;
    invalidateMatrix();
    void runMutation(
      () => confirmPaperVersion(selected, item.key, item.current_pdf_sha256!),
      `Confirmed the changed PDF version for “${item.title ?? shortKey(item.key)}”. Notes written against the old version are kept.`,
    );
  };

  const onRemove = (item: ProjectItem) => {
    if (!writable || !selected) return;
    invalidateMatrix();
    void runMutation(
      () => removePaper(selected, item.key),
      `Removed “${item.title ?? shortKey(item.key)}” from this project. The paper stays in your library.`,
    );
  };

  const onMatrix = async () => {
    if (!selected || matrixBusy) return;
    const requestProject = selected;
    const requestFormat = matrixFormat;
    const requestId = ++matrixRequestId.current;
    const isCurrent = () => matrixRequestId.current === requestId;
    setMatrixBusy(true);
    setActionError(null);
    try {
      const data = await getProjectMatrix(requestProject, requestFormat);
      if (!isCurrent()) return;
      setMatrixResult({
        project: requestProject,
        format: requestFormat,
        rows: data.rows ?? [],
        content: data.content ?? "",
      });
    } catch (exc) {
      if (!isCurrent()) return;
      setActionError(errorText(exc));
      setMatrixResult(null);
    } finally {
      if (isCurrent()) setMatrixBusy(false);
    }
  };

  // Only a result built for the current project and format may be shown
  // or downloaded. This also covers selection changes made elsewhere
  // (for example when the project list reloads).
  const shownMatrix =
    matrixResult && matrixResult.project === selected && matrixResult.format === matrixFormat
      ? matrixResult
      : null;

  const onDownload = () => {
    if (!shownMatrix) return;
    const ext = shownMatrix.format === "bib" ? "bib" : shownMatrix.format === "md" ? "md" : "json";
    const mime = shownMatrix.format === "bib" ? "text/plain" : shownMatrix.format === "md" ? "text/markdown" : "application/json";
    const safe = shownMatrix.project.replace(/[^A-Za-z0-9_-]+/g, "-") || "project";
    download(shownMatrix.content, `${safe}-matrix.${ext}`, mime);
  };

  const onVerify = async () => {
    const key = (verifyKey || items[0]?.key || "").trim();
    const quote = verifyText.trim();
    if (!key || !quote || verifyBusy) return;
    setVerifyBusy(true);
    setVerifyResult(null);
    setActionError(null);
    try {
      const pageText = verifyPage.trim();
      const pageNum = pageText === "" ? undefined : Number(pageText);
      const data = await verifyQuote(key, quote, Number.isFinite(pageNum) ? pageNum : undefined);
      setVerifyResult(
        data.matched
          ? `Quote found on page ${data.page ?? "?"}.`
          : "Quote not found on the verified pages. Nothing was changed.",
      );
    } catch (exc) {
      setActionError(errorText(exc));
    } finally {
      setVerifyBusy(false);
    }
  };

  if (state.phase === "loading") {
    return (
      <section className="space-y-4">
        <PageHeader title="Research projects" />
        <LoadingLine>Checking library access…</LoadingLine>
      </section>
    );
  }

  if (state.phase === "error") {
    return (
      <LibraryUnavailable
        message="The library service could not be reached. No private data was loaded."
        onRetry={retry}
      />
    );
  }

  if (!state.capabilities.enabled) {
    return (
      <LibraryUnavailable
        message="Private library access is turned off on this server. Public search still works."
        onRetry={retry}
      />
    );
  }

  return (
    <section className="space-y-4">
      <PageHeader
        title="Research projects"
        description={
          writable
            ? "Group papers, track screening, verify quotes, and export the included matrix."
            : "Group papers, track screening, verify quotes, and export the included matrix. Read only — changes are off."
        }
      />

      <div>
        <a href="/library" className="text-sm text-primary hover:underline">
          ← Back to My Library
        </a>
      </div>

      {actionError && (
        <Alert>
          <span>Could not complete the change. {actionError}</span>
        </Alert>
      )}
      {notice && (
        <Alert tone="ok">
          <span>{notice}</span>
        </Alert>
      )}

      <Card className="space-y-3">
        <h2 className="m-0 text-base font-semibold">Projects</h2>
        {loadingList && <LoadingLine>Loading projects…</LoadingLine>}
        {listError && (
          <div className="space-y-2">
            <Alert>
              <span>Could not load projects. {listError}</span>
            </Alert>
            <Button variant="outline" size="sm" onClick={() => void loadProjects()}>
              Try again
            </Button>
          </div>
        )}
        {!loadingList && !listError && projects.length === 0 && (
          <p className="m-0 text-[13px] text-muted-foreground" role="status">
            No research projects yet. Create one below, then add papers from a paper’s details.
          </p>
        )}
        {projects.length > 0 && (
          <Field label="Project">
            <Select
              key={projectOptions.map(([key, text]) => `${key}:${text}`).join("\n")}
              aria-label="Project"
              value={selected}
              options={projectOptions}
              onValueChange={selectProject}
            />
          </Field>
        )}
        <form
          className="flex flex-col gap-2 sm:flex-row sm:items-end"
          onSubmit={(e) => {
            e.preventDefault();
            void onCreate();
          }}
        >
          <Field label="New project name" className="min-w-0 flex-1">
            <Input
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="e.g. hospital-records-review"
              aria-label="New project name"
              disabled={!writable}
            />
          </Field>
          <Button type="submit" disabled={!writable || newName.trim() === "" || creating}>
            Create project
          </Button>
        </form>
        {!writable && (
          <p className="m-0 text-[13px] text-muted-foreground" role="status">
            Read only — creating a project and changing screening are off.
          </p>
        )}
      </Card>

      <LibraryCandidates writable={writable} />

      {selected && (
        <>
          <Card className="space-y-3">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h2 className="m-0 text-base font-semibold">
                Members — {selected} ({items.length})
              </h2>
              <Button variant="outline" size="sm" onClick={() => setRefreshKey((v) => v + 1)}>
                Refresh
              </Button>
            </div>
            {loadingItems && <LoadingLine>Loading project papers…</LoadingLine>}
            {itemsError && (
              <div className="space-y-2">
                <Alert>
                  <span>Could not load project papers. {itemsError}</span>
                </Alert>
                <Button variant="outline" size="sm" onClick={() => setRefreshKey((v) => v + 1)}>
                  Try again
                </Button>
              </div>
            )}
            {!loadingItems && !itemsError && items.length === 0 && (
              <p className="m-0 text-[13px] text-muted-foreground" role="status">
                This project has no papers yet. Open a paper in My Library and use “Add to
                project” in its details.
              </p>
            )}
            {items.length > 0 && (
              <ul className="m-0 list-none space-y-3 p-0" aria-label="Project papers">
                {items.map((item) => (
                  <li key={item.key} className="border-b border-border pb-3 last:border-b-0">
                    <div className="min-w-0">
                      <p className="m-0 break-words text-sm font-semibold text-foreground">
                        {item.title ?? "Untitled paper"}
                      </p>
                      <p className="m-0 mt-0.5 text-xs text-muted-foreground">
                        <span className="font-mono" title={item.key}>{shortKey(item.key)}</span>
                        {item.pdf_state ? ` · PDF: ${item.pdf_state}` : ""}
                        {` · Reading: ${item.status} · Decision: ${item.decision}`}
                      </p>
                    </div>
                    <div className="mt-2 flex flex-wrap items-end gap-2">
                      <Field label="Reading status">
                        <Select
                          aria-label={`Reading status for ${item.title ?? item.key}`}
                          value={item.status}
                          options={STATUS_OPTIONS}
                          disabled={!writable}
                          onValueChange={(value) => onMark(item, { status: value as ScreeningStatus })}
                        />
                      </Field>
                      <Field label="Screening decision">
                        <Select
                          aria-label={`Screening decision for ${item.title ?? item.key}`}
                          value={item.decision}
                          options={DECISION_OPTIONS}
                          disabled={!writable}
                          onValueChange={(value) => onMark(item, { decision: value as ScreeningDecision })}
                        />
                      </Field>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={!writable}
                        onClick={() => onRemove(item)}
                        aria-label={`Remove ${item.title ?? item.key} from project`}
                      >
                        Remove from project
                      </Button>
                      {item.pdf_state === "changed" && item.current_pdf_sha256 && (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={!writable}
                          onClick={() => onConfirmVersion(item)}
                          aria-label={`Confirm changed PDF version for ${item.title ?? item.key}`}
                        >
                          Confirm changed PDF version
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setVerifyKey(item.key)}
                        aria-label={`Use ${item.title ?? item.key} for quote check`}
                      >
                        Check quote
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <Card className="space-y-3">
            <h2 className="m-0 text-base font-semibold">Verify a quote</h2>
            <p className="m-0 text-[13px] text-muted-foreground">
              Checks the quote against the stored page text. It does not change anything, and
              it also works when read only.
            </p>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-[1fr_140px]">
              <Field label="Quote">
                <Input
                  value={verifyText}
                  onChange={(e) => setVerifyText(e.target.value)}
                  placeholder="Paste a short quote from the paper"
                  aria-label="Quote to verify"
                />
              </Field>
              <Field label="Page (optional)">
                <Input
                  value={verifyPage}
                  onChange={(e) => setVerifyPage(e.target.value)}
                  inputMode="numeric"
                  placeholder="e.g. 2"
                  aria-label="Page number (optional)"
                />
              </Field>
            </div>
            <label className="block text-xs text-muted-foreground">
              Paper key
              <Input
                value={verifyKey}
                onChange={(e) => setVerifyKey(e.target.value)}
                placeholder={items[0]?.key ?? "Pick a paper above (Check quote)"}
                aria-label="Paper key for quote check"
                className="mt-1 font-mono"
              />
            </label>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                disabled={verifyBusy || verifyText.trim() === "" || (verifyKey.trim() === "" && items.length === 0)}
                onClick={() => void onVerify()}
              >
                Verify quote
              </Button>
              {verifyResult && (
                <span role="status" className="text-[13px] text-foreground">
                  {verifyResult}
                </span>
              )}
            </div>
          </Card>

          <Card className="space-y-3">
            <h2 className="m-0 text-base font-semibold">Included matrix</h2>
            <p className="m-0 text-[13px] text-muted-foreground">
              Only papers marked Included in the current version. Download as JSON, Markdown,
              or BibTeX (BibTeX needs verified papers only).
            </p>
            <div className="flex flex-wrap items-end gap-2">
              <Field label="Format">
                <Select
                  aria-label="Matrix format"
                  value={matrixFormat}
                  options={MATRIX_OPTIONS}
                  onValueChange={(value) => selectMatrixFormat(value as MatrixFormat)}
                  className="w-36"
                />
              </Field>
              <Button disabled={matrixBusy} onClick={() => void onMatrix()}>
                {matrixBusy ? "Building matrix…" : "Build matrix"}
              </Button>
              <Button variant="outline" disabled={!shownMatrix} onClick={onDownload}>
                Download
              </Button>
            </div>
            {shownMatrix && shownMatrix.rows.length > 0 && (
              <div className="overflow-x-auto">
                <table className="table w-full text-left text-[13px]" aria-label="Included matrix">
                  <thead>
                    <tr>
                      <th scope="col" className="py-1 pr-3 font-semibold">Title</th>
                      <th scope="col" className="py-1 pr-3 font-semibold">Author</th>
                      <th scope="col" className="py-1 font-semibold">Year</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shownMatrix.rows.map((row, i) => (
                      <tr key={`${row.paper_key}-${i}`}>
                        <td className="py-1 pr-3">{row.title ?? row.paper_key}</td>
                        <td className="py-1 pr-3">{row.author ?? "—"}</td>
                        <td className="py-1">{row.year ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {shownMatrix && shownMatrix.content && (
              <pre className="m-0 max-h-72 overflow-auto whitespace-pre-wrap break-words rounded border border-border p-3 text-xs" aria-label="Matrix content">
                {shownMatrix.content}
              </pre>
            )}
          </Card>
        </>
      )}
    </section>
  );
}
