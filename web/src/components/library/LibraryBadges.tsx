import { Chip } from "../ui";
import type { LibraryPaper } from "../../lib/libraryCatalog";

export function humanStatus(status: string | null): string {
  if (!status) return "Unknown";
  return status
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

/** Small, scannable status labels. Pending metadata is never shown as final. */
export function LibraryPaperBadges({ paper }: { paper: LibraryPaper }) {
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      <Chip variant="outline">{humanStatus(paper.status)}</Chip>
      {paper.metadata_pending && <Chip>Metadata pending</Chip>}
      {!paper.pdf_present && <Chip>PDF missing</Chip>}
      {paper.weak && <Chip>Weak result</Chip>}
    </span>
  );
}
