import { useEffect, useState } from "react";
import { Alert, Button, Field, Input, LoadingLine } from "../ui";
import {
  getPaperMetadata,
  postPaperMetadata,
  type LibraryMetadata,
} from "../../lib/libraryDetails";

type Draft = {
  title: string;
  author: string;
  year: string;
  doi: string;
  journal: string;
  verified: boolean;
};

function shortRevision(revision: string): string {
  return revision.length > 12 ? `${revision.slice(0, 8)}…` : revision;
}

function toDraft(m: LibraryMetadata): Draft {
  return {
    title: m.title,
    author: m.author ?? "",
    year: m.year === null ? "" : String(m.year),
    doi: m.doi ?? "",
    journal: m.journal ?? "",
    verified: m.verified,
  };
}

function toBody(draft: Draft, base: LibraryMetadata, apply: boolean) {
  const yearRaw = draft.year.trim();
  return {
    title: draft.title.trim(),
    author: draft.author.trim() || null,
    year: yearRaw === "" ? null : Number(yearRaw),
    doi: draft.doi.trim() || null,
    journal: draft.journal.trim() || null,
    verified: draft.verified,
    revision: base.revision,
    apply,
  };
}

type Props = {
  paperKey: string;
  writable: boolean;
  /** Called after a successful apply so the drawer/list can refetch. */
  onApplied?: (metadata: LibraryMetadata) => void;
  onClose?: () => void;
};

/**
 * Metadata preview/apply editor. Preview (apply=false) never writes.
 * Apply sends the revision loaded with the form; a stale revision or a
 * DOI conflict is shown as a server error and nothing is changed here.
 */
export function MetadataEditor({ paperKey, writable, onApplied, onClose }: Props) {
  const [base, setBase] = useState<LibraryMetadata | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [preview, setPreview] = useState<LibraryMetadata | null>(null);
  const [applied, setApplied] = useState<LibraryMetadata | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    setPreview(null);
    setApplied(null);
    getPaperMetadata(paperKey)
      .then((m) => {
        if (!alive) return;
        setBase(m);
        setDraft(toDraft(m));
      })
      .catch((exc: unknown) => {
        if (alive) setError(exc instanceof Error ? exc.message : String(exc));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [paperKey]);

  if (loading) return <LoadingLine>Loading metadata…</LoadingLine>;
  if (!base || !draft) {
    return (
      <Alert tone="warn">
        <span>Metadata is not available for this paper. {error ?? ""}</span>
      </Alert>
    );
  }

  const set = (patch: Partial<Draft>) => {
    setDraft((d) => (d ? { ...d, ...patch } : d));
    setPreview(null);
    setApplied(null);
    setError(null);
  };

  const runPreview = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await postPaperMetadata(paperKey, toBody(draft, base, false));
      setPreview(result);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  };

  const runApply = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await postPaperMetadata(paperKey, toBody(draft, base, true));
      setApplied(result);
      setBase(result);
      setDraft(toDraft(result));
      setPreview(null);
      onApplied?.(result);
    } catch (exc) {
      // Revision/DOI conflict or read-only rejection: show it, change nothing.
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  };

  const yearInvalid =
    draft.year.trim() !== "" && (!Number.isInteger(Number(draft.year)) || Number(draft.year) <= 0);
  const titleInvalid = draft.title.trim() === "";

  return (
    <section aria-label="Edit metadata" className="space-y-3">
      <form
        onSubmit={(e) => {
          e.preventDefault();
        }}
        className="space-y-3"
      >
        <Field label="Title">
          <Input
            aria-label="Title"
            value={draft.title}
            disabled={!writable || busy}
            onChange={(e) => set({ title: e.target.value })}
          />
        </Field>
        <Field label="Author">
          <Input
            aria-label="Author"
            value={draft.author}
            disabled={!writable || busy}
            onChange={(e) => set({ author: e.target.value })}
          />
        </Field>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Year">
            <Input
              aria-label="Year"
              inputMode="numeric"
              value={draft.year}
              disabled={!writable || busy}
              onChange={(e) => set({ year: e.target.value })}
            />
          </Field>
          <Field label="DOI">
            <Input
              aria-label="DOI"
              value={draft.doi}
              disabled={!writable || busy}
              onChange={(e) => set({ doi: e.target.value })}
            />
          </Field>
        </div>
        <Field label="Journal">
          <Input
            aria-label="Journal"
            value={draft.journal}
            disabled={!writable || busy}
            onChange={(e) => set({ journal: e.target.value })}
          />
        </Field>
        <label className="flex items-center gap-2 text-sm text-foreground">
          <input
            type="checkbox"
            className="input h-4 w-4 shrink-0"
            checked={draft.verified}
            disabled={!writable || busy}
            onChange={(e) => set({ verified: e.target.checked })}
          />
          Verified
        </label>
        <p className="text-xs text-muted-foreground">
          Revision <span className="font-mono" title={base.revision}>{shortRevision(base.revision)}</span>
          {!writable ? " · Read only — preview only, apply is off." : ""}
        </p>
        {titleInvalid && <Alert tone="warn"><span>Title is required.</span></Alert>}
        {yearInvalid && <Alert tone="warn"><span>Year must be a whole number or empty.</span></Alert>}
        {error && <Alert><span>{error}</span></Alert>}
        {applied && (
          <Alert tone="ok">
            <span>Metadata applied. Revision <span className="font-mono" title={applied.revision}>{shortRevision(applied.revision)}</span>.</span>
          </Alert>
        )}
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="outline"
            disabled={busy || titleInvalid || yearInvalid}
            onClick={() => void runPreview()}
          >
            Preview changes
          </Button>
          <Button
            type="button"
            disabled={!writable || busy || titleInvalid || yearInvalid}
            onClick={() => void runApply()}
          >
            Apply metadata
          </Button>
          {onClose && (
            <Button type="button" variant="ghost" disabled={busy} onClick={onClose}>
              Done
            </Button>
          )}
        </div>
      </form>

      {preview && (
        <div aria-live="polite" className="rounded border border-border p-3 text-sm">
          <p className="font-semibold">Preview (not saved)</p>
          <dl className="mt-2 space-y-1">
            <div><dt className="inline text-muted-foreground">Title: </dt><dd className="inline">{preview.title}</dd></div>
            <div><dt className="inline text-muted-foreground">Author: </dt><dd className="inline">{preview.author ?? "—"}</dd></div>
            <div><dt className="inline text-muted-foreground">Year: </dt><dd className="inline">{preview.year ?? "—"}</dd></div>
            <div><dt className="inline text-muted-foreground">DOI: </dt><dd className="inline">{preview.doi ?? "—"}</dd></div>
            <div><dt className="inline text-muted-foreground">Journal: </dt><dd className="inline">{preview.journal ?? "—"}</dd></div>
            <div><dt className="inline text-muted-foreground">Verified: </dt><dd className="inline">{preview.verified ? "Yes" : "No"}</dd></div>
            <div><dt className="inline text-muted-foreground">Revision: </dt><dd className="inline font-mono" title={preview.revision}>{shortRevision(preview.revision)}</dd></div>
          </dl>
          <p className="mt-2 text-xs text-muted-foreground">
            Nothing was changed. Use “Apply metadata” to save these values at this revision.
          </p>
        </div>
      )}
    </section>
  );
}
