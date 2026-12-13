import { useEffect, useRef, useState } from "react";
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
import {
  getStats,
  listPapers,
  onLibraryChanged,
  searchPapers,
  type LibraryPaper,
  type LibrarySearchMode,
  type LibrarySort,
  type LibraryStats,
  type LibraryStatusFilter,
} from "../lib/libraryCatalog";
import { libraryChanged, listJobs, pollJob } from "../lib/libraryJobs";
import { useLibraryCapabilities } from "../components/library/useLibraryCapabilities";
import { LibraryUnavailable } from "../components/library/LibraryUnavailable";
import { LibraryPaperBadges } from "../components/library/LibraryBadges";
import { LibraryPaperDrawer } from "../components/library/LibraryPaperDrawer";

const PAGE_SIZES: readonly [string, string][] = [
  ["10", "10"],
  ["25", "25"],
  ["50", "50"],
  ["100", "100"],
];

const STATUS_OPTIONS: readonly [LibraryStatusFilter, string][] = [
  ["all", "All papers"],
  ["pending", "Metadata pending"],
  ["verified", "Verified"],
  ["needs_ocr", "Needs OCR"],
];

const SORT_OPTIONS: readonly [LibrarySort, string][] = [
  ["title", "Title"],
  ["year_desc", "Newest year"],
  ["key", "Library key"],
];

const MODE_OPTIONS: readonly [LibrarySearchMode, string][] = [
  ["hybrid", "Hybrid"],
  ["bm25", "Keywords (BM25)"],
  ["dense", "Meaning (dense)"],
  ["metadata", "Metadata"],
];

function statsLine(stats: LibraryStats | null): string {
  if (!stats) return "Loading library summary…";
  return [
    `${stats.papers} papers`,
    `${stats.pdfs} PDFs`,
    `${stats.chunks} chunks`,
    `${stats.metadata_pending} metadata pending`,
    `${stats.needs_ocr} need OCR`,
    `Index: ${stats.dense_index ?? "not reported"}`,
  ].join(" · ");
}

