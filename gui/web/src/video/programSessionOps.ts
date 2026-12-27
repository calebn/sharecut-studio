import { hasPendingRipple } from "../document/pendingDrafts";
import { overlayTimesBase, timesHead } from "../document/timesHead";
import { useDawStore } from "../state/dawStore";
import type { ToastKind } from "../state/types";
import type { ProgramLivePin } from "../types/programSwitch";
import { camerasFitting } from "./cameraSync";
import type { ProgramCommand, ProgramReply } from "./programCommands";
import {
  type ProgramStep,
  reduceEditedLivePin,
  reduceEndLivePin,
  reduceLivePinHead,
  reducePendingRippleLivePin,
  reduceSwitchIntent,
} from "./programEpisodeState";
import { livePinPayloadAt } from "./programPayloads";
import type { ProgramSwitchKeyIntent } from "./programSwitchState";

export type ProgramOpResult = {
  readonly path: string;
  readonly send: ProgramCommand | null;
  readonly notice: string | null;
  readonly done?: string | ((reply: ProgramReply) => string);
  readonly kind?: ToastKind;
};

function commit(step: ProgramStep, path: string): ProgramOpResult {
  useDawStore
    .getState()
    .setProgramSession(reduceLivePinHead(step.session, timesHead()));
  return { path, send: step.send, notice: step.notice };
}

function commitClosingPin(
  step: ProgramStep,
  closingPin: ProgramLivePin | null,
  endSec: number,
  path: string,
): ProgramOpResult {
  if (step.send?.kind === "pin" && closingPin && hasPendingRipple()) {
    const payload = livePinPayloadAt(closingPin, endSec, overlayTimesBase());
    return commit(
      { ...step, send: payload ? { kind: "pin", payload } : null },
      path,
    );
  }
  return commit(step, path);
}

export function readPlayheadSec(): number {
  const raw = useDawStore.getState().playheadSec;
  return Number.isFinite(raw) && raw >= 0 ? raw : 0;
}

export function runSwitchIntent(
  intent: ProgramSwitchKeyIntent,
): ProgramOpResult | null {
  const s = useDawStore.getState();
  const { programSession, project, isPlaying } = s;
  const video = project?.video;
  if (!programSession || !video) return null;
  const playhead = readPlayheadSec();
  const step = reduceSwitchIntent(
    programSession,
    intent,
    playhead,
    { ...video, fitting: camerasFitting(s) },
    isPlaying,
  );
  return isPlaying
    ? commitClosingPin(
        step,
        programSession.livePin,
        playhead,
        programSession.hostPath,
      )
    : commit(step, programSession.hostPath);
}

export function runEndLivePin(endSec?: number): ProgramOpResult | null {
  const { programSession } = useDawStore.getState();
  const pin = programSession?.livePin;
  if (!pin) return null;
  const rawEnd = endSec ?? readPlayheadSec();
  const resolvedEnd = Math.max(
    pin.startedAtSec,
    Number.isFinite(rawEnd) ? rawEnd : 0,
  );
  return commitClosingPin(
    reduceEndLivePin(programSession, resolvedEnd),
    pin,
    resolvedEnd,
    programSession.hostPath,
  );
}

/** Has an open live switch go on after an edit; its times up to now are of the show before. */
export function followLivePin(playheadSec: number, headId: string): void {
  const { programSession, setProgramSession } = useDawStore.getState();
  const pin = programSession?.livePin;
  if (!pin) return;
  if (timesHead() === null) {
    // Wait until own pending ripple trims resolve before attaching a post-edit head.
    if (pin.stretches) {
      setProgramSession(
        reducePendingRippleLivePin(programSession, playheadSec, true),
      );
    }
    return;
  }
  setProgramSession(reduceEditedLivePin(programSession, playheadSec, headId));
}

/** Tracks when an unanswered own ripple trim shifts the screen mid-switch. */
export function syncLivePinPendingRipple(playheadSec: number): void {
  const { programSession, setProgramSession } = useDawStore.getState();
  if (!programSession?.livePin?.stretches) return;
  const next = reducePendingRippleLivePin(
    programSession,
    playheadSec,
    hasPendingRipple(),
  );
  if (next !== programSession) setProgramSession(next);
}

export function dropPreview(): void {
  const { programSession, patchProgramSession } = useDawStore.getState();
  if (programSession?.previewIndex != null) {
    patchProgramSession({ previewIndex: null });
  }
}

export function dropLivePin(): void {
  const { programSession, patchProgramSession } = useDawStore.getState();
  if (programSession?.livePin) patchProgramSession({ livePin: null });
}
