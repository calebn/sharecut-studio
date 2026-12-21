/**
 * Pure episode program-switching state transitions (`#6266`, VID-09 Slice 4).
 *
 * Bridges `VideoCameraResponse` + `programSwitchState` transitions into immutable
 * shot/pin state updates without touching React, DOM, window, or storage APIs.
 */

import type { VideoCameraResponse } from "../api";
import {
  applyProgramSwitchIntent,
  closeLivePinAt,
  createProgramSwitchState,
  type DirectorReviewShotInput,
  markShotsReviewed,
  PROGRAM_GRID_CYCLE,
  type ProgramGridLayout,
  type ProgramPinTarget,
  type ProgramSwitchKeyIntent,
  type ProgramSwitchState,
} from "./programSwitchState";
import type {
  ProgramCameraDescriptor,
  ProgramLayout,
  ProgramMode,
  ShotInspectorInputData,
} from "./videoProgramViewModel";

export const DEFAULT_PROGRAM_DURATION_SEC = 16;

export type ProgramEpisodeState = {
  readonly projectPath: string;
  readonly programMode: ProgramMode;
  readonly directorHasRun: boolean;
  readonly shots: readonly ShotInspectorInputData[];
  readonly selectedShotId: string | null;
  readonly currentReviewShotId: string | null;
  readonly switchState: ProgramSwitchState;
  readonly notice: string | null;
};

export type WireProgramMode = "auto" | "manual";

export type SetProgramModeCommandPayload = {
  readonly mode: WireProgramMode;
};

export type PinShotCommandPayload = {
  readonly cam: string;
  readonly start: number;
  readonly end: number;
  readonly also: readonly string[];
};

export type UnpinShotsCommandPayload = {
  readonly shot_ids: readonly string[];
};

export type SetShotAngleCommandPayload = {
  readonly shot_id: string;
  readonly cam: string;
  readonly also: readonly string[];
};

export type MarkShotsReviewedCommandPayload = {
  readonly shot_ids?: readonly string[];
};

function ownGet<V>(record: Readonly<Record<string, V>>, key: string): V | null {
  return Object.hasOwn(record, key) ? (record[key] ?? null) : null;
}

function uniqueNonEmptyStrings(
  items: readonly string[],
  exclude?: string,
): string[] {
  const seen = new Set<string>(exclude ? [exclude] : []);
  const out: string[] = [];
  for (const raw of items) {
    const clean = raw.trim();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    out.push(clean);
  }
  return out;
}

function normalizeAlsoCameras(
  primaryCameraId: string,
  also?: readonly string[],
): string[] {
  if (!also || also.length === 0) return [];
  return uniqueNonEmptyStrings(also, primaryCameraId.trim());
}

function layoutForAlsoCount(count: number): ProgramLayout {
  if (count === 1) return "split_2up";
  if (count === 2) return "grid_3up";
  if (count >= 3) return "grid_4up";
  return "single";
}

export function buildSetProgramModePayload(
  mode: ProgramMode,
): SetProgramModeCommandPayload {
  return { mode: mode === "manual" ? "manual" : "auto" };
}

export function buildPinShotPayload(
  shot: Pick<ShotInspectorInputData, "cameraId" | "startSec" | "endSec"> & {
    readonly alsoCameraIds?: readonly string[];
  },
): PinShotCommandPayload | null {
  const cam = shot.cameraId?.trim() ?? "";
  if (!cam) return null;
  if (
    !Number.isFinite(shot.startSec) ||
    !Number.isFinite(shot.endSec) ||
    shot.startSec < 0 ||
    shot.endSec <= shot.startSec
  ) {
    return null;
  }
  return {
    cam,
    start: shot.startSec,
    end: shot.endSec,
    also: normalizeAlsoCameras(cam, shot.alsoCameraIds),
  };
}

export function buildUnpinShotsPayload(
  shotIds: readonly string[],
): UnpinShotsCommandPayload | null {
  const cleanIds = uniqueNonEmptyStrings(shotIds);
  return cleanIds.length > 0 ? { shot_ids: cleanIds } : null;
}

