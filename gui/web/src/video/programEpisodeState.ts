import type { ProgramSession } from "../state/programSessionSlice";
import type { ProgramShotView, ProgramView } from "../types/project.generated";
import { cameraName } from "./cameraNames";
import { cameraOutOfSync } from "./cameraSync";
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

/** The cameras and shots that a press works on. */
type SwitchedProgram = Pick<ProgramView, "cameras" | "shots"> & {
  /** `camerasFitting`, for what a refused press says of a camera out of sync. */
  readonly fitting?: string | null;
};

export type ProgramStep = {
  readonly session: ProgramSession;
  readonly send: ProgramCommand | null;
  readonly notice: string | null;
};

const REFUSAL_NOTICE: Readonly<Record<PickRefusal, string>> = {
  camera_unsynced: "",
  no_wide_camera: "No camera shows everyone yet. Set one in Video, Cameras.",
  wide_unsynced: "The camera that shows everyone isn't synced yet.",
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

/** Has an open switch go on from *playheadSec* in the show as it is at *headId*, after an edit. */
export function reduceEditedLivePin(
  prev: ProgramSession,
  playheadSec: number,
  headId: string,
): ProgramSession {
  const pin = prev.livePin;
  // It began over an own trim that was on its way, and that has landed by this step.
  if (!pin?.stretches) return reduceLivePinHead(prev, headId);
  const { pendingFromSec, ...rest } = pin;
  const minFrom = pin.stretches.at(-1)?.fromSec ?? pin.startedAtSec;
  const rawFrom = pendingFromSec !== undefined ? pendingFromSec : playheadSec;
  const fromSec = Math.max(minFrom, rawFrom);
  return {
    ...prev,
    livePin: {
      ...rest,
      stretches: [...pin.stretches, { fromSec, headId }],
    },
  };
}

/** Marks or clears where an unanswered ripple trim began mid-switch. */
export function reducePendingRippleLivePin(
  prev: ProgramSession,
  playheadSec: number,
  active: boolean,
): ProgramSession {
  const pin = prev.livePin;
  if (!pin?.stretches) return prev;
  if (!active) {
    if (pin.pendingFromSec === undefined) return prev;
    const { pendingFromSec: _drop, ...rest } = pin;
    return { ...prev, livePin: rest };
  }
  if (pin.pendingFromSec !== undefined) return prev;
  const minFrom = pin.stretches.at(-1)?.fromSec ?? pin.startedAtSec;
  const safeSec = Number.isFinite(playheadSec) ? playheadSec : 0;
  return {
    ...prev,
    livePin: { ...pin, pendingFromSec: Math.max(minFrom, safeSec) },
  };
}

/** Notes in which show a switch that just began reads its times. */
export function reduceLivePinHead(
  prev: ProgramSession,
  headId: string | null,
): ProgramSession {
  const pin = prev.livePin;
  if (!pin || pin.stretches || headId === null) return prev;
  return {
    ...prev,
    livePin: { ...pin, stretches: [{ fromSec: pin.startedAtSec, headId }] },
  };
}

function refusal(
  reason: PickRefusal,
  intent: ProgramSwitchKeyIntent,
  { cameras, fitting = null }: SwitchedProgram,
): string {
  if (reason !== "camera_unsynced") return REFUSAL_NOTICE[reason];
  const index = "cameraIndex" in intent ? intent.cameraIndex : 0;
  const cam = cameras[index];
  return cam ? cameraOutOfSync(cameraName(cam, cameras), fitting) : "";
}

export const outOfRangeNotice = (digit: number, count: number): string =>
  `Camera ${String(digit)} isn't set up. This show has ${String(count)} ${count === 1 ? "camera" : "cameras"}.`;

export function reduceRangePin(
  prev: ProgramSession,
  intent: ProgramSwitchKeyIntent,
  span: { readonly start: number; readonly end: number },
  program: SwitchedProgram,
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
      notice: refusal(pick, intent, program),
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
  program: SwitchedProgram,
  isPlaying: boolean,
): ProgramStep {
  if (intent.kind === "preview_camera") {
    const cam = program.cameras[intent.cameraIndex];
    if (cam && !cam.synced) {
      return {
        session: prev,
        send: null,
        notice: refusal("camera_unsynced", intent, program),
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
    notice = refusal(result.send.reason, intent, program);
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
