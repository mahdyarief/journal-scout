import { useCallback, useEffect, useState } from "react";
import { Alert, Button, Field, Input, LoadingLine, Textarea } from "../ui";
import { libraryRequest } from "../../lib/libraryTransport";

type Props = {
  paperKey: string;
  writable: boolean;
};

type ReaderPage = {
  page: number;
  pages: number;
  text: string;
  filename: string;
};

type ReaderNote = {
  page: number | null;
  text: string;
  project: string;
  pdf_state?: "current" | "changed" | "unknown" | "missing";
};

type NotesResponse = { items: ReaderNote[] };

const pagePath = (paperKey: string, page: number) =>
  `/papers/${encodeURIComponent(paperKey)}/pages?page=${page}`;
const notesPath = (paperKey: string) =>
  `/papers/${encodeURIComponent(paperKey)}/notes`;

/**
 * W3 reader (9B). PDF bytes are fetched with the library request header and
 * shown through a blob URL inside an <embed>; page text comes only from the
 * verified-evidence endpoint; notes are per-page project annotations via
 * ResearchStore. Read-only mode still shows PDF + evidence, just no form.
 */
export function LibraryReader({ paperKey, writable }: Props) {
  const [pdfUrl, setPdfUrl] = useState<string | null>(null);
  const [pdfError, setPdfError] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [pageData, setPageData] = useState<ReaderPage | null>(null);
  const [pageError, setPageError] = useState<string | null>(null);
  const [loadingPage, setLoadingPage] = useState(true);
  const [notes, setNotes] = useState<ReaderNote[]>([]);
  const [notesError, setNotesError] = useState<string | null>(null);
  const [project, setProject] = useState("");
  const [noteText, setNoteText] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  // Reset local state when the paper changes.
  useEffect(() => {
    setPdfUrl(null);
    setPdfError(null);
    setPage(1);
    setPageData(null);
    setNotes([]);
    setProject("");
    setNoteText("");
    setSaveError(null);
    setRefreshKey((value) => value + 1);
  }, [paperKey]);

  // Validated PDF bytes -> blob URL. Revoked on paper change / unmount.
  useEffect(() => {
    let cancelled = false;
    let objectUrl: string | null = null;
    setPdfError(null);
    fetch(`/api/library/papers/${encodeURIComponent(paperKey)}/pdf`, {
      credentials: "same-origin",
      cache: "no-store",
      headers: { "X-Library-Request": "1" },
    })
      .then(async (response) => {
        if (!response.ok) {
          const body = (await response.json().catch(() => null)) as
            | { error?: string }
            | null;
          throw new Error(body?.error ?? `PDF unavailable (${response.status})`);
        }
        return response.blob();
      })
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setPdfUrl(objectUrl);
      })
      .catch((exc: unknown) => {
        if (cancelled) return;
        setPdfError(exc instanceof Error ? exc.message : String(exc));
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [paperKey]);

  const loadPage = useCallback(
    async (target: number) => {
      setLoadingPage(true);
      setPageError(null);
      try {
        const data = await libraryRequest<ReaderPage>(pagePath(paperKey, target));
        setPageData(data);
        setPage(data.page);
      } catch (exc: unknown) {
        setPageError(exc instanceof Error ? exc.message : String(exc));
      } finally {
        setLoadingPage(false);
      }
    },
    [paperKey],
  );

  useEffect(() => {
    void loadPage(page);
  }, [page, loadPage, refreshKey]);

  const loadNotes = useCallback(async () => {
    setNotesError(null);
    try {
      const data = await libraryRequest<NotesResponse>(notesPath(paperKey));
      setNotes(data.items ?? []);
    } catch (exc: unknown) {
      setNotesError(exc instanceof Error ? exc.message : String(exc));
    }
  }, [paperKey]);

  useEffect(() => {
    void loadNotes();
  }, [loadNotes, refreshKey]);

  const saveNote = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!writable || !project.trim() || !noteText.trim() || saving) return;
    setSaving(true);
    setSaveError(null);
    try {
      await libraryRequest<ReaderNote>(notesPath(paperKey), {
        method: "POST",
        body: JSON.stringify({ page, text: noteText.trim(), project: project.trim() }),
      });
      setNoteText("");
      await loadNotes();
    } catch (exc: unknown) {
      setSaveError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setSaving(false);
    }
  };

  const totalPages = pageData?.pages ?? 0;
  // Only notes saved against the current PDF version count as evidence for
  // this version; changed/unknown/missing states are shown separately.
  const pageNotes = notes.filter(
    (note) => note.page === page && (note.pdf_state ?? "current") === "current",
  );
  const stalePageNotes = notes.filter(
    (note) => note.page === page && (note.pdf_state ?? "current") !== "current",
  );

  return (
    <section aria-label="PDF reader" className="space-y-3 text-sm">
      {pdfError && (
        <Alert>
          <span>Could not load the PDF. {pdfError}</span>
        </Alert>
      )}
      {!pdfError && !pdfUrl && <LoadingLine>Loading PDF…</LoadingLine>}
      {pdfUrl && (
        <>
          <embed
            // Key by paper+page forces the native viewer to reload at the
            // evidence page instead of keeping the previous paper/page.
            key={`${paperKey}-${page}`}
            src={`${pdfUrl}#page=${page}`}
            type="application/pdf"
            className="h-[420px] w-full rounded border border-border"
            aria-label={pageData?.filename ?? "Paper PDF"}
          />
          <p className="m-0 text-[13px]">
            <a
              href={`${pdfUrl}#page=${page}`}
              target="_blank"
              rel="noreferrer"
              className="text-primary hover:underline"
            >
              Open PDF
            </a>{" "}
            <span className="text-muted-foreground">(same page, if your browser has no built-in viewer)</span>
          </p>
        </>
      )}

      <nav aria-label="Evidence pages" className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          size="sm"
          disabled={page <= 1 || loadingPage}
          onClick={() => setPage((value) => Math.max(1, value - 1))}
        >
          Previous page
        </Button>
        <span className="text-[13px] text-muted-foreground" aria-live="polite">
          {totalPages > 0 ? `Page ${page} of ${totalPages}` : `Page ${page}`}
          {pageData?.filename ? ` · ${pageData.filename}` : ""}
        </span>
        <Button
          variant="outline"
          size="sm"
          disabled={totalPages === 0 || page >= totalPages || loadingPage}
          onClick={() => setPage((value) => value + 1)}
        >
          Next page
        </Button>
      </nav>

      {loadingPage && <LoadingLine>Loading page text…</LoadingLine>}
      {pageError && (
        <Alert>
          <span>Verified page text is unavailable. {pageError}</span>
        </Alert>
      )}
      {!loadingPage && !pageError && pageData && (
        <div>
          <h3 className="m-0 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Evidence · page {pageData.page}
          </h3>
          <p className="mt-1 max-h-64 overflow-y-auto whitespace-pre-wrap text-[13px] leading-relaxed text-foreground">
            {pageData.text || "No extractable text on this page."}
          </p>
        </div>
      )}

      {pageNotes.length > 0 && (
        <div>
          <h3 className="m-0 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Notes on this page
          </h3>
          <ul className="m-0 mt-1 list-none space-y-1 p-0">
            {pageNotes.map((note, index) => (
              <li key={`${note.project}-${index}`} className="text-[13px]">
                <span className="font-medium">{note.project}</span>: {note.text}
              </li>
            ))}
          </ul>
        </div>
      )}

      {stalePageNotes.length > 0 && (
        <div>
          <h3 className="m-0 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            Notes from another PDF version
          </h3>
          <ul className="m-0 mt-1 list-none space-y-1 p-0">
            {stalePageNotes.map((note, index) => (
              <li key={`stale-${note.project}-${index}`} className="text-[13px] text-muted-foreground">
                <span className="font-medium">{note.project}</span> ({note.pdf_state ?? "unknown"}): {note.text}
              </li>
            ))}
          </ul>
        </div>
      )}

      {notesError && (
        <Alert tone="warn">
          <span>Notes unavailable: {notesError}</span>
        </Alert>
      )}

      {writable ? (
        <form className="space-y-2" onSubmit={saveNote}>
          <Field label="Project">
            <Input
              value={project}
              onChange={(event) => setProject(event.target.value)}
              placeholder="Project name"
              aria-label="Project"
              maxLength={256}
            />
          </Field>
          <Field label={`Note (page ${page})`}>
            <Textarea
              value={noteText}
              onChange={(event) => setNoteText(event.target.value)}
              placeholder="Annotation for this page"
              aria-label="Note"
              maxLength={4000}
              rows={3}
            />
          </Field>
          {saveError && (
            <Alert>
              <span>Could not save the note. {saveError}</span>
            </Alert>
          )}
          <Button type="submit" disabled={!project.trim() || !noteText.trim() || saving}>
            {saving ? "Saving…" : "Save note"}
          </Button>
        </form>
      ) : (
        <p className="m-0 text-[13px] text-muted-foreground" role="status">
          Read-only: notes cannot be added in this view.
        </p>
      )}
    </section>
  );
}
