import { useCallback, useEffect, useRef, useState } from "react";
import { libraryRequest } from "../../lib/libraryTransport";
import { LinkButton, TextButton } from "../ui";

export type CandidateDecision = "pending" | "approved" | "rejected" | "queued" | "failed" | "acquired";
export type CandidateOwnership = "not_owned" | "owned" | "ambiguous" | "other_version";

export interface LibraryCandidate {
  id: string;
  title: string;
  doi: string | null;
  arxiv: string | null;
  year: number | null;
  author: string;
  venue: string;
  decision: CandidateDecision;
  ownership: { state: CandidateOwnership; local_keys: string[]; identifier: string | null };
  identifier: string | null;
  acquirable: boolean;
  sources: { kind: string; ref: string; seen_at: number }[];
  job_id: string | null;
  job_state: string | null;
  acquired_key: string | null;
}

type WatchOption = { id: string; name?: string };

async function postCandidate<T>(body: Record<string, unknown>): Promise<T> {
  return libraryRequest<T>("/candidates", { method: "POST", body: JSON.stringify(body) });
}

function stateLabel(item: LibraryCandidate): string {
  if (item.decision === "acquired") return "Acquired";
  if (item.decision === "failed") return "Failed — can retry";
  if (item.decision === "queued") return "Queued";
  if (item.ownership.state === "owned") return "Owned";
  if (item.ownership.state === "ambiguous") return "Ambiguous";
  if (item.ownership.state === "other_version") return "Other version owned";
  return "Not owned";
}

/** Wave 10 W3: persistent candidates from watch/search, explicit approval only. */
export function LibraryCandidates({ writable }: { writable: boolean }) {
  const [items, setItems] = useState<LibraryCandidate[]>([]);
  const [watches, setWatches] = useState<WatchOption[]>([]);
  const [watchId, setWatchId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ title: "", doi: "", arxiv: "", year: "", author: "" });
  const timerRef = useRef<number | null>(null);

  const clearPoll = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const load = useCallback(async () => {
    try {
      const data = await libraryRequest<{ items: LibraryCandidate[] }>("/candidates");
      const next = data.items ?? [];
      setItems(next);
      setError(null);
      // Poll until no candidate is queued/running, so the UI never sticks.
      clearPoll();
      if (next.some((i) => i.decision === "queued")) {
        timerRef.current = window.setTimeout(() => void load(), 2000);
      }
      return next;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Candidates unavailable.");
      return [];
    }
  }, [clearPoll]);

  useEffect(() => clearPoll, [clearPoll]);

  useEffect(() => {
    void load();
    if (writable) {
      fetch("/api/watches", { credentials: "same-origin" })
        .then((r) => (r.ok ? r.json() : []))
        .then((rows: unknown) => {
          const list = (Array.isArray(rows) ? rows : (rows as { watches?: unknown[] })?.watches ?? []) as WatchOption[];
          setWatches(list.filter((w) => w && typeof w.id === "string"));
        })
        .catch(() => setWatches([]));
    }
  }, [load, writable]);

  const mutate = async (body: Record<string, unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await postCandidate(body);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  };

  const addManual = () => {
    const entry: Record<string, string> = {};
    if (form.doi.trim()) entry.doi = form.doi.trim();
    if (form.arxiv.trim()) entry.arxiv = form.arxiv.trim();
    if (form.title.trim()) entry.title = form.title.trim();
    if (form.author.trim()) entry.author = form.author.trim();
    if (form.year.trim()) entry.year = form.year.trim();
    if (!entry.doi && !entry.arxiv && !entry.title) {
      setError("Supply a DOI, arXiv ID, or title.");
      return;
    }
    void mutate({ action: "add", source_kind: "manual", items: [entry] });
  };

  return (
    <section aria-labelledby="candidates-heading" className="space-y-3">
      <h2 id="candidates-heading" className="text-base font-semibold">Candidates</h2>
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}

      {writable && (
        <div className="flex flex-wrap items-end gap-2">
          {([
            ["title", "Title"],
            ["doi", "DOI"],
            ["arxiv", "arXiv ID"],
            ["year", "Year"],
            ["author", "Author"],
          ] as const).map(([key, label]) => (
            <label key={key} className="flex flex-col gap-1 text-sm">
              {label}
              <input
                value={form[key]}
                onChange={(e) => setForm({ ...form, [key]: e.target.value })}
                className="rounded border border-neutral-300 px-2 py-1"
                aria-label={label}
              />
            </label>
          ))}
          <TextButton type="button" onClick={addManual} disabled={busy}>Add candidate</TextButton>
          {watches.length > 0 && (
            <>
              <label className="flex flex-col gap-1 text-sm">
                Watch
                <select
                  value={watchId}
                  onChange={(e) => setWatchId(e.target.value)}
                  className="rounded border border-neutral-300 px-2 py-1"
                  aria-label="Watch"
                >
                  <option value="">Select watch</option>
                  {watches.map((w) => (
                    <option key={w.id} value={w.id}>{w.name || w.id}</option>
                  ))}
                </select>
              </label>
              <TextButton
                type="button"
                disabled={busy || !watchId}
                onClick={() => void mutate({ action: "from_watch", watch_id: watchId })}
              >
                Import watch results
              </TextButton>
            </>
          )}
        </div>
      )}

      {items.length === 0 ? (
        <p className="text-sm text-neutral-500">No candidates yet.</p>
      ) : (
        <ul className="space-y-2">
          {items.map((item) => (
            <li key={item.id} className="rounded border border-neutral-200 p-3">
              <div className="font-medium">{item.title || item.identifier || item.id}</div>
              <div className="text-sm text-neutral-600">
                {item.identifier ?? "No identifier"} · {stateLabel(item)} · decision: {item.decision}
                {item.ownership.local_keys.length > 0 && ` · local: ${item.ownership.local_keys.join(", ")}`}
              </div>
              {writable && (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {(item.decision === "pending" || item.decision === "failed") && (
                    <TextButton type="button" disabled={busy}
                      onClick={() => void mutate({ action: "decide", id: item.id, decision: "approved" })}>
                      Approve
                    </TextButton>
                  )}
                  {(item.decision === "pending" || item.decision === "failed") && (
                    <TextButton type="button" disabled={busy}
                      onClick={() => void mutate({ action: "decide", id: item.id, decision: "rejected" })}>
                      Reject
                    </TextButton>
                  )}
                  {(item.decision === "approved" || item.decision === "failed") && item.acquirable && (
                    <TextButton type="button" disabled={busy}
                      onClick={() => void mutate({ action: "acquire", id: item.id })}>
                      {item.decision === "failed" ? "Retry acquisition" : "Acquire"}
                    </TextButton>
                  )}
                  {(item.decision === "failed" || item.decision === "approved" || item.decision === "rejected") && (
                    <button type="button" disabled={busy}
                      onClick={() => void mutate({ action: "decide", id: item.id, decision: "pending" })}
                      className="text-sm underline">
                      Pending
                    </button>
                  )}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      <p className="text-xs text-neutral-500">
        Acquisition downloads only after approval and never replaces an owned PDF.
        {writable ? null : " Read-only: decisions are disabled."}
      </p>
      {writable && <LinkButton to="/library/jobs">View jobs</LinkButton>}
    </section>
  );
}
