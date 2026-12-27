import type { OverlayEntryResponse } from "../types/api.generated";
import { type CameraTimeline, INSIDE_END_SEC } from "./cameraTimeline";
import type { AspectRatio } from "./compositorLayout";
import {
  computeCameraFitGeometry,
  type FitMode,
  type NormalizedUvRect,
} from "./compositorLayout";
import type { MonitorSlotFraming } from "./monitorSlotMedia";
import { savedCropFor } from "./videoReframeMath";

type ClipFile = NonNullable<OverlayEntryResponse["clip"]>;
type ClipFraming = NonNullable<OverlayEntryResponse["framing"]>;

/** The file one b-roll overlay plays, and where the show reads it. */
export type OverlayClip = {
  readonly quickFp: string;
  readonly width: number;
  readonly height: number;
  readonly timeline: CameraTimeline;
  readonly framing: ClipFraming;
};
/** By overlay. */
export type OverlayClips = Readonly<Record<string, OverlayClip>>;

/**
 * The clip as a camera timeline of its own, so that the same code plays both. Where the
 * file is shorter than the overlay, its last frame stays, as in an export.
 */
export function overlayClipOf(
  file: ClipFile,
  {
    startSec,
    endSec,
    sourceStartSec,
    framing,
  }: {
    readonly startSec: number;
    readonly endSec: number;
    readonly sourceStartSec: number;
    readonly framing: ClipFraming;
  },
): OverlayClip {
  const lastSec = Math.max(0, file.duration_sec - INSIDE_END_SEC);
  const fromSec = Math.min(sourceStartSec, lastSec);
  const holdSec = Math.min(endSec, startSec + lastSec - fromSec);
  const spans: CameraTimeline["spans"] = [];
  if (holdSec > startSec) spans.push([startSec, holdSec, 0, fromSec, 1]);
  if (endSec > holdSec) spans.push([holdSec, endSec, 0, lastSec, 0]);
  return {
    quickFp: file.quick_fp,
    width: file.width,
    height: file.height,
    timeline: {
      camera_id: file.quick_fp,
      synced: true,
      files: [file.quick_fp],
      spans,
    },
    framing,
  };
}

/** How the clip's picture goes into the frame, as an export has it: a part of it, or all. */
export function overlayClipFit(
  { width, height, framing }: OverlayClip,
  aspect: AspectRatio,
  canvas: { readonly width: number; readonly height: number },
): {
  readonly fit: FitMode;
  readonly framing?: MonitorSlotFraming;
  readonly sourceUv?: NormalizedUvRect;
} {
  const box = savedCropFor(Object.values(framing), aspect);
  if (box?.whole) return { fit: "contain" };
  const { cx, cy, zoom } = box ?? { cx: 0.5, cy: 0.5, zoom: 1 };
  const { sourceUv } = computeCameraFitGeometry({
    sourceWidth: width,
    sourceHeight: height,
    slotRect: { x: 0, y: 0, ...canvas },
    fit: "cover",
    focalX: cx,
    focalY: cy,
    zoom,
  });
  return { fit: "cover", framing: { cx, cy, zoom }, sourceUv };
}
