import { runPointerCommand } from "../commands/pointer";
import type { VideoProgramModel } from "../hooks/useVideoProgram";
import { gridLabel, gridSize } from "../video/programGrids";
import {
  PICK_REFUSED,
  type PickWant,
  resolvePick,
} from "../video/programPayloads";
import type { AngleStripItem } from "../video/videoProgramViewModel";

export type AngleTile = {
  readonly item: AngleStripItem;
  /** The button's words. Grid names the one on screen, else the one it would show. */
  readonly label: string;
  /** Why a press would do nothing now. */
  readonly refused: string | undefined;
};

function wantOf(item: AngleStripItem): PickWant {
  if (item.tileKind === "grid")
    return { kind: "grid", size: item.ownGrid ? gridSize(item.ownGrid) : 2 };
  if (item.tileKind === "wide") return { kind: "wide" };
  return { kind: "camera", index: item.cameraIndex ?? -1 };
}

/** The camera, wide and grid buttons, with the refusals of 1 to 9, W and G. */
export function angleTiles(
  { angleStrip, cameras }: Pick<VideoProgramModel, "angleStrip" | "cameras">,
  /** What to say of a camera that isn't in sync. */
  outOfSync: string,
): readonly AngleTile[] {
  return angleStrip.items.map((item) => {
    const pick = resolvePick(cameras, wantOf(item), null);
    return {
      item,
      label:
        item.gridLayout && !item.ownGrid
          ? `${item.label} (${gridLabel(item.gridLayout)})`
          : item.label,
      refused:
        typeof pick !== "string"
          ? undefined
          : pick === "camera_unsynced"
            ? outOfSync
            : PICK_REFUSED[pick],
    };
  });
}

/** Switches the Program with the same targets as 1 to 9, W and G. */
export function pressAngle(item: AngleStripItem): void {
  if (item.tileKind === "wide") runPointerCommand("video.wide");
  else if (item.tileKind === "grid")
    runPointerCommand(
      "video.grid",
      item.ownGrid ? { size: gridSize(item.ownGrid) } : {},
    );
  else runPointerCommand("video.switchAngle", { index: item.cameraIndex });
}
