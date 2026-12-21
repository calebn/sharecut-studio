import type { ProgramSession } from "../state/programSessionSlice";
import type { ProjectView } from "../types/project";
import type {
  ProgramCameraView,
  ProgramShotView,
  ProgramView,
} from "../types/project.generated";
import type { ProgramCommand, ProgramReply } from "./programCommands";
import {
  activeShotAt,
  anglePayload,
  type PickRefusal,
  pinPayload,
  resolvePick,
} from "./programPayloads";
import {
  applyProgramSwitchIntent,
  closeLivePinAt,
  markShotsReviewed,
  type ProgramSend,
  type ProgramSwitchKeyIntent,
  type ProgramSwitchState,
  pickWant,
} from "./programSwitchState";

export type ProgramStep = {
  readonly session: ProgramSession;
  readonly send: ProgramCommand | null;
  readonly notice: string | null;
};

const REFUSAL_NOTICE: Readonly<Record<PickRefusal, string>> = {
  camera_unsynced: "",
  no_wide_camera: "No synced wide camera is set.",
  too_few_cameras: "A grid needs at least 2 synced cameras.",
};

const NO_CHANGE_NOTICE: Readonly<
  Record<ProgramCommand["kind"], string | null>
> = {
  mode: null,
  pin: "That switch is already pinned.",
  angle: "That shot already shows this angle.",
  unpin: "Nothing to unpin.",
  review: "Already reviewed.",
};

const cameraName = (cam: ProgramCameraView, index: number): string =>
  cam.label.trim() || `Camera ${String(index + 1)}`;

const syncingNotice = (cam: ProgramCameraView, index: number): string =>
  `${cameraName(cam, index)} is still syncing.`;

export function switchStateOf(
  session: ProgramSession,
  isPlaying: boolean,
): ProgramSwitchState {
  return {
    hasVideo: true,
    isPlaying,
    activeLivePin: session.livePin,
    previewCameraIndex: session.previewIndex,
    activeGridLayout: session.gridLayout,
  };
}

function withSwitchState(
  session: ProgramSession,
  state: ProgramSwitchState,
): ProgramSession {
  return {
    ...session,
    livePin: state.activeLivePin,
    previewIndex: state.previewCameraIndex,
    gridLayout: state.activeGridLayout,
  };
}

const toCommand = (send: ProgramSend | null): ProgramCommand | null =>
  send === null || send.kind === "refused" ? null : send;

export function reduceEndLivePin(
  prev: ProgramSession,
  playheadSec: number,
): ProgramStep {
  const pin = prev.livePin;
  if (!pin) return { session: prev, send: null, notice: null };
  const endSec = Math.max(
    pin.startedAtSec,
    Number.isFinite(playheadSec) ? playheadSec : 0,
  );
  const closed = closeLivePinAt(switchStateOf(prev, true), endSec);
  return {
    session: withSwitchState(prev, closed.state),
    send: toCommand(closed.send),
    notice: null,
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

export const outOfRangeNotice = (digit: number, count: number): string =>
  `Camera ${String(digit)} isn't set up. This show has ${String(count)} ${count === 1 ? "camera" : "cameras"}.`;

export function reduceRangePin(
  prev: ProgramSession,
  intent: ProgramSwitchKeyIntent,
  span: { readonly start: number; readonly end: number },
  program: Pick<ProgramView, "cameras" | "shots">,
  shotId?: string,
): ProgramStep {
  if (intent.kind === "camera_out_of_range") {
    return {
      session: prev,
      send: null,
      notice: outOfRangeNotice(intent.digit, intent.cameraCount),
    };
  }
  const { want, nextGridLayout } = pickWant(
    intent,
    prev.gridLayout,
    program.cameras,
  );
  const lead = activeShotAt(program.shots, span.start)?.cam ?? null;
  const pick = resolvePick(program.cameras, want, lead);
  if (typeof pick === "string") {
    return {
      session: prev,
      send: null,
      notice: refusal(pick, intent, program.cameras),
    };
  }
  return {
    session: { ...prev, gridLayout: nextGridLayout, previewIndex: null },
    send:
      shotId === undefined
        ? { kind: "pin", payload: pinPayload(pick, span.start, span.end) }
        : { kind: "angle", payload: anglePayload(shotId, pick) },
    notice: null,
  };
}

export function reduceSwitchIntent(
  prev: ProgramSession,
  intent: ProgramSwitchKeyIntent,
  playheadSec: number,
  program: Pick<ProgramView, "cameras" | "shots">,
  isPlaying: boolean,
): ProgramStep {
  if (intent.kind === "preview_camera") {
    const cam = program.cameras[intent.cameraIndex];
    if (cam && !cam.synced) {
      return {
        session: prev,
        send: null,
        notice: syncingNotice(cam, intent.cameraIndex),
      };
    }
  }
  const result = applyProgramSwitchIntent({
    state: switchStateOf(prev, isPlaying),
    intent,
    playheadSec,
    program,
  });
  let notice: string | null = null;
  if (intent.kind === "camera_out_of_range") {
    notice = outOfRangeNotice(intent.digit, intent.cameraCount);
  } else if (result.send?.kind === "refused") {
    notice = refusal(result.send.reason, intent, program.cameras);
  }
  return {
    session: withSwitchState(prev, result.state),
    send: toCommand(result.send),
    notice,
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
    return { kind: "unpin", payload: { shot_ids: [shot.id] } };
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
  if (reply.queued) return null;
  if (reply.stillLocked.length > 0) return reply.summary;
  if (!reply.changed) return NO_CHANGE_NOTICE[command.kind];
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
      return "Unpinned shot.";
    case "review":
      return command.payload.shot_ids?.length === 1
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
