/**
 * What a review link shows over the cameras, as the host's monitor has it, so that the same
 * code draws both (#6044).
 */

import type {
  GuestReviewPictureLayer,
  GuestReviewPictureTile,
} from "../types/reviewPicture";
import type { AspectRatio } from "./compositorLayout";
import {
  buildMonitorOverlaysFromList,
  DEFAULT_MONITOR_OVERLAY_CANVAS,
  type MonitorOverlayPreviewBundle,
} from "./monitorOverlays";
import { monitorSlotMediaFramingVars } from "./monitorSlotMedia";
import { overlayClipFit } from "./overlayClips";
import type { SlotLook } from "./slotBuffers";

/** A guest is never told what a file is called. */
const LABELS = {
  broll: "B-roll",
  still: "Still picture",
  lower_third: "Name title",
} as const;

function framingOf(
  { cx, cy, zoom, whole }: GuestReviewPictureTile,
  aspect: AspectRatio,
) {
  return whole || zoom !== undefined
    ? { [aspect]: { cx: cx ?? 0.5, cy: cy ?? 0.5, zoom: zoom ?? 1, whole } }
    : null;
}

export function guestOverlays(
  layers: readonly GuestReviewPictureLayer[],
  aspect: AspectRatio,
): MonitorOverlayPreviewBundle {
  const bundle = buildMonitorOverlaysFromList(
    layers.map(({ key, kind, startSec, endSec, row, name, clip }) => ({
      id: key,
      ref: key,
      kind,
      startSec,
      endSec,
      row,
      name: name || LABELS.lower_third,
      label: LABELS[kind],
      ...(clip
        ? {
            clip: {
              quick_fp: key,
              width: clip.width,
              height: clip.height,
              duration_sec: endSec - startSec,
            },
            framing: framingOf(clip, aspect),
          }
        : {}),
    })),
  );
  // The host knows what each picture depends on.
  const looks = Object.fromEntries(layers.map(({ key, look }) => [key, look]));
  return { ...bundle, looks };
}

/** How each b-roll clip goes into the frame, by its key. */
export function guestClipLooks(
  { clips }: MonitorOverlayPreviewBundle,
  aspect: AspectRatio,
): ReadonlyMap<string, SlotLook> {
  const [width, height] = DEFAULT_MONITOR_OVERLAY_CANVAS[aspect];
  return new Map(
    Object.entries(clips).map(([key, clip]) => {
      const { fit, framing, sourceUv } = overlayClipFit(clip, aspect, {
        width,
        height,
      });
      const crop = monitorSlotMediaFramingVars(framing, sourceUv);
      return [key, { fit, ...(crop ? { crop } : {}) }];
    }),
  );
}
