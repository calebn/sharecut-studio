import { type RefObject, useLayoutEffect, useRef } from "react";
import { lastPressedRect } from "../ui/pressedControl";
import { useResizeObserver } from "../ui/useResizeObserver";

const ROOM_DOCK = ".sys-room-view-dock";
const SHEET_SCROLL =
  ".bottom-sheet:not(.bottom-sheet--column, .bottom-sheet--panel-scroll) .sys-sheet-scroll, .sys-sheet-takeover > .command-palette-body, .sys-inspector--phone:not([data-dragging]) .sys-inspector-scroll";
const SHEET_CLEARANCE = "--toast-sheet-clearance";
const DIALOG_ROOM = "--toast-dialog-room";

/**
 * Phone chrome docked to the bottom edge. The toast sits above the highest of
 * these that is shown. The Edit dock and the Inspector include the grips
 * that rise above their edges. The Room dock also sets the resting floor
 * through `restTopWithDock`.
 */
const FLOOR_SELECTORS = [
  ".stage-frame-tabs",
  ".stage-frame-player",
  ".edit-dock",
  ".edit-dock .sys-actions-grip",
  '.edit-workspace[data-bar-form="dock"] > .sys-actions--dock',
  ".precision-jog",
  ".bottom-sheet:not(.bottom-sheet--column)",
  ".sys-inspector--phone .sys-inspector-grip",
] as const;

const PROTECT_SELECTORS = [
  ".sys-composer",
  ".sys-actions--pinned",
  ".clip-block.selected :is(.trim-handle, .fade-corner)",
  ".edit-timeline-col > .edit-corner",
  '.sys-inspector--card [data-row="refused"]',
  '.sys-inspector--card [data-row="error"]',
] as const;

/** Phone actions pinned on screen; the toast rests above one when that is clear. */
const PINNED_SELECTORS = [".dv-export:not([inert] *)"] as const;

/** Phone chrome docked to the top edge; the toast stays below it. */
const CEILING_SELECTORS = [".stage-frame--phone .stage-frame-header"] as const;

type VerticalSpan = Readonly<{ top: number; bottom: number }>;
type HorizontalSpan = Readonly<{ left: number; right: number }>;
type MeasuredRect = VerticalSpan & HorizontalSpan;

const TOUCH_FIXED_PX = 44;

/** When the floating toast covers the scrollport's lower edge, allow the
 * last row to scroll entirely above it. Where no touch row fits in that band,
 * adding scroll space cannot resolve the overlap. */
export function sheetToastClearancePx(
  scroll: MeasuredRect,
  toast: MeasuredRect,
  touchRowPx: number,
  gapPx: number,
): number {
  const clearBand = toast.top - scroll.top;
  const coversTail =
    scroll.left < toast.right &&
    scroll.right > toast.left &&
    toast.top < scroll.bottom &&
    toast.bottom >= scroll.bottom - Math.max(gapPx, TOUCH_FIXED_PX);
  return coversTail && clearBand >= touchRowPx + gapPx
    ? scroll.bottom - toast.top + gapPx
    : 0;
}

function shownSheetScroll(): HTMLElement | null {
  return (
    [...document.querySelectorAll<HTMLElement>(SHEET_SCROLL)]
      .reverse()
      .find((el) => {
        const rect = el.getBoundingClientRect();
        return (
          rect.width > 0 &&
          rect.height > 0 &&
          getComputedStyle(el).visibility === "visible"
        );
      }) ?? null
  );
}

function hostingDialog(region: HTMLElement): HTMLElement | null {
  const host = document.getElementById(region.dataset.modalActionOrigin ?? "");
  return host?.hasAttribute("data-hosts-toast")
    ? host.closest<HTMLElement>(".ui-dialog-root")
    : null;
}

/** Own only the temporary inset, not a scroll offset or the sheet's layout. */
function insetWriter(property: string) {
  let current: HTMLElement | null = null;
  return (target: HTMLElement | null, rem = 0): boolean => {
    let changed = false;
    if (target !== current) {
      if (current?.style.getPropertyValue(property)) {
        current.style.removeProperty(property);
        changed = true;
      }
      current = target;
    }
    if (!current) return changed;
    const value = rem > 0 ? `${rem}rem` : "";
    if (current.style.getPropertyValue(property) === value) return changed;
    if (value) current.style.setProperty(property, value);
    else current.style.removeProperty(property);
    return true;
  };
}