export function buildSetShotAnglePayload(
  shotId: string,
  cameraId: string,
  also?: readonly string[],
): SetShotAngleCommandPayload | null {
  const cleanShotId = shotId.trim();
  const cleanCam = cameraId.trim();
  if (!cleanShotId || !cleanCam) return null;
  return {
    shot_id: cleanShotId,
    cam: cleanCam,
    also: normalizeAlsoCameras(cleanCam, also),
  };
}

export function buildMarkShotsReviewedPayload(
  shotIds?: readonly string[],
): MarkShotsReviewedCommandPayload | null {
  if (shotIds === undefined) return {};
  const cleanIds = uniqueNonEmptyStrings(shotIds);
  return cleanIds.length > 0 ? { shot_ids: cleanIds } : null;
}

function isGridLayout(
  layout: ProgramLayout | null | undefined,
): layout is ProgramGridLayout {
  return (
    layout !== null &&
    layout !== undefined &&
    (PROGRAM_GRID_CYCLE as readonly string[]).includes(layout)
  );
}

/** Deduplicates blank or repeated `camera_id` values before view-model validation. */
export function mapCameraDescriptors(
  rawCameras: readonly VideoCameraResponse[],
  speakerByTrack: Readonly<Record<string, string>>,
): ProgramCameraDescriptor[] {
  const seenIds = new Set<string>();
  const result: ProgramCameraDescriptor[] = [];
  for (const cam of rawCameras) {
    const cleanId = cam.camera_id.trim();
    if (!cleanId || seenIds.has(cleanId)) continue;
    seenIds.add(cleanId);
    const speaker = ownGet(speakerByTrack, cam.follows_track_id)?.trim();
    const synced = cam.media.some((m) => m.synced);
    result.push(
      speaker
        ? {
            cameraId: cleanId,
            label: cam.label.trim() || cleanId,
            synced,
            speakerName: speaker,
          }
        : {
            cameraId: cleanId,
            label: cam.label.trim() || cleanId,
            synced,
          },
    );
  }
  return result;
}

export function nextShotId(
  shots: readonly ShotInspectorInputData[],
  prefix: string,
): string {
  const existing = new Set(shots.map((s) => s.shotId));
  let counter = shots.length + 1;
  while (existing.has(`${prefix}-${String(counter)}`)) {
    counter += 1;
  }
  return `${prefix}-${String(counter)}`;
}

export function findShotIdAtPlayhead(
  shots: readonly ShotInspectorInputData[],
  playheadSec: number,
  selectedShotId: string | null,
  durationSec: number,
): string | null {
  if (shots.length === 0 || !Number.isFinite(playheadSec) || playheadSec < 0) {
    return null;
  }
  const atEpisodeEnd =
    Number.isFinite(durationSec) &&
    durationSec > 0 &&
    playheadSec >= durationSec;
  const covers = (shot: ShotInspectorInputData): boolean =>
    (shot.startSec <= playheadSec && playheadSec < shot.endSec) ||
    (atEpisodeEnd && playheadSec === shot.endSec);

  if (selectedShotId) {
    const selected = shots.find((s) => s.shotId === selectedShotId);
    if (selected && covers(selected)) return selected.shotId;
  }
  for (let i = shots.length - 1; i >= 0; i -= 1) {
    const shot = shots[i];
    if (shot && covers(shot)) return shot.shotId;
  }
  return null;
}

