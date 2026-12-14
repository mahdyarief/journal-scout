import { Fragment, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import {
  Alert,
  Button,
  Card,
  Chip,
  Field,
  Input,
  LoadingLine,
  PageHeader,
  Select,
  Spinner,
} from "../components/ui";
import { useLibraryCapabilities } from "../components/library/useLibraryCapabilities";
import { LibraryUnavailable } from "../components/library/LibraryUnavailable";
import {
  getActivityTrace,
  listActivityErrors,
  listActivityTraces,
  retryJob,
  type ActivityErrorRow,
  type ActivityTraceDetail,
  type ActivityTraceSummary,
  type ActivityTreeSpan,
} from "../lib/libraryActivity";
import { getJob, isTerminalJob, type LibraryJob } from "../lib/libraryJobs";

const STATUS_OPTIONS: readonly [string, string][] = [
  ["all", "All statuses"],
  ["running", "Running"],
  ["error", "Error"],
  ["success", "Success"],
];

function formatMs(ms: number | null): string {
  if (ms == null || !Number.isFinite(ms)) return "-";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

function relativeTime(started: number | null): string {
  if (started == null) return "-";
  const diff = Date.now() - started * 1000;
  if (diff < 0) return "just now";
  const seconds = Math.floor(diff / 1000);
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function statusIcon(status: string): string {
  if (status === "error") return "✕";
  if (status === "success") return "✓";
  if (status === "running") return "…";
  return "i";
}

function TreeRows({ spans, depth, max }: { spans: ActivityTreeSpan[]; depth: number; max: number }) {
  return (
    <>
      {spans.map((span) => (
        <Fragment key={span.span_id}>
          <div
            className="flex flex-wrap items-baseline gap-x-2 px-3 py-2 text-xs"
            style={{ paddingLeft: `${12 + depth * 18}px` }}
          >
            <span aria-hidden="true" className={span.status === "error" ? "text-red-800" : "text-muted-foreground"}>
              {statusIcon(span.status)}
            </span>
            <span className="min-w-0 font-mono text-foreground">{span.name}</span>
            <Chip>{span.status}</Chip>
            <span className="tabular-nums text-muted-foreground">{formatMs(span.duration_ms)}</span>
            <span className="relative h-1.5 min-w-16 flex-1 overflow-hidden rounded bg-muted" aria-hidden="true">
              <span
                className="absolute inset-y-0 left-0 bg-primary"
                style={{ width: `${span.duration_ms != null && max > 0 ? Math.max(2, Math.min(100, (span.duration_ms / max) * 100)) : 0}%` }}
              />
            </span>
            {span.error_code && <span className="font-mono text-red-800">{span.error_code}</span>}
            {span.message && <span className="text-muted-foreground">{span.message}</span>}
          </div>
          <TreeRows spans={span.children} depth={depth + 1} max={max} />
        </Fragment>
      ))}
    </>
  );
}

export function LibraryActivityPage() {
  const { state, retry } = useLibraryCapabilities();
  const navigate = useNavigate();
  const search = useSearch({ from: "/library/activity" }) as { trace?: string };
  const traceParam = typeof search.trace === "string" ? search.trace : "";

  const [live, setLive] = useState(true);
  const [traces, setTraces] = useState<ActivityTraceSummary[]>([]);
  const [errors, setErrors] = useState<ActivityErrorRow[]>([]);
  const [statusFilter, setStatusFilter] = useState("all");
  const [nameFilter, setNameFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nowTick, setNowTick] = useState(0);

  const [detail, setDetail] = useState<ActivityTraceDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const [job, setJob] = useState<LibraryJob | null>(null);
  const [retryPending, setRetryPending] = useState(false);
  const [retryMessage, setRetryMessage] = useState<string | null>(null);

  const enabled = state.phase === "ready" && state.capabilities.enabled;
  const writable = state.phase === "ready" && state.capabilities.writable;
  const canRetry = state.phase === "ready" && state.capabilities.retry === true;

  async function loadList() {
    try {
      const [list, errs] = await Promise.all([
        listActivityTraces({
          limit: 100,
          status: statusFilter === "all" ? undefined : statusFilter,
          name: nameFilter.trim() || undefined,
        }),
        listActivityErrors(24),
      ]);
      setTraces(list.traces);
      setErrors(errs.errors);
      setError(null);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (!enabled) return;
    void loadList();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, statusFilter, nameFilter]);

  useEffect(() => {
    if (!enabled || !live) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState !== "visible") return;
      void loadList();
      setNowTick((v) => v + 1);
    }, 2000);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, live, statusFilter, nameFilter]);

  useEffect(() => {
    if (!traceParam || !enabled) {
      setDetail(null);
      setJob(null);
      return;
    }
    let alive = true;
    setDetailLoading(true);
    setDetailError(null);
    getActivityTrace(traceParam)
      .then((data) => {
        if (alive) setDetail(data);
      })
      .catch((exc: unknown) => {
        if (alive) setDetailError(exc instanceof Error ? exc.message : String(exc));
      })
      .finally(() => {
        if (alive) setDetailLoading(false);
      });
    getJob(traceParam)
      .then((data) => {
        if (alive) setJob(data);
      })
      .catch(() => {
        if (alive) setJob(null);
      });
    return () => {
      alive = false;
    };
  }, [traceParam, enabled]);

  // While a job on this trace is still queued/running, keep its view fresh
  // so the Retry button returns when the retried item fails again.
  useEffect(() => {
    if (!traceParam || !enabled || !job) return;
    if (isTerminalJob(job.status)) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      if (document.visibilityState !== "visible") return;
      void getJob(traceParam)
        .then((fresh) => {
          if (!cancelled) setJob(fresh);
        })
        .catch(() => undefined);
    }, 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [traceParam, enabled, job?.job_id, job?.status]);

  const retryableItems = useMemo(
    () => (job?.items ?? []).filter((item) => item.retryable === true && item.status === "failed"),
    [job],
  );
  const canRetryCurrent = canRetry && retryableItems.length > 0;
  const maxMs = detail ? Math.max(0, ...detail.spans.map((s) => s.duration_ms ?? 0)) : 0;
  void nowTick;

  function openTrace(traceId: string) {
    void navigate({ to: "/library/activity", search: { trace: traceId } });
  }

  async function copyTrace() {
    try {
      await navigator.clipboard.writeText(traceParam);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }

  async function doRetry() {
    if (!job || retryPending) return;
    setRetryPending(true);
    setRetryMessage(null);
    try {
      await retryJob(job.job_id);
      setRetryMessage("Retry queued. Failed items are running again.");
      const [freshJob, freshDetail] = await Promise.all([
        getJob(job.job_id).catch(() => null),
        getActivityTrace(job.job_id).catch(() => null),
      ]);
      if (freshJob) setJob(freshJob);
      if (freshDetail) setDetail(freshDetail);
      void loadList();
    } catch (exc) {
      setRetryMessage(exc instanceof Error ? exc.message : "Retry failed.");
    } finally {
      setRetryPending(false);
    }
  }

  if (state.phase === "loading") {
    return (
      <section className="space-y-4">
        <PageHeader title="Activity" />
        <LoadingLine>Checking library access…</LoadingLine>
      </section>
    );
  }

  if (state.phase === "error") {
    return (
      <LibraryUnavailable message="The library service could not be reached. No private data was loaded." onRetry={retry} />
    );
  }

  if (!state.capabilities.enabled || state.capabilities.activity === false) {
    return (
      <LibraryUnavailable message="Activity logging is not available on this server." onRetry={retry} />
    );
  }

  return (
    <section className="space-y-4">
      <PageHeader title="Activity" description="Debug traces for library jobs, searches and uploads." />
      {!writable && (
        <Alert tone="warn">This library is read-only. You can view activity and traces, but retry is turned off.</Alert>
      )}
      {error && (
        <Alert tone="error" role="alert">
          {error}
        </Alert>
      )}

      <Card className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="m-0 text-sm font-semibold text-foreground">Errors (24 h)</h2>
          {errors.length === 0 ? (
            <span className="text-xs text-muted-foreground">No errors in the last 24 hours.</span>
          ) : (
            <ul className="m-0 flex flex-wrap gap-1.5 p-0" aria-label="Recent errors">
              {errors.map((row) => (
                <li key={`${row.name}-${row.error_code}`}>
                  <Chip className="border-red-500/40 bg-red-500/10 text-red-800">
                    {row.name}: {row.error_code} ×{row.count}
                  </Chip>
                </li>
              ))}
            </ul>
          )}
        </div>

        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => event.preventDefault()}
          aria-label="Activity filters"
        >
          <Field label="Status">
            <Select
              aria-label="Filter by status"
              value={statusFilter}
              options={STATUS_OPTIONS}
              onValueChange={setStatusFilter}
            />
          </Field>
          <Field label="Stage name">
            <Input
              aria-label="Filter by stage name"
              value={nameFilter}
              onChange={(event) => setNameFilter(event.target.value)}
              placeholder="save_to_library"
              className="w-44"
            />
          </Field>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setLive((v) => !v)}
            aria-pressed={live}
          >
            {live ? "Pause live" : "Go live"}
          </Button>
          <Button variant="ghost" size="sm" onClick={() => void loadList()}>
            Refresh
          </Button>
          <span className="text-xs text-muted-foreground" role="status" aria-live="polite">
            {live && !document.hidden ? "Live updates on." : "Live updates paused."}
          </span>
        </form>
      </Card>

      {loading ? (
        <LoadingLine>Loading activity…</LoadingLine>
      ) : traces.length === 0 ? (
        <p className="m-0 text-xs text-muted-foreground" role="status">
          No activity yet. Traces appear after a search, upload or import job.
        </p>
      ) : (
        <Card className="divide-y divide-border" aria-label="Activity traces">
          {traces.map((trace) => (
            <div key={trace.trace_id} className="flex flex-wrap items-center gap-2 px-3 py-2.5">
              <button
                type="button"
                className="btn min-w-0 flex-1 text-left"
                data-variant="ghost"
                onClick={() => openTrace(trace.trace_id)}
                aria-label={`Open trace ${trace.trace_id}`}
              >
                <span className="block truncate font-mono text-xs text-foreground">{trace.root || trace.name}</span>
                <span className="block text-xs text-muted-foreground">
                  {relativeTime(trace.started)} · {formatMs(trace.duration_ms)} · {trace.span_count} spans
                  {trace.error_code ? ` · ${trace.error_code}` : ""}
                </span>
              </button>
              <Chip>{trace.status}</Chip>
            </div>
          ))}
        </Card>
      )}

      {traceParam && (
        <section className="space-y-2" aria-label="Trace detail">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="m-0 text-sm font-semibold text-foreground">
              Trace <span className="font-mono">{traceParam}</span>
            </h2>
            <Button variant="outline" size="sm" onClick={() => void copyTrace()}>
              {copied ? "Copied" : "Copy trace id"}
            </Button>
            <Link to="/library/activity" search={{}} className="btn text-primary" data-variant="outline" data-size="sm">
              Close
            </Link>
          </div>

          {detailLoading && <LoadingLine>Loading trace…</LoadingLine>}
          {detailError && (
            <Alert tone="error" role="alert">
              {detailError}
            </Alert>
          )}
          {detail && detail.spans.length === 0 && !detailLoading && (
            <p className="m-0 text-xs text-muted-foreground" role="status">
              No spans recorded for this trace.
            </p>
          )}
          {detail && detail.spans.length > 0 && (
            <>
              {detail.diagnosis.length > 0 && (
                <div className="space-y-1" aria-label="Diagnosis">
                  {detail.diagnosis.map((item) => (
                    <Alert key={`${item.span}-${item.error_code}`} tone="warn">
                      <span className="font-mono">{item.error_code}</span> — {item.hint}
                    </Alert>
                  ))}
                </div>
              )}
              <Card className="divide-y divide-border">
                <TreeRows spans={detail.tree} depth={0} max={maxMs} />
              </Card>
            </>
          )}

          {job ? (
            <Card className="space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="m-0 text-sm font-semibold text-foreground">Job</h3>
                <Chip>{job.status}</Chip>
                <span className="text-xs text-muted-foreground">{retryableItems.length} retryable failed item(s)</span>
              </div>
              {canRetryCurrent ? (
                <Button onClick={() => void doRetry()} disabled={retryPending}>
                  {retryPending ? (
                    <>
                      <Spinner size="xs" /> Retrying…
                    </>
                  ) : (
                    "Retry failed items"
                  )}
                </Button>
              ) : (
                <p className="m-0 text-xs text-muted-foreground" role="status">
                  {canRetry ? "No retryable failed items on this job." : "Retry is not available in this mode."}
                </p>
              )}
              {retryMessage && (
                <p className="m-0 text-xs text-muted-foreground" role="status" aria-live="polite">
                  {retryMessage}
                </p>
              )}
            </Card>
          ) : null}
        </section>
      )}
    </section>
  );
}
