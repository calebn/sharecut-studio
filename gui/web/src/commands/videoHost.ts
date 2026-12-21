import { selectionSpan } from "../edit/editSelection";
import { useDawStore } from "../state/dawStore";
import { dispatchProgram } from "../video/programDispatch";
import { outOfRangeNotice, reduceRangePin } from "../video/programEpisodeState";
import {
  dropPreview,
  readPlayheadSec,
  runEndLivePin,
  runSwitchIntent,
} from "../video/programSessionOps";
import type { ProgramSwitchKeyIntent } from "../video/programSwitchState";
import { registerCommand } from "./execute";
import type { ExecuteResult } from "./types";

const PICK_HINT = "Press 1–9, or choose a camera in the Program bar";

type CameraIntent = Extract<ProgramSwitchKeyIntent, { readonly digit: number }>;

function cameraIntent(args: Record<string, unknown>): CameraIntent | null {
  const index = args.index;
  const video = useDawStore.getState().project?.video;
  if (typeof index !== "number" || !Number.isInteger(index) || index < 0) {
    return null;
  }
  const cameraCount = video?.cameras.length ?? 0;
  const digit = index + 1;
  return index >= cameraCount
    ? { kind: "camera_out_of_range", cameraIndex: index, digit, cameraCount }
    : { kind: "pin_camera", cameraIndex: index, digit };
}

async function switchTo(
  intent: ProgramSwitchKeyIntent,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const { programSession, project, selection } = s;
  const video = project?.video;
  if (!programSession || !project || !video) return { status: "ok" };
  if (selection?.kind === "range" || selection?.kind === "transcriptRange") {
    const span = selectionSpan(selection, project);
    if (span) {
      const step = reduceRangePin(
        programSession,
        intent,
        { start: span.start, end: span.end },
        video,
      );
      s.setProgramSession(step.session);
      return dispatchProgram({
        path: programSession.hostPath,
        send: step.send,
        notice: step.notice,
      });
    }
  }
  return dispatchProgram(runSwitchIntent(intent));
}

export function registerVideoCommands(): void {
  registerCommand("video.switchAngle", (args) => {
    const intent = cameraIntent(args);
    if (intent === null) {
      return { status: "disabled", reason: PICK_HINT, hint: true };
    }
    return switchTo(intent);
  });
  registerCommand("video.previewAngle", (args) => {
    if (args.on === false) {
      dropPreview();
      return { status: "ok" };
    }
    const intent = cameraIntent(args);
    if (intent === null) return { status: "ok" };
    if (intent.kind === "camera_out_of_range") {
      useDawStore
        .getState()
        .announceStatus(outOfRangeNotice(intent.digit, intent.cameraCount), {
          toast: false,
        });
      return { status: "ok" };
    }
    return dispatchProgram(
      runSwitchIntent({
        kind: "preview_camera",
        cameraIndex: intent.cameraIndex,
        digit: intent.digit,
      }),
    );
  });
  registerCommand("video.wide", () => switchTo({ kind: "pin_wide" }));
  registerCommand("video.grid", () => switchTo({ kind: "pin_grid" }));
  registerCommand("video.endLivePin", () =>
    dispatchProgram(runEndLivePin(readPlayheadSec())),
  );
}
