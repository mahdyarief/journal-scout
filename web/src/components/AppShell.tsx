/*
 * App shell: collapsible left rail on desktop, off-canvas drawer below md.
 */
import { useEffect, useState } from "react";
import { Link, Outlet, useRouterState } from "@tanstack/react-router";
import { cn, Button, Modal } from "./ui";
import {
  GraphIcon,
  ActivityIcon,
  HistoryIcon,
  ImportsIcon,
  LandscapeIcon,
  LibraryIcon,
  MetricsIcon,
  PanelToggleIcon,
  PdfIcon,
  SearchIcon,
  DocsIcon,
} from "./icons";
import { useLibraryCapabilities } from "./library/useLibraryCapabilities";

const NAV = [
  { to: "/", label: "Search", Icon: SearchIcon },
  { to: "/landscape", label: "Landscape", Icon: LandscapeIcon },
  { to: "/graph", label: "Citation graph", Icon: GraphIcon },
  { to: "/metrics", label: "Metrics", Icon: MetricsIcon },
  { to: "/pdf", label: "PDF download", Icon: PdfIcon },
  { to: "/history", label: "History", Icon: HistoryIcon },
  { to: "/docs", label: "Docs", Icon: DocsIcon },
] as const;

const LIBRARY_NAV = [
  { to: "/library", label: "My Library", Icon: LibraryIcon },
  { to: "/library/imports", label: "Imports", Icon: ImportsIcon },
  { to: "/library/activity", label: "Activity", Icon: ActivityIcon },
] as const;

const COLLAPSE_KEY = "josc.sidebar.collapsed";

const NAV_ITEM_CLASS =
  "btn flex h-11 justify-start shrink-0 items-center gap-3 rounded-lg text-sm no-underline transition-colors";

const NAV_ACTIVE = "bg-primary text-white font-semibold hover:bg-primary hover:text-white";
const NAV_IDLE = "text-slate-300 hover:bg-white/10 hover:text-slate-100";

function BrandMark() {
  return (
    <span className="flex h-9 w-9 shrink-0 items-center justify-center gap-0.5 rounded-lg bg-primary text-white">
      <span className="mt-1 h-4 w-1 rounded-sm bg-current" />
      <span className="h-4 w-1 rounded-sm bg-current" />
      <span className="mb-1 h-4 w-1 rounded-sm bg-current" />
    </span>
  );
}

type NavIcon = (props: { className?: string }) => React.ReactNode;

function NavLink({
  to,
  label,
  Icon,
  collapsed,
  onNavigate,
}: {
  to: string;
  label: string;
  Icon: NavIcon;
  collapsed: boolean;
  onNavigate?: () => void;
}) {
  return (
    <Link
      data-variant="ghost"
      to={to as never}
      onClick={onNavigate}
      title={collapsed ? label : undefined}
      aria-label={collapsed ? label : undefined}
      activeProps={{ className: NAV_ACTIVE }}
      inactiveProps={{ className: NAV_IDLE }}
      className={cn(NAV_ITEM_CLASS, collapsed ? "justify-center px-0" : "px-2.5")}
    >
      <Icon className="h-4 w-4 shrink-0" />
      {!collapsed && <span className="truncate">{label}</span>}
    </Link>
  );
}

function SidebarBody({
  collapsed,
  onNavigate,
  onToggle,
  libraryEnabled,
}: {
  collapsed: boolean;
  onNavigate?: () => void;
  onToggle?: () => void;
  libraryEnabled: boolean;
}) {
  return (
    <>
      <div
        className={cn(
          "flex h-20 shrink-0 items-center gap-2.5 border-b border-slate-800",
          collapsed ? "justify-center px-0" : "px-3",
        )}
      >
        <Link
          to="/"
          search={{}}
          onClick={onNavigate}
          className="flex items-center gap-2.5 no-underline"
          aria-label="Journal Scout home"
        >
          <BrandMark />
          {!collapsed && (
            <span className="truncate text-lg font-semibold tracking-tight text-white">
              Journal Scout
            </span>
          )}
        </Link>
      </div>

      {!collapsed && (
        <span className="px-6 pt-6 text-xs font-semibold tracking-wider text-slate-300">WORKSPACE</span>
      )}
      <nav
        aria-label="Main"
        className={cn(
          "scroll-thin flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto py-4",
          collapsed ? "px-2" : "px-3",
        )}
      >
        {NAV.map((item) => (
          <NavLink key={item.to} {...item} collapsed={collapsed} onNavigate={onNavigate} />
        ))}
        {/* Private items appear only after capabilities confirm the feature is on. */}
        {libraryEnabled &&
          LIBRARY_NAV.map((item) => (
            <NavLink key={item.to} {...item} collapsed={collapsed} onNavigate={onNavigate} />
          ))}
      </nav>

      {onToggle && (
        <div
          className={cn(
            "flex h-12 shrink-0 items-center border-t border-slate-800",
            collapsed ? "justify-center px-0" : "justify-end px-2.5",
          )}
        >
          <Button
            variant="ghost"
            size="sm"
            onClick={onToggle}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            aria-expanded={!collapsed}
            title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            className={cn(
              "h-8 gap-2 text-xs text-slate-300 hover:bg-white/10 hover:text-white aria-expanded:bg-transparent aria-expanded:text-slate-300",
              collapsed ? "w-8" : "px-2",
            )}
          >
            <PanelToggleIcon className="h-4 w-4 shrink-0" />
            {!collapsed && <span>Collapse</span>}
          </Button>
        </div>
      )}
    </>
  );
}