export function LibraryPage() {
  const { state, retry } = useLibraryCapabilities();
  const enabled = state.phase === "ready" && state.capabilities.enabled;
  const writable = state.phase === "ready" && state.capabilities.writable;

  const [stats, setStats] = useState<LibraryStats | null>(null);
  const [watchFailed, setWatchFailed] = useState(false);
  const [watchRetry, setWatchRetry] = useState(0);
  const [statsError, setStatsError] = useState<string | null>(null);

  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<LibrarySearchMode>("hybrid");
  const [searchActive, setSearchActive] = useState(false);
  const [degraded, setDegraded] = useState<string | null>(null);
  const [searchModeUsed, setSearchModeUsed] = useState<string>("");

  const [status, setStatus] = useState<LibraryStatusFilter>("all");
  const [sort, setSort] = useState<LibrarySort>("title");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);

  const [items, setItems] = useState<LibraryPaper[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  const [selected, setSelected] = useState<LibraryPaper | null>(null);
  const selectedTrigger = useRef<HTMLElement | null>(null);
  const sequence = useRef(0);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    getStats(controller.signal)
      .then((data) => {
        setStats(data);
        setStatsError(null);
      })
      .catch((exc: unknown) => {
        if (controller.signal.aborted) return;
        setStatsError(exc instanceof Error ? exc.message : String(exc));
      });
    return () => controller.abort();
  }, [enabled, refreshKey]);

  useEffect(() => {
    if (!enabled) return;
    const current = ++sequence.current;
    const controller = new AbortController();
    setLoading(true);
    setError(null);

    const request = searchActive
      ? searchPapers({ query: query.trim(), mode, limit: 20 }, controller.signal).then(
          (result) => ({
            rows: result.items,
            total: result.items.length,
            degraded: result.degraded,
            modeUsed: result.mode,
          }),
        )
      : listPapers({ page, pageSize, status, sort }, controller.signal).then((result) => ({
          rows: result.items,
          total: result.total,
          degraded: null,
          modeUsed: "",
        }));

    request
      .then((result) => {
        if (sequence.current !== current || controller.signal.aborted) return;
        setItems(result.rows);
        setTotal(result.total);
        setDegraded(result.degraded);
        setSearchModeUsed(result.modeUsed);
        setLoading(false);
      })
      .catch((exc: unknown) => {
        if (sequence.current !== current || controller.signal.aborted) return;
        setError(exc instanceof Error ? exc.message : String(exc));
        setItems([]);
        setLoading(false);
      });

    return () => controller.abort();
  }, [enabled, searchActive, query, mode, page, pageSize, status, sort, refreshKey]);

  useEffect(() => {
    return onLibraryChanged(() => setRefreshKey((value) => value + 1));
  }, []);

  // W2: resume watching still-pending import jobs from THIS page.
  // Imports owns its pollers only while mounted; navigating here while a
  // job is queued used to lose the terminal refresh (controller repro:
  // job done server-side, list still showed the old count). Poll locally
  // with pollJob until terminal, then bump refreshKey so list+stats
  // (and an open drawer via its own library-changed listener) refetch
  // with no reload. Cleanup aborts only this page's controllers.
  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    const controllers = new Map<string, AbortController>();
    const startWatch = (jobId: string) => {
      if (controllers.has(jobId)) return;
      const controller = new AbortController();
      controllers.set(jobId, controller);
      const run = async () => {
        try {
          await pollJob(jobId, () => undefined, { signal: controller.signal });
        } catch {
          if (!cancelled && !controller.signal.aborted) setWatchFailed(true);
          return;
        } finally {
          controllers.delete(jobId);
        }
        if (!cancelled && !controller.signal.aborted) {
          // Dispatch the shared event (not only local state) so an open
          // detail drawer refetches too; this page's own listener bumps
          // refreshKey as well.
          libraryChanged();
          setRefreshKey((value) => value + 1);
        }
      };
      void run();
    };
    void (async () => {
      try {
        const list = await listJobs(1, 25);
        if (cancelled) return;
        for (const job of list.items) {
          const pending =
            (job.counts?.queued ?? 0) > 0 ||
            (job.counts?.running ?? 0) > 0 ||
            job.status === "queued" ||
            job.status === "running";
          if (pending) startWatch(job.job_id);
        }
      } catch {
        // Initial list/stats effects surface real errors; a failed job
        // scan here is retried on the next mount.
      }
    })();
    return () => {
      cancelled = true;
      for (const c of controllers.values()) c.abort();
      controllers.clear();
    };
  }, [enabled, watchRetry]);

  const runSearch = () => {
    if (query.trim() === "") return;
    setSearchActive(true);
  };

  const clearSearch = () => {
    setSearchActive(false);
    setQuery("");
    setDegraded(null);
  };

  const openDetail = (paper: LibraryPaper, trigger: HTMLElement) => {
    selectedTrigger.current = trigger;
    setSelected(paper);
  };

  const closeDetail = () => setSelected(null);

  const pageCount = Math.max(1, Math.ceil(total / pageSize));

  if (state.phase === "loading") {
    return (
      <section className="space-y-4">
        <PageHeader title="My Library" />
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
        title="My Library"
        description={
          writable
            ? statsLine(stats)
            : `${statsLine(stats)} · Read only`
        }
      />
      <div>
        <a href="/library/projects" className="text-sm text-primary hover:underline">
          Research projects
        </a>
      </div>
      {watchFailed && (
        <Alert tone="warn">
          Import status updates stopped.
          <button onClick={() => { setWatchFailed(false); setWatchRetry(v => v + 1); }}>Try again</button>
        </Alert>
      )}
      {statsError && (
        <Alert tone="warn">
          <span>Summary unavailable: {statsError}</span>
        </Alert>
      )}

      <Card className="space-y-3">
        <form
          className="flex flex-col gap-2 sm:flex-row sm:items-end"
          onSubmit={(event) => {
            event.preventDefault();
            runSearch();
          }}
        >
          <Field label="Search my library" className="min-w-0 flex-1">
            <Input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Title words, authors, or concepts"
              aria-label="Search my library"
            />
          </Field>
          <Select
            aria-label="Search mode"
            value={mode}
            options={MODE_OPTIONS}
            onValueChange={(value) => setMode(value as LibrarySearchMode)}
            className="sm:w-44"
          />
          <Button type="submit" disabled={query.trim() === "" || loading}>
            Search
          </Button>
          {searchActive && (
            <Button variant="outline" onClick={clearSearch}>
              Browse all
            </Button>
          )}
        </form>

        {searchActive && (
          <p className="m-0 text-[13px] text-muted-foreground" role="status">
            Showing top search results
            {searchModeUsed ? ` (${searchModeUsed})` : ""}. Use “Browse all” for the full catalog.
          </p>
        )}
        {searchActive && degraded && (
          <Alert tone="warn">
            <span>
              Search is running in a limited mode ({degraded}). Weak matches are labeled
              below.
            </span>
          </Alert>
        )}

        {!searchActive && (
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            <Field label="Status filter">
              <Select
                aria-label="Status filter"
                value={status}
                options={STATUS_OPTIONS}
                onValueChange={(value) => {
                  setStatus(value as LibraryStatusFilter);
                  setPage(1);
                }}
              />
            </Field>
            <Field label="Sort by">
              <Select
                aria-label="Sort by"
                value={sort}
                options={SORT_OPTIONS}
                onValueChange={(value) => {
                  setSort(value as LibrarySort);
                  setPage(1);
                }}
              />
            </Field>
            <Field label="Per page">
              <Select
                aria-label="Papers per page"
                value={String(pageSize)}
                options={PAGE_SIZES}
                onValueChange={(value) => {
                  setPageSize(Number(value));
                  setPage(1);
                }}
              />
            </Field>
          </div>
        )}
      </Card>

      {loading && <LoadingLine>Loading your library…</LoadingLine>}
      {error && (
        <div className="space-y-2">
          <Alert>
            <span>Could not load the library. {error}</span>
          </Alert>
          <Button variant="outline" onClick={() => setRefreshKey((value) => value + 1)}>
            Try again
          </Button>
        </div>
      )}

      {!loading && !error && items.length === 0 && (
        <Card>
          <p className="m-0 text-[13px] text-muted-foreground">
            {searchActive
              ? "No matching papers in your library. Try different words or another mode."
              : "Your library is empty. Use Imports to add a PDF or save a paper from search results."}
          </p>
        </Card>
      )}

      {items.length > 0 && (
        <ul className="m-0 list-none space-y-2 p-0" aria-label="Library papers">
          {items.map((paper) => (
            <li key={paper.key}>
              <Card className="space-y-2">
                <button
                  type="button"
                  onClick={(event) => openDetail(paper, event.currentTarget)}
                  className="block w-full max-w-full text-left"
                  aria-label={`Details for ${paper.title ?? "untitled paper"}`}
                >
                  <span className="block truncate text-sm font-semibold text-foreground">
                    {paper.title ?? "Untitled paper"}
                  </span>
                  <span className="mt-0.5 block truncate text-xs text-muted-foreground">
                    {[paper.author ?? "Unknown author", paper.year].filter(Boolean).join(" · ")}
                    {" · "}
                    {paper.chunks} chunks
                    {paper.page_start != null ? ` · page ${paper.page_start}` : ""}
                  </span>
                </button>
                <LibraryPaperBadges paper={paper} />
                {paper.snippet && (
                  <p className="m-0 line-clamp-2 text-[13px] leading-relaxed text-muted-foreground">
                    {paper.snippet}
                  </p>
                )}
              </Card>
            </li>
          ))}
        </ul>
      )}

      {!searchActive && total > 0 && (
        <nav aria-label="Library pages" className="flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={page <= 1 || loading}
            onClick={() => setPage((value) => Math.max(1, value - 1))}
          >
            Previous
          </Button>
          <span className="text-[13px] text-muted-foreground" aria-live="polite">
            Page {page} of {pageCount} · {total} papers
          </span>
          <Button
            variant="outline"
            size="sm"
            disabled={page >= pageCount || loading}
            onClick={() => setPage((value) => Math.min(pageCount, value + 1))}
          >
            Next
          </Button>
        </nav>
      )}

      {selected && (
        <LibraryPaperDrawer
          paper={selected}
          writable={writable}
          onClose={closeDetail}
          returnFocusTo={selectedTrigger.current}
          onOpenPaper={(paper) => {
            selectedTrigger.current = document.activeElement as HTMLElement | null;
            setSelected(paper);
          }}
        />
      )}
    </section>
  );
}
