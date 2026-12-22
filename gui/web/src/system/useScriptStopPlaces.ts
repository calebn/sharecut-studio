import { type RefObject, useCallback, useEffect, useRef } from "react";
import { useTriggerLayoutEffect } from "../hooks/useTriggerEffect";
import { useResizeObserver } from "../ui/useResizeObserver";
import type { Measured, ScriptLive } from "./scriptLive";
import type { ScriptCaret, ScriptPiece } from "./scriptPieces";
import type { StopRects } from "./scriptSelection";

/** The lines a place occupies, measured into the body's own scrolling space so a scroll does not stale them. */
const fragmentsOf = (
  el: HTMLElement | undefined,
  dx: number,
  dy: number,
): StopRects | null => {
  if (!el) return null;
  const list = Array.from(el.getClientRects());
  const lines = list.length > 0 ? list : [el.getBoundingClientRect()];
  return lines.map((r) => ({
    top: r.top + dy,
    bottom: r.bottom + dy,
    left: r.left + dx,
    right: r.right + dx,
  }));
};

/** Where every stop sits, for the moves that need geometry. */
export function useScriptStopPlaces({
  bodyRef,
  registryRef,
  liveRef,
}: {
  bodyRef: RefObject<HTMLDivElement | null>;
  registryRef: RefObject<Map<number, HTMLElement>>;
  liveRef: RefObject<ScriptLive>;
}) {
  const layoutCache = useRef<Measured | null>(null);
  const measure = useCallback((): Measured => {
    if (layoutCache.current) return layoutCache.current;
    const body = bodyRef.current;
    const origin = body?.getBoundingClientRect();
    const dx = origin && body ? body.scrollLeft - origin.left : 0;
    const dy = origin && body ? body.scrollTop - origin.top : 0;
    const rects = liveRef.current.stops.map((stop) =>
      fragmentsOf(registryRef.current.get(stop.start), dx, dy),
    );
    layoutCache.current = rects;
    return rects;
  }, [bodyRef, registryRef, liveRef]);

  const stale = useCallback(() => {
    layoutCache.current = null;
  }, []);

  return { measure, stale };
}

/**
 * Drops the measured places when the layout changes. Its own hook so the pane
 * sets these observers up after its reading-position ones.
 */
export function useStalePlaces({
  bodyRef,
  headerInBody,
  stale,
  piecesByTurn,
  layout,
  carets,
  bodyShown,
}: {
  bodyRef: RefObject<HTMLDivElement | null>;
  headerInBody: () => Element | null | undefined;
  stale: () => void;
  piecesByTurn: readonly ScriptPiece[][];
  layout: "desktop" | "phone";
  carets: readonly ScriptCaret[];
  bodyShown: boolean;
}) {
  // Places are measured once per layout, not once per key or pointer move.
  useTriggerLayoutEffect(() => {
    stale();
  }, [piecesByTurn, layout, carets, bodyShown]);
  useResizeObserver([bodyRef, headerInBody], stale, bodyShown);
  useEffect(() => {
    document.fonts?.addEventListener("loadingdone", stale);
    return () => document.fonts?.removeEventListener("loadingdone", stale);
  }, [stale]);
}
