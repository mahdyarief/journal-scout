import { Chip } from "../ui";
import type { SearchScoping } from "../../lib/types";

export function QueryScopingPanel({ scoping }: { scoping?: Record<string, SearchScoping> }) {
  if (Object.keys(scoping || {}).length === 0) return null;

  return (
    <div className="card scout-card gap-1 p-2 text-xs text-muted-foreground">
      <div className="font-medium uppercase tracking-wide">Query scoping</div>
      {Object.entries(scoping || {}).map(([provider, scoping]) => (
        <div key={provider} className="flex flex-wrap items-center gap-1.5">
          <span className="text-foreground">{provider}:</span>
          {scoping.honored.map((field) => (
            <Chip key={`${provider}-h-${field}`}>{field}</Chip>
          ))}
          {scoping.degraded.length > 0 && (
            <span className="text-amber-800/90">{scoping.degraded.join(", ")} → free text</span>
          )}
          {scoping.honored.length === 0 && scoping.degraded.length === 0 && (
            <span className="text-muted-foreground">no clauses</span>
          )}
        </div>
      ))}
    </div>
  );
}