export function buildInitialAutoShots(
  cameras: readonly ProgramCameraDescriptor[],
  totalDurationSec: number,
): ShotInspectorInputData[] {
  const synced = cameras.filter((c) => c.synced);
  if (synced.length < 2) return [];
  const safeDur =
    Number.isFinite(totalDurationSec) && totalDurationSec >= 4
      ? totalDurationSec
      : DEFAULT_PROGRAM_DURATION_SEC;
  const count = Math.min(synced.length * 2, 4);
  const seg = Number((safeDur / count).toFixed(2));
  return Array.from({ length: count }, (_, idx) => {
    const cam = synced[idx % synced.length]!;
    const startSec = Number((idx * seg).toFixed(2));
    const endSec =
      idx === count - 1
        ? Number(safeDur.toFixed(2))
        : Number(((idx + 1) * seg).toFixed(2));
    return {
      shotId: `shot-auto-${String(idx + 1)}`,
      startSec,
      endSec: Math.max(startSec, endSec),
      origin: "auto",
      kind: "camera",
      cameraId: cam.cameraId,
      layout: "single",
      reason: idx % 2 === 0 ? "active_speaker" : "cut_lead",
      pinned: false,
      reviewed: false,
      speakerName: cam.speakerName ?? null,
    };
  });
}

function resolveTargetFields(
  target: ProgramPinTarget,
  cameras: readonly ProgramCameraDescriptor[],
): {
  readonly cameraId: string | null;
  readonly layout: ProgramLayout;
  readonly reason: string;
  readonly speakerName: string | null;
} {
  if (target.kind === "wide") {
    return {
      cameraId: null,
      layout: "wide",
      reason: "default_wide",
      speakerName: null,
    };
  }
  if (target.kind === "grid") {
    return {
      cameraId: null,
      layout: target.layout,
      reason: "layout_override",
      speakerName: null,
    };
  }
  const cam =
    (target.cameraId
      ? cameras.find((c) => c.cameraId === target.cameraId)
      : undefined) ?? cameras[target.cameraIndex];
  return {
    cameraId: cam?.cameraId ?? target.cameraId ?? null,
    layout: "single",
    reason: "manual_pin",
    speakerName: cam?.speakerName ?? null,
  };
}

function unpinnedReason(layout: ProgramLayout | null | undefined): string {
  if (layout === "wide") return "default_wide";
  if (isGridLayout(layout)) return "layout_override";
  return "active_speaker";
}

export function createEpisodeState(
  projectPath: string,
  hasVideo: boolean,
  isPlaying: boolean,
  initialMode: ProgramMode,
  initialShots: readonly ShotInspectorInputData[],
): ProgramEpisodeState {
  const firstShot = initialShots[0] ?? null;
  return {
    projectPath,
    programMode: initialMode,
    directorHasRun: initialShots.length > 0,
    shots: initialShots,
    selectedShotId: firstShot?.shotId ?? null,
    currentReviewShotId: null,
    switchState: createProgramSwitchState({ hasVideo, isPlaying }),
    notice: null,
  };
}

export function toReviewInputs(
  shots: readonly ShotInspectorInputData[],
): DirectorReviewShotInput[] {
  return shots.map((s) => ({
    id: s.shotId,
    startSec: s.startSec,
    endSec: s.endSec,
    origin: s.origin,
    kind: s.kind,
    reviewed: s.reviewed,
  }));
}

function appendLivePinShot(
  shots: readonly ShotInspectorInputData[],
  target: ProgramPinTarget,
  startSec: number,
  endSec: number,
  cameras: readonly ProgramCameraDescriptor[],
): {
  readonly shots: readonly ShotInspectorInputData[];
  readonly newId: string;
} {
  const resolved = resolveTargetFields(target, cameras);
  const newId = nextShotId(shots, "shot-live");
  return {
    newId,
    shots: [
      ...shots,
      {
        shotId: newId,
        startSec,
        endSec,
        origin: "pinned",
        kind: "camera",
        cameraId: resolved.cameraId,
        layout: resolved.layout,
        reason: "live_switch",
        speakerName: resolved.speakerName,
        pinned: true,
        reviewed: false,
        lockedBy: "pin",
      },
    ],
  };
}

