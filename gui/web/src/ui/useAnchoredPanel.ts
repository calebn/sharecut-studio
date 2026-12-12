import { type RefObject, useLayoutEffect } from "react";
import { useStableCallback } from "../utils/useStableCallback";
import {
  type AnchoredPlacement,
  type AnchorRect,
  areaRects,
  inlineSizeCaps,
  type PanelPlacer,
  placeAnchored,
  placeAnchoredExcluding,
  visualViewportBox,
} from "./anchoredPlacement";
import { useResizeObserver } from "./useResizeObserver";
import { useStyleObserver } from "./useStyleObserver";

export type AnchorExclusion = {
  elements: () => readonly (Element | null | undefined)[];
  withinRef: RefObject<HTMLElement | null>;
};

/** Where an anchored `Dialog` sits: beside `ref`, clear of `avoidRef`. */
export type DialogAnchor = {
  /**
   * Why this dialog stays a panel beside its subject instead of becoming a
   * sheet on phone and tablet. Written at the call site; `dialogSheet.test.ts`
   * fails an anchor without one.
   */
  reason: string;
  /** The element the dialog is about, which stays visible and unobscured. */
  ref: RefObject<HTMLElement | null>;
  /** Chrome the panel must not cover (a bottom bar or rail). */
  avoidRef?: RefObject<HTMLElement | null>;
  exclusion?: AnchorExclusion;
  /** A value that moves the anchor without a scroll or resize, such as the seam time. */
  moves?: unknown;
  /** The side tried first; below unless the subject asks to be covered less from above, or beside it at its inline end. */
  prefer?: "below" | "above" | "inline-end";
  /** Which edge of `ref` the panel lines up with; centered when left out. */
  align?: "start" | "center" | "end";
  clearTop?: () => number;
  /** The viewport x the panel must stay right of, as `clearTop` is the y it stays below. */
  clearStart?: () => number;
  /**
   * Where to place against instead of `ref`'s own rect: the visible part of a
   * partly scrolled anchor, or the edge point a pinned one sits nearest. Null
   * falls back to the rect of `ref`.
   */
  rect?: () => AnchorRect | null;
  placer?: PanelPlacer | null;
};

/**
 * Keeps `panelRef` fixed beside `anchor` while `enabled`: on mount, when the
 * window resizes or anything scrolls, when the panel or the avoided chrome
 * resizes (a mode change adds a row), and when `anchor.moves` changes.
 */
export function useAnchoredPanel(
  panelRef: RefObject<HTMLElement | null>,
  anchor: DialogAnchor | undefined,
  enabled: boolean,
): void {
  const anchorRef = anchor?.ref;
  const avoidRef = anchor?.avoidRef;
  const exclusion = anchor?.exclusion;
  const withinRef = anchor?.exclusion?.withinRef;
  const moves = anchor?.moves;
  const prefer = anchor?.prefer;
  const align = anchor?.align ?? "center";
  const clearTop = anchor?.clearTop;
  const clearStart = anchor?.clearStart;
  const rectOf = anchor?.rect;
  const placer = anchor?.placer;
  const active = enabled && anchorRef != null;

  const place = useStableCallback(() => {
    const anchorEl = anchorRef?.current;
    const panel = panelRef.current;
    if (!anchorEl || !panel) {
      return;
    }
    const rootPx =
      Number.parseFloat(
        getComputedStyle(panel.ownerDocument.documentElement).fontSize,
      ) || 16;
    const scrollTop = panel.scrollTop;
    panel.style.maxHeight = "";
    panel.style.maxWidth = "";
    panel.style.minWidth = "";
    const anchorRect = rectOf?.() ?? anchorEl.getBoundingClientRect();
    const size = { width: panel.offsetWidth, height: panel.offsetHeight };
    const options = {
      margin: 0.5 * rootPx,
      gap: 0.5 * rootPx,
      align,
      prefer,
      rtl:
        prefer === "inline-end" &&
        getComputedStyle(anchorEl).direction === "rtl",
      clearTop: clearTop?.(),
    } as const;
    const excluded = areaRects(exclusion?.elements() ?? []);
    const withinEl = withinRef?.current;
    const viewport = visualViewportBox(avoidRef?.current ?? null);
    const startX = clearStart?.() ?? 0;
    if (startX > viewport.left) {
      viewport.width = Math.max(0, viewport.width - (startX - viewport.left));
      viewport.left = startX;
    }
    const placed: AnchoredPlacement =
      placer?.({
        element: panel,
        panel: size,
        viewport,
        margin: options.margin,
        gap: options.gap,
      }) ??
      (excluded.length > 0 && withinEl
        ? placeAnchoredExcluding(
            anchorRect,
            size,
            viewport,
            excluded,
            withinEl.getBoundingClientRect(),
            options,
          )
        : placeAnchored(anchorRect, size, viewport, options));
    panel.style.left = `${placed.left}px`;
    panel.style.top = `${placed.top}px`;
    panel.style.visibility = placed.covered ? "hidden" : "";
    const caps = inlineSizeCaps(placed, size);
    if (caps) {
      panel.style.maxHeight = `${caps.maxHeight}px`;
      panel.style.maxWidth = `${caps.maxWidth}px`;
      panel.style.minWidth = `min(15rem, ${caps.maxWidth}px)`;
      panel.scrollTop = scrollTop;
    }
    if (prefer === "inline-end") panel.dataset.side = placed.side;
  });

  useLayoutEffect(() => {
    if (!active) {
      return;
    }
    place();
    window.addEventListener("resize", place);
    const onScroll = (event: Event) => {
      const target = event.target;
      if (target instanceof Node && panelRef.current?.contains(target)) return;
      place();
    };
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [active, moves, place, withinRef, panelRef]);
  useResizeObserver(panelRef, place, active);
  useResizeObserver(avoidRef, place, active);
  useResizeObserver(
    () => exclusion?.elements().filter((el) => el != null),
    place,
    active,
  );
  useResizeObserver(withinRef, place, active);
  useStyleObserver(
    () => withinRef?.current,
    () => exclusion?.elements() ?? [],
    place,
    active && exclusion !== undefined,
  );
}
