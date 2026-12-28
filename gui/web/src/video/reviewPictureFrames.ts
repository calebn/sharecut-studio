/**
 * Where each camera of a review link's picture is, moment by moment. It draws them with the
 * layout and crops of the host's monitor, so a guest sees what an export shows (#6044).
 */

import type { GuestReviewPictureFrame } from "../types/reviewPicture";
import type { AspectRatio } from "./compositorLayout";
import { planShownFrame, slotPlaceVars } from "./monitorFrame";
import { monitorSlotMediaFramingVars } from "./monitorSlotMedia";
import { gridOf } from "./programGrids";
import type { SlotLook } from "./slotBuffers";

export type GuestTilePlace = {
  /** Null where the link names no cameras: whatever plays then is the picture. */
  readonly cameraId: string | null;
  /** The CSS variables that place it. */
  readonly slot: Readonly<Record<string, string>>;
  readonly look: SlotLook;
};

/** A version published before links showed grids and crops: one camera, all of its picture. */
const ONE_WHOLE_CAMERA: readonly GuestTilePlace[] = [
  { cameraId: null, slot: {}, look: { fit: "contain" } },
];

function placeTiles(
  { tiles }: GuestReviewPictureFrame,
  aspectRatio: AspectRatio,
): readonly GuestTilePlace[] {
  const crops = tiles.map(({ cx, cy, zoom, whole }) =>
    whole || zoom !== undefined
      ? { cx: cx ?? 0.5, cy: cy ?? 0.5, zoom: zoom ?? 1, whole }
      : null,
  );
  const plan = planShownFrame({
    layout: gridOf(tiles.length) ?? "single",
    aspectRatio,
    cameras: tiles.map(({ cameraId, width, height }, index) => ({
      cameraId,
      size: { width, height },
      crop: crops[index] ?? null,
    })),
  });
  return plan.slots.map((slot, index) => {
    const fit = slot.fit ?? "cover";
    const crop =
      fit === "cover"
        ? monitorSlotMediaFramingVars(crops[index], slot.sourceUv)
        : undefined;
    return {
      cameraId: slot.cameraId,
      slot: slotPlaceVars(slot, plan),
      look: { fit, ...(crop ? { crop } : {}) },
    };
  });
}

export type GuestPlaces = {
  /** The cameras on screen at a second of the show; none where the show has no picture. */
  readonly at: (tSec: number) => readonly GuestTilePlace[];
  /** The most cameras the show ever has on screen at once. */
  readonly most: number;
};

/** Without *frames* the link shows one camera at a time. */
export function guestPlaces(
  frames: readonly GuestReviewPictureFrame[] | undefined,
  aspectRatio: AspectRatio,
): GuestPlaces {
  if (!frames) return { at: () => ONE_WHOLE_CAMERA, most: 1 };
  const placed = new Map<GuestReviewPictureFrame, readonly GuestTilePlace[]>();
  return {
    at: (tSec) => {
      const frame = frames.find(
        ({ startSec, endSec }) => startSec <= tSec && tSec < endSec,
      );
      if (!frame) return [];
      const known = placed.get(frame);
      if (known) return known;
      const tiles = placeTiles(frame, aspectRatio);
      placed.set(frame, tiles);
      return tiles;
    },
    most: Math.max(1, ...frames.map(({ tiles }) => tiles.length)),
  };
}
