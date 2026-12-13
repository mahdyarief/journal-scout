import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "@tanstack/react-router";
import {
  deleteSearch,
  duplicateSearch,
  fetchSearches,
  importPapers,
  importSearchArchive,
  importWorkspaceArchive,
  mergePapers,
  replaySearch,
  searchArchiveUrl,
  splitSearch,
  workspaceArchiveUrl,
} from "../lib/api";
import type { Paper, SearchArchive, SearchHistoryRow } from "../lib/types";
import {
  Alert,
  Button,
  Card,
  Chip,
  PageHeader,
  LoadingLine,
  Spinner,
  LINK_CLASS,
  Checkbox,
  Input,
  Modal,
  Label,
} from "../components/ui";

const SEARCH_LIMIT = 20;

function saveJson(value: unknown, filename: string) {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }),
  );
  try {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    URL.revokeObjectURL(url);
  }
}

function formatTimestamp(timestamp: number): string {
  return new Date(timestamp * 1000).toLocaleString();
}

function formatAge(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)}s ago`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)}h ago`;
  return `${Math.round(seconds / 86400)}d ago`;
}

// The backend records all four filter keys, mostly as null, so drop empty ones.
function filterEntries(row: SearchHistoryRow): [string, string][] {
  return Object.entries(row.filters ?? {})
    .filter(([, value]) => typeof value === "string" && value.trim() !== "")
    .map(([key, value]) => [key, String(value)]);
}

