import { useDawStore } from "../state/dawStore";
import type { ToastKind } from "../state/types";
import type { ProjectView } from "../types/project";
import { followedSec } from "../utils/followedTimes";
import { camerasFitting } from "./cameraSync";
import type { ProgramCommand, ProgramReply } from "./programCommands";
import {
  type ProgramStep,
  reduceEndLivePin,
  reduceFollowLivePin,
  reduceSwitchIntent,
} from "./programEpisodeState";
import type { ProgramSwitchKeyIntent } from "./programSwitchState";

export type ProgramOpResult = {
  readonly path: string;
  readonly send: ProgramCommand | null;
  readonly notice: string | null;
  readonly done?: string | ((reply: ProgramReply) => string);
  readonly kind?: ToastKind;
};

function commit(step: ProgramStep, path: string): ProgramOpResult {
  useDawStore.getState().setProgramSession(step.session);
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

/** Keeps an open live switch on its words after an edit made *now* of *before*. */
export function runFollowLivePin(
  before: ProjectView | null,
  now: ProjectView | null,
): ProgramOpResult | null {
  const { programSession } = useDawStore.getState();
  if (!programSession?.livePin) return null;
  return commit(
    reduceFollowLivePin(
      programSession,
      (sec) => followedSec(before, now, sec),
      readPlayheadSec(),
    ),
    programSession.hostPath,
  );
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
