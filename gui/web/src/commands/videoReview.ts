import { useDawStore } from "../state/dawStore";
import { dispatchProgram } from "../video/programDispatch";
import { reviewCommand } from "../video/programEpisodeState";
import {
  firstReviewId,
  nextAfterId,
  REVIEW_LEAD_SEC,
  stepReviewId,
} from "../video/programReview";
import { readPlayheadSec } from "../video/programSessionOps";
import { registerCommand } from "./execute";
import { executePointerCommand } from "./pointer";
import { seekTransport } from "./seek";
import type { ExecuteResult } from "./types";

const OK: ExecuteResult = { status: "ok" };

function showShot(shotId: string): void {
  const live = useDawStore.getState();
  const shot = live.project?.video?.shots.find((entry) => entry.id === shotId);
  if (!shot) return;
  live.patchProgramSession({ reviewShotId: shotId });
  live.setSelection({ kind: "shot", id: shotId }, null);
  void seekTransport(Math.max(0, shot.start - REVIEW_LEAD_SEC), null).then(
    () => {
      if (!useDawStore.getState().isPlaying) {
        void executePointerCommand("transport.togglePlay", {
          episodeOnly: true,
        });
      }
    },
  );
}

function endReview(): void {
  useDawStore.getState().patchProgramSession({ reviewShotId: null });
}

function step(direction: "prev" | "next"): ExecuteResult {
  const { programSession, project } = useDawStore.getState();
  const video = project?.video;
  if (!programSession?.reviewShotId || !video) return OK;
  const to = stepReviewId(video, programSession.reviewShotId, direction);
  if (to !== null) showShot(to);
  return OK;
}

async function markReviewed(): Promise<ExecuteResult> {
  const { programSession, project } = useDawStore.getState();
  const video = project?.video;
  const id = programSession?.reviewShotId;
  if (!programSession || !video || !id) return OK;
  const next = nextAfterId(video, id);
  const send = reviewCommand(video.shots, [id]);
  if (send !== null) {
    const result = await dispatchProgram({
      path: programSession.hostPath,
      send,
      notice: null,
      done: "Marked reviewed",
      kind: "review",
    });
    if (result.status !== "ok") return result;
  }
  if (useDawStore.getState().programSession?.reviewShotId !== id) return OK;
  if (next === null) endReview();
  else showShot(next);
  return OK;
}

export function registerVideoReviewCommands(): void {
  registerCommand("video.review", () => {
    const video = useDawStore.getState().project?.video;
    const id = video ? firstReviewId(video, readPlayheadSec()) : null;
    if (id !== null) showShot(id);
    return OK;
  });
  registerCommand("video.endReview", () => {
    endReview();
    return OK;
  });
  registerCommand("video.reviewPrev", () => step("prev"));
  registerCommand("video.reviewNext", () => step("next"));
  registerCommand("video.markReviewed", markReviewed);
  registerCommand("video.markAllReviewed", async () => {
    const { programSession, project } = useDawStore.getState();
    const send = reviewCommand(project?.video?.shots ?? []);
    if (!programSession || send === null) return OK;
    const result = await dispatchProgram({
      path: programSession.hostPath,
      send,
      notice: null,
      done: "Marked every switch reviewed",
    });
    if (result.status === "ok") endReview();
    return result;
  });
  registerCommand("video.directTheShow", async () => {
    const { programSession } = useDawStore.getState();
    if (!programSession) return OK;
    return dispatchProgram({
      path: programSession.hostPath,
      send: { kind: "mode", payload: { mode: "auto" } },
      notice: null,
      done: (reply) =>
        `Directed the show: ${String(reply.switchCount)} ${reply.switchCount === 1 ? "switch" : "switches"}`,
    });
  });
}
