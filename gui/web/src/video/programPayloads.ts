import type { OverlayTimesBase } from "../document/timesHead";
import type {
  MarkShotsReviewedPayload,
  PinShotPayload,
  SetProgramModePayload,
  SetShotAnglePayload,
  UnpinShotsPayload,
} from "../types/documentCommands.generated";
import { TIME_EPS_SEC as EPS } from "../types/limits.generated";
import type {
  PickWant,
  ProgramLivePin,
  ProgramPick,
} from "../types/programSwitch";
import type {
  ProgramCameraView,
  ProgramShotView,
} from "../types/project.generated";
import { upperBound } from "../utils/math";
import {
  redoPendingRipplePoint,
  redoPendingRippleSpan,
  undoPendingRippleTimes,
} from "../utils/ripplePreview";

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

type ShotIndex = {
  readonly sorted: boolean;
  readonly starts: number[];
  readonly prefixMaxEnds: number[];
};

const shotIndexCache = new WeakMap<readonly ProgramShotView[], ShotIndex>();

function getShotIndex(shots: readonly ProgramShotView[]): ShotIndex {
  const existing = shotIndexCache.get(shots);
  if (existing) return existing;
  const n = shots.length;
  const starts = new Array<number>(n);
  const prefixMaxEnds = new Array<number>(n);
  let prevStart = Number.NEGATIVE_INFINITY;
  let maxEnd = Number.NEGATIVE_INFINITY;
  let sorted = true;
  for (let i = 0; i < n; i += 1) {
    const shot = shots[i]!;
    if (
      !Number.isFinite(shot.start) ||
      !Number.isFinite(shot.end) ||
      shot.start < prevStart
    ) {
      sorted = false;
      break;
    }
    prevStart = shot.start;
    if (shot.end > maxEnd) maxEnd = shot.end;
    starts[i] = shot.start;
    prefixMaxEnds[i] = maxEnd;
  }
  const index: ShotIndex = sorted
    ? { sorted: true, starts, prefixMaxEnds }
    : { sorted: false, starts: [], prefixMaxEnds: [] };
  shotIndexCache.set(shots, index);
  return index;
}

export function activeShotAt(
  shots: readonly ProgramShotView[],
  sec: number,
): ProgramShotView | null {
  if (shots.length === 0) return null;
  const index = getShotIndex(shots);
  if (index.sorted && Number.isFinite(sec)) {
    const hi = upperBound(index.starts, sec);
    if (hi === 0 || index.prefixMaxEnds[hi - 1]! <= sec) {
      return null;
    }
    const lo = upperBound(index.prefixMaxEnds, sec);
    for (let i = lo; i < hi; i += 1) {
      const shot = shots[i]!;
      if (shot.start <= sec && sec < shot.end) return shot;
    }
    return null;
  }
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

function clippedLivePinPayload(
  pin: ProgramLivePin,
  endSec: number,
): PinShotPayload | null {
  const stretches = pin.stretches ?? [];
  if (stretches.length === 0) return livePinPayload(pin, endSec);
  const kept = stretches.filter((s) => s.fromSec < endSec - EPS);
  if (kept.length === 0) return null;
  return livePinPayload({ ...pin, stretches: kept }, endSec);
}

/**
 * Rebase a closing live switch onto `base.headId` when an unanswered own
 * ripple trim shifted `endSec` (and any post-trim stretch) on screen.
 */
export function livePinPayloadAt(
  pin: ProgramLivePin,
  endSec: number,
  base: OverlayTimesBase,
): PinShotPayload | null {
  if (base.rippleSteps.length === 0) return livePinPayload(pin, endSec);
  const { pick, startedAtSec, stretches = [], pendingFromSec } = pin;
  if (stretches.length === 0) {
    if (endSec <= startedAtSec) return null;
    const rebased =
      base.headId === null
        ? null
        : undoPendingRippleTimes(base.rippleSteps, {
            start: startedAtSec,
            end: endSec,
            spanStart: startedAtSec,
            spanEnd: endSec,
          });
    if (rebased?.start != null && rebased.end != null && base.headId !== null) {
      return {
        ...pinPayload(pick, rebased.start, rebased.end),
        times_head_id: base.headId,
      };
    }
    return pinPayload(pick, startedAtSec, endSec);
  }
  if (pendingFromSec !== undefined) {
    const splitSec = Math.max(stretches.at(-1)!.fromSec, pendingFromSec);
    if (endSec <= splitSec) {
      return livePinPayload(
        { kind: pin.kind, pick, startedAtSec, stretches },
        endSec,
      );
    }
    const pre =
      splitSec > startedAtSec
        ? livePinPayload(
            { kind: pin.kind, pick, startedAtSec, stretches },
            splitSec,
          )
        : null;
    const rebased =
      base.headId === null
        ? null
        : undoPendingRippleTimes(base.rippleSteps, {
            start: splitSec,
            end: endSec,
            spanStart: splitSec,
            spanEnd: endSec,
          });
    if (rebased?.start != null && rebased.end != null && base.headId !== null) {
      const preWatched =
        pre?.end != null && pre.times_head_id != null
          ? [
              ...(pre.watched ?? []),
              {
                start: pre.start,
                end: pre.end,
                times_head_id: pre.times_head_id,
              },
            ]
          : [];
      return {
        ...pinPayload(pick, rebased.start, rebased.end),
        times_head_id: base.headId,
        ...(preWatched.length > 0 ? { watched: preWatched } : {}),
      };
    }
    const movedPre =
      pre?.end != null
        ? redoPendingRippleSpan(base.rippleSteps, pre.start, pre.end)
        : null;
    if (
      movedPre &&
      movedPre.start <= endSec + EPS &&
      splitSec <= movedPre.end + EPS
    ) {
      return pinPayload(
        pick,
        Math.min(movedPre.start, splitSec),
        Math.max(movedPre.end, endSec),
      );
    }
    // The trim put new audio between the two parts, and one pin can't cover both.
    return pre && splitSec - startedAtSec > endSec - splitSec
      ? pre
      : pinPayload(pick, splitSec, endSec);
  }
  const postStarts = stretches.map((s) =>
    redoPendingRipplePoint(base.rippleSteps, s.fromSec),
  );
  const anchor =
    postStarts.filter((start) => start < endSec - EPS).at(-1) ?? postStarts[0]!;
  const rebased =
    base.headId === null
      ? null
      : undoPendingRippleTimes(base.rippleSteps, {
          end: endSec,
          spanStart: anchor,
          spanEnd: endSec,
        });
  if (rebased?.end != null) {
    return clippedLivePinPayload(pin, rebased.end);
  }
  const nextStart = postStarts.filter((start) => start < endSec - EPS).at(-1);
  if (nextStart === undefined) return null;
  return pinPayload(pick, Math.max(0, nextStart), endSec);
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