function normalizeStaleLivePin(
  prev: ProgramEpisodeState,
  playheadSec: number,
  cameras: readonly ProgramCameraDescriptor[],
): ProgramEpisodeState {
  const pin = prev.switchState.activeLivePin;
  if (!pin) return prev;
  if (prev.switchState.isPlaying && playheadSec >= pin.startedAtSec) {
    return prev;
  }
  const safeEnd = Math.max(pin.startedAtSec, playheadSec);
  const closed = closeLivePinAt(prev.switchState, safeEnd);
  if (!closed.command || closed.command.type !== "PinShot") {
    return { ...prev, switchState: closed.state };
  }
  const appended = appendLivePinShot(
    prev.shots,
    closed.command.target,
    closed.command.startSec,
    closed.command.endSec,
    cameras,
  );
  return {
    ...prev,
    shots: appended.shots,
    selectedShotId: appended.newId,
    switchState: closed.state,
  };
}

export function reduceSwitchIntent(
  prev: ProgramEpisodeState,
  intent: ProgramSwitchKeyIntent,
  playheadSec: number,
  cameras: readonly ProgramCameraDescriptor[],
  durationSec: number,
): ProgramEpisodeState {
  if (intent.kind === "pin_camera" || intent.kind === "preview_camera") {
    const cam = cameras[intent.cameraIndex];
    if (cam && !cam.synced) {
      return {
        ...prev,
        notice: `${cam.label} is still syncing.`,
      };
    }
  }

  const normalizedPrev = normalizeStaleLivePin(prev, playheadSec, cameras);
  const activeShotId = normalizedPrev.switchState.isPlaying
    ? (normalizedPrev.selectedShotId ?? normalizedPrev.shots[0]?.shotId ?? null)
    : findShotIdAtPlayhead(
        normalizedPrev.shots,
        playheadSec,
        normalizedPrev.selectedShotId,
        durationSec,
      );

  const result = applyProgramSwitchIntent({
    state: normalizedPrev.switchState,
    intent,
    playheadSec,
    cameras,
    activeShotId,
  });
  if (result.audio_only_blocked) return normalizedPrev;

  let nextShots = normalizedPrev.shots;
  let nextSelectedId = normalizedPrev.selectedShotId;
  let nextNotice: string | null = normalizedPrev.notice;

  if (intent.kind === "camera_out_of_range") {
    nextNotice = `Camera ${String(intent.digit)} is not configured (${String(cameras.length)} available).`;
  } else if (result.command?.type === "SetShotAngle") {
    const resolved = resolveTargetFields(result.command.target, cameras);
    const targetShotId = result.command.shotId;
    const exists =
      targetShotId !== null &&
      normalizedPrev.shots.some((s) => s.shotId === targetShotId);
    if (exists && targetShotId) {
      nextShots = normalizedPrev.shots.map((shot) =>
        shot.shotId === targetShotId
          ? {
              ...shot,
              origin: "pinned",
              kind: "camera",
              cameraId: resolved.cameraId,
              layout: resolved.layout,
              reason: resolved.reason,
              speakerName: resolved.speakerName,
              pinned: true,
              lockedBy: "pin",
            }
          : shot,
      );
      nextSelectedId = targetShotId;
    } else {
      const newId = nextShotId(normalizedPrev.shots, "shot-pin");
      const boundedEnd =
        Number.isFinite(durationSec) && durationSec > playheadSec
          ? Math.min(durationSec, playheadSec + 4)
          : playheadSec + 4;
      nextShots = [
        ...normalizedPrev.shots,
        {
          shotId: newId,
          startSec: playheadSec,
          endSec: Math.max(playheadSec, boundedEnd),
          origin: "pinned",
          kind: "camera",
          cameraId: resolved.cameraId,
          layout: resolved.layout,
          reason: resolved.reason,
          speakerName: resolved.speakerName,
          pinned: true,
          reviewed: false,
          lockedBy: "pin",
        },
      ];
      nextSelectedId = newId;
    }
    nextNotice = "Updated shot angle.";
  } else if (result.command?.type === "PinShot") {
    const appended = appendLivePinShot(
      normalizedPrev.shots,
      result.command.target,
      result.command.startSec,
      result.command.endSec,
      cameras,
    );
    nextShots = appended.shots;
    nextSelectedId = appended.newId;
    nextNotice = "Pinned live switch shot.";
  } else if (intent.kind === "preview_camera") {
    nextNotice = `Previewing ${cameras[intent.cameraIndex]?.label ?? `Camera ${String(intent.digit)}`} (Esc to clear).`;
  } else if (intent.kind === "clear_preview") {
    nextNotice = null;
  }

  return {
    ...normalizedPrev,
    shots: nextShots,
    selectedShotId: nextSelectedId,
    switchState: result.state,
    notice: nextNotice,
  };
}

