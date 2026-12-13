import { libraryRequest } from "./libraryTransport";

/** Metadata contract (9B W1): nullable except title, verified, revision.
 * revision is a SHA-256 hex string (W1), not a number. */
export type LibraryMetadata = {
  title: string;
  author: string | null;
  year: number | null;
  doi: string | null;
  journal: string | null;
  verified: boolean;
  revision: string;
};

export type LibraryMetadataPost = LibraryMetadata & { apply: boolean };

export type CitationLink = {
  key: string;
  title: string;
  external: boolean;
};

export type LibraryCitations = {
  incoming: CitationLink[];
  outgoing: CitationLink[];
};

function paperPath(key: string, suffix: string): string {
  return `/papers/${encodeURIComponent(key)}${suffix}`;
}

export function getPaperMetadata(key: string): Promise<LibraryMetadata> {
  return libraryRequest<LibraryMetadata>(paperPath(key, "/metadata"));
}

/** apply=false previews (no write); apply=true writes only when revision matches. */
export function postPaperMetadata(
  key: string,
  body: LibraryMetadataPost,
): Promise<LibraryMetadata> {
  return libraryRequest<LibraryMetadata>(paperPath(key, "/metadata"), {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function getPaperCitations(key: string): Promise<LibraryCitations> {
  return libraryRequest<LibraryCitations>(paperPath(key, "/citations"));
}
