import { useEffect, useRef, useState } from "react";
import { Link } from "@tanstack/react-router";
import { fetchPaper, fetchRelations } from "../lib/api";
import type { Paper } from "../lib/types";
import { AnchorButton, Button, Modal, LoadingLine, Spinner, Chip, Alert } from "./ui";
import { SaveToLibraryButton } from "./libraryImport/SaveToLibraryButton";
import { libraryRequest } from "../lib/libraryTransport";
import { useLibraryCapabilities } from "./library/useLibraryCapabilities";
import { CloseIcon } from "./icons";

type RelationKind = "related" | "citations";

// Keys of ``Paper.ids`` whose value is only meaningful to the provider that
// produced it. A bare number is read as a PMID by PubMed and as a Scopus id by
// Scopus, so the drawer must name the owner.
const ID_SOURCES = ["openalex", "scopus", "crossref", "garuda", "arxiv", "pubmed", "consensus", "exa"];

function identifierFor(paper: Paper): { identifier: string; source?: string } | null {
  if (paper.doi) return { identifier: paper.doi };
  for (const key of ID_SOURCES) {
    const value = paper.ids[key];
    if (value) return { identifier: value, source: key };
  }
  return null;
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[92px_1fr] gap-2 border-b border-border py-1.5 last:border-b-0">
      <dt className="m-0 text-xs uppercase tracking-wide text-muted-foreground">{label}</dt>
      <dd className="m-0 min-w-0 break-words text-xs leading-relaxed text-foreground">{children}</dd>
    </div>
  );
}

