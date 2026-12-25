import { type RefObject, useEffect, useState } from "react";
import { useTriggerLayoutEffect } from "../../hooks/useTriggerEffect";
import { useDawStore } from "../../state/dawStore";
import { useOverlayLines } from "../../timeline/useShotLaneHeight";
import { tokenHeightPx } from "../../ui/tokenHeight";
import { useResizeObserver } from "../../ui/useResizeObserver";
import { useOpenStageLoaded } from "../hosts/stageCode";
import { useRafSchedule } from "./useRafSchedule";

/** The natural (unfolded) sizes the frame must fit, in px. */
export interface FrameFitSizes {
  frameHeight: number;
  headerHeight: number;
  playerHeight: number;
  tabsHeight: number;
  /** The Edit rows a fold moves into Tools (the surface switch and the Action bar dock); 0 off the phone's Edit. */
  rowsHeight: number;
  /** The stage body's floor: the Edit lanes (`--stage-stacked-lanes-min`) or the Record room (`--stage-record-room-min`). */
  lanesMin: number;
  bodyMin: number;
  /** The Edit lanes' column and the corner floating over its foot; 0 off Edit. */
  laneAreaHeight: number;
  cornerHeight: number;
}

/** A Player that has grown past this share of the frame leaves the sheets no room, so it folds. */
const PLAYER_SHARE_LIMIT = 0.4;

/**
 * Whether the frame folds: it cannot hold its full header, the full Player,
 * the tab bar, the Edit rows and the larger of the lanes' floor and a stage's list floor
 * (Prepare's `--prepare-list-min`) together, the Player has grown past
 * 40% of the frame, or (on Edit) the
 * corner would leave the lanes less than their floor, so it covers a lane. A size that did not measure (NaN, or a
 * frame not laid out yet) never folds.
 */
export function frameFolds(sizes: FrameFitSizes): boolean {
  const {
    frameHeight,
    headerHeight,
    playerHeight,
    tabsHeight,
    rowsHeight,
    lanesMin,
    bodyMin,
    laneAreaHeight,
    cornerHeight,
  } = sizes;
  const need =
    headerHeight +
    playerHeight +
    tabsHeight +
    rowsHeight +
    Math.max(lanesMin, bodyMin);
  if (!(frameHeight > 0) || Number.isNaN(need)) {
    return false;
  }
  if (frameHeight < need || playerHeight > frameHeight * PLAYER_SHARE_LIMIT) {
    return true;
  }
  const covered = laneAreaHeight > 0 && cornerHeight > 0;
  return covered && laneAreaHeight - cornerHeight < lanesMin;
}

export interface EditReserve {
  rowsHeight: number;
  cornerHeight: number;
  lanes: boolean;
}

export function reserveEditRows(
  sizes: FrameFitSizes,
  reserve: EditReserve,
): FrameFitSizes {
  const { frameHeight, headerHeight, playerHeight, tabsHeight } = sizes;
  const rowsHeight = reserve.rowsHeight;
  return {
    ...sizes,
    rowsHeight,
    laneAreaHeight: reserve.lanes
      ? Math.max(
          0,
          frameHeight - headerHeight - playerHeight - tabsHeight - rowsHeight,
        )
      : 0,
    cornerHeight: reserve.lanes ? reserve.cornerHeight : 0,
  };
}

export function prepareListFloor(
  stage: string,
  frame: { width: number; height: number },
  tokenPx: number,
): number {
  if (stage !== "prepare" || !(frame.width < frame.height)) return 0;
  return Number.isFinite(tokenPx) && tokenPx > 0 ? tokenPx : 0;
}

/** Floor height for the Deliver list across portrait and landscape frames. */
export function deliverListFloor(stage: string, tokenPx: number): number {
  if (stage !== "deliver") return 0;
  return Number.isFinite(tokenPx) && tokenPx > 0 ? tokenPx : 0;
}

const FOLD_ATTRIBUTE = "frameShort";

export function isFrameFolded(): boolean {
  return FOLD_ATTRIBUTE in document.documentElement.dataset;
}

function applyFoldAttribute(folds: boolean): void {
  const root = document.documentElement;
  const hasFold = FOLD_ATTRIBUTE in root.dataset;
  if (folds && !hasFold) root.dataset[FOLD_ATTRIBUTE] = "";
  else if (!folds && hasFold) delete root.dataset[FOLD_ATTRIBUTE];
}

/**
 * Measures the frame with the fold lifted, so the header, the Player and the
 * tab bar report their natural size whichever way the frame sits now. All
 * reads and the restore happen in one task, before any paint.
 */
