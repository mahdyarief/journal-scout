import { useEffect, useState } from "react";
import { Alert, Button, Chip, LoadingLine } from "../ui";
import { getPaperCitations, type CitationLink } from "../../lib/libraryDetails";

type Props = {
  paperKey: string;
  currentTitle?: string | null;
  /** Open a neighbouring paper in the drawer (local exploration only). */
  onOpenPaper?: (link: CitationLink) => void;
};

function shortLabel(link: CitationLink): string {
  const label = (link.title || link.key || "Untitled").trim();
  return label.length > 28 ? `${label.slice(0, 27)}…` : label;
}

/** Small two-way diagram: incoming on the left, this paper in the centre,
 * outgoing on the right. Arrows show citation direction. Local nodes are
 * keyboard-selectable buttons; the lists below stay the accessible path
 * on small screens, so the diagram is decorative-plus-shortcut, never the
 * only way to reach a neighbour. */
function CitationDiagram({
  paperKey,
  currentTitle,
  incoming,
  outgoing,
  onOpenPaper,
}: {
  paperKey: string;
  currentTitle?: string | null;
  incoming: CitationLink[];
  outgoing: CitationLink[];
  onOpenPaper?: Props["onOpenPaper"];
}) {
  const left = incoming.slice(0, 3);
  const right = outgoing.slice(0, 3);
  const rows = Math.max(1, left.length, right.length);
  const height = 44 + rows * 36;
  const centreY = height / 2;
  const centreLabel = shortLabel({ key: paperKey, title: currentTitle ?? paperKey, external: false });
  const node = (link: CitationLink, x: number, y: number, side: "in" | "out", idx: number) => {
    const label = shortLabel(link);
    const selectable = !link.external && Boolean(onOpenPaper);
    const cx = x;
    const cy = y;
    const arrowToCentre = side === "in";
    return (
      <g key={`${side}-${link.key}-${idx}`}>
        <line
          x1={arrowToCentre ? cx + 44 : 160 + 44}
          y1={cy}
          x2={arrowToCentre ? 160 - 44 : cx - 44}
          y2={centreY}
          stroke="currentColor"
          strokeWidth="1.5"
          markerEnd={`url(#cite-arrow-${side})`}
          opacity="0.65"
        />
        {selectable ? (
          <g
            role="button"
            tabIndex={0}
            aria-label={`Open ${link.title || link.key}`}
            className="cursor-pointer outline-none focus:opacity-80"
            onClick={() => onOpenPaper?.(link)}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onOpenPaper?.(link); }
            }}
          >
            <rect x={cx - 44} y={cy - 13} width="88" height="26" rx="13" fill="var(--color-primary)" opacity="0.14" stroke="currentColor" />
            <text x={cx} y={cy + 4} textAnchor="middle" fontSize="10" fill="currentColor">{label}</text>
          </g>
        ) : (
          <g>
            <rect x={cx - 44} y={cy - 13} width="88" height="26" rx="13" fill="none" stroke="currentColor" strokeDasharray="3 2" />
            <text x={cx} y={cy + 4} textAnchor="middle" fontSize="10" fill="currentColor">{label}</text>
          </g>
        )}
      </g>
    );
  };
  return (
    <div>
      <svg
        viewBox={`0 0 320 ${height}`}
        width="100%"
        role="img"
        aria-label={`Citation diagram: ${incoming.length} incoming, ${outgoing.length} outgoing`}
        className="max-w-full text-foreground"
      >
        <defs>
          <marker id="cite-arrow-in" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" fill="currentColor" />
          </marker>
          <marker id="cite-arrow-out" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" fill="currentColor" />
          </marker>
        </defs>
        {left.map((link, i) => node(link, 52, 30 + i * 36, "in", i))}
        {right.map((link, i) => node(link, 268, 30 + i * 36, "out", i))}
        <rect x={116} y={centreY - 14} width="88" height="28" rx="14" fill="var(--color-primary)" opacity="0.22" stroke="currentColor" strokeWidth="1.5" />
        <text x="160" y={centreY + 4} textAnchor="middle" fontSize="10" fontWeight="600" fill="currentColor">{centreLabel}</text>
      </svg>
      <p className="text-center text-[11px] text-muted-foreground">
        Left cites this paper · right is cited by this paper · arrows point to the cited paper
      </p>
    </div>
  );
}

