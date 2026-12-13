import { Link } from "@tanstack/react-router";
import { ChevronDownIcon, SlidersIcon } from "../icons";
import type { SearchCondition, SearchField } from "../../lib/types";
import type { SearchController } from "../../hooks/useSearchController";
import { Button, Card, Chip, Input, Select, Spinner, LINK_CLASS, cn, Checkbox, Label } from "../ui";

const PROVIDERS = ["scopus", "arxiv", "openalex", "crossref", "pubmed", "garuda", "consensus", "exa"];

export function SearchForm({ controller }: { controller: SearchController }) {
  const {
    query,
    setQuery,
    limit,
    setLimit,
    sort,
    setSort,
    order,
    setOrder,
    advancedOpen,
    setAdvancedOpen,
    activeFilterCount,
    submit,
    yearFrom,
    setYearFrom,
    yearTo,
    setYearTo,
    offset,
    setOffset,
    techOnly,
    setTechOnly,
    author,
    setAuthor,
    venue,
    setVenue,
    affiliation,
    setAffiliation,
    issn,
    setIssn,
    orcid,
    setOrcid,
    doi,
    setDoi,
    selectedSources,
    setSelectedSources,
    conditions,
    addCondition,
    updateCondition,
    removeCondition,
    resetFilters,
    loading,
  } = controller;

  return (
    <Card className="space-y-3 p-4">
      <form onSubmit={submit} className="space-y-4">
        <div className="flex flex-col gap-1.5 sm:flex-row sm:items-center">
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="e.g. graph neural networks for citation recommendation"
            aria-label="Search query"
            className="h-12 min-w-0 bg-muted text-base sm:flex-1"
          />
          <div className="flex items-center gap-2">
            <Label className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
              per source
              <Input
                type="number"
                min={1}
                max={50}
                value={limit}
                onChange={(event) => setLimit(Number(event.target.value) || 10)}
                controlSize="sm"
                className="w-16"
              />
            </Label>
            <Button type="submit" disabled={loading} className="h-12 flex-1 px-8 sm:flex-none">
              {loading ? (
                <>
                  <Spinner size="xs" />
                  Searching…
                </>
              ) : (
                "Search"
              )}
            </Button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 border-t border-border pt-2 text-xs text-muted-foreground">
          <span className="font-medium uppercase tracking-wide">Sort</span>
          <Select
            value={sort}
            onValueChange={(next) => setSort(next as "relevance" | "citations" | "year" | "title")}
            aria-label="Sort results"
            options={[
              ["relevance", "Relevance"],
              ["citations", "Citations"],
              ["year", "Year"],
              ["title", "Title"],
            ]}
          />
          <Button
            variant="ghost"
            onClick={() => setOrder((current) => (current === "asc" ? "desc" : "asc"))}
          >
            {order === "asc" ? "Ascending" : "Descending"}
          </Button>

          <Button
            variant={advancedOpen ? "accent" : "ghost"}
            onClick={() => setAdvancedOpen((current) => !current)}
            aria-expanded={advancedOpen}
            aria-controls="search-advanced"
            className="gap-1.5"
          >
            <SlidersIcon className="h-3.5 w-3.5 shrink-0" />
            Filters
            {activeFilterCount > 0 && (
              <Chip className="bg-primary px-1 text-[10px] font-semibold leading-4 text-primary-foreground">
                {activeFilterCount}
              </Chip>
            )}
            <ChevronDownIcon
              className={cn("h-3.5 w-3.5 shrink-0 transition-transform", advancedOpen && "rotate-180")}
            />
          </Button>

          <span className="flex-1" />
          <Link to="/history" className={LINK_CLASS} data-variant="link">
            Import file
          </Link>
        </div>

        {advancedOpen && (
          <div id="search-advanced" className="space-y-2.5 border-t border-border pt-2">
            <div className="grid gap-1.5 sm:grid-cols-2 lg:grid-cols-4">
              <Label className="flex flex-col gap-1 text-xs text-muted-foreground">
                Year from
                <Input
                  type="number"
                  min={1900}
                  max={2100}
                  value={yearFrom}
                  onChange={(event) => setYearFrom(event.target.value)}
                  placeholder="any"
                  controlSize="sm"
                />
              </Label>
              <Label className="flex flex-col gap-1 text-xs text-muted-foreground">
                Year to
                <Input
                  type="number"
                  min={1900}
                  max={2100}
                  value={yearTo}
                  onChange={(event) => setYearTo(event.target.value)}
                  placeholder="any"
                  controlSize="sm"
                />
              </Label>
              <Label className="flex flex-col gap-1 text-xs text-muted-foreground">
                Offset
                <Input
                  type="number"
                  min={0}
                  value={offset}
                  onChange={(event) => setOffset(event.target.value)}
                  placeholder="0"
                  controlSize="sm"
                />
              </Label>
              <Label className="flex h-8 items-center gap-1.5 self-end text-xs text-foreground">
                <Checkbox
                  checked={techOnly}
                  onChange={({ target: { checked } }) => setTechOnly(checked)}
                  aria-label="tech only"
                />
                tech only
              </Label>
            </div>

            <div className="grid gap-1.5 sm:grid-cols-2 lg:grid-cols-4">
              <Label className="flex flex-col gap-1 text-xs text-muted-foreground">
                Author
                <Input
                  value={author}
                  onChange={(event) => setAuthor(event.target.value)}
                  placeholder="any"
                  controlSize="sm"
                />
              </Label>
              <Label className="flex flex-col gap-1 text-xs text-muted-foreground">
                Venue
                <Input
                  value={venue}
                  onChange={(event) => setVenue(event.target.value)}
                  placeholder="any"
                  controlSize="sm"
                />
              </Label>
              <Label className="flex flex-col gap-1 text-xs text-muted-foreground">
                Affiliation
                <Input
                  value={affiliation}
                  onChange={(event) => setAffiliation(event.target.value)}
                  placeholder="any"
                  controlSize="sm"
                />
              </Label>
              <Label className="flex flex-col gap-1 text-xs text-muted-foreground">
                ISSN
                <Input
                  value={issn}
                  onChange={(event) => setIssn(event.target.value)}
                  placeholder="any"
                  controlSize="sm"
                />
              </Label>
              <Label className="flex flex-col gap-1 text-xs text-muted-foreground">
                ORCID
                <Input
                  value={orcid}
                  onChange={(event) => setOrcid(event.target.value)}
                  placeholder="any"
                  controlSize="sm"
                />
              </Label>
              <Label className="flex flex-col gap-1 text-xs text-muted-foreground">
                DOI
                <Input
                  value={doi}
                  onChange={(event) => setDoi(event.target.value)}
                  placeholder="any"
                  controlSize="sm"
                />
              </Label>
            </div>

            <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
              <span className="mr-1 font-medium uppercase tracking-wide">Sources</span>
              <div role="group" aria-label="Sources" className="flex flex-wrap gap-1">
                {PROVIDERS.map((provider) => (
                  <Label key={provider} className="btn" data-size="sm" data-variant="outline">
                    <Checkbox
                      checked={selectedSources.includes(provider)}
                      onChange={(event) =>
                        setSelectedSources(
                          event.target.checked
                            ? [...selectedSources, provider]
                            : selectedSources.filter((source) => source !== provider),
                        )
                      }
                    />
                    {provider}
                  </Label>
                ))}
              </div>
              {selectedSources.length > 0 && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setSelectedSources([])}
                  className="px-1 text-xs text-primary underline-offset-2 hover:underline"
                >
                  all providers
                </Button>
              )}
            </div>

            <div className="space-y-1.5 border-t border-border pt-2">
              <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                <span className="font-medium uppercase tracking-wide">Field filters</span>
                <span className="text-muted-foreground">
                  compiled per provider; unsupported fields degrade to free text
                </span>
                <Button variant="ghost" size="sm" onClick={addCondition}>
                  + condition
                </Button>
              </div>
              {conditions.length === 0 ? (
                <p className="text-xs text-muted-foreground">
                  Optional. Add a field-scoped clause such as{" "}
                  <span className="text-foreground">title contains "data quality"</span> to search titles
                  only where the provider supports it.
                </p>
              ) : (
                conditions.map((condition, index) => (
                  <div key={index} className="flex flex-wrap items-center gap-1.5">
                    {index > 0 ? (
                      <Select
                        value={condition.operator}
                        onValueChange={(next) =>
                          updateCondition(index, {
                            operator: next as SearchCondition["operator"],
                          })
                        }
                        aria-label={`Operator for condition ${index + 1}`}
                        className="w-20"
                        options={[
                          ["AND", "AND"],
                          ["OR", "OR"],
                          ["NOT", "NOT"],
                        ]}
                      />
                    ) : (
                      <span className="w-20 text-xs text-muted-foreground">where</span>
                    )}
                    <Select
                      value={condition.field}
                      onValueChange={(next) =>
                        updateCondition(index, {
                          field: next as SearchField,
                        })
                      }
                      aria-label={`Field for condition ${index + 1}`}
                      className="w-32"
                      options={[
                        ["title", "title"],
                        ["abstract", "abstract"],
                        ["author", "author"],
                        ["venue", "venue"],
                        ["all", "all fields"],
                      ]}
                    />
                    <Input
                      value={condition.value}
                      onChange={(event) => updateCondition(index, { value: event.target.value })}
                      placeholder="value"
                      aria-label={`Value for condition ${index + 1}`}
                      controlSize="sm"
                      className="min-w-0 flex-1"
                    />
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => removeCondition(index)}
                      className="px-1 text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
                      aria-label={`Remove condition ${index + 1}`}
                    >
                      remove
                    </Button>
                  </div>
                ))
              )}
            </div>

            {activeFilterCount > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 border-t border-border pt-2 text-xs text-muted-foreground">
                <span className="font-medium uppercase tracking-wide">Active</span>
                {yearFrom && <Chip className="tabular-nums">from {yearFrom}</Chip>}
                {yearTo && <Chip className="tabular-nums">to {yearTo}</Chip>}
                {offset && <Chip className="tabular-nums">offset {offset}</Chip>}
                {techOnly && <Chip>tech only</Chip>}
                {author.trim() && <Chip>author: {author.trim()}</Chip>}
                {venue.trim() && <Chip>venue: {venue.trim()}</Chip>}
                {affiliation.trim() && <Chip>affiliation: {affiliation.trim()}</Chip>}
                {issn.trim() && <Chip>issn: {issn.trim()}</Chip>}
                {orcid.trim() && <Chip>orcid: {orcid.trim()}</Chip>}
                {doi.trim() && <Chip>doi: {doi.trim()}</Chip>}
                {conditions
                  .filter((condition) => condition.value.trim() !== "")
                  .map((condition, index) => (
                    <Chip key={`${condition.field}-${index}`}>
                      {condition.field}: {condition.value.trim()}
                    </Chip>
                  ))}
                {selectedSources.map((source) => (
                  <Chip key={source}>{source}</Chip>
                ))}
                <Button variant="ghost" size="sm" onClick={resetFilters}>
                  Reset
                </Button>
              </div>
            )}
          </div>
        )}
      </form>
    </Card>
  );
}