export function HistoryPage() {
  const navigate = useNavigate({ from: "/history" });
  const [rows, setRows] = useState<SearchHistoryRow[]>([]);
  const [persistent, setPersistent] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [action, setAction] = useState<{ kind: "split" | "delete"; row: SearchHistoryRow } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const [importResult, setImportResult] = useState<{ count: number; format: string } | null>(null);
  const [replay, setReplay] = useState<{ id: string; query: string; papers: Paper[] } | null>(null);
  const fileInput = useRef<HTMLInputElement | null>(null);
  const importFileInput = useRef<HTMLInputElement | null>(null);
  const workspaceFileInput = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    fetchSearches(SEARCH_LIMIT)
      .then((payload) => {
        if (cancelled) return;
        setRows(payload.searches ?? []);
        setPersistent(payload.persistent !== false);
      })
      .catch((exc: unknown) => {
        if (cancelled) return;
        setError(exc instanceof Error ? exc.message : String(exc));
        setRows([]);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [refreshKey]);

  function toggleRow(id: string) {
    setSelectedIds((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function fetchArchive(row: SearchHistoryRow): Promise<SearchArchive> {
    const response = await fetch(searchArchiveUrl(row.id));
    if (!response.ok) {
      throw new Error(`Could not export "${row.query}" (${response.status})`);
    }
    return (await response.json()) as SearchArchive;
  }

  async function exportArchive(row: SearchHistoryRow) {
    setBusy(`export:${row.id}`);
    setNotice(null);
    setError(null);
    try {
      saveJson(await fetchArchive(row), `search-${row.id}.json`);
      setNotice(`Exported archive for "${row.query}"`);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  }

  async function mergeSelected() {
    const selected = rows.filter((row) => selectedIds.has(row.id));
    if (selected.length === 0) return;
    setBusy("merge");
    setNotice(null);
    setError(null);
    try {
      const archives = await Promise.all(selected.map(fetchArchive));
      const papers = archives.flatMap((archive) => archive.results ?? []);
      if (papers.length === 0) {
        throw new Error(
          "The selected searches have no archived results. Searches recorded before archives were stored cannot be merged; re-run them to capture their results.",
        );
      }
      const merged = await mergePapers(papers);
      saveJson(
        {
          format: "josc-search-archive",
          version: 1,
          query: selected.map((row) => row.query).join(" OR "),
          author: null,
          sources: null,
          filters: null,
          created_at: Date.now() / 1000,
          results: merged.results,
        } satisfies SearchArchive,
        "merged-search.json",
      );
      setNotice(`Merged ${merged.input_count} papers into ${merged.merged_count} unique results`);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  }

  async function importArchive(file: File) {
    setBusy("import");
    setNotice(null);
    setError(null);
    try {
      const archive = JSON.parse(await file.text()) as SearchArchive;
      if (!Array.isArray(archive.results)) {
        throw new Error("Archive is missing a 'results' array.");
      }
      const imported = await importSearchArchive(archive);
      setNotice(`Imported ${imported.result_count} results`);
      setRefreshKey((key) => key + 1);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
      if (fileInput.current) fileInput.current.value = "";
    }
  }

  async function importFile(file: File) {
    setBusy("import-file");
    setNotice(null);
    setError(null);
    setImportResult(null);
    try {
      const imported = await importPapers(await file.text(), undefined);
      setImportResult({ count: imported.count, format: imported.format });
      setNotice(`Imported ${imported.count} papers (format: ${imported.format})`);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
      if (importFileInput.current) importFileInput.current.value = "";
    }
  }

  async function splitRow(row: SearchHistoryRow, size: number) {
    setBusy(`split:${row.id}`);
    setNotice(null);
    setError(null);
    try {
      const split = await splitSearch(row.id, size);
      setNotice(`Split into ${split.count} searches`);
      setRefreshKey((key) => key + 1);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  }

  async function duplicateRow(row: SearchHistoryRow) {
    setBusy(`duplicate:${row.id}`);
    setNotice(null);
    setError(null);
    try {
      const copy = await duplicateSearch(row.id);
      setNotice(`Duplicated "${row.query}" as ${copy.id.slice(0, 8)}`);
      setRefreshKey((key) => key + 1);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  }

  async function deleteRow(row: SearchHistoryRow) {
    const label = row.query || row.id;
    setBusy(`delete:${row.id}`);
    setNotice(null);
    setError(null);
    try {
      await deleteSearch(row.id);
      setSelectedIds((current) => {
        const next = new Set(current);
        next.delete(row.id);
        return next;
      });
      if (replay?.id === row.id) setReplay(null);
      setNotice(`Deleted "${label}"`);
      setRefreshKey((key) => key + 1);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  }

  async function replayRow(row: SearchHistoryRow) {
    setBusy(`replay:${row.id}`);
    setNotice(null);
    setError(null);
    setReplay(null);
    try {
      const payload = await replaySearch(row.id);
      setReplay({ id: row.id, query: row.query, papers: payload.results ?? [] });
      setNotice(`Served ${payload.results?.length ?? 0} cached results (no network)`);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  }

  async function exportWorkspace() {
    setBusy("export-workspace");
    setNotice(null);
    setError(null);
    try {
      const response = await fetch(workspaceArchiveUrl());
      if (!response.ok) {
        throw new Error(`Could not export workspace (${response.status})`);
      }
      const archive = await response.json();
      saveJson(archive, "journal-scout-workspace.json");
      setNotice(`Exported ${archive.count ?? 0} searches`);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
    }
  }

  async function importWorkspace(file: File) {
    setBusy("import-workspace");
    setNotice(null);
    setError(null);
    try {
      const archive = JSON.parse(await file.text());
      if (!Array.isArray(archive.searches)) {
        throw new Error("Workspace archive is missing a 'searches' array.");
      }
      const imported = await importWorkspaceArchive(archive);
      setNotice(`Imported ${imported.count} searches`);
      setRefreshKey((key) => key + 1);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(null);
      if (workspaceFileInput.current) workspaceFileInput.current.value = "";
    }
  }

  function reload(row: SearchHistoryRow) {
    const filters = (row.filters ?? {}) as Record<string, unknown>;
    const text = (value: unknown): string | undefined =>
      typeof value === "string" && value.trim() !== "" ? value : undefined;
    navigate({
      to: "/",
      search: {
        q: row.query,
        sources: row.sources?.length ? row.sources.join(",") : undefined,
        affiliation: text(filters.affiliation),
        issn: text(filters.issn),
        orcid: text(filters.orcid),
        doi: text(filters.doi),
      },
    });
  }

  // Opens the archived result set on the search page without re-running the
  // query, so the history table does not gain a duplicate row.
  function loadCached(row: SearchHistoryRow) {
    navigate({ to: "/", search: { cached: row.id } });
  }

  return (
    <div className="w-full space-y-5">
      {action && (
        <Modal
          aria-label={action.kind === "delete" ? "Delete search" : "Split search"}
          onDismiss={() => setAction(null)}
        >
          <form
            onSubmit={(event) => {
              event.preventDefault();
              if (action.kind === "delete") {
                void deleteRow(action.row);
              } else {
                const size = Number(new FormData(event.currentTarget).get("size"));
                if (!Number.isSafeInteger(size) || size < 1) return;
                void splitRow(action.row, size);
              }
              setAction(null);
            }}
          >
            <header>
              <h2>{action.kind === "delete" ? "Delete search?" : "Split search"}</h2>
              <p className="break-words">{action.row.query || action.row.id}</p>
            </header>
            {action.kind === "delete" ? (
              <p>This permanently removes the search from history.</p>
            ) : (
              <Label className="flex-col items-start">
                Results per search
                <Input name="size" type="number" min={1} step={1} required defaultValue={50} />
              </Label>
            )}
            <footer>
              <Button variant="outline" onClick={() => setAction(null)}>
                Cancel
              </Button>
              <Button
                type="submit"
                disabled={busy !== null}
                variant={action.kind === "delete" ? "danger" : "primary"}
              >
                {action.kind === "delete" ? "Delete search" : "Split search"}
              </Button>
            </footer>
          </form>
        </Modal>
      )}
      <PageHeader
        title="Search history"
        description="Recent searches recorded by the server, newest first. Reload one to re-run it with the same query, sources and filters."
      />

      <div className="flex flex-wrap items-center gap-1.5">
        <Button variant="ghost" onClick={() => fileInput.current?.click()} disabled={busy !== null}>
          {busy === "import" ? (
            <>
              <Spinner size="xs" />
              Importing…
            </>
          ) : (
            "Import archive"
          )}
        </Button>
        <Input
          ref={fileInput}
          type="file"
          accept="application/json,.json"
          className="hidden"
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) void importArchive(file);
          }}
        />
        <Button
          variant="ghost"
          onClick={() => importFileInput.current?.click()}
          disabled={busy !== null}
        >
          {busy === "import-file" ? (
            <>
              <Spinner size="xs" />
              Importing…
            </>
          ) : (
            "Import file"
          )}
        </Button>
        <Input
          ref={importFileInput}
          type="file"
          accept=".ris,.bib,.bibtex,.enw,.csv,.txt,.ciw"
          className="hidden"
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) void importFile(file);
          }}
        />
        <Button variant="ghost" onClick={exportWorkspace} disabled={busy !== null}>
          {busy === "export-workspace" ? (
            <>
              <Spinner size="xs" />
              Exporting…
            </>
          ) : (
            "Export workspace"
          )}
        </Button>
        <Button
          variant="ghost"
          onClick={() => workspaceFileInput.current?.click()}
          disabled={busy !== null}
        >
          {busy === "import-workspace" ? (
            <>
              <Spinner size="xs" />
              Importing…
            </>
          ) : (
            "Import workspace"
          )}
        </Button>
        <Input
          ref={workspaceFileInput}
          type="file"
          accept="application/json,.json"
          className="hidden"
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) void importWorkspace(file);
          }}
        />
        <Button onClick={mergeSelected} disabled={busy !== null || selectedIds.size === 0}>
          {busy === "merge" ? (
            <>
              <Spinner size="xs" />
              Merging…
            </>
          ) : (
            `Merge selected (${selectedIds.size})`
          )}
        </Button>
        {selectedIds.size > 0 && (
          <Button variant="ghost" onClick={() => setSelectedIds(new Set())}>
            Clear
          </Button>
        )}
      </div>

      {notice && <Alert tone="ok">{notice}</Alert>}

      {importResult && (
        <div className="flex flex-wrap items-center gap-2 text-[13px] text-muted-foreground">
          <span>
            Imported {importResult.count} papers (format: {importResult.format})
          </span>
          <Link to="/" className={LINK_CLASS} data-variant="link">
            Go to search
          </Link>
        </div>
      )}

      {replay && (
        <div className="card scout-card gap-1 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="m-0 text-[13px] text-foreground">
              Cached results for "{replay.query}" · {replay.papers.length} papers
            </p>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setReplay(null)}
              className="text-xs text-muted-foreground hover:text-foreground"
            >
              Close
            </Button>
          </div>
          <ul className="scroll-thin mt-2 max-h-56 space-y-1 overflow-auto pl-4 text-xs text-muted-foreground">
            {replay.papers.slice(0, 50).map((paper, index) => (
              <li key={`${paper.doi ?? paper.title}-${index}`}>
                {paper.title}
                {paper.year ? ` (${paper.year})` : ""}
              </li>
            ))}
          </ul>
          {replay.papers.length > 50 && (
            <p className="mt-1 text-xs text-muted-foreground">
              Showing the first 50 of {replay.papers.length}.
            </p>
          )}
        </div>
      )}

      {loading && <LoadingLine>Loading history…</LoadingLine>}

      {error && <Alert>{error}</Alert>}

      {!error && !loading && !persistent && (
        <Alert tone="warn">History unavailable: persistent storage (Turso) is not configured.</Alert>
      )}

      {!error && !loading && persistent && rows.length === 0 && (
        <p className="m-0 text-[13px] text-muted-foreground">No searches recorded yet.</p>
      )}

      {rows.length > 0 && (
        <div className="space-y-2">
          {rows.map((row) => {
            const filters = filterEntries(row);
            return (
              <Card
                key={row.id}
                className={`history-row flex flex-col gap-1.5 p-2.5 ${
                  selectedIds.has(row.id) ? "border-primary/60 bg-primary/[0.07]" : ""
                }`}
              >
                <div className="flex flex-wrap items-start justify-between gap-1.5">
                  <div className="flex min-w-0 items-start gap-1.5">
                    <Checkbox
                      checked={selectedIds.has(row.id)}
                      onChange={() => toggleRow(row.id)}
                      aria-label={`Select search ${row.query || row.id}`}
                      className="mt-0.5 shrink-0"
                    />
                    <div className="min-w-0">
                      <p className="m-0 break-words text-[13px] font-medium text-foreground">
                        {row.query || "(empty query)"}
                      </p>
                      <p className="m-0 text-xs text-muted-foreground">
                        {formatTimestamp(row.created_at)}
                        {row.author ? ` · ${row.author}` : ""}
                      </p>
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => exportArchive(row)}
                      disabled={busy !== null}
                    >
                      {busy === `export:${row.id}` ? (
                        <>
                          <Spinner size="xs" />
                          Exporting…
                        </>
                      ) : (
                        "Export"
                      )}
                    </Button>
                    <Button variant="ghost" size="sm" onClick={() => reload(row)}>
                      Reload
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => setAction({ kind: "split", row })}
                      disabled={busy !== null}
                    >
                      {busy === `split:${row.id}` ? (
                        <>
                          <Spinner size="xs" />
                          Splitting…
                        </>
                      ) : (
                        "Split"
                      )}
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => duplicateRow(row)}
                      disabled={busy !== null}
                    >
                      {busy === `duplicate:${row.id}` ? (
                        <>
                          <Spinner size="xs" />
                          Copying…
                        </>
                      ) : (
                        "Duplicate"
                      )}
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => loadCached(row)}
                      disabled={busy !== null}
                    >
                      Load cached results
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => replayRow(row)}
                      disabled={busy !== null}
                    >
                      {busy === `replay:${row.id}` ? (
                        <>
                          <Spinner size="xs" />
                          Loading…
                        </>
                      ) : (
                        "Retry from cache"
                      )}
                    </Button>
                    <Button
                      variant="danger"
                      size="sm"
                      onClick={() => setAction({ kind: "delete", row })}
                      disabled={busy !== null}
                    >
                      {busy === `delete:${row.id}` ? (
                        <>
                          <Spinner size="xs" />
                          Deleting…
                        </>
                      ) : (
                        "Delete"
                      )}
                    </Button>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                  <Chip className="tabular-nums text-foreground">{row.result_count} results</Chip>
                  {typeof row.size_bytes === "number" && row.size_bytes > 0 && (
                    <Chip className="tabular-nums">{(row.size_bytes / 1024).toFixed(1)} KB</Chip>
                  )}
                  {typeof row.age_seconds === "number" && (
                    <Chip className="tabular-nums">{formatAge(row.age_seconds)}</Chip>
                  )}
                  {(row.sources ?? []).map((source) => (
                    <Chip key={source}>{source}</Chip>
                  ))}
                  {filters.map(([name, value]) => (
                    <Chip key={name}>
                      {name}: {String(value)}
                    </Chip>
                  ))}
                </div>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