function LinkRow({ link, onOpenPaper }: { link: CitationLink; onOpenPaper?: Props["onOpenPaper"] }) {
  const label = link.title || link.key;
  if (link.external || !onOpenPaper) {
    return (
      <li className="flex flex-wrap items-center gap-2 py-1 text-sm">
        <span className="min-w-0 flex-1 break-words">{label}</span>
        <Chip variant="outline">{link.external ? "External" : "Local"}</Chip>
      </li>
    );
  }
  return (
    <li className="py-1">
      <button
        type="button"
        className="block w-full text-left text-sm text-primary hover:underline"
        aria-label={`Open ${label}`}
        onClick={() => onOpenPaper(link)}
      >
        <span className="break-words">{label}</span>
        <span className="ml-2"><Chip variant="outline">Local</Chip></span>
      </button>
    </li>
  );
}

/**
 * Two-way local citation view: who cites this paper (incoming) and what
 * it cites (outgoing). Local neighbours open in place; external entries
 * are shown as text only and never fetched.
 */
export function CitationGraph({ paperKey, currentTitle, onOpenPaper }: Props) {
  const [incoming, setIncoming] = useState<CitationLink[]>([]);
  const [outgoing, setOutgoing] = useState<CitationLink[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    getPaperCitations(paperKey)
      .then((data) => {
        if (!alive) return;
        setIncoming(data.incoming ?? []);
        setOutgoing(data.outgoing ?? []);
      })
      .catch((exc: unknown) => {
        if (alive) setError(exc instanceof Error ? exc.message : String(exc));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [paperKey, reloadKey]);

  if (loading) return <LoadingLine>Loading citations…</LoadingLine>;

  return (
    <section aria-label="Citations" className="space-y-4">
      {error && (
        <div className="space-y-2">
          <Alert><span>Could not load citations. {error}</span></Alert>
          <Button variant="outline" size="sm" onClick={() => setReloadKey((v) => v + 1)}>
            Try again
          </Button>
        </div>
      )}
      {!error && (
        <>
          {(incoming.length > 0 || outgoing.length > 0) && (
            <CitationDiagram
              paperKey={paperKey}
              currentTitle={currentTitle}
              incoming={incoming}
              outgoing={outgoing}
              onOpenPaper={onOpenPaper}
            />
          )}
          <div>
            <h3 className="text-sm font-semibold">
              Cites this paper ({incoming.length})
            </h3>
            {currentTitle ? (
              <p className="mt-1 text-xs text-muted-foreground">{currentTitle}</p>
            ) : null}
            {incoming.length === 0 ? (
              <p className="mt-1 text-sm text-muted-foreground">No incoming citations in the local library.</p>
            ) : (
              <ul className="mt-1 list-none divide-y divide-border p-0">
                {incoming.map((link) => (
                  <LinkRow key={`in-${link.key}-${link.external}`} link={link} onOpenPaper={onOpenPaper} />
                ))}
              </ul>
            )}
          </div>
          <div>
            <h3 className="text-sm font-semibold">
              This paper cites ({outgoing.length})
            </h3>
            {outgoing.length === 0 ? (
              <p className="mt-1 text-sm text-muted-foreground">No outgoing citations in the local library.</p>
            ) : (
              <ul className="mt-1 list-none divide-y divide-border p-0">
                {outgoing.map((link) => (
                  <LinkRow key={`out-${link.key}-${link.external}`} link={link} onOpenPaper={onOpenPaper} />
                ))}
              </ul>
            )}
          </div>
        </>
      )}
    </section>
  );
}
