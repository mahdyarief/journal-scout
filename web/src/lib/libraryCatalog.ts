/*
 * Private catalog client for My Library (wave 9A, W2).
 * Transport, error shape, and canonical types come from W1's
 * lib/libraryTransport.ts. This module only adds catalog-specific helpers:
 * one shared capabilities promise, server-side pagination, POST search,
 * and the josc:library-changed refresh event from W3.
 */
import {
  LibraryApiError,
  getLibraryCapabilities,
  getLibraryPaper as transportGetPaper,
  getLibraryStats as transportGetStats,
  listLibraryPapers as transportListPapers,
  searchLibrary as transportSearch,
  type LibraryCapabilities,
  type LibraryPaper,
  type LibraryPaperDetail,
  type LibraryPaperList,
  type LibrarySearchResult,
  type LibraryStats,
} from "./libraryTransport";

export {
  LibraryApiError,
  type LibraryCapabilities,
  type LibraryPaper,
  type LibraryPaperDetail,
  type LibraryPaperList,
  type LibrarySearchResult,
  type LibraryStats,
};

export type LibraryStatusFilter = "all" | "pending" | "verified" | "needs_ocr";
export type LibrarySort = "title" | "year_desc" | "key";
export type LibrarySearchMode = LibrarySearchResult["mode"];

export const LIBRARY_CHANGED_EVENT = "josc:library-changed";

let capabilitiesPromise: Promise<LibraryCapabilities> | null = null;

/**
 * Capabilities are not private data (only booleans and limits), so one shared
 * promise per page load is safe and keeps AppShell and pages in agreement.
 */
export function getCapabilities(signal?: AbortSignal): Promise<LibraryCapabilities> {
  if (!capabilitiesPromise) {
    capabilitiesPromise = getLibraryCapabilities().catch((exc: unknown) => {
      capabilitiesPromise = null;
      throw exc;
    });
  }
  if (signal) {
    // The shared promise is not abortable per caller; still honor an
    // already-aborted signal so callers do not flash private content.
    if (signal.aborted) {
      return Promise.reject(new DOMException("Aborted", "AbortError"));
    }
  }
  return capabilitiesPromise;
}

export function resetCapabilitiesCache(): void {
  capabilitiesPromise = null;
}

export function getStats(_signal?: AbortSignal): Promise<LibraryStats> {
  return transportGetStats();
}

export function listPapers(
  params: {
    page: number;
    pageSize: number;
    status: LibraryStatusFilter;
    sort: LibrarySort;
  },
  _signal?: AbortSignal,
): Promise<LibraryPaperList> {
  return transportListPapers(params);
}

export function searchPapers(
  body: { query: string; mode: LibrarySearchMode; limit: number },
  _signal?: AbortSignal,
): Promise<LibrarySearchResult> {
  return transportSearch(body);
}

export function getPaper(key: string, _signal?: AbortSignal): Promise<LibraryPaperDetail> {
  return transportGetPaper(key);
}

export function onLibraryChanged(handler: () => void): () => void {
  window.addEventListener(LIBRARY_CHANGED_EVENT, handler);
  return () => window.removeEventListener(LIBRARY_CHANGED_EVENT, handler);
}

export function notifyLibraryChanged(): void {
  window.dispatchEvent(new Event(LIBRARY_CHANGED_EVENT));
}