/** Movable-control spans already intersect the card horizontally. */
export type ToastDockInput = {
  viewportHeight: number;
  /** Bottom of the lowest top-docked control row (the frame header). */
  ceilingPx: number;
  /** Tops of the bottom-docked chrome that is shown (tab bar, Player, sheet). */
  floorTopsPx: readonly number[];
  /** Top of the chrome the toast rests above when no free band fits (tab bar on phone, Player elsewhere). */
  restTopPx: number;
  toastHeightPx: number;
  gapPx: number;
  /**
   * Vertical extent of the control just pressed (outside the toast), so the
   * toast that reports it does not cover it, e.g. "Move track down" in a full
   * sheet.
   */
  pressedPx?: { top: number; bottom: number } | null;
  /** Fields take priority over the ceiling and other controls when a clear position fits. */
  protectPx?: readonly { top: number; bottom: number }[];
  /** Pinned actions: the toast rests above one only if nothing else is covered there. */
  pinnedPx?: readonly VerticalSpan[];
};

/**
 * Where the toast's bottom edge goes, as a distance from the viewport
 * bottom. It docks just above the highest bottom chrome (an open sheet, the
 * Player, or the tab bar) when the band between that and the frame header
 * fits it, so it covers neither controls nor sheet fields. A
 * full-height sheet leaves no such band; the toast then sits above the rest
 * chrome, over the sheet's scrolling body, which the person can scroll past.
 * If that spot covers a pinned action, the toast rests above the action when
 * that covers nothing else listed here. If that spot covers the control just
 * pressed, the toast first slides down into the gap over the chrome. When the gap is too small, it
 * moves just above the control, or just below it when there is no room above;
 * the first spot that covers none of them wins. If no position fits, it keeps
 * the original resting position.
 */
export function toastDockBottomPx({
  viewportHeight,
  ceilingPx,
  floorTopsPx,
  restTopPx,
  toastHeightPx,
  gapPx,
  pressedPx,
  protectPx = [],
  pinnedPx = [],
}: ToastDockInput): number {
  const floor = Math.min(restTopPx, ...floorTopsPx);
  const fits = floor - ceilingPx >= toastHeightPx + 2 * gapPx;
  const dockBottom = fits ? floor : restTopPx;
  const spot = dockBottom - gapPx;
  const avoid = [...(pressedPx ? [pressedPx] : []), ...protectPx];
  const clearOf = (extent: { top: number; bottom: number }, bottom: number) =>
    extent.top >= bottom || extent.bottom <= bottom - toastHeightPx;
  const clear = (bottom: number) =>
    avoid.every((extent) => clearOf(extent, bottom));
  const clearsPinned = (bottom: number) =>
    pinnedPx.every((extent) => clearOf(extent, bottom));
  if (!clearsPinned(spot)) {
    const abovePinned = pinnedPx
      .map((extent) => extent.top - gapPx)
      .find(
        (bottom) =>
          bottom - toastHeightPx >= ceilingPx + gapPx &&
          clear(bottom) &&
          clearsPinned(bottom),
      );
    if (abovePinned !== undefined) return viewportHeight - abovePinned;
  }
  if (clear(spot)) {
    return viewportHeight - spot;
  }
  const slid = Math.max(
    ...avoid
      .filter((extent) => !clearOf(extent, spot))
      .map((extent) => extent.bottom + toastHeightPx),
  );
  if (slid < dockBottom && clear(slid)) return viewportHeight - slid;
  const above = avoid
    .map((extent) => extent.top - gapPx)
    .filter(
      (bottom) => bottom <= spot && bottom - toastHeightPx >= ceilingPx + gapPx,
    );
  const below = avoid
    .map((extent) => extent.bottom + gapPx + toastHeightPx)
    .filter(
      (bottom) =>
        bottom <= restTopPx - gapPx && bottom - toastHeightPx >= ceilingPx,
    );
  const moved = [...above, ...below].find(clear);
  if (moved !== undefined) return viewportHeight - moved;
  if (protectPx.length === 0) return viewportHeight - spot;
  // Protected fields win over the ceiling: go past it, keeping everything clear
  // if the viewport allows, else at least the protected fields.
  for (const keep of [avoid, protectPx]) {
    const clearOfKept = (bottom: number) =>
      keep.every((extent) => clearOf(extent, bottom));
    const past = [
      spot,
      ...keep.map((extent) => extent.top - gapPx),
      ...keep.map((extent) => extent.bottom + gapPx + toastHeightPx),
    ].find(
      (bottom) =>
        bottom - toastHeightPx >= 0 &&
        bottom <= viewportHeight &&
        clearOfKept(bottom),
    );
    if (past !== undefined) return viewportHeight - past;
  }
  return viewportHeight - spot;
}

