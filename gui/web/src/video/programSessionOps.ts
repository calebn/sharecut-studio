import { useDawStore } from "../state/dawStore";
import type { ToastKind } from "../state/types";
import { camerasFitting } from "./cameraSync";
import type { ProgramCommand, ProgramReply } from "./programCommands";
import {
  type ProgramStep,
  reduceEditedLivePin,
  reduceEndLivePin,
  reduceLivePinHead,
  reduceSwitchIntent,
} from "./programEpisodeState";
import type { ProgramSwitchKeyIntent } from "./programSwitchState";
import { timesHead } from "./timesHead";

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
  return commit(
    reduceSwitchIntent(
      programSession,
      intent,
      readPlayheadSec(),
      { ...video, fitting: camerasFitting(s) },
      isPlaying,
    ),
    programSession.hostPath,
  );
}

export function runEndLivePin(endSec?: number): ProgramOpResult | null {
  const { programSession } = useDawStore.getState();
  if (!programSession?.livePin) return null;
  return commit(
    reduceEndLivePin(programSession, endSec ?? readPlayheadSec()),
    programSession.hostPath,
  );
}

/** Has an open live switch go on after an edit; its times up to now are of the show before. */
export function followLivePin(playheadSec: number, headId: string): void {
  const { programSession, setProgramSession } = useDawStore.getState();
  const pin = programSession?.livePin;
  if (!pin) return;
  // It began over an own trim, and other steps can land before that one.
  if (!pin.stretches && timesHead() === null) return;
  setProgramSession(reduceEditedLivePin(programSession, playheadSec, headId));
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
