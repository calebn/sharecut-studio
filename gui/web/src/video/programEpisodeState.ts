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

function ownGet<V>(record: Readonly<Record<string, V>>, key: string): V | null {
  return Object.hasOwn(record, key) ? (record[key] ?? null) : null;
}

export function mapCameraDescriptors(
  rawCameras: readonly VideoCameraResponse[],
  speakerByTrack: Readonly<Record<string, string>>,
): ProgramCameraDescriptor[] {
  return rawCameras.map((cam) => {
    const speaker = ownGet(speakerByTrack, cam.follows_track_id)?.trim();
    const synced = cam.media.some((m) => m.synced);
    return speaker
      ? {
          cameraId: cam.camera_id,
          label: cam.label.trim() || cam.camera_id,
          synced,
          speakerName: speaker,
        }
      : {
          cameraId: cam.camera_id,
          label: cam.label.trim() || cam.camera_id,
          synced,
        };
  });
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

export function reduceSwitchIntent(
  prev: ProgramEpisodeState,
  intent: ProgramSwitchKeyIntent,
  playheadSec: number,
  cameras: readonly ProgramCameraDescriptor[],
  durationSec: number,
): ProgramEpisodeState {
  const result = applyProgramSwitchIntent({
    state: prev.switchState,
    intent,
    playheadSec,
    cameras,
    activeShotId: prev.selectedShotId ?? prev.shots[0]?.shotId ?? null,
  });
  if (result.audio_only_blocked) return prev;

  let nextShots = prev.shots;
  let nextSelectedId = prev.selectedShotId;
  let nextNotice: string | null = prev.notice;

  if (intent.kind === "camera_out_of_range") {
    nextNotice = `Camera ${String(intent.digit)} is not configured (${String(cameras.length)} available).`;
  } else if (result.command?.type === "SetShotAngle") {
    const resolved = resolveTargetFields(result.command.target, cameras);
    const targetShotId = result.command.shotId;
    const exists =
      targetShotId !== null &&
      prev.shots.some((s) => s.shotId === targetShotId);
    if (exists && targetShotId) {
      nextShots = prev.shots.map((shot) =>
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
      const newId = `shot-pin-${String(prev.shots.length + 1)}`;
      const endSec = Math.max(
        playheadSec + 4,
        Math.min(durationSec, playheadSec + 4),
      );
      nextShots = [
        ...prev.shots,
        {
          shotId: newId,
          startSec: playheadSec,
          endSec: Math.max(playheadSec, endSec),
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
    const resolved = resolveTargetFields(result.command.target, cameras);
    const newId = `shot-live-${String(prev.shots.length + 1)}`;
    nextShots = [
      ...prev.shots,
      {
        shotId: newId,
        startSec: result.command.startSec,
        endSec: result.command.endSec,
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
    ];
    nextSelectedId = newId;
    nextNotice = "Pinned live switch shot.";
  } else if (intent.kind === "preview_camera") {
    nextNotice = `Previewing ${cameras[intent.cameraIndex]?.label ?? `Camera ${String(intent.digit)}`} (Esc to clear).`;
  } else if (intent.kind === "clear_preview") {
    nextNotice = null;
  }

  return {
    ...prev,
    shots: nextShots,
    selectedShotId: nextSelectedId,
    switchState: result.state,
    notice: nextNotice,
  };
}

export function reduceEndLivePin(
  prev: ProgramEpisodeState,
  endSec: number,
  cameras: readonly ProgramCameraDescriptor[],
): ProgramEpisodeState {
  const closed = closeLivePinAt(prev.switchState, endSec);
  if (closed.audio_only_blocked) return prev;
  let nextShots = prev.shots;
  let nextSelected = prev.selectedShotId;
  if (closed.command?.type === "PinShot") {
    const resolved = resolveTargetFields(closed.command.target, cameras);
    const newId = `shot-live-${String(prev.shots.length + 1)}`;
    nextShots = [
      ...prev.shots,
      {
        shotId: newId,
        startSec: closed.command.startSec,
        endSec: closed.command.endSec,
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
    ];
    nextSelected = newId;
  }
  return {
    ...prev,
    shots: nextShots,
    selectedShotId: nextSelected,
    switchState: closed.state,
    notice: "Ended live pin.",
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
