import { useEffect, useRef, useState } from "react";
import { Alert, Button, Chip, LoadingLine, Modal, Select } from "../ui";
import { addPaper, listProjects, type ProjectSummary } from "../../lib/libraryProjects";
import { CloseIcon } from "../icons";
import {
  getPaper,
  notifyLibraryChanged,
  onLibraryChanged,
  type LibraryPaper,
  type LibraryPaperDetail,
} from "../../lib/libraryCatalog";
import type { CitationLink } from "../../lib/libraryDetails";
import { LibraryPaperBadges, humanStatus } from "./LibraryBadges";
import { MetadataEditor } from "./MetadataEditor";
import { CitationGraph } from "./CitationGraph";
import { LibraryReader } from "./LibraryReader";

function DetailField({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[104px_1fr] gap-2 border-b border-border py-1.5 last:border-b-0">
      <dt className="m-0 text-xs uppercase tracking-wide text-muted-foreground">{label}</dt>
      <dd className="m-0 min-w-0 break-words text-xs leading-relaxed text-foreground">{children}</dd>
    </div>
  );
}

/** Managed file name only: basename, never a server path. */
function managedName(detail: LibraryPaperDetail | null): string | null {
  if (!detail) return null;
  const raw = (detail as unknown as Record<string, unknown>).managed_filename
    ?? (detail as unknown as Record<string, unknown>).filename
    ?? (detail as unknown as Record<string, unknown>).file_name;
  if (typeof raw !== "string" || raw.trim() === "") return null;
  const base = raw.split(/[\\/]/).pop()?.trim();
  return base ? base : null;
}

type Panel = "none" | "edit" | "citations" | "read" | "project";

type Props = {
  paper: LibraryPaper;
  onClose: () => void;
  returnFocusTo: HTMLElement | null;
  /** From capabilities; false renders the editor view-only. */
  writable?: boolean;
  /** Open a neighbouring local paper from the citation graph. */
  onOpenPaper?: (paper: LibraryPaper) => void;
};

/**
 * Compact local detail. It only calls the private library API. It never
 * sends the local key or text to a public provider. Metadata editing,
 * the two-way citation graph, and the W3 PDF reader open in panels here.
 */
