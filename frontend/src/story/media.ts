import { useSyncExternalStore } from "react";

/** Follows a media query. Without matchMedia the given fallback stands. */
function useMedia(query: string, fallback: boolean): boolean {
  return useSyncExternalStore(
    (changed) => {
      const list = window.matchMedia?.(query);
      list?.addEventListener("change", changed);
      return () => list?.removeEventListener("change", changed);
    },
    () => window.matchMedia?.(query).matches ?? fallback,
  );
}

/** The same width as in story.css. */
export const useNarrow = () => useMedia("(max-width: 860px)", false);
export const useStill = () => useMedia("(prefers-reduced-motion: reduce)", true);
