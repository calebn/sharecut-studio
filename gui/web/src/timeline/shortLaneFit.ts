import { type RefObject, useEffect, useLayoutEffect, useRef } from "react";
import { isTypingTarget } from "../keymap/typing";
import { isFrameFolded } from "../stage/frame/useShortFrame";
import { useDawStore } from "../state/dawStore";
import { LARGE_TEXT_ROOT_PX } from "../ui/crampedScreen";
import { rootFontPx } from "../ui/rootFont";
import { useResizeObserver } from "../ui/useResizeObserver";
import { scriptColumnShown } from "../utils/editArrangement";
import type { LaneHeightMode } from "../utils/laneHeightPref";
import { FIT_GUTTER, RULER_HEIGHT } from "../utils/layout";
import {
  type LaneFit,
  resolveLaneHeight,
  shrunkShortLane,
} from "./timelineMetrics";

const TOUCH_TARGET_PX = 44;
const HEADER_BORDER_PX = 1;
const TRIMMED_HEADER_PX = TOUCH_TARGET_PX + HEADER_BORDER_PX;
const TRIM_ATTRIBUTE = "data-lanes-trim";

const STACKED = ".edit-workspace--stacked";
const SCRIPT_LINE_REM = 2.25;

function endColumnAtLanes(column: HTMLElement | null, px: number | null): void {
  if (column) column.style.maxBlockSize = px === null ? "" : `${px}px`;
}

function lanesOnlyColumnPx(
  scroller: HTMLElement,
  stacked: HTMLElement,
  lanesPx: number,
): number | null {
  const column = scroller.closest<HTMLElement>(".edit-timeline-col");
  const firstLane = scroller.querySelector(".lane-row");
  const addRow = scroller.querySelector<HTMLElement>(".plus-menu");
  if (
    !isFrameFolded() ||
    !column ||
    !firstLane ||
    !addRow ||
    stacked.matches(
      ".edit-workspace--script-hidden, .edit-workspace--script-focus",
    )
  ) {
    return null;
  }
  const columnPx = Math.ceil(
    firstLane.getBoundingClientRect().top -
      column.getBoundingClientRect().top +
      scroller.scrollTop +
      lanesPx,
  );
  const linePx = TOUCH_TARGET_PX + SCRIPT_LINE_REM * rootFontPx();
  const scriptPx = stacked.clientHeight - columnPx;
  return scriptPx >= linePx && scriptPx - addRow.offsetHeight < linePx
    ? columnPx
    : null;
}

export function clearShortLanes(scroller: HTMLElement | null): void {
  endColumnAtLanes(
    scroller?.closest<HTMLElement>(".edit-timeline-col") ?? null,
    null,
  );
  scroller?.closest(".stage-frame")?.removeAttribute(TRIM_ATTRIBUTE);
  useDawStore.getState().setScriptYields(false);
}

/**
 * The height the lanes could have. Under the Script (stacked) that is the whole
 * workspace, whatever the content-sized column has now (hidden in Script focus
 * too); null when the Script must stay: an unfolded frame, or a field being
 * typed in under visible lanes (a software keyboard shrinks the frame).
 * The margin the docked selection bar holds under the stage body counts as
 * room: the bar goes with the Script, so it must not decide whether it yields.
 */
function laneSpacePx(
  scroller: HTMLElement,
  stacked: HTMLElement | null,
): number | null {
  if (!stacked) return scroller.clientHeight;
  const column = scroller.closest(".edit-timeline-col");
  const typing = document.activeElement;
  if (
    !isFrameFolded() ||
    (!column?.closest("[hidden]") &&
      isTypingTarget(typing) &&
      typing?.closest(".edit-script"))
  ) {
    return null;
  }
  const above =
    scroller.getBoundingClientRect().top -
    (column?.getBoundingClientRect().top ?? 0);
  const body = stacked.closest<HTMLElement>(".stage-frame-body");
  const dockRoom = Number.parseFloat(body?.style.marginBlockEnd ?? "") || 0;
  return stacked.clientHeight + dockRoom - above;
}

function scriptShownPx(stacked: HTMLElement, roomPx: number): number {
  const mounted = stacked.querySelector(".edit-script");
  const script = mounted ?? document.createElement("div");
  if (!mounted) {
    script.className = "edit-script";
    stacked.append(script);
  }
  const min = Number.parseFloat(getComputedStyle(script).minBlockSize);
  if (!mounted) script.remove();
  return min || roomPx / 2;
}