export function resolveEndLivePinTransition(
  prev: ProgramEpisodeState,
  playheadSec: number,
  cameras: readonly ProgramCameraDescriptor[],
): {
  readonly state: ProgramEpisodeState;
  readonly pinPayload: PinShotCommandPayload | null;
} {
  const pin = prev.switchState.activeLivePin;
  if (!pin) return { state: prev, pinPayload: null };
  const endSec = Math.max(
    pin.startedAtSec,
    Number.isFinite(playheadSec) && playheadSec >= 0 ? playheadSec : 0,
  );
  const closed = closeLivePinAt(prev.switchState, endSec);
  if (closed.audio_only_blocked) return { state: prev, pinPayload: null };
  let nextShots = prev.shots;
  let nextSelected = prev.selectedShotId;
  let pinPayload: PinShotCommandPayload | null = null;
  if (closed.command?.type === "PinShot") {
    const appended = appendLivePinShot(
      prev.shots,
      closed.command.target,
      closed.command.startSec,
      closed.command.endSec,
      cameras,
    );
    nextShots = appended.shots;
    nextSelected = appended.newId;
    const newShot = appended.shots[appended.shots.length - 1];
    pinPayload = newShot ? buildPinShotPayload(newShot) : null;
  }
  return {
    state: {
      ...prev,
      shots: nextShots,
      selectedShotId: nextSelected,
      switchState: closed.state,
      notice: "Ended live pin.",
    },
    pinPayload,
  };
}

export function reduceEndLivePin(
  prev: ProgramEpisodeState,
  playheadSec: number,
  cameras: readonly ProgramCameraDescriptor[],
): ProgramEpisodeState {
  return resolveEndLivePinTransition(prev, playheadSec, cameras).state;
}

export function reduceReangleShot(
  prev: ProgramEpisodeState,
  shotId: string,
  cameraId: string,
  also?: readonly string[],
  cameras?: readonly ProgramCameraDescriptor[],
): ProgramEpisodeState {
  const cleanShotId = shotId.trim();
  const cleanCam = cameraId.trim();
  if (!cleanShotId || !cleanCam) return prev;
  if (!prev.shots.some((s) => s.shotId === cleanShotId)) return prev;
  const cleanAlso = normalizeAlsoCameras(cleanCam, also);
  const layout = layoutForAlsoCount(cleanAlso.length);
  const reason = cleanAlso.length > 0 ? "layout_override" : "manual_pin";
  const matchedCam = cameras?.find((c) => c.cameraId === cleanCam);
  return {
    ...prev,
    shots: prev.shots.map((shot) =>
      shot.shotId === cleanShotId
        ? {
            ...shot,
            origin: "pinned",
            kind: "camera",
            cameraId: cleanCam,
            layout,
            reason,
            speakerName: matchedCam?.speakerName ?? shot.speakerName ?? null,
            pinned: true,
            lockedBy: "pin",
          }
        : shot,
    ),
    selectedShotId: cleanShotId,
    notice: "Updated shot angle.",
  };
}