export function LibraryPaperDrawer({
  paper,
  onClose,
  returnFocusTo,
  writable = false,
  onOpenPaper,
}: Props) {
  const [detail, setDetail] = useState<LibraryPaperDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [panel, setPanel] = useState<Panel>("none");
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectChoice, setProjectChoice] = useState<string>("");
  const [projectBusy, setProjectBusy] = useState(false);
  const [projectError, setProjectError] = useState<string | null>(null);
  const [projectNotice, setProjectNotice] = useState<string | null>(null);
  const requestId = useRef(0);

  useEffect(() => {
    const current = ++requestId.current;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setPanel("none");
    setProjectError(null);
    setProjectNotice(null);
    setProjectChoice("");
    getPaper(paper.key, controller.signal)
      .then((data) => {
        if (requestId.current === current) {
          setDetail(data);
          setLoading(false);
        }
      })
      .catch((exc: unknown) => {
        if (requestId.current !== current || controller.signal.aborted) return;
        setError(exc instanceof Error ? exc.message : String(exc));
        setLoading(false);
      });
    return () => controller.abort();
  }, [paper.key]);

  // W2: when a watched import job finishes while this drawer is open,
  // refetch detail (aliases/status/chunks) instead of keeping stale data.
  useEffect(() => {
    return onLibraryChanged(() => {
      const current = ++requestId.current;
      getPaper(paper.key)
        .then((data) => {
          if (requestId.current === current) setDetail(data);
        })
        .catch(() => undefined); // keep last good detail on transient error
    });
  }, [paper.key]);

  useEffect(() => {
    return () => {
      returnFocusTo?.focus();
    };
  }, [returnFocusTo]);

  const shown = detail ?? paper;
  const authors = detail?.authors?.length ? detail.authors.join(", ") : paper.author;
  const fileName = managedName(detail);
  const toggle = (next: Panel) => {
    setPanel((p) => (p === next ? "none" : next));
    if (next === "project") {
      setProjectError(null);
      setProjectNotice(null);
      void listProjects()
        .then((data) => {
          const rows = data.items ?? [];
          setProjects(rows);
          setProjectChoice((prev) => (prev && rows.some((r) => r.name === prev) ? prev : rows[0]?.name ?? ""));
        })
        .catch((exc: unknown) => setProjectError(exc instanceof Error ? exc.message : String(exc)));
    }
  };

  const addToProject = async () => {
    if (!projectChoice || projectBusy || !writable) return;
    setProjectBusy(true);
    setProjectError(null);
    setProjectNotice(null);
    try {
      await addPaper(projectChoice, paper.key);
      setProjectNotice(`Added to project “${projectChoice}”.`);
    } catch (exc: unknown) {
      setProjectError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setProjectBusy(false);
    }
  };

  const openNeighbour = (link: CitationLink) => {
    onOpenPaper?.({
      key: link.key,
      title: link.title || link.key,
      author: null,
      year: null,
      doi: null,
      pdf_present: false,
      metadata_pending: false,
      status: "pending",
      chunks: 0,
    });
  };

  const refetchDetail = () => {
    getPaper(paper.key)
      .then((data) => setDetail(data))
      .catch(() => undefined);
  };

  return (
    <Modal side="right" aria-label={`Details for ${paper.title ?? "paper"}`} onDismiss={onClose}>
      <div className="flex w-[min(92vw,480px)] flex-col gap-0 bg-background">
        <div className="flex items-start gap-3 border-b border-border px-4 py-3">
          <div className="min-w-0 flex-1">
            <h2 className="m-0 text-base font-semibold leading-snug text-foreground">
              {shown.title ?? "Untitled paper"}
            </h2>
            <p className="m-0 mt-1 text-xs text-muted-foreground">
              {authors ?? "Unknown author"}
              {shown.year !== null ? ` · ${shown.year}` : ""}
              {shown.page_start != null ? ` · Page ${shown.page_start}` : ""}
            </p>
          </div>
          <Button
            variant="ghost"
            size="icon"
            aria-label="Close details"
            onClick={onClose}
            className="shrink-0 text-foreground hover:bg-muted"
          >
            <CloseIcon className="size-4" />
          </Button>
        </div>

        <div className="max-h-[calc(100dvh-65px)] overflow-y-auto px-4 py-3">
          <LibraryPaperBadges paper={shown} />
          {loading && <LoadingLine className="mt-4">Loading details…</LoadingLine>}
          {error && (
            <Alert className="mt-4">
              <span>Could not load details. {error}</span>
            </Alert>
          )}

          <div className="mt-3 flex flex-wrap gap-2" role="group" aria-label="Paper actions">
            <Button
              type="button"
              variant={panel === "edit" ? "primary" : "outline"}
              size="sm"
              aria-pressed={panel === "edit"}
              aria-expanded={panel === "edit"}
              onClick={() => toggle("edit")}
            >
              Edit metadata
            </Button>
            <Button
              type="button"
              variant={panel === "citations" ? "primary" : "outline"}
              size="sm"
              aria-pressed={panel === "citations"}
              aria-expanded={panel === "citations"}
              onClick={() => toggle("citations")}
            >
              Citations
            </Button>
            <Button
              type="button"
              variant={panel === "read" ? "primary" : "outline"}
              size="sm"
              aria-pressed={panel === "read"}
              aria-expanded={panel === "read"}
              onClick={() => toggle("read")}
            >
              Read PDF
            </Button>
            <Button
              type="button"
              variant={panel === "project" ? "primary" : "outline"}
              size="sm"
              aria-pressed={panel === "project"}
              aria-expanded={panel === "project"}
              onClick={() => toggle("project")}
            >
              Add to project
            </Button>
          </div>

          {panel === "edit" && (
            <div className="mt-3 border-t border-border pt-3">
              <MetadataEditor
                paperKey={paper.key}
                writable={writable}
                onApplied={() => {
                  refetchDetail();
                  notifyLibraryChanged();
                }}
                onClose={() => setPanel("none")}
              />
            </div>
          )}
          {panel === "citations" && (
            <div className="mt-3 border-t border-border pt-3">
              <CitationGraph
                paperKey={paper.key}
                currentTitle={shown.title}
                onOpenPaper={onOpenPaper ? openNeighbour : undefined}
              />
            </div>
          )}
          {panel === "project" && (
            <div className="mt-3 border-t border-border pt-3">
              <h3 className="m-0 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                Add to a research project
              </h3>
              {!writable && (
                <p className="m-0 mt-2 text-[13px] text-muted-foreground" role="status">
                  Read only — adding a paper to a project is off.
                </p>
              )}
              {projectError && (
                <Alert className="mt-2">
                  <span>Could not use projects. {projectError}</span>
                </Alert>
              )}
              {projectNotice && (
                <Alert tone="ok" className="mt-2">
                  <span>{projectNotice}</span>
                </Alert>
              )}
              {projects.length === 0 ? (
                <p className="m-0 mt-2 text-[13px] text-muted-foreground" role="status">
                  No projects yet. Create one on the Research projects page.
                </p>
              ) : (
                <div className="mt-2 flex flex-wrap items-end gap-2">
                  <label className="min-w-0 flex-1 text-xs text-muted-foreground">
                    Project
                    <Select
                      aria-label="Project to add this paper to"
                      value={projectChoice}
                      options={projects.map((p) => [p.name, `${p.name} (${p.count})`] as [string, string])}
                      disabled={!writable}
                      onValueChange={setProjectChoice}
                      className="mt-1"
                    />
                  </label>
                  <Button type="button" size="sm" disabled={!writable || projectBusy || !projectChoice} onClick={() => void addToProject()}>
                    {projectBusy ? "Adding…" : "Add paper"}
                  </Button>
                </div>
              )}
              <p className="m-0 mt-2 text-[13px]">
                <a href="/library/projects" className="text-primary hover:underline">Open Research projects</a>
              </p>
            </div>
          )}
          {panel === "read" && (
            <div className="mt-3 border-t border-border pt-3">
              {shown.pdf_present ? (
                <LibraryReader paperKey={paper.key} writable={writable} />
              ) : (
                <Alert tone="warn">
                  <span>No PDF is stored for this paper, so there is nothing to read.</span>
                </Alert>
              )}
            </div>
          )}

          <dl className="m-0 mt-3">
            <DetailField label="Status">{humanStatus(shown.status)}</DetailField>
            <DetailField label="PDF">{shown.pdf_present ? "Present" : "Missing"}</DetailField>
            {fileName && <DetailField label="Managed file">{fileName}</DetailField>}
            <DetailField label="Chunks">{shown.chunks}</DetailField>
            <DetailField label="DOI">{shown.doi ?? "No DOI"}</DetailField>
            <DetailField label="Metadata">
              {shown.metadata_pending ? "Pending confirmation" : "Confirmed"}
            </DetailField>
            <DetailField label="Citation">
              {detail ? (detail.bibtex_available ? "BibTeX available" : "BibTeX not available") : "…"}
            </DetailField>
            {detail?.venue && <DetailField label="Venue">{detail.venue}</DetailField>}
            <DetailField label="Aliases">
              {detail && detail.aliases.length > 0 ? (
                <span className="flex flex-wrap gap-1">
                  {detail.aliases.map((alias) => (
                    <Chip key={alias} variant="outline">{alias}</Chip>
                  ))}
                </span>
              ) : (
                "None recorded"
              )}
            </DetailField>
          </dl>

          {shown.snippet && (
            <div className="mt-4">
              <h3 className="m-0 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                Snippet{shown.page_start != null ? ` · page ${shown.page_start}` : ""}
              </h3>
              <p className="m-0 mt-1 whitespace-pre-wrap text-[13px] leading-relaxed text-foreground">
                {shown.snippet}
              </p>
            </div>
          )}

          {detail?.abstract && (
            <div className="mt-4">
              <h3 className="m-0 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                Abstract
              </h3>
              <p className="m-0 mt-1 whitespace-pre-wrap text-[13px] leading-relaxed text-foreground">
                {detail.abstract}
              </p>
            </div>
          )}

          {shown.metadata_pending && (
            <Alert tone="warn" className="mt-4">
              Metadata is still pending. Do not cite this item as a final reference yet.
            </Alert>
          )}
        </div>
      </div>
    </Modal>
  );
}