function shownRects(selectors: readonly string[]): DOMRect[] {
  return selectors.flatMap((selector) =>
    Array.from(document.querySelectorAll<HTMLElement>(selector))
      .filter((el) => getComputedStyle(el).visibility === "visible")
      .map((el) => el.getBoundingClientRect())
      .filter((rect) => rect.height > 0 && rect.width > 0),
  );
}

/** The Room dock sits above the tab bar, so the toast never rests lower than its top. */
export function restTopWithDock(
  restTopPx: number,
  dockTopsPx: readonly number[],
): number {
  return Math.min(restTopPx, ...dockTopsPx);
}

/** A hidden chrome row leaves the viewport bottom. */
function restTop(chrome: HTMLElement): number {
  const rect = chrome.getBoundingClientRect();
  return rect.height > 0 ? rect.top : window.innerHeight;
}

function spansAcrossCard(
  rects: readonly MeasuredRect[],
  card: HorizontalSpan,
): VerticalSpan[] {
  return rects
    .filter((rect) => rect.left < card.right && rect.right > card.left)
    .map(({ top, bottom }) => ({ top, bottom }));
}

function visibleRects(selectors: readonly string[]): MeasuredRect[] {
  return selectors.flatMap((selector) =>
    Array.from(document.querySelectorAll<HTMLElement>(selector)).flatMap(
      (el) => {
        const rect = el.getBoundingClientRect();
        if (rect.height <= 0 || rect.width <= 0) return [];
        let { top, bottom, left, right } = rect;
        for (let a = el.parentElement; a; a = a.parentElement) {
          const style = getComputedStyle(a);
          const box = a.getBoundingClientRect();
          if (style.overflowX !== "visible") {
            left = Math.max(left, box.left);
            right = Math.min(right, box.right);
          }
          if (style.overflowY !== "visible") {
            top = Math.max(top, box.top);
            bottom = Math.min(bottom, box.bottom);
          }
        }
        return bottom > top && right > left
          ? [{ top, bottom, left, right }]
          : [];
      },
    ),
  );
}

/** Where the person just pressed a control (not Undo or Dismiss in a toast). */
function pressedExtent(): DOMRect | null {
  const rect = lastPressedRect();
  return rect && rect.height > 0 && rect.width > 0 ? rect : null;
}

const NOOP_SCHEDULE = () => {};

