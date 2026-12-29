import type { ShowPictureRow } from "../api";
import type { ProgramShotView, ProgramView } from "../types/project.generated";
import {
  type CameraTimeline,
  type CameraTimelines,
  fileTimeAt,
  spanIndexAt,
} from "./cameraTimeline";
import {
  DEFAULT_SPRITE_COLS,
  DEFAULT_SPRITE_INTERVAL_SEC,
  DEFAULT_SPRITE_ROWS,
  DEFAULT_SPRITE_TILE_HEIGHT_PX,
  DEFAULT_SPRITE_TILE_WIDTH_PX,
} from "./filmstripSprites";
import { shownCameraAt } from "./programPayloads";

/** Switches closer together than this are drawn as one stretch. */
export const MIN_SHOT_PX = 4;
/** The same for a finger, which cannot pick out less (`--target-min`). */
export const MIN_TOUCH_SHOT_PX = 24;
/** A picture narrower than this says nothing. */
export const MIN_THUMB_PX = 16;

const FRAMES_PER_SHEET = DEFAULT_SPRITE_COLS * DEFAULT_SPRITE_ROWS;
/** One sheet is 1600 by 900 pixels, so this many take about 140 MB while on screen. */
const MAX_SHEETS_IN_VIEW = 24;
/** How much of a file one filmstrip sheet covers. */
export const SHEET_SEC = FRAMES_PER_SHEET * DEFAULT_SPRITE_INTERVAL_SEC;

type Program = Pick<ProgramView, "cameras" | "shots">;

/** A stretch of the show on one angle. `shot` is null where no shot decides it. */
export type ShotBlock = {
  readonly start: number;
  readonly end: number;
  readonly cam: string | null;
  readonly shot: ProgramShotView | null;
};

/** The show from its start to `endSec`, one block for each shot and each stretch between shots. */
export function shotBlocks(
  program: Program,
  endSec: number,
): readonly ShotBlock[] {
  const blocks: ShotBlock[] = [];
  const between = (start: number, end: number) => {
    if (end <= start) return;
    const cam = shownCameraAt(program, start);
    blocks.push({ start, end, cam, shot: null });
  };
  let at = 0;
  for (const shot of program.shots.toSorted((a, b) => a.start - b.start)) {
    between(at, shot.start);
    blocks.push({ start: shot.start, end: shot.end, cam: shot.cam, shot });
    at = Math.max(at, shot.end);
  }
  between(at, endSec);
  return blocks;
}

type Placed = { readonly leftPx: number; readonly widthPx: number };
export type LaneShot = Placed & ShotBlock;
export type ShotLaneLayout = {
  readonly shots: readonly LaneShot[];
  /** Where the switches are too close together to draw one by one. */
  readonly stretches: readonly Placed[];
};

/** Places the blocks in `[fromPx, toPx]`. The `keepId` shot is always drawn, by itself. */
export function layoutShotLane({
  blocks,
  pxPerSec,
  fromPx,
  toPx,
  minPx,
  keepId,
}: {
  readonly blocks: readonly ShotBlock[];
  readonly pxPerSec: number;
  readonly fromPx: number;
  readonly toPx: number;
  readonly minPx: number;
  readonly keepId: string | null;
}): ShotLaneLayout {
  const shots: LaneShot[] = [];
  const stretches: Placed[] = [];
  let inStretch = false;
  for (const block of blocks) {
    const leftPx = block.start * pxPerSec;
    const rightPx = block.end * pxPerSec;
    const keep = keepId !== null && block.shot?.id === keepId;
    if (!keep && (rightPx < fromPx || leftPx > toPx)) continue;
    const widthPx = rightPx - leftPx;
    if (keep || widthPx >= minPx) {
      shots.push({ ...block, leftPx, widthPx });
      inStretch = false;
      continue;
    }
    const open = inStretch ? stretches.pop() : undefined;
    const startPx = open?.leftPx ?? leftPx;
    stretches.push({ leftPx: startPx, widthPx: rightPx - startPx });
    inStretch = true;
  }
  return { shots, stretches };
}

/** The stretches without a picture from any camera. */
export function pictureHoles(
  picture: readonly ShowPictureRow[] | null,
): readonly { readonly start: number; readonly end: number }[] {
  return (picture ?? [])
    .filter((row) => row[2] === null)
    .map(([start, end]) => ({ start, end }));
}

/** One frame of a filmstrip sheet, and where to draw it. */
export type LaneThumb = Placed & {
  readonly sheetUrl: string;
  readonly sheetXPx: number;
  readonly sheetYPx: number;
};

