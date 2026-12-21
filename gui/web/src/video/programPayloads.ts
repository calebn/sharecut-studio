import type {
  MarkShotsReviewedPayload,
  PinShotPayload,
  SetProgramModePayload,
  SetShotAnglePayload,
  UnpinShotsPayload,
} from "../types/documentCommands.generated";
import type {
  ProgramCameraView,
  ProgramShotView,
} from "../types/project.generated";

export type {
  MarkShotsReviewedPayload,
  PinShotPayload,
  SetProgramModePayload,
  SetShotAnglePayload,
  UnpinShotsPayload,
};

export type NonEmpty<T> = readonly [T, ...T[]];
export type ProgramMode = SetProgramModePayload["mode"];
export type ReviewShots = { readonly shot_ids: NonEmpty<string> };
export type UnpinShots =
  | { readonly shot_ids: NonEmpty<string> }
  | { readonly start: number; readonly end: number };

export type ProgramPick = {
  readonly cam: string;
  readonly also: readonly string[];
};
export type PickWant =
  | { readonly kind: "camera"; readonly index: number }
  | { readonly kind: "wide" }
  | { readonly kind: "grid"; readonly size: 2 | 3 | 4 };
export type PickRefusal =
  | "camera_unsynced"
  | "no_wide_camera"
  | "too_few_cameras"
  | "no_shot_here";

export function nonEmpty<T>(items: readonly T[]): NonEmpty<T> | null {
  const [head, ...rest] = items;
  return head === undefined ? null : [head, ...rest];
}

export function activeShotAt(
  shots: readonly ProgramShotView[],
  sec: number,
): ProgramShotView | null {
  return shots.find((s) => s.start <= sec && sec < s.end) ?? null;
}

export function resolvePick(
  cameras: readonly ProgramCameraView[],
  want: PickWant,
  leadCam: string | null,
): ProgramPick | PickRefusal {
  if (want.kind === "camera") {
    const camera = cameras[want.index];
    if (!camera?.synced) return "camera_unsynced";
    return { cam: camera.id, also: [] };
  }
  if (want.kind === "wide") {
    const wide = cameras.find((c) => c.wide && c.synced);
    return wide ? { cam: wide.id, also: [] } : "no_wide_camera";
  }
  const synced = cameras.filter((c) => c.synced);
  const lead = synced.find((c) => c.id === leadCam) ?? synced[0] ?? null;
  if (!lead || synced.length < want.size) return "too_few_cameras";
  const at = synced.indexOf(lead);
  const others = [...synced.slice(at + 1), ...synced.slice(0, at)];
  return {
    cam: lead.id,
    also: others.slice(0, want.size - 1).map((c) => c.id),
  };
}

export function pinPayload(
  pick: ProgramPick,
  start: number,
  end: number,
): PinShotPayload {
  return {
    cam: pick.cam,
    start,
    end,
    ...(pick.also.length > 0 ? { also: [...pick.also] } : {}),
  };
}

export function anglePayload(
  shotId: string,
  pick: ProgramPick,
): SetShotAnglePayload {
  return {
    shot_id: shotId,
    cam: pick.cam,
    ...(pick.also.length > 0 ? { also: [...pick.also] } : {}),
  };
}

export function unpinPayload(ids: NonEmpty<string>): UnpinShots {
  return { shot_ids: ids };
}
