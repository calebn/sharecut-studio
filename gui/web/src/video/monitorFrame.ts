/**
 * Turns what the show has on screen into the frame a monitor draws: a slot per
 * camera, each with its crop. Shared by the desktop monitor and the phone preview.
 */

import type { VideoCameraResponse } from "../api";
import type {
  ProgramFramingView,
  ProgramView,
} from "../types/project.generated";
import {
  ASPECT_RATIOS,
  type AspectRatio,
  type CompositorCameraInput,
  type CompositorFramePlan,
  type CompositorLayoutKind,
  type CompositorSlotPlan,
  planCompositorFrame,
} from "./compositorLayout";
import type { VideoFrameSourceTier } from "./frameSourceTiers";
import type { ShownPicture } from "./shownPicture";
import {
  clampFramingDraft,
  deriveSourceSize,
  type FramingLike,
  savedCropFor,
} from "./videoReframeMath";

/** One size for every ratio, so the gap between tiles stays as thin on each. */
const CANVAS_LONG_SIDE_PX = 640;

type FrameCamera = {
  readonly camera: VideoCameraResponse;
  /** Its file on screen. */
  readonly quickFp: string | null;
  readonly tierDecision: { readonly tier: VideoFrameSourceTier };
};

/** The framing of a camera on screen, or null where it has none and fills its tile. */
export type CropOf = (cameraId: string, isLead: boolean) => FramingLike | null;

export function planMonitorFrame({
  layout,
  aspectRatio,
  cameraIds,
  cameras,
  cropOf,
}: {
  readonly layout: CompositorLayoutKind;
  readonly aspectRatio: AspectRatio;
  /** On screen, the lead camera first. */
  readonly cameraIds: readonly string[];
  readonly cameras: readonly FrameCamera[];
  readonly cropOf: CropOf;
}): CompositorFramePlan {
  const spec = ASPECT_RATIOS[aspectRatio];
  const scale =
    CANVAS_LONG_SIDE_PX / Math.max(spec.widthRatio, spec.heightRatio);
  return planCompositorFrame({
    layout,
    aspectRatio,
    canvasWidth: spec.widthRatio * scale,
    canvasHeight: spec.heightRatio * scale,
    cameras: cameraIds.map((cameraId, index): CompositorCameraInput => {
      const entry = cameras.find((c) => c.camera.camera_id === cameraId);
      if (!entry || entry.tierDecision.tier === "no_camera_slate") {
        return { cameraId, slate: "no_camera" };
      }
      if (entry.tierDecision.tier === "offline_slate") {
        return { cameraId, slate: "offline" };
      }
      const size = deriveSourceSize(entry.camera, entry.quickFp);
      const crop = cropOf(cameraId, index === 0);
      const framing = crop && clampFramingDraft(crop);
      return {
        cameraId,
        sourceWidth: size?.width ?? 16,
        sourceHeight: size?.height ?? 9,
        fit: framing?.whole ? "contain" : "cover",
        ...(framing && !framing.whole
          ? { focalX: framing.cx, focalY: framing.cy, zoom: framing.zoom }
          : {}),
      };
    }),
    gutterPx: layout === "single" || layout === "wide" ? 0 : 8,
  });
}

/** The crop the shot on screen has of its own for its lead camera. */
export function leadShotCrop(
  program: Pick<ProgramView, "shots"> | null | undefined,
  picture: ShownPicture | null,
  aspect: AspectRatio,
): ProgramFramingView | null {
  const shot = program?.shots.find((s) => s.id === picture?.shotId);
  return shot && shot.cam === picture?.cameras[0]
    ? savedCropFor(shot.framing, aspect)
    : null;
}

/** The cameras of `near` that the frame does not show, to load out of sight. */
export function camerasOutOfSight(
  plan: CompositorFramePlan,
  near: readonly string[],
): readonly string[] {
  const left = new Set(near);
  for (const slot of plan.slots) left.delete(slot.cameraId ?? "");
  return [...left];
}

/** The CSS variables that place a slot in its frame, whatever the frame's size. */
export function slotPlaceVars(
  slot: CompositorSlotPlan,
  plan: CompositorFramePlan,
): Readonly<Record<string, string>> {
  const w = Math.max(1, plan.canvasWidth);
  const h = Math.max(1, plan.canvasHeight);
  return {
    "--slot-left": `${((slot.slotRect.x / w) * 100).toFixed(4)}%`,
    "--slot-top": `${((slot.slotRect.y / h) * 100).toFixed(4)}%`,
    "--slot-width": `${((slot.slotRect.width / w) * 100).toFixed(4)}%`,
    "--slot-height": `${((slot.slotRect.height / h) * 100).toFixed(4)}%`,
    "--slot-z": String(slot.zIndex),
  };
}