export type SheetUrlOf = (quickFp: string, sheetIndex: number) => string | null;

/** The frame of a filmstrip sheet at one moment, by its place among the sheet's. */
export type SheetFrame = {
  readonly quickFp: string;
  readonly sheetUrl: string;
  readonly col: number;
  readonly row: number;
};

/** The filmstrip frame of a camera at `showSec`; null without a picture there, or one not built yet. */
export function sheetFrameAt(
  timeline: CameraTimeline | undefined,
  showSec: number,
  sheetUrlOf: SheetUrlOf,
): SheetFrame | null {
  const file = timeline ? fileTimeAt(timeline, showSec) : null;
  if (!file?.quickFp) return null;
  // A file that ends with the show has no frame that starts there.
  const atEnd =
    timeline?.synced && showSec >= (timeline.spans.at(-1)?.[1] ?? Infinity);
  const sec = Math.max(0, atEnd ? file.sec - 1e-3 : file.sec);
  const frame = Math.floor(sec / DEFAULT_SPRITE_INTERVAL_SEC);
  const sheetUrl = sheetUrlOf(
    file.quickFp,
    Math.floor(frame / FRAMES_PER_SHEET),
  );
  if (!sheetUrl) return null;
  const cell = frame % FRAMES_PER_SHEET;
  return {
    quickFp: file.quickFp,
    sheetUrl,
    col: cell % DEFAULT_SPRITE_COLS,
    row: Math.floor(cell / DEFAULT_SPRITE_COLS),
  };
}

export const thumbWidthPx = (heightPx: number): number =>
  (heightPx * DEFAULT_SPRITE_TILE_WIDTH_PX) / DEFAULT_SPRITE_TILE_HEIGHT_PX;

export const sheetSizePx = (heightPx: number): readonly [number, number] => [
  thumbWidthPx(heightPx) * DEFAULT_SPRITE_COLS,
  heightPx * DEFAULT_SPRITE_ROWS,
];

/**
 * Pictures side by side from the start of each shot, each of the moment under
 * its middle. The last one of a shot is cropped to its middle. There are none
 * at a zoom where the cameras could have more than `MAX_SHEETS_IN_VIEW` sheets on
 * screen: a long show zoomed out would load them to show a frame or two of each.
 */
export function shotThumbs({
  shots,
  pxPerSec,
  fromPx,
  toPx,
  viewPx,
  heightPx,
  timelines,
  picture,
  sheetUrlOf,
}: {
  readonly shots: readonly LaneShot[];
  readonly pxPerSec: number;
  readonly fromPx: number;
  readonly toPx: number;
  /** The width of the timeline on screen; `fromPx` to `toPx` is wider. */
  readonly viewPx: number;
  readonly heightPx: number;
  readonly timelines: CameraTimelines | null;
  readonly picture: readonly ShowPictureRow[] | null;
  readonly sheetUrlOf: SheetUrlOf;
}): readonly LaneThumb[] {
  const fullPx = thumbWidthPx(heightPx);
  if (!timelines || pxPerSec <= 0 || fullPx <= 0) return [];
  const sheetsPerCamera = viewPx / pxPerSec / SHEET_SEC + 1;
  if (Object.keys(timelines).length * sheetsPerCamera > MAX_SHEETS_IN_VIEW) {
    return [];
  }
  const thumbs: LaneThumb[] = [];
  for (const { leftPx: shotLeftPx, widthPx: shotPx, cam } of shots) {
    const shotRightPx = shotLeftPx + shotPx;
    const first = Math.max(0, Math.floor((fromPx - shotLeftPx) / fullPx));
    for (
      let leftPx = shotLeftPx + first * fullPx;
      leftPx < Math.min(shotRightPx, toPx);
      leftPx += fullPx
    ) {
      const widthPx = Math.min(fullPx, shotRightPx - leftPx);
      if (widthPx < MIN_THUMB_PX) break;
      const showSec = (leftPx + widthPx / 2) / pxPerSec;
      const lead = picture
        ? (picture[spanIndexAt(picture, showSec)]?.[2] ?? null)
        : cam;
      const frame = sheetFrameAt(
        lead === null ? undefined : timelines[lead],
        showSec,
        sheetUrlOf,
      );
      if (!frame) continue;
      thumbs.push({
        leftPx,
        widthPx,
        sheetUrl: frame.sheetUrl,
        sheetXPx: -frame.col * fullPx - (fullPx - widthPx) / 2,
        sheetYPx: -frame.row * heightPx,
      });
    }
  }
  return thumbs;
}
