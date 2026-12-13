import { useCallback, useEffect, useState } from "react";
import {
  getCapabilities,
  resetCapabilitiesCache,
  type LibraryCapabilities,
} from "../../lib/libraryCatalog";

export type CapabilitiesState =
  | { phase: "loading" }
  | { phase: "error"; message: string }
  | { phase: "ready"; capabilities: LibraryCapabilities };

/**
 * Fail-closed gate state. Callers must not render private content until
 * phase is "ready" and capabilities.enabled is true.
 */
export function useLibraryCapabilities(): {
  state: CapabilitiesState;
  retry: () => void;
} {
  const [state, setState] = useState<CapabilitiesState>({ phase: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    setState({ phase: "loading" });
    getCapabilities(controller.signal)
      .then((capabilities) => {
        if (!cancelled) setState({ phase: "ready", capabilities });
      })
      .catch((exc: unknown) => {
        if (cancelled || controller.signal.aborted) return;
        setState({
          phase: "error",
          message: exc instanceof Error ? exc.message : String(exc),
        });
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [attempt]);

  const retry = useCallback(() => {
    resetCapabilitiesCache();
    setAttempt((value) => value + 1);
  }, []);

  return { state, retry };
}
