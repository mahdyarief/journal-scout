import { Link } from "@tanstack/react-router";
import { PaperDrawer } from "../components/PaperDrawer";
import { SearchForm } from "../components/search/SearchForm";
import { SearchResults } from "../components/search/SearchResults";
import { Alert, LoadingLine, PageHeader } from "../components/ui";
import { useSearchController } from "../hooks/useSearchController";

export function SearchPage() {
  const controller = useSearchController();
  const { data, error, loading, drawerPaper, setDrawerPaper } = controller;

  return (
    <div className="w-full space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <PageHeader title="Literature search" />
        <Link to="/history" className="btn text-primary" data-variant="ghost">
          Search history
        </Link>
      </div>

      <SearchForm controller={controller} />

      {error && <Alert>{error}</Alert>}

      {loading && <LoadingLine>Searching across providers, then merging duplicates…</LoadingLine>}

      {data && (
        <div
          className={
            drawerPaper ? "grid items-start gap-6 xl:grid-cols-[minmax(0,1fr)_396px]" : undefined
          }
        >
          <SearchResults controller={controller} />
          {drawerPaper && (
            <PaperDrawer
              key={data.results.indexOf(drawerPaper)}
              paper={drawerPaper}
              onClose={() => setDrawerPaper(null)}
            />
          )}
        </div>
      )}
    </div>
  );
}
