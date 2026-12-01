import {
  type RefObject,
  useEffect,
  useEffectEvent,
  useLayoutEffect,
} from "react";
import { useResizeObserver } from "../ui/useResizeObserver";

const MODE = "data-room-sheet";
/** The least a sheet may be left with under the room header. */
const SHEET_MIN_REM = 7;

/**
 * Insets are measured against the layout viewport, which is what the fixed
 * sheet root is positioned in, so they hold on a page with no stage frame.
 * The bottom inset is for a dock row, the end inset for the landscape guest's
 * dock column. An embedded host's column also publishes the column's foot as
 * the floor, because that room has no Player under it for the sheet to clear,
 * and the room header's foot as the top, so the sheet never covers End room.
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
    const dock = open ? getDock() : null;
    const rect = dock?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) {
      clear(root);
      return;
    }
    const { clientWidth, clientHeight } = root;
    // An embedded host's sheet starts under the room's own header, at every
    // detent, so End room stays a tap away; at large text, where that would
    // leave the sheet less than SHEET_MIN_REM tall, it keeps its usual slot.
    const header = embedded ? getHeader()?.getBoundingClientRect() : null;
    const foot = rect.width > clientWidth / 2 ? rect.top : rect.bottom;
    const minimum =
      SHEET_MIN_REM *
      (Number.parseFloat(getComputedStyle(root).fontSize) || 16);
    if (header && header.height > 0 && foot - header.bottom >= minimum) {
      root.style.setProperty(
        "--room-sheet-top",
        `${Math.max(0, header.bottom)}px`,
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
    if (!open) return;
    const viewport = window.visualViewport;
    window.addEventListener("resize", remeasure);
    viewport?.addEventListener("resize", remeasure);
    return () => {
      window.removeEventListener("resize", remeasure);
      viewport?.removeEventListener("resize", remeasure);
    };
  }, [open]);

  useLayoutEffect(() => () => clear(document.documentElement), []);
}
