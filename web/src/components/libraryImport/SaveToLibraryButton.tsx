import { Link } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { Button, Spinner } from "../ui";
import {
  createJob,
  getLibraryCapabilities,
  newImportRequestId,
  normalizeIdentifier,
  libraryChanged,
  type LibraryCapabilities,
} from "../../lib/libraryJobs";

type State = "idle" | "checking" | "saving" | "saved" | "error" | "unavailable";

/**
 * Explicit "Save to library" action for a DOI or arXiv id already shown on
 * the page. Rendered separately from any download button: downloading to
 * the computer never saves to the library, and saving never downloads.
 *
 * Props (contract): { identifier: string }. Renders nothing when the
 * identifier is not a supported DOI/arXiv id, or when the private library
 * is disabled or read-only.
 *
 * Request ids: keyed by (component instance too, enforced below). One
 * fresh id per save action; retrying the same failed action reuses it so
 * the server replays instead of duplicating. A different identifier, or
 * a new row for the same identifier in pdf.tsx / a reopened drawer, means
 * a new action only after the previous one finished: the parent passes
 * instanceKey to force a fresh component identity per row/open.
 */
export function SaveToLibraryButton({
  identifier,
  className,
  instanceKey,
}: {
  identifier: string;
  className?: string;
  instanceKey?: string;
}) {
  const [capabilities, setCapabilities] = useState<LibraryCapabilities | null>(null);
  const [state, setState] = useState<State>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const requestIdRef = useRef<string | null>(null);
  const normalized = normalizeIdentifier(identifier);
  const normalizedValue = normalized.kind === "invalid" ? "" : normalized.value;
  const seenKeyRef = useRef<string | null>(null);
  const actionKey = `${instanceKey ?? ""}|${normalizedValue}`;
  if (seenKeyRef.current !== actionKey) {
    seenKeyRef.current = actionKey;
    requestIdRef.current = null;
    if (state === "saved" || state === "error") {
      // Reset during render for a genuinely new action (new instanceKey or
      // new identifier). React allows adjusting state of own component here.
      setState("idle");
      setMessage(null);
    }
  }

  useEffect(() => {
    let alive = true;
    getLibraryCapabilities()
      .then((caps) => {
        if (alive) setCapabilities(caps);
      })
      .catch(() => {
        if (alive) setCapabilities({ enabled: false, writable: false, max_pdf_bytes: null, max_identifiers: null });
      });
    return () => {
      alive = false;
    };
  }, []);

  // A different paper is a different action and needs a fresh id. A retry
  // of the same action keeps the id minted for it.
  useEffect(() => {
    requestIdRef.current = null;
    setState((current) => (current === "saved" || current === "error" ? "idle" : current));
    setMessage(null);
  }, [normalizedValue, instanceKey]);

  if (normalized.kind === "invalid") return null;
  if (!capabilities?.enabled) return null;

  if (capabilities.network === false) {
    const command = `josc-library transfer ${normalized.value} --server ${window.location.origin} --password-file <password-file>`;
    return (
      <span className={className}>
        <span className="text-xs text-amber-800" role="status">
          This private library is offline. Upload the PDF, or transfer it from your computer:
        </span>{" "}
        <code className="break-all font-mono text-xs">{command}</code>{" "}
        <button
          type="button"
          className="text-xs text-primary hover:underline"
          aria-label="Copy transfer command"
          onClick={() => {
            void navigator.clipboard.writeText(command).then(() => {
              setCopied(true);
              window.setTimeout(() => setCopied(false), 2000);
            }).catch(() => undefined);
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>{" "}
        <Link to="/library/imports" className="text-xs text-primary hover:underline">
          Go to imports / upload
        </Link>
      </span>
    );
  }

  if (!capabilities.writable) return null;

  async function save() {
    if (state === "saving" || state === "saved") return;
    if (!requestIdRef.current) {
      requestIdRef.current = newImportRequestId();
    }
    setState("saving");
    setMessage(null);
    try {
      const job = await createJob({
        request_id: requestIdRef.current,
        identifiers: [normalized.value],
      });
      if (job.status === "failed" || job.status === "partial" || job.status === "cancelled") {
        setState("error");
        setMessage("The library could not save this paper. Try again from Library imports.");
        return;
      }
      setState("saved");
      setMessage("Queued in My Library imports.");
      setJobId(job.job_id);
      libraryChanged();
    } catch (exc) {
      setState("error");
      setMessage(exc instanceof Error ? exc.message : "Save failed.");
    }
  }

  if (state === "saved") {
    return (
      <span className={className} role="status">
        <span className="text-xs text-emerald-800">Saved to library queue</span>
        {message && <span className="ml-2 text-xs text-muted-foreground">{message}</span>}
        {jobId && (
          <Link
            to="/library/activity"
            search={{ trace: jobId }}
            className="ml-2 text-xs text-primary hover:underline"
          >
            View trace
          </Link>
        )}
      </span>
    );
  }

  return (
    <span className={className}>
      <Button variant="outline" size="sm" onClick={save} disabled={state === "saving"}>
        {state === "saving" ? (
          <>
            <Spinner size="xs" /> Saving…
          </>
        ) : (
          "Save to library"
        )}
      </Button>
      {state === "error" && message && (
        <span className="ml-2 text-xs text-red-800" role="alert">
          {message}
        </span>
      )}
    </span>
  );
}
