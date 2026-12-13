import { useEffect, useMemo, useState } from "react";
import type { Paper } from "../lib/types";
import { Button, Checkbox, Select, cn, Table, Chip } from "./ui";
import { ChevronDownIcon } from "./icons";

export type SortKey = "year" | "title" | "authors" | "venue" | "type" | "citations";

export type PaperRow = { paper: Paper; key: string };

function authorSummary(authors: string[]): string {
  if (authors.length === 0) return "Unknown authors";
  if (authors.length <= 2) return authors.join(", ");
  return `${authors[0]} et al.`;
}

function compare(a: Paper, b: Paper, key: SortKey): number {
  switch (key) {
    case "year":
      return (a.year ?? 0) - (b.year ?? 0);
    case "citations":
      return (a.citation_count ?? 0) - (b.citation_count ?? 0);
    case "title":
      return (a.title || "").localeCompare(b.title || "");
    case "authors":
      return (a.authors[0] ?? "").localeCompare(b.authors[0] ?? "");
    case "venue":
      return (a.venue ?? "").localeCompare(b.venue ?? "");
    case "type":
      return (a.type ?? "").localeCompare(b.type ?? "");
  }
}

function SortHeader({
  label,
  sortKey,
  activeKey,
  direction,
  onSort,
  className,
}: {
  label: string;
  sortKey: SortKey;
  activeKey: SortKey | null;
  direction: "asc" | "desc";
  onSort: (key: SortKey) => void;
  className?: string;
}) {
  const active = activeKey === sortKey;
  return (
    <th
      scope="col"
      aria-sort={active ? (direction === "asc" ? "ascending" : "descending") : "none"}
      className={cn(
        "sticky top-0 z-10 border-b border-border bg-surface-alt px-2 py-1.5 text-left text-xs font-medium uppercase tracking-wide text-muted-foreground",
        className,
      )}
    >
      <Button
        variant="ghost"
        size="sm"
        onClick={() => onSort(sortKey)}
        className={cn(
          "h-auto gap-1 p-0 text-xs uppercase tracking-wide transition-colors hover:text-foreground",
          active && "text-primary",
        )}
      >
        {label}
        <ChevronDownIcon
          className={cn(
            "h-3 w-3 shrink-0 transition-transform",
            !active && "opacity-0",
            active && direction === "asc" && "rotate-180",
          )}
        />
      </Button>
    </th>
  );
}

