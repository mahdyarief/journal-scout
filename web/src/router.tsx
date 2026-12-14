import {
  createRootRoute,
  createRoute,
  createRouter,
} from "@tanstack/react-router";
import { AppShell } from "./components/AppShell";
import { GraphPage } from "./routes/graph";
import { HistoryPage } from "./routes/history";
import { LandscapePage } from "./routes/landscape";
import { MetricsPage } from "./routes/metrics";
import { PdfPage } from "./routes/pdf";
import { SearchPage } from "./routes/search";
import { DocsPage } from "./routes/docs";
import { LibraryPage } from "./routes/library";
import { LibraryProjectsPage } from "./routes/libraryProjects";
import { LibraryImportsPage } from "./routes/libraryImports";
import { LibraryActivityPage } from "./routes/libraryActivity";

const rootRoute = createRootRoute({ component: AppShell });

const searchRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  validateSearch: (
    search: Record<string, unknown>,
  ): {
    q?: string;
    sources?: string;
    author?: string;
    venue?: string;
    affiliation?: string;
    issn?: string;
    orcid?: string;
    doi?: string;
    cached?: string;
  } => {
    const text = (value: unknown): string | undefined =>
      typeof value === "string" ? value : undefined;
    return {
      q: text(search.q),
      sources: text(search.sources),
      author: text(search.author),
      venue: text(search.venue),
      affiliation: text(search.affiliation),
      issn: text(search.issn),
      orcid: text(search.orcid),
      doi: text(search.doi),
      // A search id to load from the history archive instead of querying again.
      cached: text(search.cached),
    };
  },
  component: SearchPage,
});

const graphRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/graph",
  validateSearch: (search: Record<string, unknown>) => ({
    identifier: typeof search.identifier === "string" ? search.identifier : "",
  }),
  component: GraphPage,
});

const metricsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/metrics",
  component: MetricsPage,
});

const pdfRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/pdf",
  // ?doi=... prefills the form so other pages can link straight here.
  validateSearch: (search: Record<string, unknown>): { doi?: string } => ({
    doi: typeof search.doi === "string" ? search.doi : undefined,
  }),
  component: PdfPage,
});

const historyRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/history",
  component: HistoryPage,
});

const landscapeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/landscape",
  component: LandscapePage,
});

const docsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/docs",
  component: DocsPage,
});

const libraryRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/library",
  component: LibraryPage,
});

const libraryProjectsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/library/projects",
  component: LibraryProjectsPage,
});

const libraryImportsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/library/imports",
  component: LibraryImportsPage,
});

export const libraryActivityRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/library/activity",
  validateSearch: (search: Record<string, unknown>): { trace?: string } => ({
    trace: typeof search.trace === "string" ? search.trace : undefined,
  }),
  component: LibraryActivityPage,
});

const routeTree = rootRoute.addChildren([
  searchRoute,
  graphRoute,
  metricsRoute,
  pdfRoute,
  historyRoute,
  landscapeRoute,
  docsRoute,
  libraryRoute,
  libraryProjectsRoute,
  libraryImportsRoute,
  libraryActivityRoute,
]);

export const router = createRouter({ routeTree });

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
