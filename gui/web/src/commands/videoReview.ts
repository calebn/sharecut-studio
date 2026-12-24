import { useDawStore } from "../state/dawStore";
import type { LinkedReveal } from "../types/project";
import {
  allReviewedText,
  directorShotIds,
  firstReviewId,
  nextAfterId,
  REVIEW_LEAD_SEC,
  reviewTotals,
  stepReviewId,
} from "../utils/programReview";
import { formatTimeShort } from "../utils/time";
import { dispatchProgram } from "../video/programDispatch";
import { reviewCommand } from "../video/programEpisodeState";
import { readPlayheadSec } from "../video/programSessionOps";
import { registerCommand } from "./execute";
import { executePointerCommand } from "./pointer";
import { seekTransport } from "./seek";
import type { ExecuteResult } from "./types";

const OK: ExecuteResult = { status: "ok" };

/** Moves the review to a shot. An Inspector that is open on the review goes with it. */
export function reviewShot(shotId: string, reveal: LinkedReveal | null): void {
  const live = useDawStore.getState();
  const before = live.programSession?.reviewShotId;
  const following = before != null && live.inspectorKey === `shot:${before}`;
  live.patchProgramSession({ reviewShotId: shotId, timelineShotId: null });
  live.setSelection({ kind: "shot", id: shotId }, reveal);
  if (following) live.setInspectorOpen(true);
}

function showShot(shotId: string): void {
  const shot = useDawStore
    .getState()
    .project?.video?.shots.find((entry) => entry.id === shotId);
  if (!shot) return;
  reviewShot(shotId, null);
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
  useDawStore
    .getState()
    .patchProgramSession({ reviewShotId: null, reviewRoster: [] });
}

function step(direction: "prev" | "next"): ExecuteResult {
  const { programSession, project } = useDawStore.getState();
  const video = project?.video;
  if (!programSession?.reviewShotId || !video) return OK;
  const to = stepReviewId(
    video,
    programSession.reviewShotId,
    direction,
    readPlayheadSec(),
  );
  if (to !== null) showShot(to);
  else {
    useDawStore
      .getState()
      .announceStatus(direction === "prev" ? "First switch" : "Last switch", {
        toast: false,
      });
  }
  return OK;
}

async function markReviewed(
  args: Record<string, unknown>,
): Promise<ExecuteResult> {
  const { programSession, project } = useDawStore.getState();
  const video = project?.video;
  const id =
    typeof args.shotId === "string"
      ? args.shotId
      : programSession?.reviewShotId;
  if (!programSession || !video || !id) return OK;
  if (programSession.inFlightShotIds.includes(id)) return OK;
  const next = nextAfterId(video, id);
  const total = reviewTotals(video).total;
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
  const { announceStatus, project: after } = useDawStore.getState();
  if (next.id === null) {
    endReview();
    announceStatus(allReviewedText(total), { toast: false });
    return OK;
  }
  showShot(next.id);
  const shot = after?.video?.shots.find((entry) => entry.id === next.id);
  if (next.wrapped && shot) {
    announceStatus(
      `Back to the first unreviewed switch at ${formatTimeShort(shot.start)}`,
      { toast: false },
    );
  }
  return OK;
}

export function registerVideoReviewCommands(): void {
  registerCommand("video.review", () => {
    const video = useDawStore.getState().project?.video;
    const id = video ? firstReviewId(video, readPlayheadSec()) : null;
    if (video && id !== null) {
      useDawStore
        .getState()
        .patchProgramSession({ reviewRoster: directorShotIds(video) });
      showShot(id);
    }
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
