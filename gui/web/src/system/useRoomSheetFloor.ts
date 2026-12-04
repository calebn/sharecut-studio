import {
  type RefObject,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
} from "react";
import { useResizeObserver } from "../ui/useResizeObserver";

const MODE = "data-room-sheet";
/** The shortest slot measured to keep the sheet's header off the dock; below it the usual slot stands. */
const SHEET_MIN_REM = 4;
/** Embedded host scroll offset beyond which the live room is scrolled away and the fixed sheet suspends. */
const HOST_SCROLL_THRESHOLD_PX = 4;

/**
 * The pan `useViewportPan` published and `layout.css` applies to the frame;
 * touch only, like the CSS.
 */
function panTop(root: HTMLElement): number {
  if (!root.hasAttribute("data-viewport-pan")) return 0;
  if (!window.matchMedia?.("(pointer: coarse)")?.matches) return 0;
  return (
    Number.parseFloat(root.style.getPropertyValue("--viewport-pan-top")) || 0
  );
}

/**
 * Insets are measured against the layout viewport, which is what the fixed
 * sheet root is positioned in, so they hold on a page with no stage frame.
 * The bottom inset is for a dock row, the end inset for the landscape guest's
 * dock column. An embedded host's column also publishes the column's foot as
 * the floor, because that room has no Player under it for the sheet to clear,
 * and the room header's foot as the top. The sheet keeps its usual slot, and
 * may cover End room, when the slot under the header is shorter than the 4 rem
 * floor in the live text size (the top is then not published).
 * That top is relative to the stage frame (the foot minus the Safari pan, if
 * any): the sheet's CSS adds `--viewport-pan-top` back.
 */
export function useRoomSheetFloor(
  roomRef: RefObject<HTMLElement | null>,
  open: boolean,
  embedded = false,
): void {
  const getDock = () =>
    roomRef.current?.querySelector<HTMLElement>(".sys-room-view-dock") ?? null;

  const getHeader = () =>
    roomRef.current?.querySelector<HTMLElement>(".sys-room-view-header") ??
    null;

  const clear = (root: HTMLElement) => {
    root.style.removeProperty("--room-sheet-bottom");
    root.style.removeProperty("--room-sheet-end");
    root.style.removeProperty("--room-sheet-floor");
    root.style.removeProperty("--room-sheet-top");
    root.removeAttribute(MODE);
  };

  const measure = () => {
    const root = document.documentElement;
    const host = embedded
      ? (roomRef.current?.closest<HTMLElement>(".stage-host") ?? null)
      : null;
    if (!open || (host && host.scrollTop > HOST_SCROLL_THRESHOLD_PX)) {
      clear(root);
      return;
    }
    const dock = getDock();
    const rect = dock?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) {
      clear(root);
      return;
    }
    const { clientWidth, clientHeight } = root;
    // An embedded host's sheet starts under the room's own header, at every
    // detent, so End room stays a tap away; a slot under SHEET_MIN_REM keeps
    // the usual one.
    const header = embedded ? getHeader()?.getBoundingClientRect() : null;
    const foot = rect.width > clientWidth / 2 ? rect.top : rect.bottom;
    const minimum =
      SHEET_MIN_REM *
      (Number.parseFloat(getComputedStyle(root).fontSize) || 16);
    if (header && header.height > 0 && foot - header.bottom >= minimum) {
      // Frame-relative: bottom-sheet.css adds the live pan back, so a pan that
      // moves later needs no remeasure and is never counted twice.
      root.style.setProperty(
        "--room-sheet-top",
        `${Math.max(0, header.bottom - panTop(root))}px`,
      );
    } else {
      root.style.removeProperty("--room-sheet-top");
    }
    if (rect.width > clientWidth / 2) {
      root.style.setProperty(
        "--room-sheet-bottom",
        `${Math.max(0, clientHeight - rect.top)}px`,
      );
      root.style.removeProperty("--room-sheet-end");
      root.style.removeProperty("--room-sheet-floor");
      root.setAttribute(MODE, "bottom");
      return;
    }
    const rtl = getComputedStyle(root).direction === "rtl";
    root.style.setProperty(
      "--room-sheet-end",
      `${Math.max(0, rtl ? rect.right : clientWidth - rect.left)}px`,
    );
    root.style.removeProperty("--room-sheet-bottom");
    if (embedded) {
      root.style.setProperty(
        "--room-sheet-floor",
        `${Math.max(0, clientHeight - rect.bottom)}px`,
      );
    } else {
      root.style.removeProperty("--room-sheet-floor");
    }
    root.setAttribute(MODE, "end");
  };

  useResizeObserver([roomRef, getDock, getHeader], measure, open);

  useLayoutEffect(() => {
    measure();
  });

  const remeasure = useEffectEvent(measure);
  useEffect(() => {
    if (!open && !embedded) return;
    const viewport = window.visualViewport;
    const host = embedded
      ? (roomRef.current?.closest<HTMLElement>(".stage-host") ?? null)
      : null;
    window.addEventListener("resize", remeasure);
    viewport?.addEventListener("resize", remeasure);
    host?.addEventListener("scroll", remeasure, { passive: true });
    return () => {
      window.removeEventListener("resize", remeasure);
      viewport?.removeEventListener("resize", remeasure);
      host?.removeEventListener("scroll", remeasure);
    };
  }, [open, embedded, roomRef]);

  useLayoutEffect(() => () => clear(document.documentElement), []);
}
