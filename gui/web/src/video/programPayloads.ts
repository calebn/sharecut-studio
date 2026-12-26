import type {
  MarkShotsReviewedPayload,
  PinShotPayload,
  SetProgramModePayload,
  SetShotAnglePayload,
  UnpinShotsPayload,
} from "../types/documentCommands.generated";
import type {
  PickWant,
  ProgramLivePin,
  ProgramPick,
} from "../types/programSwitch";
import type {
  ProgramCameraView,
  ProgramShotView,
} from "../types/project.generated";

export type {
  MarkShotsReviewedPayload,
  PickWant,
  PinShotPayload,
  ProgramPick,
  SetProgramModePayload,
  SetShotAnglePayload,
  UnpinShotsPayload,
};

export type NonEmpty<T> = readonly [T, ...T[]];
export type ProgramMode = SetProgramModePayload["mode"];
export type ReviewShots = { readonly shot_ids?: NonEmpty<string> };
export type UnpinShots =
  | { readonly shot_ids: NonEmpty<string> }
  | { readonly start: number; readonly end: number };

export type PickRefusal =
  "camera_unsynced" | "no_wide_camera" | "wide_unsynced" | "too_few_cameras";

/** Why a camera, wide or grid button cannot be pressed. */
export const PICK_REFUSED: Readonly<Record<PickRefusal, string>> = {
  camera_unsynced: "Still syncing",
  no_wide_camera: "No camera shows everyone yet. Set one in Video, Cameras.",
  wide_unsynced: "The camera that shows everyone isn't synced yet",
  too_few_cameras: "Needs more synced cameras",
};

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

/**
 * The camera the host shows at `sec`: the shot there, else the next shot's
 * camera, the wide, then the first camera (`_angle_order` in camera_frame.py).
 */
export function shownCameraAt(
  program: {
    readonly cameras: readonly ProgramCameraView[];
    readonly shots: readonly ProgramShotView[];
  },
  sec: number,
): string | null {
  const here = activeShotAt(program.shots, sec);
  if (here) return here.cam;
  const synced = program.cameras.filter((c) => c.synced);
  let next: ProgramShotView | null = null;
  for (const shot of program.shots) {
    const sooner = next === null || shot.start < next.start;
    if (shot.start > sec && sooner && synced.some((c) => c.id === shot.cam)) {
      next = shot;
    }
  }
  return next?.cam ?? (synced.find((c) => c.wide) ?? synced[0])?.id ?? null;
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
    const wides = cameras.filter((c) => c.wide);
    const wide = wides.find((c) => c.synced);
    if (wide) return { cam: wide.id, also: [] };
    return wides.length > 0 ? "wide_unsynced" : "no_wide_camera";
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
  end?: number,
): PinShotPayload {
  return {
    cam: pick.cam,
    start,
    ...(end === undefined ? {} : { end }),
    ...(pick.also.length > 0 ? { also: [...pick.also] } : {}),
  };
}

/**
 * What was shown in a live switch up to *endSec*, or null when that is nothing. The playhead
 * stays at its time when someone edits, so each stretch ends where the next one begins.
 */
export function livePinPayload(
  { pick, startedAtSec, stretches = [] }: ProgramLivePin,
  endSec: number,
): PinShotPayload | null {
  const shown = stretches.flatMap(({ fromSec, headId }, index) => {
    const end = stretches[index + 1]?.fromSec ?? endSec;
    return end > fromSec
      ? [{ start: fromSec, end, times_head_id: headId }]
      : [];
  });
  const last = shown.at(-1);
  if (!last) {
    return endSec > startedAtSec && stretches.length === 0
      ? pinPayload(pick, startedAtSec, endSec)
      : null;
  }
  const watched = shown.slice(0, -1);
  return {
    ...pinPayload(pick, last.start, last.end),
    times_head_id: last.times_head_id,
    ...(watched.length > 0 ? { watched } : {}),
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