function measureFit(frame: HTMLElement): FrameFitSizes {
  const { stage, editSurface } = useDawStore.getState();
  const root = document.documentElement;
  const folded = FOLD_ATTRIBUTE in root.dataset;
  if (folded) delete root.dataset[FOLD_ATTRIBUTE];
  const height = (selector: string) =>
    frame.querySelector(selector)?.getBoundingClientRect().height ?? 0;
  // A stage with no Player leaves the tab bar in the grid's flexible row, which
  // stretches it to the free space: measure it at its natural height.
  const tabs = frame.querySelector<HTMLElement>(".stage-frame-tabs");
  const tabsAlign = tabs?.style.alignSelf ?? "";
  if (tabs) tabs.style.alignSelf = "start";
  const frameBox = frame.getBoundingClientRect();
  const sizes = {
    frameHeight: frameBox.height,
    headerHeight: height(".stage-frame-header"),
    playerHeight: height(".stage-frame-player"),
    tabsHeight: height(".stage-frame-tabs"),
    rowsHeight:
      height(".phone-edit-bar") + height(".edit-dock") + height(".dv-dock"),
    lanesMin: tokenHeightPx(
      frame,
      stage === "record"
        ? "--stage-record-room-min"
        : "--stage-stacked-lanes-min",
    ),
    bodyMin:
      stage === "deliver"
        ? deliverListFloor(stage, tokenHeightPx(frame, "--deliver-list-min"))
        : prepareListFloor(
            stage,
            { width: frameBox.width, height: frameBox.height },
            tokenHeightPx(frame, "--prepare-list-min"),
          ),
    laneAreaHeight: height(
      ".edit-workspace .edit-timeline-col, .phone-edit-lanes",
    ),
    cornerHeight: height(".edit-workspace .edit-corner"),
  };
  const unmounted =
    stage === "edit" &&
    root.dataset.shell === "phone" &&
    frame.querySelector(".edit-workspace") === null;
  const reserve: EditReserve | null = unmounted
    ? {
        rowsHeight: tokenHeightPx(frame, "--phone-edit-rows-height"),
        cornerHeight: tokenHeightPx(frame, "--phone-edit-corner-height"),
        lanes: editSurface !== "text",
      }
    : null;
  if (tabs) tabs.style.alignSelf = tabsAlign;
  if (folded) root.dataset[FOLD_ATTRIBUTE] = "";
  return reserve ? reserveEditRows(sizes, reserve) : sizes;
}

/**
 * Writes `data-frame-short` on the root while the frame is folded: the tab bar
 * moves into the header's Stage menu, the Edit rows and corner into its Tools
 * button, and the Player becomes one touch-height row (system.css and
 * stage-frame.css key on the attribute). The fold is a measured fit
 * (`frameFolds`), so it tracks text size, header wrapping and the safe area
 * with no fixed threshold. Sheets live outside the frame and read the
 * attribute for their bottom offset. Returns whether the frame is folded, for
 * the header controls that exist only then.
 */
export function useShortFrame(frame: RefObject<HTMLElement | null>): boolean {
  const [short, setShort] = useState(false);
  const header = () => frame.current?.querySelector(".stage-frame-header");
  const player = () => frame.current?.querySelector(".stage-frame-player");
  const dock = () => frame.current?.querySelector(".edit-dock");
  const deliverDock = () => frame.current?.querySelector(".dv-dock");
  // What a stage shows changes the fit (the Edit rows exist only on Edit) with
  // no resize of the frame, the header or the Player to report it.
  const shown = useDawStore((s) => `${s.stage}:${s.editSurface}`);
  // So does the stage's own code arriving after the frame has drawn.
  const stageLoaded = useOpenStageLoaded();
  // The lanes' floor counts the rows of camera shots and overlays.
  const shotLane = useOverlayLines();
  const update = () => {
    const el = frame.current;
    if (!el) return;
    const folds = frameFolds(measureFit(el));
    setShort(folds);
    applyFoldAttribute(folds);
  };
  const { schedule, cancel } = useRafSchedule(update);
  useResizeObserver([frame, header, player, dock, deliverDock], schedule);
  useTriggerLayoutEffect(() => {
    cancel();
    update();
  }, [frame, shown, stageLoaded, shotLane]);
  useEffect(
    () => () => {
      cancel();
      delete document.documentElement.dataset[FOLD_ATTRIBUTE];
    },
    [cancel],
  );
  return short;
}