/** Keeps the region's --toast-dock-bottom (rem) on toastDockBottomPx, re-measuring when layout inputs change. */
export function useToastDock(
  regionRef: RefObject<HTMLElement | null>,
  active: boolean,
): void {
  const scheduleRef = useRef<() => void>(NOOP_SCHEDULE);
  useResizeObserver(
    [
      regionRef,
      () => {
        const region = regionRef.current;
        if (!region) return [];
        const phone = document.documentElement.dataset.shell === "phone";
        const rest =
          (phone ? document.querySelector(".stage-frame-tabs") : null) ??
          document.querySelector(".stage-frame-player");
        return [
          region.firstElementChild,
          rest,
          document.querySelector(".bottom-sheet:not(.bottom-sheet--column)"),
          document.querySelector(".sys-inspector--phone"),
        ].filter((el): el is Element => el instanceof Element);
      },
    ],
    () => scheduleRef.current(),
    active,
  );
  useLayoutEffect(() => {
    const region = regionRef.current;
    if (!active || !region) return;
    let frame = 0;
    let disposed = false;
    const writeSheetClearance = insetWriter(SHEET_CLEARANCE);
    const writeDialogRoom = insetWriter(DIALOG_ROOM);
    const measure = (): boolean => {
      const phone = document.documentElement.dataset.shell === "phone";
      // A phone guest has no tab bar: the Player is the chrome at the bottom.
      const rest =
        (phone ? document.querySelector(".stage-frame-tabs") : null) ??
        document.querySelector(".stage-frame-player");
      const card = region.firstElementChild;
      const dialog = card ? hostingDialog(region) : null;
      const rootStyle = getComputedStyle(document.documentElement);
      const rootPx = Number.parseFloat(rootStyle.fontSize) || 16;
      // The same gap the CSS placement uses: var(--space-3), in rem.
      const gapRem =
        Number.parseFloat(rootStyle.getPropertyValue("--space-3")) || 0.5;
      const reserveDialogRoom = (): boolean =>
        writeDialogRoom(
          dialog,
          (window.innerHeight - region.getBoundingClientRect().top) / rootPx +
            gapRem,
        );
      if (!(rest instanceof HTMLElement) || !card) {
        let changed = false;
        if (region.style.getPropertyValue("--toast-dock-bottom")) {
          region.style.removeProperty("--toast-dock-bottom");
          changed = true;
        }
        changed = writeSheetClearance(null) || changed;
        changed = reserveDialogRoom() || changed;
        return changed;
      }
      const cardRect = card.getBoundingClientRect();
      const pressed = phone ? pressedExtent() : null;
      const dockTops = phone
        ? shownRects([ROOM_DOCK]).map((rect) => rect.top)
        : [];
      const phoneOnly = phone
        ? {
            ceilingPx: Math.max(
              0,
              ...shownRects(CEILING_SELECTORS).map((rect) => rect.bottom),
            ),
            floorTopsPx: shownRects(FLOOR_SELECTORS).map((rect) => rect.top),
            pressedPx:
              spansAcrossCard(pressed ? [pressed] : [], cardRect)[0] ?? null,
            pinnedPx: spansAcrossCard(visibleRects(PINNED_SELECTORS), cardRect),
          }
        : { ceilingPx: 0, floorTopsPx: [], pressedPx: null };
      const reachableProtected = dialog ? [] : PROTECT_SELECTORS;
      const bottomPx = toastDockBottomPx({
        viewportHeight: window.innerHeight,
        restTopPx: restTopWithDock(restTop(rest), dockTops),
        toastHeightPx: cardRect.height,
        gapPx: gapRem * rootPx,
        ...phoneOnly,
        protectPx: spansAcrossCard(visibleRects(reachableProtected), cardRect),
      });
      const value = `${bottomPx / rootPx}rem`;
      let changed = false;
      if (region.style.getPropertyValue("--toast-dock-bottom") !== value) {
        region.style.setProperty("--toast-dock-bottom", value);
        changed = true;
      }
      const scroll =
        phone && !region.closest("[inert]") ? shownSheetScroll() : null;
      const toastBottom = window.innerHeight - bottomPx;
      const clearance = scroll
        ? sheetToastClearancePx(
            scroll.getBoundingClientRect(),
            {
              left: cardRect.left,
              right: cardRect.right,
              top: toastBottom - cardRect.height,
              bottom: toastBottom,
            },
            (Number.parseFloat(rootStyle.getPropertyValue("--touch-min")) ||
              2.75) * rootPx,
            gapRem * rootPx,
          )
        : 0;
      changed = writeSheetClearance(scroll, clearance / rootPx) || changed;
      changed = reserveDialogRoom() || changed;
      return changed;
    };
    const runPass = () => {
      const changed = measure();
      mo?.takeRecords();
      if (changed) schedule();
    };
    const schedule = () => {
      if (disposed || frame !== 0) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        if (!disposed) runPass();
      });
    };
    const mo =
      typeof MutationObserver === "function"
        ? new MutationObserver(() => schedule())
        : null;
    mo?.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: [
        "class",
        "style",
        "hidden",
        "inert",
        "open",
        "data-row",
        "data-detent",
        "data-dragging",
        "data-bar-form",
        "data-drawer-motion",
        "data-detent-motion",
        "data-hosts-toast",
        "data-modal-action-origin",
      ],
    });
    mo?.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-shell", "style", "class", "data-theme"],
    });
    const vv = window.visualViewport;
    window.addEventListener("resize", schedule, { passive: true });
    window.addEventListener("scroll", schedule, {
      capture: true,
      passive: true,
    });
    vv?.addEventListener("resize", schedule, { passive: true });
    document.addEventListener("transitionrun", schedule, { passive: true });
    document.addEventListener("transitionend", schedule, { passive: true });
    document.addEventListener("transitioncancel", schedule, { passive: true });
    document.addEventListener("animationend", schedule, { passive: true });
    document.addEventListener("animationcancel", schedule, { passive: true });
    document.addEventListener("focusin", schedule, { passive: true });
    window.addEventListener("click", schedule, { passive: true });
    scheduleRef.current = schedule;
    runPass();
    return () => {
      disposed = true;
      scheduleRef.current = NOOP_SCHEDULE;
      if (frame !== 0) window.cancelAnimationFrame(frame);
      mo?.disconnect();
      window.removeEventListener("resize", schedule);
      window.removeEventListener("scroll", schedule, true);
      vv?.removeEventListener("resize", schedule);
      document.removeEventListener("transitionrun", schedule);
      document.removeEventListener("transitionend", schedule);
      document.removeEventListener("transitioncancel", schedule);
      document.removeEventListener("animationend", schedule);
      document.removeEventListener("animationcancel", schedule);
      document.removeEventListener("focusin", schedule);
      window.removeEventListener("click", schedule);
      region.style.removeProperty("--toast-dock-bottom");
      writeSheetClearance(null);
      writeDialogRoom(null);
    };
  }, [regionRef, active]);
}