export function reduceMarkReviewed(
  prev: ProgramEpisodeState,
  shotIds?: readonly string[],
): ProgramEpisodeState {
  if (prev.shots.length === 0) return prev;
  if (
    shotIds &&
    !shotIds.some((id) => prev.shots.some((s) => s.shotId === id))
  ) {
    return prev;
  }
  const cmd = markShotsReviewed(toReviewInputs(prev.shots), shotIds);
  if (cmd.shotIds.length === 0) return prev;
  const ids = new Set(cmd.shotIds);
  return {
    ...prev,
    shots: prev.shots.map((shot) =>
      ids.has(shot.shotId) ? { ...shot, reviewed: true } : shot,
    ),
    currentReviewShotId: shotIds ? prev.currentReviewShotId : null,
    notice: shotIds
      ? "Marked shot reviewed."
      : "All director switches reviewed.",
  };
}

export function reduceDirectTheShow(
  prev: ProgramEpisodeState,
  cameras: readonly ProgramCameraDescriptor[],
  durationSec: number,
): ProgramEpisodeState {
  const generated =
    prev.shots.length > 0
      ? prev.shots
      : buildInitialAutoShots(cameras, durationSec);
  const nextSelected = generated[0]?.shotId ?? prev.selectedShotId;
  return {
    ...prev,
    programMode:
      prev.programMode === "manual" ? "auto_director" : prev.programMode,
    directorHasRun: true,
    shots: generated,
    selectedShotId: nextSelected,
    notice:
      generated.length > 0
        ? `Directed ${String(generated.length)} shots across ${String(cameras.filter((c) => c.synced).length)} cameras.`
        : "Director armed.",
  };
}

export function planToggleShotPinCommand(
  shots: readonly ShotInspectorInputData[],
  shotId: string,
):
  | { readonly type: "UnpinShots"; readonly payload: UnpinShotsCommandPayload }
  | { readonly type: "PinShot"; readonly payload: PinShotCommandPayload }
  | null {
  const target = shots.find((s) => s.shotId === shotId);
  if (!target) return null;
  if (target.pinned) {
    const payload = buildUnpinShotsPayload([shotId]);
    return payload ? { type: "UnpinShots", payload } : null;
  }
  const payload = buildPinShotPayload(target);
  return payload ? { type: "PinShot", payload } : null;
}

export function reduceToggleShotPin(
  prev: ProgramEpisodeState,
  shotId: string,
): ProgramEpisodeState {
  if (!prev.shots.some((s) => s.shotId === shotId)) return prev;
  return {
    ...prev,
    shots: prev.shots.map((shot) => {
      if (shot.shotId !== shotId) return shot;
      const nextPinned = !shot.pinned;
      if (nextPinned) {
        return {
          ...shot,
          origin: "pinned",
          pinned: true,
          reason:
            unpinnedReason(shot.layout) === "active_speaker"
              ? "manual_pin"
              : unpinnedReason(shot.layout),
          lockedBy: "pin",
        };
      }
      return {
        ...shot,
        origin: "auto",
        pinned: false,
        reason: unpinnedReason(shot.layout),
        lockedBy: shot.reviewed ? "reviewed" : null,
      };
    }),
  };
}

/**
 * Extract unique ordered shot IDs from `project.video.program.shots` when the
 * serialized episode payload includes them, returning `[]` otherwise.
 */
export function extractEpisodeProgramShotIds(project: unknown): string[] {
  if (!project || typeof project !== "object") return [];
  const video = (project as { readonly video?: unknown }).video;
  if (!video || typeof video !== "object") return [];
  const program = (video as { readonly program?: unknown }).program;
  if (!program || typeof program !== "object") return [];
  const shots = (program as { readonly shots?: unknown }).shots;
  if (!Array.isArray(shots)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const shot of shots) {
    if (!shot || typeof shot !== "object") continue;
    const candidate = shot as {
      readonly id?: unknown;
      readonly shotId?: unknown;
    };
    const rawId = candidate.id ?? candidate.shotId;
    if (typeof rawId !== "string") continue;
    const clean = rawId.trim();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    out.push(clean);
  }
  return out;
}
