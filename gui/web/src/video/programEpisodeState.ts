import type { ProjectView } from "../types/project";
import type {
  ProgramCameraView,
  ProgramShotView,
  ProgramView,
} from "../types/project.generated";
import type { ProgramCommand, ProgramReply } from "./programCommands";
import {
  anglePayload,
  type NonEmpty,
  type PickRefusal,
  unpinPayload,
} from "./programPayloads";
import {
  applyProgramSwitchIntent,
  closeLivePinAt,
  createProgramSwitchState,
  markShotsReviewed,
  type ProgramSend,
  type ProgramSwitchKeyIntent,
  type ProgramSwitchState,
} from "./programSwitchState";

export type ProgramUiState = {
  readonly projectPath: string;
  readonly selectedShotId: string | null;
  readonly currentReviewShotId: string | null;
  readonly switchState: ProgramSwitchState;
  readonly notice: string | null;
};

export type ProgramStep = {
  readonly state: ProgramUiState;
  readonly send: ProgramCommand | null;
};

const REFUSAL_NOTICE: Readonly<Record<PickRefusal, string>> = {
  camera_unsynced: "",
  no_wide_camera: "No synced wide camera is set.",
  too_few_cameras: "A grid needs at least 2 synced cameras.",
  no_shot_here: "Move the playhead onto a shot to change its angle.",
};

const cameraName = (cam: ProgramCameraView, index: number): string =>
  cam.label.trim() || `Camera ${String(index + 1)}`;

const syncingNotice = (cam: ProgramCameraView, index: number): string =>
  `${cameraName(cam, index)} is still syncing.`;

export function createUiState(
  projectPath: string,
  hasVideo: boolean,
  isPlaying: boolean,
): ProgramUiState {
  return {
    projectPath,
    selectedShotId: null,
    currentReviewShotId: null,
    switchState: createProgramSwitchState({ hasVideo, isPlaying }),
    notice: null,
  };
}

const toCommand = (send: ProgramSend | null): ProgramCommand | null =>
  send === null || send.kind === "refused" ? null : send;

function dropStaleLivePin(
  state: ProgramSwitchState,
  playheadSec: number,
): ProgramSwitchState {
  const pin = state.activeLivePin;
  return pin && playheadSec < pin.startedAtSec
    ? closeLivePinAt(state, pin.startedAtSec).state
    : state;
}

export function reduceEndLivePin(
  prev: ProgramUiState,
  playheadSec: number,
): ProgramStep {
  const pin = prev.switchState.activeLivePin;
  if (!pin) return { state: prev, send: null };
  const endSec = Math.max(
    pin.startedAtSec,
    Number.isFinite(playheadSec) ? playheadSec : 0,
  );
  const closed = closeLivePinAt(prev.switchState, endSec);
  if (closed.audio_only_blocked) return { state: prev, send: null };
  return {
    state: { ...prev, switchState: closed.state, notice: "Ended live pin." },
    send: toCommand(closed.send),
  };
}

function refusal(
  reason: PickRefusal,
  intent: ProgramSwitchKeyIntent,
  cameras: readonly ProgramCameraView[],
): string {
  if (reason !== "camera_unsynced") return REFUSAL_NOTICE[reason];
  const index = "cameraIndex" in intent ? intent.cameraIndex : 0;
  const cam = cameras[index];
  return cam ? syncingNotice(cam, index) : "";
}

export function reduceSwitchIntent(
  prev: ProgramUiState,
  intent: ProgramSwitchKeyIntent,
  playheadSec: number,
  program: Pick<ProgramView, "cameras" | "shots">,
): ProgramStep {
  const base = {
    ...prev,
    switchState: dropStaleLivePin(prev.switchState, playheadSec),
  };
  if (!base.switchState.isPlaying && base.switchState.activeLivePin) {
    return reduceEndLivePin(base, playheadSec);
  }
  if (intent.kind === "preview_camera") {
    const cam = program.cameras[intent.cameraIndex];
    if (cam && !cam.synced) {
      return {
        state: { ...base, notice: syncingNotice(cam, intent.cameraIndex) },
        send: null,
      };
    }
  }
  const result = applyProgramSwitchIntent({
    state: base.switchState,
    intent,
    playheadSec,
    program,
  });
  if (result.audio_only_blocked) return { state: base, send: null };

  let notice = base.notice;
  let selectedShotId = base.selectedShotId;
  if (intent.kind === "camera_out_of_range") {
    notice = `Camera ${String(intent.digit)} is not configured (${String(intent.cameraCount)} available).`;
  } else if (result.send?.kind === "refused") {
    notice = refusal(result.send.reason, intent, program.cameras);
  } else if (intent.kind === "preview_camera") {
    const cam = program.cameras[intent.cameraIndex];
    const name = cam
      ? cameraName(cam, intent.cameraIndex)
      : `Camera ${String(intent.digit)}`;
    notice = `Previewing ${name} (Esc to clear).`;
  } else if (intent.kind === "clear_preview") {
    notice = null;
  }
  if (result.send?.kind === "angle") {
    selectedShotId = result.send.payload.shot_id;
  }
  return {
    state: { ...base, switchState: result.state, selectedShotId, notice },
    send: toCommand(result.send),
  };
}

export function reviewCommand(
  shots: readonly ProgramShotView[],
  ids?: readonly string[],
): ProgramCommand | null {
  const payload = markShotsReviewed(shots, ids);
  return payload ? { kind: "review", payload } : null;
}

export function togglePinCommand(shot: ProgramShotView): ProgramCommand {
  if (shot.source === "pinned") {
    const ids: NonEmpty<string> = [shot.id];
    return { kind: "unpin", payload: unpinPayload(ids) };
  }
  return {
    kind: "angle",
    payload: anglePayload(shot.id, { cam: shot.cam, also: shot.also }),
  };
}

export function replyNotice(
  command: ProgramCommand,
  reply: ProgramReply,
): string | null {
  if (!reply.changed) return null;
  switch (command.kind) {
    case "mode":
      return command.payload.mode === "auto"
        ? reply.summary
        : "Manual camera selection active.";
    case "pin":
      return "Pinned live switch.";
    case "angle":
      return "Updated shot angle.";
    case "unpin":
      return reply.stillLocked.length > 0 ? reply.summary : "Unpinned shot.";
    case "review":
      return command.payload.shot_ids.length === 1
        ? "Marked shot reviewed."
        : "All director switches reviewed.";
  }
}

export function extractEpisodeProgramShotIds(
  project: Pick<ProjectView, "video"> | null | undefined,
): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const shot of project?.video?.shots ?? []) {
    const clean = shot.id.trim();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    out.push(clean);
  }
  return out;
}