export function PaperDrawer({ paper, onClose }: { paper: Paper; onClose: () => void }) {
  const [resolved, setResolved] = useState<Paper | null>(null);
  const [detailState, setDetailState] = useState<"idle" | "loading" | "error">("idle");
  const [copied, setCopied] = useState(false);
  const [openPanel, setOpenPanel] = useState<RelationKind | null>(null);
  const [relationState, setRelationState] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [relations, setRelations] = useState<Paper[]>([]);
  const [relationError, setRelationError] = useState<string | null>(null);
  const relationRequest = useRef(0);

  // Wave 10 W3 candidate state (declared with the other hooks).
  const [candidateState, setCandidateState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [candidateMsg, setCandidateMsg] = useState<string | null>(null);

  const [docked, setDocked] = useState(() => window.matchMedia("(min-width: 80rem)").matches);
  useEffect(() => {
    const media = window.matchMedia("(min-width: 80rem)");
    const update = () => setDocked(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);

  useEffect(() => {
    if (!docked) return;
    const close = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) onClose();
    };
    document.addEventListener("keydown", close);
    return () => document.removeEventListener("keydown", close);
  }, [docked, onClose]);
  const target = identifierFor(paper);
  const detail = resolved ?? paper;
  const body = detail?.abstract ?? null;

  // Per-paper identity: candidate/detail state must reset and stale
  // responses must not overwrite a different paper's state.
  const paperKey = `${paper.doi ?? ""}|${paper.ids?.arxiv ?? ""}|${paper.title ?? ""}`;
  const paperKeyRef = useRef(paperKey);
  const candidateRequest = useRef(0);
  const detailRequest = useRef(0);
  const { state: capsState } = useLibraryCapabilities();
  const libraryWritable = capsState.phase === "ready"
    && capsState.capabilities.enabled && capsState.capabilities.writable;

  useEffect(() => {
    if (paperKeyRef.current === paperKey) return;
    paperKeyRef.current = paperKey;
    candidateRequest.current += 1;
    detailRequest.current += 1;
    setCandidateState("idle");
    setCandidateMsg(null);
    setResolved(null);
    setDetailState("idle");
    setCopied(false);
    setOpenPanel(null);
  }, [paperKey]);

  // One resolve fills both the abstract and a PDF link that the search result
  // did not carry, which is what the old "Find open-access copy" button did.
  async function loadDetail() {
    if (!target) return;
    const current = detailRequest.current + 1;
    detailRequest.current = current;
    const keyAtStart = paperKeyRef.current;
    setDetailState("loading");
    try {
      const { paper: fetched } = await fetchPaper(target.identifier, target.source);
      if (detailRequest.current !== current || paperKeyRef.current !== keyAtStart) return;
      if (fetched) {
        setResolved(fetched);
        setDetailState("idle");
      } else {
        setDetailState("error");
      }
    } catch {
      if (detailRequest.current !== current || paperKeyRef.current !== keyAtStart) return;
      setDetailState("error");
    }
  }

  async function toggleRelations(kind: RelationKind) {
    if (openPanel === kind) {
      setOpenPanel(null);
      return;
    }
    setOpenPanel(kind);
    if (!target) return;
    const current = relationRequest.current + 1;
    relationRequest.current = current;
    setRelationState("loading");
    setRelationError(null);
    try {
      const { results } = await fetchRelations(kind, target.identifier, target.source);
      if (relationRequest.current !== current) return;
      setRelations(results);
      setRelationState("ready");
    } catch (exc) {
      if (relationRequest.current !== current) return;
      setRelationError(exc instanceof Error ? exc.message : String(exc));
      setRelationState("error");
    }
  }

  async function copyDoi() {
    if (!detail?.doi) return;
    try {
      await navigator.clipboard.writeText(detail.doi);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  }

  // Wave 10 W3: candidate layer only — records the result, downloads nothing.
  async function addCandidate() {
    if (!detail || !libraryWritable) return;
    const current = candidateRequest.current + 1;
    candidateRequest.current = current;
    const keyAtStart = paperKeyRef.current;
    const entryPaper = detail;
    setCandidateState("saving");
    setCandidateMsg(null);
    const entry: Record<string, unknown> = { title: entryPaper.title };
    if (entryPaper.doi) entry.doi = entryPaper.doi;
    if (entryPaper.ids?.arxiv) entry.arxiv = entryPaper.ids.arxiv;
    if (entryPaper.year != null) entry.year = entryPaper.year;
    if (entryPaper.authors?.length) entry.author = entryPaper.authors.join(", ");
    if (entryPaper.venue) entry.venue = entryPaper.venue;
    try {
      await libraryRequest("/candidates", {
        method: "POST",
        body: JSON.stringify({ action: "add", source_kind: "search", items: [entry] }),
      });
      if (candidateRequest.current !== current || paperKeyRef.current !== keyAtStart) return;
      setCandidateState("saved");
      setCandidateMsg("Added as candidate.");
    } catch (exc) {
      if (candidateRequest.current !== current || paperKeyRef.current !== keyAtStart) return;
      setCandidateState("error");
      setCandidateMsg(exc instanceof Error ? exc.message : "Could not add candidate.");
    }
  }

  const content = (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex items-start gap-2 border-b border-border px-4 py-3">
        <h2 className="m-0 flex-1 break-words text-lg font-semibold leading-snug text-foreground">
          {detail.title || "(untitled)"}
        </h2>
        <Button
          variant="ghost"
          size="sm"
          onClick={onClose}
          aria-label="Close details"
          className="shrink-0 rounded p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
        >
          <CloseIcon className="h-4 w-4" />
        </Button>
      </header>

      <div className="scroll-thin flex-1 overflow-y-auto px-4 py-3">
        {detail.is_retracted && (
          <Alert tone="error" className="my-2 text-xs">
            This record carries a retraction notice. Read it before citing.
          </Alert>
        )}
        <dl className="m-0">
          <Field label="Authors">
            {detail.authors.length > 0 ? detail.authors.join(", ") : "Unknown authors"}
          </Field>
          <Field label="Year">{detail.year ?? "—"}</Field>
          <Field label="Venue">{detail.venue || "—"}</Field>
          <Field label="Type">{detail.type || "—"}</Field>
          <Field label="Cited">
            {detail.citation_count != null ? detail.citation_count : "—"}
            {detail.cited_by_percentile != null && (
              <span className="ml-1 text-xs text-muted-foreground">
                · top {100 - detail.cited_by_percentile}%
              </span>
            )}
          </Field>
          <Field label="Sources">
            <span className="flex flex-wrap gap-1">
              {detail.sources.map((source) => (
                <Chip
                  key={source}
                  className="border-border bg-muted px-1 py-0.5 text-[10px] uppercase tracking-wide text-foreground"
                >
                  {source}
                </Chip>
              ))}
              {detail.is_open_access && (
                <Chip className="border-emerald-600/40 bg-emerald-500/10 px-1 py-0.5 text-[10px] uppercase tracking-wide text-emerald-800">
                  open access
                </Chip>
              )}
            </span>
          </Field>
          <Field label="DOI">
            {detail.doi ? (
              <AnchorButton
                variant="link"
                href={`https://doi.org/${detail.doi}`}
                target="_blank"
                rel="noreferrer"
                className="inline h-auto whitespace-normal break-all p-0 text-left text-xs"
              >
                {detail.doi}
              </AnchorButton>
            ) : (
              "—"
            )}
          </Field>
          <Field label="IDs">
            {Object.keys(detail.ids).length > 0 ? (
              <span className="flex flex-col gap-0.5">
                {Object.entries(detail.ids).map(([key, value]) => (
                  <span key={key} className="text-xs text-muted-foreground">
                    <span className="uppercase tracking-wide">{key}</span>: {value}
                  </span>
                ))}
              </span>
            ) : (
              "—"
            )}
          </Field>
          {detail.topics && detail.topics.length > 0 && (
            <Field label="Topics">{detail.topics.join(" · ")}</Field>
          )}
          {detail.keywords && detail.keywords.length > 0 && (
            <Field label="Keywords">{detail.keywords.join(", ")}</Field>
          )}
          {detail.publication_types && detail.publication_types.length > 0 && (
            <Field label="Pub types">{detail.publication_types.join(", ")}</Field>
          )}
          {detail.institutions && detail.institutions.length > 0 && (
            <Field label="Institutions">{detail.institutions.join(" · ")}</Field>
          )}
          {detail.funders && detail.funders.length > 0 && (
            <Field label="Funders">{detail.funders.join(" · ")}</Field>
          )}
          {detail.license && (
            <Field label="License">
              <AnchorButton
                variant="link"
                href={detail.license}
                target="_blank"
                rel="noreferrer"
                className="inline h-auto whitespace-normal break-all p-0 text-left text-xs"
              >
                {detail.license}
              </AnchorButton>
            </Field>
          )}
          {detail.language && <Field label="Language">{detail.language}</Field>}
        </dl>

        {detail.takeaway && (
          <section className="mt-4">
            <h3 className="m-0 flex items-center gap-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Consensus takeaway
              {detail.study_type && (
                <Chip className="border-emerald-700/50 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-normal normal-case tracking-normal text-emerald-800">
                  {detail.study_type}
                </Chip>
              )}
              {detail.study_count ? (
                <span className="text-[10px] font-normal normal-case tracking-normal text-muted-foreground">
                  {detail.study_count} studies
                </span>
              ) : null}
            </h3>
            <Alert tone="ok" className="my-2 text-xs">
              {detail.takeaway}
            </Alert>
          </section>
        )}

        {detail.tldr && (
          <section className="mt-4">
            <h3 className="m-0 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              TL;DR
            </h3>
            <Alert tone="info" className="my-2 text-xs">
              {detail.tldr}
            </Alert>
          </section>
        )}

        {detail.citations_by_year && Object.keys(detail.citations_by_year).length > 0 && (
          <section className="mt-4">
            <h3 className="m-0 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Citations per year
            </h3>
            <ul className="m-0 mt-1.5 list-none space-y-0.5 p-0">
              {Object.entries(detail.citations_by_year)
                .map(([year, count]) => [Number(year), count] as const)
                .sort((a, b) => b[0] - a[0])
                .slice(0, 8)
                .map(([year, count]) => (
                  <li key={year} className="flex items-center gap-2 text-xs text-foreground">
                    <span className="w-10 tabular-nums text-muted-foreground">{year}</span>
                    <span
                      className="h-1.5 rounded bg-primary/40"
                      style={{ width: `${Math.min(count, 40) * 4}px` }}
                    />
                    <span className="tabular-nums">{count}</span>
                  </li>
                ))}
            </ul>
          </section>
        )}

        <section className="mt-4">
          <div className="flex items-center justify-between">
            <h3 className="m-0 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Abstract
            </h3>
            {!body && target && (
              <Button
                variant="accent"
                size="sm"
                onClick={loadDetail}
                disabled={detailState === "loading"}
              >
                {detailState === "loading" ? (
                  <>
                    <Spinner size="xs" />
                    Loading…
                  </>
                ) : (
                  "Fetch details"
                )}
              </Button>
            )}
          </div>
          {body ? (
            <p className="mb-0 mt-1.5 whitespace-pre-wrap text-xs leading-relaxed text-foreground">
              {body}
            </p>
          ) : (
            <p className="mb-0 mt-1.5 text-xs text-muted-foreground">
              {detailState === "error"
                ? "No abstract available from the source."
                : "No abstract in the search result."}
            </p>
          )}
        </section>

        {target && (
          <section className="mt-4">
            <div className="flex items-center justify-between gap-1.5">
              <h3 className="m-0 text-xs font-medium uppercase tracking-wide text-muted-foreground">
                Related
              </h3>
              <span className="flex gap-1">
                <Button
                  variant={openPanel === "related" ? "accent" : "ghost"}
                  size="sm"
                  onClick={() => toggleRelations("related")}
                  disabled={openPanel === "related" && relationState === "loading"}
                >
                  {openPanel === "related" && relationState === "loading" ? (
                    <>
                      <Spinner size="xs" />
                      Loading…
                    </>
                  ) : (
                    "Related works"
                  )}
                </Button>
                <Button
                  variant={openPanel === "citations" ? "accent" : "ghost"}
                  size="sm"
                  onClick={() => toggleRelations("citations")}
                  disabled={openPanel === "citations" && relationState === "loading"}
                >
                  {openPanel === "citations" && relationState === "loading" ? (
                    <>
                      <Spinner size="xs" />
                      Loading…
                    </>
                  ) : (
                    "Citing works"
                  )}
                </Button>
              </span>
            </div>
            {openPanel && (
              <div className="card scout-card mt-1.5 gap-1 px-2 py-1.5">
                {relationState === "loading" && (
                  <LoadingLine className="text-xs">
                    Loading {openPanel === "related" ? "related works" : "citing works"}…
                  </LoadingLine>
                )}
                {relationState === "error" && (
                  <p className="m-0 text-xs text-rose-800">{relationError ?? "Request failed"}</p>
                )}
                {relationState === "ready" && relations.length === 0 && (
                  <p className="m-0 text-xs text-muted-foreground">No results.</p>
                )}
                {relationState === "ready" && relations.length > 0 && (
                  <ul className="m-0 list-none space-y-1 p-0">
                    {relations.slice(0, 10).map((item, index) => (
                      <li key={`${item.doi ?? item.title}-${index}`} className="text-xs leading-snug">
                        <span className="text-foreground">{item.title || "(untitled)"}</span>
                        <span className="text-muted-foreground">
                          {[item.year, item.venue].filter(Boolean).join(" · ")}
                        </span>
                        {item.doi && (
                          <AnchorButton
                            variant="link"
                            href={`https://doi.org/${item.doi}`}
                            target="_blank"
                            rel="noreferrer"
                            className="ml-1 h-auto p-0 text-xs"
                          >
                            DOI
                          </AnchorButton>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </section>
        )}
      </div>

      <footer className="flex flex-wrap items-center gap-1.5 border-t border-border px-4 py-3">
        {detail?.pdf_url ? (
          <AnchorButton variant="primary" href={detail.pdf_url} target="_blank" rel="noreferrer">
            Download PDF
          </AnchorButton>
        ) : detail?.url ? (
          <AnchorButton href={detail.url} target="_blank" rel="noreferrer">
            Open source page
          </AnchorButton>
        ) : null}
        {detail?.doi && (
          <Button variant="ghost" onClick={copyDoi}>
            {copied ? "Copied" : "Copy DOI"}
          </Button>
        )}
              {libraryWritable && (detail?.doi || detail?.ids?.arxiv || detail?.title) && (
          <span className="flex min-w-0 max-w-full flex-wrap items-center gap-1.5">
            <Button variant="outline" size="sm" onClick={addCandidate} disabled={candidateState === "saving" || candidateState === "saved"}>
              {candidateState === "saving" ? "Adding…" : candidateState === "saved" ? "Candidate added" : "Add candidate"}
            </Button>
            {candidateMsg && (
              <span role="status" className={`min-w-0 break-words text-xs ${candidateState === "error" ? "text-red-800" : "text-muted-foreground"}`}>
                {candidateMsg}
              </span>
            )}
          </span>
        )}
        {(detail?.doi || detail?.ids?.arxiv) && (
          <SaveToLibraryButton key={`${detail.doi ?? detail.ids.arxiv ?? ""}|${detail.title}`} identifier={detail.doi ?? detail.ids.arxiv ?? ""} />
        )}
        {target && (
          <Link
            to="/graph"
            search={{ identifier: target.identifier }}
            className="btn text-primary"
            data-variant="outline"
          >
            Citation graph
          </Link>
        )}
      </footer>
    </div>
  );

  return docked ? (
    <aside
      aria-label="Paper details"
      className="card sticky top-6 max-h-[calc(100dvh-3rem)] min-w-0 gap-0 p-0 [&>div]:px-0"
    >
      {content}
    </aside>
  ) : (
    <Modal side="right" aria-label="Paper details" onDismiss={onClose}>
      <div className="w-full max-w-[520px] gap-0">{content}</div>
    </Modal>
  );
}