export function AppShell() {
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(COLLAPSE_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [drawerOpen, setDrawerOpen] = useState(false);
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  const { state: capabilities } = useLibraryCapabilities();
  const libraryEnabled = capabilities.phase === "ready" && capabilities.capabilities.enabled;

  useEffect(() => {
    try {
      localStorage.setItem(COLLAPSE_KEY, collapsed ? "1" : "0");
    } catch {
      // Storage can be unavailable in private mode; the rail still toggles for the session.
    }
  }, [collapsed]);

  useEffect(() => {
    setDrawerOpen(false);
  }, [pathname]);

  useEffect(() => {
    const desktop = window.matchMedia("(min-width: 48rem)");
    const closeOnDesktop = () => {
      if (desktop.matches) setDrawerOpen(false);
    };
    desktop.addEventListener("change", closeOnDesktop);
    return () => desktop.removeEventListener("change", closeOnDesktop);
  }, []);

  return (
    <div className="flex min-h-dvh bg-canvas">
      <aside
        aria-label="Primary"
        className={cn(
          "sticky top-0 hidden h-dvh shrink-0 flex-col border-r border-slate-800 bg-rail md:flex",
          collapsed ? "w-16" : "w-[212px]",
        )}
      >
        <SidebarBody
          collapsed={collapsed}
          libraryEnabled={libraryEnabled}
          onToggle={() => setCollapsed((v) => !v)}
        />
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-border bg-canvas/95 px-4 backdrop-blur-sm md:hidden">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setDrawerOpen(true)}
            aria-label="Open navigation"
            aria-controls="mobile-nav"
            aria-expanded={drawerOpen}
            className="flex h-8 w-8 items-center justify-center rounded-md text-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <PanelToggleIcon className="h-5 w-5" />
          </Button>
          <Link to="/" search={{}} className="flex items-center gap-2 no-underline">
            <BrandMark />
            <span className="text-[13px] font-semibold tracking-tight text-foreground">
              Journal Scout
            </span>
          </Link>
        </header>

        <main className="mx-auto w-full max-w-[1440px] flex-1 px-4 pb-10 pt-5 sm:px-6 lg:px-8">
          <Outlet />
        </main>

        <footer className="border-t border-border">
          <div className="mx-auto w-full max-w-[1440px] px-4 py-4 text-xs text-muted-foreground sm:px-6 lg:px-8">
            Powered by journal-scout. Scopus, OpenAlex, Crossref, arXiv, PubMed, Consensus.
          </div>
        </footer>
      </div>

      {drawerOpen && (
        <Modal
          id="mobile-nav"
          side="left"
          aria-label="Navigation"
          onDismiss={() => setDrawerOpen(false)}
        >
          <div className="flex w-[248px] flex-col gap-0 bg-rail">
            <Button
              variant="ghost"
              size="icon"
              aria-label="Close navigation"
              className="absolute right-1 top-1 text-white hover:bg-white/10 hover:text-white"
              onClick={() => setDrawerOpen(false)}
            >
              <PanelToggleIcon className="size-4" />
            </Button>
            <SidebarBody
              collapsed={false}
              libraryEnabled={libraryEnabled}
              onNavigate={() => setDrawerOpen(false)}
            />
          </div>
        </Modal>
      )}
    </div>
  );
}
