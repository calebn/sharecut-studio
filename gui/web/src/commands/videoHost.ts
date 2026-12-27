import { selectionSpan } from "../edit/editSelection";
import { wordsApart } from "../edit/selectionClipboard";
import { useDawStore } from "../state/dawStore";
import { scriptColumnShown } from "../utils/editArrangement";
import { toastCopy } from "../utils/toastCatalog";
import { cameraName } from "../video/cameraNames";
import { cameraOutOfSync, camerasFitting } from "../video/cameraSync";
import { editPicture } from "../video/editPicturePref";
import { dispatchProgram } from "../video/programDispatch";
import {
  outOfRangeNotice,
  reduceRangePin,
  togglePinCommand,
} from "../video/programEpisodeState";
import { anglePayload } from "../video/programPayloads";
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
  const program = { ...video, fitting: camerasFitting(s) };
  const targetId =
    programSession.reviewShotId ??
    (selection?.kind === "shot" ? selection.id : null);
  if (targetId !== null) {
    const shot = video.shots.find((x) => x.id === targetId);
    if (shot) {
      const step = reduceRangePin(
        programSession,
        intent,
        { start: shot.start, end: shot.end },
        program,
        shot.id,
      );
      s.setProgramSession(step.session);
      return dispatchProgram({
        path: programSession.hostPath,
        send: step.send,
        notice: step.notice,
      });
    }
  }
  if (selection?.kind === "range" || selection?.kind === "transcriptRange") {
    const apart = wordsApart(project, selection);
    if (apart) return { status: "disabled", reason: apart };
    const span = selectionSpan(selection, project);
    if (span) {
      const step = reduceRangePin(
        programSession,
        intent,
        { start: span.start, end: span.end },
        program,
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

function shotOf(args: Record<string, unknown>) {
  const { project, selection } = useDawStore.getState();
  const id =
    typeof args.shotId === "string"
      ? args.shotId
      : selection?.kind === "shot"
        ? selection.id
        : null;
  return project?.video?.shots.find((shot) => shot.id === id) ?? null;
}

function togglePin(args: Record<string, unknown>): Promise<ExecuteResult> {
  const { programSession } = useDawStore.getState();
  const shot = shotOf(args);
  if (!programSession || !shot) return Promise.resolve({ status: "ok" });
  return dispatchProgram({
    path: programSession.hostPath,
    send: togglePinCommand(shot),
    notice: null,
    done: toastCopy(
      shot.source === "pinned" ? "program.unpinned" : "program.pinned",
    ),
  });
}

function setShotAngle(args: Record<string, unknown>): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const { programSession, project } = s;
  const shot = shotOf(args);
  const cameras = project?.video?.cameras ?? [];
  const cam = cameras.find((c) => c.id === args.cam);
  const also = Array.isArray(args.also)
    ? args.also.filter((id): id is string => typeof id === "string")
    : [];
  if (!programSession || !shot || !cam)
    return Promise.resolve({ status: "ok" });
  const blocked = [cam, ...cameras.filter((c) => also.includes(c.id))].find(
    (c) => !c.synced,
  );
  if (blocked) {
    const note = cameraOutOfSync(
      cameraName(blocked, cameras),
      camerasFitting(s),
    );
    s.announceStatus(note, { toast: false });
    return Promise.resolve({ status: "disabled", reason: note, told: true });
  }
  return dispatchProgram({
    path: programSession.hostPath,
    send: {
      kind: "angle",
      payload: anglePayload(shot.id, { cam: cam.id, also }),
    },
    notice: null,
  });
}

/** The picture sits above the Script, so showing it brings a hidden Script back. */
function togglePicture(): ExecuteResult {
  const s = useDawStore.getState();
  const show = !(editPicture.get() && scriptColumnShown(s));
  editPicture.set(show);
  if (!scriptColumnShown(s)) s.setScriptCollapsed(false);
  s.announceStatus(toastCopy("view.pictureVisibility", show));
  return { status: "ok" };
}

export function registerVideoCommands(): void {
  registerCommand("video.togglePicture", togglePicture);
  registerCommand("video.togglePin", togglePin);
  registerCommand("video.setShotAngle", setShotAngle);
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
  registerCommand("video.grid", ({ size }) =>
    switchTo(
      typeof size === "number"
        ? { kind: "pin_grid", size }
        : { kind: "pin_grid" },
    ),
  );
  registerCommand("video.endLivePin", () =>
    dispatchProgram(runEndLivePin(readPlayheadSec())),
  );
}