export function PaperTable({
  rows,
  selectedIds,
  onToggle,
  onOpen,
  activeKey,
}: {
  rows: PaperRow[];
  selectedIds: Set<string>;
  onToggle: (key: string) => void;
  onOpen: (paper: Paper) => void;
  activeKey?: string | null;
}) {
  const [sortKey, setSortKey] = useState<SortKey | null>(null);
  const [direction, setDirection] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);

  const pageCount = Math.max(1, Math.ceil(rows.length / pageSize));
  const currentPage = Math.min(page, pageCount);

  useEffect(() => {
    setPage(1);
  }, [rows, pageSize]);

  function handleSort(key: SortKey) {
    setPage(1);
    if (sortKey === key) {
      setDirection((prev) => (prev === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setDirection(
        key === "title" || key === "authors" || key === "venue" || key === "type" ? "asc" : "desc",
      );
    }
  }

  const sorted = useMemo(() => {
    if (!sortKey) return rows;
    const copy = [...rows];
    copy.sort((a, b) => {
      const result = compare(a.paper, b.paper, sortKey);
      return direction === "asc" ? result : -result;
    });
    return copy;
  }, [rows, sortKey, direction]);

  const pageRows = useMemo(
    () => sorted.slice((currentPage - 1) * pageSize, currentPage * pageSize),
    [sorted, currentPage, pageSize],
  );

  const firstRow = sorted.length === 0 ? 0 : (currentPage - 1) * pageSize + 1;
  const lastRow = Math.min(currentPage * pageSize, sorted.length);

  return (
    <div className="@container space-y-3">
      <div className="flex flex-wrap items-center gap-2 @min-[1040px]:hidden">
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          Sort rows
          <Select
            value={sortKey ?? ""}
            onValueChange={(next) => {
              const key = next as SortKey | "";
              if (key) handleSort(key);
              else setSortKey(null);
            }}
            aria-label="Sort rows"
            options={[
              ["", "Search order"],
              ["year", "Year"],
              ["title", "Title"],
              ["authors", "Authors"],
              ["venue", "Venue"],
              ["type", "Type"],
              ["citations", "Citations"],
            ]}
          />
        </div>
        {sortKey && (
          <Button variant="outline" size="sm" onClick={() => handleSort(sortKey)}>
            {direction === "asc" ? "Ascending" : "Descending"}
          </Button>
        )}
      </div>
      <div className="table-container rounded-lg border border-border">
        <Table className="w-full table-fixed border-collapse text-[13px] [&_td]:whitespace-normal [&_td]:break-words">
          <caption className="sr-only">Search results</caption>
          <thead>
            <tr>
              <th scope="col" className="w-8 border-b border-border bg-surface-alt px-2 py-1.5">
                <span className="sr-only">Select</span>
              </th>
              <SortHeader
                label="Year"
                sortKey="year"
                activeKey={sortKey}
                direction={direction}
                onSort={handleSort}
                className="w-16"
              />
              <SortHeader
                label="Title"
                sortKey="title"
                activeKey={sortKey}
                direction={direction}
                onSort={handleSort}
              />
              <SortHeader
                label="Authors"
                sortKey="authors"
                activeKey={sortKey}
                direction={direction}
                onSort={handleSort}
                className="hidden @min-[1040px]:table-cell w-40"
              />
              <SortHeader
                label="Venue"
                sortKey="venue"
                activeKey={sortKey}
                direction={direction}
                onSort={handleSort}
                className="hidden @min-[1040px]:table-cell w-48"
              />
              <SortHeader
                label="Type"
                sortKey="type"
                activeKey={sortKey}
                direction={direction}
                onSort={handleSort}
                className="hidden @min-[1040px]:table-cell w-28"
              />
              <SortHeader
                label="Cited"
                sortKey="citations"
                activeKey={sortKey}
                direction={direction}
                onSort={handleSort}
                className="w-16 text-right"
              />
              <th
                scope="col"
                className="hidden @min-[1040px]:table-cell w-40 border-b border-border bg-surface-alt px-2 py-1.5 text-left text-xs font-medium uppercase tracking-wide text-muted-foreground"
              >
                Source
              </th>
            </tr>
          </thead>
          <tbody>
            {pageRows.map(({ paper, key }) => {
              const selected = selectedIds.has(key);
              const isActive = activeKey === key;
              return (
                <tr
                  key={key}
                  tabIndex={0}
                  onClick={() => onOpen(paper)}
                  onKeyDown={(event) => {
                    if (event.target !== event.currentTarget) return;
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      onOpen(paper);
                    }
                  }}
                  className={cn(
                    "cursor-pointer border-b border-border transition-colors last:border-b-0 focus-visible:outline focus-visible:outline-1 focus-visible:-outline-offset-2 focus-visible:outline-primary",
                    selected ? "bg-primary/[0.07]" : "hover:bg-muted",
                    isActive && "bg-secondary shadow-[inset_4px_0_0_0_var(--primary)]",
                  )}
                >
                  <td className="px-2 py-3 align-top" onClick={(event) => event.stopPropagation()}>
                    <Checkbox
                      checked={selected}
                      onChange={() => onToggle(key)}
                      aria-label={`Select ${paper.title || "untitled"}`}
                      className="mt-0.5"
                    />
                  </td>
                  <td className="px-2 py-3 align-top tabular-nums text-foreground">
                    {paper.year ?? "—"}
                  </td>
                  <td className="px-2 py-3 align-top">
                    <span className="line-clamp-3 text-sm font-semibold leading-snug text-foreground">
                      {paper.title || "(untitled)"}
                    </span>
                    <span className="mt-1 line-clamp-2 text-xs text-muted-foreground @min-[1040px]:hidden">
                      {[authorSummary(paper.authors), paper.venue].filter(Boolean).join(" · ")}
                    </span>
                    <span className="mt-1 flex flex-wrap items-center gap-1">
                      {paper.is_retracted && (
                        <Chip className="border-rose-600/50 bg-rose-500/10 px-1 py-0.5 text-[10px] uppercase tracking-wide text-rose-800">
                          retracted
                        </Chip>
                      )}
                      {paper.is_open_access && (
                        <Chip className="border-emerald-600/40 bg-emerald-500/10 px-1 py-0.5 text-[10px] uppercase tracking-wide text-emerald-800">
                          open access
                        </Chip>
                      )}
                      {paper.topics?.[0] && (
                        <Chip
                          className="max-w-full truncate border-border bg-muted px-1 py-0.5 text-[10px] text-foreground"
                          title={paper.topics.join(", ")}
                        >
                          {paper.topics[0]}
                        </Chip>
                      )}
                    </span>
                  </td>
                  <td className="hidden px-2 py-3 align-top text-muted-foreground @min-[1040px]:table-cell">
                    <span className="line-clamp-2">{authorSummary(paper.authors)}</span>
                  </td>
                  <td className="hidden px-2 py-3 align-top text-muted-foreground @min-[1040px]:table-cell">
                    <span className="line-clamp-2">{paper.venue || "—"}</span>
                  </td>
                  <td className="hidden px-2 py-3 align-top text-muted-foreground @min-[1040px]:table-cell">
                    <span className="line-clamp-2">{paper.type || "—"}</span>
                  </td>
                  <td className="px-2 py-3 align-top text-right tabular-nums text-foreground">
                    {paper.citation_count ?? "—"}
                    {paper.cited_by_percentile != null && (
                      <span
                        className="block text-[10px] font-normal text-muted-foreground"
                        title="Citation percentile within its field and year"
                      >
                        top {100 - paper.cited_by_percentile}%
                      </span>
                    )}
                  </td>
                  <td className="hidden px-2 py-3 align-top @min-[1040px]:table-cell">
                    <span className="flex flex-wrap gap-1">
                      {paper.sources.map((source) => (
                        <Chip
                          key={source}
                          className="border-border bg-muted px-1 py-0.5 text-[10px] uppercase tracking-wide text-foreground"
                        >
                          {source}
                        </Chip>
                      ))}
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </Table>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-muted-foreground">
        <div className="flex items-center gap-2">
          <span>
            {firstRow}–{lastRow} of {sorted.length}
          </span>
          <div className="flex items-center gap-1.5">
            <span>Rows</span>
            <Select
              value={pageSize}
              onValueChange={(next) => setPageSize(Number(next))}
              aria-label="Rows per page"
              className="w-16"
              options={[10, 25, 50, 100].map((size) => [String(size), String(size)])}
            />
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            disabled={currentPage <= 1}
            onClick={() => setPage((value) => Math.max(1, value - 1))}
          >
            Previous
          </Button>
          <span className="tabular-nums">
            Page {currentPage} of {pageCount}
          </span>
          <Button
            variant="ghost"
            size="sm"
            disabled={currentPage >= pageCount}
            onClick={() => setPage((value) => Math.min(pageCount, value + 1))}
          >
            Next
          </Button>
        </div>
      </div>
    </div>
  );
}