function fitShortLanes(
  scroller: HTMLElement | null,
  input: {
    trackCount: number;
    markerLaneHeightPx: number;
    floorPx: number;
    minPx: number;
  },
): number | null {
  if (!scroller) return null;
  const stacked = scroller.closest<HTMLElement>(STACKED);
  const frame = scroller.closest(".stage-frame");
  const header = frame?.querySelector(".stage-frame-header");
  const trimmed = Number(frame?.getAttribute(TRIM_ATTRIBUTE) ?? 0);
  const headerPx = (header?.getBoundingClientRect().height ?? 0) + trimmed;
  const headerWrapped = headerPx >= 2 * TRIMMED_HEADER_PX;
  const headerSparePx =
    isFrameFolded() && !headerWrapped
      ? Math.max(0, headerPx - TRIMMED_HEADER_PX)
      : 0;
  const space = laneSpacePx(scroller, stacked);
  const shrunk =
    space === null
      ? null
      : shrunkShortLane({
          spacePx: space - trimmed - RULER_HEIGHT - input.markerLaneHeightPx,
          scriptPx:
            stacked && rootFontPx() >= LARGE_TEXT_ROOT_PX
              ? scriptShownPx(stacked, stacked.clientHeight - trimmed)
              : 0,
          headerSparePx,
          trackCount: input.trackCount,
          floorPx: input.floorPx,
          minPx: input.minPx,
        });
  if (!shrunk?.headerTrimPx) {
    frame?.removeAttribute(TRIM_ATTRIBUTE);
  } else {
    frame?.setAttribute(TRIM_ATTRIBUTE, String(shrunk.headerTrimPx));
  }
  useDawStore.getState().setScriptYields(shrunk !== null && stacked !== null);
  endColumnAtLanes(
    scroller.closest<HTMLElement>(".edit-timeline-col"),
    stacked && shrunk === null
      ? lanesOnlyColumnPx(scroller, stacked, input.trackCount * input.floorPx)
      : null,
  );
  return shrunk?.lanePx ?? null;
}

/**
 * Fits again where the timeline's own resize observer cannot tell: the stage
 * grew under a content-sized column, or a field that held the Script open lost
 * focus.
 */
export function useShortLaneRefit(
  scroller: RefObject<HTMLElement | null>,
  refit: () => void,
): void {
  const scriptShown = useDawStore(scriptColumnShown);
  const fittedShown = useRef(scriptShown);
  useLayoutEffect(() => {
    if (fittedShown.current === scriptShown) return;
    fittedShown.current = scriptShown;
    refit();
  }, [scriptShown, refit]);
  useResizeObserver(() => scroller.current?.closest(STACKED), refit);
  useEffect(() => {
    // Any arrangement: a side-by-side workspace can become stacked while mounted.
    const workspace = scroller.current?.closest<HTMLElement>(".edit-workspace");
    if (!workspace) return;
    let timer = 0;
    const onFocusOut = (e: FocusEvent) => {
      if (!isTypingTarget(e.target)) return;
      // Once focus has landed: it may be moving to the next field.
      window.clearTimeout(timer);
      timer = window.setTimeout(refit, 0);
    };
    workspace.addEventListener("focusout", onFocusOut);
    return () => {
      window.clearTimeout(timer);
      workspace.removeEventListener("focusout", onFocusOut);
    };
  }, [scroller, refit]);
}

/**
 * The lane height the mounted timeline draws: a short touch screen's shrunk
 * lane when that shows every track whole, else {@link resolveLaneHeight}.
 */
export function fitDrawnLaneHeight(
  scroller: HTMLElement | null,
  inputs: {
    mode: LaneHeightMode;
    fixedPx: number;
    fit: LaneFit;
    trackCount: number;
    markerLaneHeightPx: number;
  },
  stageHeightPx: number,
): number {
  let shrunk: number | null = null;
  if (inputs.fit.kind === "touchShort") {
    shrunk = fitShortLanes(scroller, {
      trackCount: inputs.trackCount,
      markerLaneHeightPx: inputs.markerLaneHeightPx,
      floorPx: inputs.fit.floorPx,
      minPx: inputs.fit.minPx,
    });
  } else {
    clearShortLanes(scroller);
  }
  return (
    shrunk ??
    resolveLaneHeight({
      mode: inputs.mode,
      fixedPx: inputs.fixedPx,
      availablePx:
        stageHeightPx - RULER_HEIGHT - inputs.markerLaneHeightPx - FIT_GUTTER,
      trackCount: inputs.trackCount,
      fit: inputs.fit,
    })
  );
}
